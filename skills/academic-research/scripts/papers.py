#!/usr/bin/env python3
"""Find, read, check and cite papers from open sources. Rows on stdout, counts and warnings on stderr.

  papers.py search '("trust game" OR reciprocity) AND culture' --since 2010 --out found.csv --log search-log.md
  papers.py read 10.7717/peerj.4375 PMC5815332 arXiv:1706.03762 my-copy.pdf --folder papers
  papers.py rank found.csv more.csv --marks marks.csv
  papers.py similar 10.7717/peerj.4375 10.1371/journal.pone.0011273 --out cited.csv
  papers.py network 10.7717/peerj.4375 10.1371/journal.pone.0011273 --show citing --since 2024
  papers.py path 10.7717/peerj.4375 10.1371/journal.pone.0011273
  papers.py map found.csv --marks marks.csv --out map.html
  papers.py quotes evidence.csv
  papers.py check references.bib
  papers.py cite 10.7717/peerj.4375 --style apa
  papers.py tidy references.bib --dedupe --sort key --out tidied.bib

No key is needed. Optional environment variables: OPENALEX_API_KEY (free, more searches a day), S2_API_KEY and
CORE_API_KEY (free, for the sources s2 and core), RESEARCH_EMAIL (sent to Unpaywall only, which asks for one),
LIBRARY_LINK (a proxy or link resolver address with {doi} in it).
"""

import argparse
import bisect
import collections
import csv
import datetime
import difflib
import gzip
import hashlib
import heapq
import html
import http.client
import io
import itertools
import json
import math
import os
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext, suppress
from html.parser import HTMLParser
from pathlib import Path

import openalex
from openalex import Fail, guarded

URLS = {
    "pubmed": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils",
    "europepmc": "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
    "arxiv": "https://export.arxiv.org/api/query",
    "econbiz": "https://api.econbiz.de/v1/search",
    "eric": "https://api.ies.ed.gov/eric/",
    "s2": "https://api.semanticscholar.org/graph/v1",
    "openaire": "https://api.openaire.eu/graph/v2/researchProducts",
    "flora": "https://rep-api.forrt.org/v1/prefix-lookup",
    "core": "https://api.core.ac.uk/v3",
    "nep": "https://nep.repec.org/rss",
    "crossref": "https://api.crossref.org/works",
    "inspire": "https://inspirehep.net/api/literature",
    "biorxiv": "https://api.biorxiv.org/details",
    "pmc": "https://pmc-oa-opendata.s3.amazonaws.com",
    "arxiv_papers": "https://arxiv.org",
    "unpaywall": "https://api.unpaywall.org/v2",
    "datacite": "https://api.datacite.org/dois",
    "trials": "https://clinicaltrials.gov/api/v2/studies",
    "doi": "https://doi.org",
    "openlibrary": "https://openlibrary.org/search.json",
    "inciteful": "https://incitefulmed.com/academic/mcp",
}
GAPS = {"pubmed": 0.4, "arxiv": 3, "arxiv_papers": 3, "crossref": 1, "crossref/": 0.25, "doi": 0.25, "inspire": 0.4, "s2": 1.5, "core": 6, "inciteful": 0.5, "openlibrary": 1,
        "d.repec.org": 2}  # seconds between requests that a service or the host of a link asks for; "crossref/" is the record of one DOI
KEYS = {"s2": ("S2_API_KEY", "x-api-key", ""), "core": ("CORE_API_KEY", "Authorization", "Bearer ")}  # variable, header, scheme
CORE_FILE = re.compile(r"https?://(?:[\w-]+\.)?core\.ac\.uk/(?:download|reader)/(?:pdf/)?(\d+)")
CORE_PAGE = 100  # rows; CORE refuses more
CORE_TEXTS = 20  # papers in one request for full texts
TRIES = 4
S2_TRIES = 9  # it refuses many requests in a row, also below its limit: about a minute of trying
LONGEST_WAIT = 16  # seconds between two tries, unless the service names a time
TIMEOUT = 60
LONG_TIMEOUT = 240  # Inciteful builds the network of much cited papers when somebody asks for it
VIEW = 100  # rows of one view; Inciteful gives no more
MAPPED = 300  # papers in one picture
MISSING = 20  # works named that several papers of a map cite, and that are not in it
TEAM = 3  # papers joined by shared authors that papers map names
LARGEST = 80_000_000  # bytes read of one answer
CITERS = 300  # citing works read by papers similar
S2_BATCH = 500  # papers of one request
CITATIONS = 9_999  # Semantic Scholar cuts an answer here without a word
SINGLE = 15  # records that Crossref gives faster one by one (0.4 s each) than in one list (5 to 19 s)
LISTS = 50  # works in one request for reference lists or registry records; Semantic Scholar cuts longer answers without a word
OPERATORS = 4  # OpenAIRE refuses a query with more
TITLES = 25  # in one search of OpenAlex; the address must stay short
PREFIXES = 200  # in one request for replications
BATCH = 40  # identifiers in one Europe PMC query
MOST = 1_000  # rows of one source
COLUMNS = ("id", "title", "year", "authors", "source", "type", "cited_by_count", "doi", "pmid", "pmcid", "arxiv",
           "oa_url", "is_retracted", "found_in", "same_title_as", "abstract")
BRIEF = "id,title,year,source,cited_by_count,found_in,same_title_as"
IDS = ("doi", "pmid", "pmcid", "arxiv")
SICI = r"\d\.\d\.[A-Za-z]{2};"  # follows the brackets in a DOI from before about 2002: <377::AID-JCC1>3.0.CO;2-P
DOI = rf"10\.\d{{4,9}}/[^\s\"<>{{}}]+(?:<[^\s\"<>{{}}]*>{SICI}[^\s\"<>{{}}]+)?"
TAG = rf"</?[a-zA-Z][^<>]*>(?!{SICI})"  # markup
BIORXIV = ("10.1101/", "10.64898/")  # the DOIs of bioRxiv and medRxiv
ARXIV = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})"


class Look(Fail):
    """The command did its work, and something that it found needs a look: exit code 1, but no error."""


def tell(line):
    print(f"# {line}", file=sys.stderr)


# ---------------------------------------------------------------- requests

next_turn, turns = {}, threading.Lock()
alone = dict.fromkeys(("crossref", "doi"), threading.Lock())  # Crossref allows one open request, and doi.org passes most to it


class Redirect(urllib.request.HTTPRedirectHandler):
    """CORE forbids programs to fetch its files in any way but its interface, and disables keys for it."""

    def redirect_request(self, request, stream, code, message, headers, target):
        if CORE_FILE.match(target) and not request.full_url.startswith(URLS["core"]) and not CORE_FILE.match(request.full_url):
            raise Fail("core.ac.uk refuses programs", 403)
        return super().redirect_request(request, stream, code, message, headers, target)


opener = urllib.request.build_opener(Redirect, urllib.request.HTTPCookieProcessor())  # a repository can send each visitor without its cookie back to the same address


def turn(host, gap):
    """Reserve the next request to a host; the seconds to wait for it.

    The limits count for a key or an address, so all runs share one clock, in the folder of the saved answers.
    """
    if not gap:
        return 0
    with turns:
        try:
            file = openalex.cache_folder() / "turns.sqlite"
            file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(file, isolation_level=None)) as clock:
                clock.execute("PRAGMA synchronous = OFF")  # nothing here must survive a power cut
                clock.execute("CREATE TABLE IF NOT EXISTS turns (host TEXT PRIMARY KEY, taken REAL, next REAL)")
                clock.execute("BEGIN IMMEDIATE")  # the other runs wait here
                now = time.time()
                taken, start = clock.execute("SELECT taken, next FROM turns WHERE host = ?", (host,)).fetchone() or (0, 0)
                start = max(now, start) if taken <= now else now  # else somebody set the clock back
                clock.execute("REPLACE INTO turns VALUES (?, ?, ?)", (host, now, start + gap))
                clock.execute("COMMIT")
            return max(0, start - time.time())
        except (OSError, sqlite3.Error):  # no folder to write in: this run alone keeps the limit
            now = time.monotonic()
            start = max(now, next_turn.get(host, 0))
            next_turn[host] = start + gap
            return start - now


def secret(service):
    return openalex.api_key(KEYS[service][0], "academic-research.conf")


def fetch(run, service, path="", params=None, accept="*/*", tries=0, timeout=TIMEOUT, body=None, check=None):
    """The bytes of one answer, from the saved answers of the last 24 hours when there.

    `service` is a name in URLS, or a complete address. `body` is sent as JSON.
    `check` raises Fail for an answer that must not be saved.
    """
    address = urllib.parse.quote(URLS.get(service, service) + path, safe="%/:=&?~#+!$,;'@()*[]")  # some links hold a space
    url = address + ("?" + urllib.parse.urlencode(params) if params else "")
    try:
        host = re.match(r"https?://", url) and urllib.parse.urlsplit(url).netloc
    except ValueError:  # http://[bad
        host = ""
    if not host:
        raise Fail(f"not a web address: {url}")
    file = openalex.cache_folder() / hashlib.sha256(json.dumps([url, accept] + ([body] if body else [])).encode()).hexdigest()
    if not run.fresh and (raw := openalex.saved_answer(file)):
        run.reused += 1
        return raw
    if service not in URLS and host in run.silent:
        raise Fail(f"{host}: timed out")
    request = urllib.request.Request(url, headers={"Accept": accept, "Accept-Encoding": "gzip", "User-Agent": "academic-research-skill"})
    if body:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    tries = tries or (S2_TRIES if service == "s2" else TRIES)
    hint = ""
    if service in KEYS:
        name, header, scheme = KEYS[service]
        if value := secret(service):
            request.add_unredirected_header(header, scheme + value)  # a redirect to another host must not carry it
        else:
            hint = f"; set {name}, the key is free"
    for attempt in range(tries):
        wait = min(2 ** attempt, LONGEST_WAIT) * random.uniform(0.5, 1)
        try:
            with alone.get(service, nullcontext()):
                time.sleep(turn(host, GAPS.get(service + "/" * bool(path), GAPS.get(service, GAPS.get(host, 0)))))
                with opener.open(request, timeout=timeout) as response:
                    packed = response.headers.get("Content-Encoding") == "gzip"
                    raw = (gzip.GzipFile(fileobj=response) if packed else response).read(LARGEST + 1)
            if len(raw) > LARGEST:
                raise Fail(f"{host}: the file is too large")
            if check:
                check(raw)
            openalex.save_answer(file, raw)
            return raw
        except urllib.error.HTTPError as error:
            problem = Fail(f"{host}: HTTP {error.code}" + (hint if error.code in (401, 403, 429) else ""), error.code)
            asked = error.headers.get("Retry-After") or ""
            wait = max(wait, int(asked) if asked.isdigit() else 0)
            with suppress(TypeError, ValueError):  # CORE names the moment
                moment = datetime.datetime.strptime(error.headers.get("X-RateLimit-Retry-After"), "%Y-%m-%dT%H:%M:%S%z")
                wait = max(wait, (moment - datetime.datetime.now(datetime.timezone.utc)).total_seconds())
            if error.code != 429 and error.code < 500 or wait > openalex.MAX_WAIT:
                raise problem from None
        except (OSError, EOFError, zlib.error, http.client.HTTPException, ValueError) as error:
            problem = Fail(f"{host}: {error}")
            if service not in URLS and isinstance(getattr(error, "reason", error), (socket.timeout, TimeoutError)):  # two classes before Python 3.10
                run.silent.add(host)  # it would hold every other link to it just as long
                raise problem from None
        if attempt < tries - 1:
            time.sleep(wait)
    raise problem


NEEDS = {"crossref": "message", "econbiz": "hits", "eric": "response", "openaire": "header", "trials": "studies"}  # the field that every good answer has


def fetch_json(run, service, path="", params=None, accept="application/json", body=None, tries=0, needs=""):
    """`needs` names the field without which the answer is a failure, also when it came as HTTP 200."""
    needs = needs or NEEDS.get(service)

    def parsed(raw):
        try:
            answer = json.loads(raw)
        except ValueError:  # some hosts answer 200 with a page for people
            raise Fail(f"{service}: the answer is not JSON") from None
        if not isinstance(answer, list if body and not needs else dict):  # only a batch gives a list
            raise Fail(f"{service}: the answer is no record")
        if needs and answer.get(needs) is None:
            raise Fail(f"{service}: {answer.get('errMsg') or answer.get('message') or 'no result list'}")
        return answer

    return parsed(fetch(run, service, path, params, accept, tries, body=body, check=parsed))


def fetch_xml(run, service, path="", params=None, root=""):
    return parse_xml(fetch(run, service, path, params, check=lambda raw: parse_xml(raw, service, root)), service)


def parse_xml(raw, service, root=""):
    try:
        node = ET.fromstring(raw)
    except ET.ParseError:
        raise Fail(f"{service}: the answer is not XML") from None
    if root and node.tag != root:
        raise Fail(f"{service}: {plain(node)[:200] or 'no result list'}")
    return node


def absent(problem):
    """The host answered, and has no such record. Any other failure proves nothing."""
    return problem.code in (404, 410)


def refused(problem):
    return problem.code in (400, 401, 403)


# ---------------------------------------------------------------- identifiers and text

def bare_doi(text):
    text = text or ""
    if text.startswith("http"):
        text = re.sub("%2f", "/", text, flags=re.I)
        text = re.sub(r"(10\.\d{4,9}/[^\s?#&]*)[?#&]\S*", r"\1", text)  # what follows the DOI in an address
        text = re.sub(r"(10\.\d{4,9}/\S+?)(?:/(?:full|abstract|e?pdf|html|meta))+/?$", r"\1", text)
        text = re.sub(r"^(https?://(?:academic\.oup\.com/.*10\.\d{4,9}/.+(?=/\d+$)|link\.springer\.com/.+(?=\.pdf$))).*", r"\1", text)  # a number, or the kind of file
    found = re.search(DOI, urllib.parse.unquote(text))
    if not found:
        return ""
    doi = found[0].partition("](")[0].rstrip(".,;:'*`")  # Markdown
    while doi.endswith((")", "]")) and doi.count(doi[-1]) > doi.count("(" if doi[-1] == ")" else "["):
        doi = doi[:-1].rstrip(".,;:'")
    if doi.startswith(BIORXIV):
        doi = re.sub(r"(?<=\d)v\d+(\.\w.*)?$", "", doi)  # the version in an address of bioRxiv or medRxiv
    return re.sub(r"^(10\.1007/.+)\.pdf$", r"\1", doi.lower())


CRAN = "10.32614/cran.package."  # packages that CRAN has archived have no DOI


def identify(raw):
    """{kind: value} for one identifier or address; empty when it is none."""
    text = raw.strip()
    if doi := bare_doi(text):
        paper = re.fullmatch(rf"10\.48550/arxiv\.({ARXIV})(v\d+)?", doi, re.I)
        return {"doi": f"10.48550/arxiv.{paper[1]}", "arxiv": paper[1]} if paper else {"doi": doi}
    if found := re.fullmatch(rf"(?:https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)?({ARXIV})(v\d+)?(?:\.pdf)?",
                             text, re.I):
        return {"arxiv": found[1], "doi": f"10.48550/arxiv.{found[1].lower()}"}
    if found := re.search(r"\bPMC\d+", text, re.I):
        return {"pmcid": found[0].upper()}
    if found := re.fullmatch(r"(?:pmid:\s*|https?://pubmed\.ncbi\.nlm\.nih\.gov/)(\d+)/?", text, re.I):
        return {"pmid": found[1]}
    if found := re.fullmatch(r"(?:https?://(?:api\.)?openalex\.org/(?:works/)?)?(W\d+)", text, re.I):
        return {"openalex": found[1].upper()}
    if found := re.search(r"https?://cran\.r-project\.org/(?:package=|web/packages/)([a-z][a-z0-9.]*[a-z0-9])", text, re.I):
        return {"doi": CRAN + found[1].lower()}
    return {}


def raised(text):
    """Text with ^ for the mark of a superscript between two digits: 45 people with a note 12 are not 4512."""
    return re.sub(r"(?<=\d)\0(?=[-\u2212]?\d)", "^", text).replace("\0", "")


def plain(node):
    """The text of an XML node on one line."""
    def parts(node):
        yield node.text or ""
        for child in node:
            if local(child) == "sup":
                yield "\0"
            if local(child) != "tex-math":
                yield from parts(child)
            yield child.tail or ""

    return " ".join(raised("".join(parts(node))).split()) if node is not None else ""


def local(node):
    return node.tag.rpartition("}")[2] if isinstance(node.tag, str) else ""


def untagged(text):
    marked = re.sub(r"<(?:\w+:)?sup\b[^<>]*>", "\0", text or "")
    return " ".join(html.unescape(raised(re.sub(TAG, "", marked))).split())


LETTERS = str.maketrans({"\u00f8": "o", "\u0142": "l", "\u0111": "d", "\u00f0": "d", "\u00fe": "th", "\u00df": "ss", "\u00e6": "ae", "\u0153": "oe", "\u0131": "i", "&": "and"})
SPELLED = str.maketrans({"\u00e4": "ae", "\u00f6": "oe", "\u00fc": "ue", "\u00f8": "oe", "\u00e5": "aa"})


def key(text):
    """Letters and digits only, without accents, to compare titles and names."""
    return "".join(c for c in letters(text) if c.isalnum())


def letters(text):
    """Small letters without accents."""
    text = re.sub(r"\bc\+\+", "plusplusc", unicodedata.normalize("NFKD", untagged(text)).lower().translate(LETTERS))  # C++ is not C
    return "".join(c for c in text if not unicodedata.combining(c))


def has_name(text, name):
    """M\u00fcller is also written Muller and Mueller. A short name must be a word of its own: Li is also in reliability."""
    for form in (str, spelled):
        wanted, there = key(form(name)), form(text)
        if len(wanted) > 4 or not wanted.isascii():
            if wanted in key(there):
                return True
            continue
        parts = filter(None, map(key, re.split(r"[\s.]+", form(name))))  # R. W. is also written RW
        short = r"['\u2019.\s-]{0,2}".join("['\u2019-]?".join(part) for part in parts)
        if re.search(rf"(?<![^\W\d_]){short}(?![^\W\d_])", letters(there.replace("&", " "))):
            return True
    return False


def has_author(text, name):
    """A registry can hold the whole name in place of the family name."""
    return has_name(text, name) or " " in name and has_name(text, name.split()[-1])


def spelled(text):
    return unicodedata.normalize("NFC", text).lower().translate(SPELLED)


def surname(authors):
    """Of the first person in "Given Family; Given Family"."""
    person = (authors or "").split(";")[0].split()
    return key(person[-1]) if person else ""


def given_first(name):
    family, comma, given = name.partition(",")
    return f"{given.strip()} {family.strip()}" if comma else name


def people(names):
    names = [name.strip() for name in names if name and name.strip()]
    return "; ".join(names[:5]) + (f"; +{len(names) - 5}" if len(names) > 5 else "")


# ---------------------------------------------------------------- search

TOKEN = re.compile(r'"[^"]*"|[()]|[^\s()"]+')  # of a query: a phrase, a bracket or a word


def together(token):
    """A word with a hyphen or an ampersand as a phrase, else most sources search for COVID and 19, or R and D."""
    return f'"{token}"' if re.search("[-&/]", token) and token[0] != '"' else token


def translate(query, term=str, negation="NOT"):
    """Write the query for one source: `term` marks each word or phrase, and side by side means AND."""
    out = []
    for token in TOKEN.findall(query):
        if token == "and":
            continue  # side by side means AND too
        if token in ("or", "not"):
            raise Fail("write OR and NOT in capital letters, or a title in quotation marks")
        if token == "NOT" and out[-1:] == ["AND"]:
            out.pop()
        if token not in ("AND", "OR", "NOT", ")") and out and out[-1] not in ("AND", "OR", negation, "("):
            out.append("AND")
        token = token if "*" in token else together(token)  # no star works in a phrase
        out.append(negation if token == "NOT" else token if token in ("AND", "OR", "(", ")") else term(token))
    bare = re.sub(r'"[^"]*"', "", query)
    if '"' in bare or bare.count("(") != bare.count(")"):
        raise Fail("a quotation mark or a bracket is not closed")
    levels = [set()]
    for token in out:
        if token == "(":
            levels.append(set())
        elif token == ")":
            if len(levels) == 1:
                raise Fail("a quotation mark or a bracket is not closed")
            levels.pop()
        elif token in ("AND", "OR", negation):
            levels[-1].add(token == "OR")
        if len(levels[-1]) > 1:
            raise Fail("AND beside OR needs brackets, as in (a OR b) AND c: the sources read it differently. Words side by side mean AND; a phrase needs quotes")
    return re.sub(r"\( | \)", lambda m: m[0].strip(), " ".join(out))


def in_years(asked, field, since, until):
    return f"({asked}) AND {field}:[{since or 1000} TO {until or 3000}]" if since or until else asked


def from_openalex(run, query, own, since, until, limit):
    asked = own or translate(query)
    params = {"search.title_abstract_keywords": asked, "rerank": "true", "select": ROW_FIELDS}
    if since or until:
        params["filter"] = f"publication_year:{since or ''}-{until or ''}"
    part = openalex.Run(run.fresh)
    try:
        works = list(openalex.walk(part, lambda **page: openalex.call(part, "/works", {**params, **page}), limit))
    finally:
        run.costs += part.costs
        run.reused += part.reused
        run.left = part.left
        run.warnings.update(part.warnings)
    return asked, part.total, [openalex_row(work) for work in works]


ROW_FIELDS = openalex.WORK_FIELDS + ",ids,abstract_inverted_index"


def openalex_row(work):
    ids = work.get("ids") or {}
    row = openalex.compact_work(work, True)
    doi = identify(row["doi"])
    return {**row, "pmid": (ids.get("pmid") or "").rpartition("/")[2], "pmcid": pmcid(ids.get("pmcid")),
            "doi": doi.get("doi", ""), "arxiv": doi.get("arxiv", "")}


def pmcid(text):
    digits = re.sub(r"\D", "", (text or "").rpartition("/")[2])
    return "PMC" + digits if digits else ""


def from_pubmed(run, query, own, since, until, limit):
    asked = own or translate(query, lambda term: term + "[tiab]")
    if since or until:
        asked = f"({asked}) AND {since or 1000}:{until or 3000}[dp]"
    def listed(raw):
        with suppress(ValueError):
            found = json.loads(raw).get("esearchresult", {})
            if "ERROR" not in found and "idlist" in found:
                return found
            raise Fail(f"pubmed: {found.get('ERROR', 'no result list')}")
        raise Fail("pubmed: the answer is not JSON")

    found = listed(fetch(run, "pubmed", "/esearch.fcgi", {
        "db": "pubmed", "term": asked, "retmax": limit, "retmode": "json", "sort": "relevance"}, check=listed))
    lost = [phrase for group in ("errorlist", "warninglist") for name, phrases in (found.get(group) or {}).items()
            if name != "outputmessages" for phrase in phrases]
    if lost:
        run.warn(f"pubmed ignored: {'; '.join(lost)}")
    rows = []
    for ids in openalex.chunks(found["idlist"], 200):
        answer = fetch_xml(run, "pubmed", "/efetch.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}, root="PubmedArticleSet")
        rows += [pubmed_row(node) for node in answer if node.tag in ("PubmedArticle", "PubmedBookArticle")]
    return asked, int(found["count"]), rows


def pubmed_row(article):
    """A PubmedArticle, or a PubmedBookArticle: a report or a chapter."""
    book = article.find("BookDocument")
    record, paper = (article.find("MedlineCitation"), article.find("MedlineCitation/Article")) if book is None else (book, book)
    ids = {node.get("IdType"): (node.text or "").strip()
           for node in article.findall("*/ArticleIdList/ArticleId")}  # those of its references lie deeper
    dates = [plain(paper.find(path)) for path in ("Journal/JournalIssue/PubDate", "ArticleDate", "Book/PubDate")]
    year = re.search(r"\b(1[6-9]|20)\d\d", " ".join(dates))
    kinds = [plain(node) for node in paper.findall("PublicationTypeList/PublicationType") + paper.findall("PublicationType")]
    sections = [": ".join(filter(None, [node.get("Label"), plain(node)])) for node in paper.findall("Abstract/AbstractText")]
    authors = [plain(a.find("CollectiveName")) or f"{plain(a.find('ForeName'))} {plain(a.find('LastName'))}"
               for a in paper.findall("AuthorList/Author") or paper.findall("Book/AuthorList/Author")]
    return {"title": plain(paper.find("ArticleTitle")) or plain(paper.find("Book/BookTitle")), "year": year and int(year[0]), "authors": people(authors),
            "source": plain(paper.find("Journal/Title")) or plain(paper.find("Book/Publisher/PublisherName")), "type": "; ".join(kinds[:3]).lower(),
            "doi": bare_doi(ids.get("doi")), "pmid": plain(record.find("PMID")),
            "pmcid": pmcid(ids.get("pmc")), "is_retracted": "Retracted Publication" in kinds,
            "abstract": " ".join(sections)}


def europepmc(run, query, limit, **more):
    return fetch_json(run, "europepmc", "", {"query": query, "format": "json", "resultType": "core",
                                             "pageSize": limit, **more}, needs="resultList")


def from_europepmc(run, query, own, since, until, limit):
    asked = in_years(own or translate(query, lambda term: f"TITLE_ABS:{term}"), "PUB_YEAR", since, until)
    # its default order finds far fewer relevant papers (0.075 against 0.187 of the references of nine reviews)
    answer = europepmc(run, asked, limit, sort="CITED desc")
    return asked, answer["hitCount"], [europepmc_row(record) for record in answer["resultList"]["result"]]


def europepmc_row(record):
    kinds = (record.get("pubTypeList") or {}).get("pubType") or []
    authors = [" ".join(filter(None, [a.get("firstName"), a.get("lastName")])) or a.get("collectiveName")
               for a in (record.get("authorList") or {}).get("author") or []]
    journal = ((record.get("journalInfo") or {}).get("journal") or {}).get("title")
    return {"title": untagged(record.get("title")), "year": int(record.get("pubYear") or 0) or None,
            "authors": people(authors), "source": journal or (record.get("bookOrReportDetails") or {}).get("publisher"),
            "type": "; ".join(kinds[:3]).lower(), "cited_by_count": record.get("citedByCount"),
            **identify(record.get("doi") or ""), "pmid": record.get("pmid"), "pmcid": record.get("pmcid"),
            "is_retracted": "retracted publication" in "; ".join(kinds).lower(),
            "abstract": untagged(re.sub(r"</h\d>", ": ", record.get("abstractText") or ""))}


def from_arxiv(run, query, own, since, until, limit):
    asked = own or translate(query, lambda term: "all:" + together(term), "ANDNOT")
    if since or until:
        asked = f"({asked}) AND submittedDate:[{since or 1991}01010000 TO {until or 2100}12312359]"
    feed = fetch_xml(run, "arxiv", "", {"search_query": asked, "max_results": limit})
    rows = []
    for entry in feed.findall("{*}entry"):
        page = plain(entry.find("{*}id"))
        if "/abs/" not in page:
            raise Fail(f"arxiv: {plain(entry.find('{*}summary'))}")
        rows.append({"title": plain(entry.find("{*}title")), "year": int(plain(entry.find("{*}published"))[:4]),
                     "authors": people([plain(name) for name in entry.findall("{*}author/{*}name")]),
                     "source": plain(entry.find("{*}journal_ref")) or "arXiv", "type": "preprint",
                     **identify(page), "oa_url": page, "abstract": plain(entry.find("{*}summary"))})
    return asked, int(plain(feed.find("{*}totalResults")) or len(rows)), rows


def from_econbiz(run, query, own, since, until, limit):
    asked = in_years(own or translate(query), "date", since, until)
    answer = fetch_json(run, "econbiz", "", {"q": asked, "size": limit})

    def listed(value):
        return value if isinstance(value, list) else [value] if value else []

    rows = []
    for hit in answer["hits"]["hits"]:
        links = [str(link) for link in listed(hit.get("identifier_url")) + listed(hit.get("identifier_doi"))]
        ids = identify(bare_doi(" ".join(links)))
        pages = [link for link in links if link.startswith("http") and not bare_doi(link)]
        files = [link for link in links if re.match(r"https?://.*\.pdf$", link, re.I)]
        year = re.search(r"\d{4}", " ".join(map(str, listed(hit.get("date")))))
        rows.append({"title": " ".join(listed(hit.get("title"))), "year": year and int(year[0]),
                     "authors": people(map(given_first, listed(hit.get("creator")))),
                     "source": " ".join(listed(hit.get("isPartOf"))[:1]), "type": " ".join(listed(hit.get("type"))[:1]),
                     **ids, "oa_url": next(iter(files or ([] if ids else pages)), ""), "abstract": untagged(" ".join(listed(hit.get("abstract"))))})
    return asked, answer["hits"].get("total"), rows


def from_eric(run, query, own, since, until, limit):
    asked = in_years(own or translate(query, lambda term: f"(title:{term} OR description:{term})"), "publicationdateyear", since, until)
    answer = fetch_json(run, "eric", "", {"search": asked, "format": "json", "rows": limit})["response"]
    rows = [{"title": untagged(doc.get("title")), "year": doc.get("publicationdateyear"),
             "authors": people(map(given_first, doc.get("author") or [])), "source": doc.get("source"),
             "type": "; ".join(doc.get("publicationtype") or []).lower(), **identify(bare_doi(doc.get("url") or "")),
             "abstract": untagged(doc.get("description"))} for doc in answer["docs"]]
    return asked, answer["numFound"], rows


def from_trials(run, query, own, since, until, limit):
    """Registered trials, also those without a paper. The years are those of the start."""
    places = ("BriefTitle", "OfficialTitle", "BriefSummary", "Condition", "InterventionName", "Keyword")  # a word can stand anywhere in a protocol
    asked = own or translate(query, lambda term: f"({' OR '.join(f'AREA[{place}]{term}' for place in places)})")
    if since or until:
        asked = f"({asked}) AND AREA[StartDate]RANGE[{f'{since}-01-01' if since else 'MIN'}, {f'{until}-12-31' if until else 'MAX'}]"
    answer = fetch_json(run, "trials", "", {"query.term": asked, "pageSize": limit, "countTotal": "true", "fields":
                                            "NCTId,BriefTitle,OverallStatus,StartDate,LeadSponsorName,BriefSummary,EnrollmentInfo,HasResults"})
    rows = []
    for study in answer["studies"]:
        part = collections.defaultdict(dict, study["protocolSection"])
        number, people_in = part["identificationModule"]["nctId"], part["designModule"].get("enrollmentInfo") or {}
        rows.append({"id": number, "title": part["identificationModule"].get("briefTitle"), "oa_url": f"https://clinicaltrials.gov/study/{number}",
                     "year": whole(((part["statusModule"].get("startDateStruct") or {}).get("date") or "")[:4]) or None,
                     "source": f"ClinicalTrials.gov, {(part['sponsorCollaboratorsModule'].get('leadSponsor') or {}).get('name') or 'no sponsor'}",
                     "type": f"trial {(part['statusModule'].get('overallStatus') or 'unknown').replace('_', ' ').lower()}{', with results' if study.get('hasResults') else ''}",
                     "abstract": (f"{people_in['count']} participants{' planned' if people_in.get('type') == 'ESTIMATED' else ''}. " if people_in.get("count") else "") + untagged(part["descriptionModule"].get("briefSummary"))})
    return asked, answer.get("totalCount"), rows


def from_s2(run, query, own, since, until, limit):
    signs = {"AND ": "+ ", "OR ": "| ", "NOT ": "-"}
    asked = own or re.sub(r'"[^"]*"|(?<![^\s(])(?:AND|OR|NOT) ', lambda m: signs.get(m[0], m[0]), translate(query, together))
    params = {"query": asked, "sort": "citationCount:desc",  # its default order is by paper number
              "fields": S2_FIELDS}
    if since or until:
        params["year"] = f"{since or ''}-{until or ''}"
    answer = fetch_json(run, "s2", "/paper/search/bulk", params, needs="data")
    return asked, answer.get("total"), [s2_row(paper) for paper in answer["data"][:limit]]


S2_FIELDS = "title,year,authors,venue,publicationTypes,citationCount,externalIds,openAccessPdf,abstract"


def s2_row(paper):
    ids = paper.get("externalIds") or {}
    only = ids.get("MAG") and not any(ids.get(kind) for kind in ("DOI", "PubMed", "PubMedCentral", "ArXiv"))  # OpenAlex kept these numbers
    kinds = paper.get("publicationTypes") or []
    return {**({"id": f"W{ids['MAG']}"} if only else {}), "title": untagged(paper.get("title")), "year": paper.get("year"), "source": paper.get("venue"),
            "authors": people(author.get("name") for author in paper.get("authors") or []),
            "type": re.sub(r"\B(?=[A-Z])", " ", "; ".join(kinds[:3])).lower(), "cited_by_count": paper.get("citationCount"),
            **identify("arxiv:" + ids.get("ArXiv", "")), **identify(ids.get("DOI", "")), "pmid": ids.get("PubMed"),
            "pmcid": pmcid(ids.get("PubMedCentral")), "oa_url": (paper.get("openAccessPdf") or {}).get("url"),
            "abstract": untagged(paper.get("abstract"))}


def at_top(query, word):
    """Split at the ANDs or the ORs outside all brackets. A NOT starts a part too, and stays with it."""
    parts, depth = [[]], 0
    for token in TOKEN.findall(query):
        if not depth and token == word:
            parts.append([])
            continue
        if not depth and token == "NOT" and word == "AND" and parts[-1]:
            parts.append([])
        depth += {"(": 1, ")": -1}.get(token, 0)
        parts[-1].append(token)
    return [" ".join(part).replace("( ", "(").replace(" )", ")") for part in parts]


def divide(query):
    """Queries with at most OPERATORS operators each, which together find what the translated query finds."""
    def bare(part):
        inner = part[1:-1]
        plain = re.sub(r'"[^"]*"', lambda phrase: "_" * len(phrase[0]), inner)
        return inner if part[0] == "(" and all(plain[:n].count("(") >= plain[:n].count(")") for n in range(len(plain))) else part

    if len(re.findall(r"\b(?:AND|OR|NOT)\b", re.sub(r'"[^"]*"', "", query))) <= OPERATORS:
        return [query]
    parts = at_top(bare(query), "AND")
    choices = [at_top(bare(part), "OR") for part in parts]  # of a part after NOT there is only one
    longest = max(range(len(parts)), key=lambda n: len(choices[n]))
    half = len(choices[longest]) // 2
    if not half:
        raise Fail("openaire takes 4 operators, and this query cannot be divided; join fewer parts with AND, or leave this source out")
    found = []
    for some in (choices[longest][:half], choices[longest][half:]):
        parts[longest] = f"({' OR '.join(some)})" if len(some) > 1 else some[0]
        found += divide(re.sub(" AND NOT ", " NOT ", " AND ".join(parts)))
    return found


def from_openaire(run, query, own, since, until, limit):
    asked = own or translate(query)
    parts, totals, size = [own] if own else divide(asked), [], min(limit, 100)
    params = {"type": "publication", "pageSize": size, "sortBy": "citationCount DESC"}  # its default order finds half as much
    if since:
        params["fromPublicationDate"] = f"{since}-01-01"
    if until:
        params["toPublicationDate"] = f"{until}-12-31"

    def walk(part):
        def read(page):
            return fetch_json(run, "openaire", "", {"search": part, "page": page, **params})

        start = read(1)
        totals.append(start["header"]["numFound"])
        pages = range(2, math.ceil(min(limit, totals[-1]) / size) + 1)
        for answer in itertools.chain([start], (workers.map if len(parts) == 1 else map)(read, pages)):  # of several parts only what is needed
            yield from ((record["id"], openaire_row(record)) for record in answer["results"])  # only roughly in order; sorting finds less

    rows = {}
    with ThreadPoolExecutor(4) as workers:
        for name, row in heapq.merge(*map(walk, parts), key=lambda pair: -(pair[1]["cited_by_count"] or 0)):
            rows.setdefault(name, row)
            if len(rows) == limit:
                break
    return asked + (f" (asked in {len(parts)} parts, a hit can count in each)" if len(parts) > 1 else ""), sum(totals), list(rows.values())


def openaire_name(one):
    """The field `surname` lacks a "van der" and can hold initials; `fullName` can have either order, with and without a comma."""
    full, name, family = one.get("fullName") or "", one.get("name") or "", one.get("surname") or ""
    if not family or re.search(r"\b[A-Z]\.", family) or "," in full and not full.startswith(f"{name},"):
        return given_first(full)
    return f"{name} {family}"


def openaire_row(record):
    """One record stands for all versions of a paper."""
    copies, ids = record.get("instances") or [], {}
    for one in [record, *copies]:
        for number in (one.get("pids") or []) + (one.get("alternateIdentifiers") or []):
            found = {"pmid": number["value"]} if number["scheme"] == "pmid" else identify(number["value"]) if number["scheme"] in ("doi", "pmc", "arXiv") else {}
            ids = {**found, **ids}
    return {"title": untagged(record.get("mainTitle")), "year": int((record.get("publicationDate") or "0")[:4]) or None,
            "authors": people(map(openaire_name, record.get("authors") or [])),
            "source": (record.get("container") or {}).get("name") or "", "type": (copies[0].get("type") or "").lower() if copies else "",
            "cited_by_count": int(((record.get("indicators") or {}).get("citationImpact") or {}).get("citationCount") or 0) or None, **ids,  # 0 also for much cited papers
            "abstract": untagged(max(filter(None, record.get("descriptions") or []), key=len, default=""))}


def core(run, query, limit, **more):
    # 301 without the last slash; two tries, because a query that is too much for it takes 30 seconds to fail
    return fetch_json(run, "core", "/search/works/", {"q": query, "limit": limit, **more}, tries=2, needs="results")


def from_core(run, query, own, since, until, limit):
    asked = own or translate(query)  # a phrase after a field name would match its single words too
    if since or until:
        asked = " AND ".join([f"({asked})"] + [f"yearPublished{sign}{year}" for sign, year in ((">=", since), ("<=", until)) if year])
    rows, total = [], limit
    for start in range(0, limit, CORE_PAGE):
        if start >= total:
            break
        answer = core(run, asked, min(CORE_PAGE, limit - start), offset=start, exclude="fullText")
        total = answer["totalHits"]
        if not start and min(total, limit) > 3 * CORE_PAGE:
            tell(f"core answers 10 times a minute: about {min(total, limit) // CORE_PAGE * 6} s. If the command is stopped, run it again: it goes on from the saved answers.")
        rows += map(core_row, answer["results"])
    return asked, total, rows


def core_row(work):
    names = [given_first(re.sub(r"\s*\(\d+\)$", "", author.get("name") or "")) for author in work.get("authors") or []]
    journals = [journal["title"] for journal in work.get("journals") or [] if journal.get("title")]
    kind = work.get("documentType") or ""
    return {"title": untagged(work.get("title")), "year": work.get("yearPublished"), "authors": people(names),
            "source": next(iter(journals), work.get("publisher")), "type": kind if isinstance(kind, str) else "; ".join(kind),
            "cited_by_count": work.get("citationCount"), **identify("arxiv:" + (work.get("arxivId") or "")),
            **identify(work.get("doi") or ""), "pmid": work.get("pubmedId"), "oa_url": work.get("downloadUrl"),
            "abstract": untagged(work.get("abstract"))}


def from_nep(run, query, own, since, until, limit):
    """All papers in the current issue of the reports named in `own`."""
    if not own:
        raise Fail("it has no search; name its reports, for example --own nep=exp,lab")
    issues, rows = [], []
    for code in own.replace(" ", "").split(","):
        try:
            feed = fetch_xml(run, "nep", f"/nep-{code}.rss.xml")
        except Fail as problem:
            raise Fail(f"nep: no report {code}, see https://nep.repec.org") if absent(problem) else problem
        issues.append(f"{code} of {plain(feed.find('{*}channel/{*}date'))}")
        for item in feed.findall("{*}item"):
            year = re.match(r"\d{4}", plain(item.find("{*}date")))
            rows.append({"title": plain(item.find("{*}title")), "year": year and int(year[0]), "type": "working paper",
                         "authors": people([plain(name) for name in item.findall("{*}creator")]), "source": "RePEc",
                         "oa_url": plain(item.find("{*}link")).partition("&")[0],  # the rest names the report
                         "abstract": plain(item.find("{*}description"))})
    rows = [row for row in rows if (since or 0) <= (row["year"] or 0) <= (until or 3000)]
    return ", ".join(issues), len(rows), rows[:limit]


def from_meaning(run, query, own, since, until, limit):
    """The works in OpenAlex that are closest in meaning to the sentence in `own`, 50 at most."""
    if not own:
        raise Fail('it needs a sentence, for example --own meaning="does paying donors reduce blood donation?"')
    years = f",publication_year:{since or ''}-{until or ''}" if since or until else ""
    rows = [openalex_row(work) for work in openalex.near(run, own, ROW_FIELDS, years)]
    return own, len(rows), rows[:limit]


CROSSREF_FIELDS = "DOI,title,subtitle,author,issued,event,container-title,type,is-referenced-by-count,abstract"


def from_crossref(run, query, own, since, until, limit):
    """It has no AND, OR and NOT: it ranks by the words, so the first rows are the good ones."""
    words, depth, refused_at = [], 0, None
    for token in TOKEN.findall(query or ""):
        if token == "NOT" and refused_at is None:
            refused_at = depth
            continue
        depth += {"(": 1, ")": -1}.get(token, 0)
        if refused_at is None and token not in ("AND", "OR", "(", ")"):
            words += token.strip('"').split()
        elif refused_at == depth:  # behind the word or the bracket that is not wanted
            refused_at = None
    asked = own or " ".join(dict.fromkeys(words))
    params = {"query.bibliographic": asked, "rows": limit, "select": CROSSREF_FIELDS}
    if since or until:
        params["filter"] = ",".join(f"{side}-pub-date:{year}" for side, year in (("from", since), ("until", until)) if year)
    answer = fetch_json(run, "crossref", "", params)["message"]
    return asked, answer.get("total-results"), [crossref_row(record) for record in answer["items"]]


def registered_works(run, works, fields, lost="some papers or their reference lists are missing"):
    """The Crossref records of the DOIs among the works. `lost` says what a silent Crossref means for the caller."""
    dois = [work for work in works if work.startswith("10.") and "," not in work]  # a comma parts the filters
    for batch in openalex.chunks(dois, LISTS):
        try:
            yield from fetch_json(run, "crossref", "", {"filter": ",".join(f"doi:{doi}" for doi in batch), "rows": len(batch),
                                                        "select": fields})["message"]["items"]
        except Fail as problem:
            run.warn(f"Crossref did not answer, {lost}: {problem}")
            return


def crossref_row(record):
    known = facts(record)
    names = [" ".join(filter(None, [name.get("given"), name.get("family") or name.get("name")])) for name in record.get("author") or []]
    return {"title": known["full"], "year": next(iter(known["years"]), None), "authors": people(names),
            "source": book_or_journal(record), "type": (record.get("type") or "").replace("-", " "),
            "cited_by_count": record.get("is-referenced-by-count"), **identify(record["DOI"]), "abstract": untagged(record.get("abstract"))}


def from_inspire(run, query, own, since, until, limit):
    asked = own or re.sub(r'"[^"]*"|\b(?:AND|OR|NOT)\b', lambda m: m[0] if m[0][0] == '"' else m[0].lower(),
                          translate(query, lambda term: f"(title {term} or abstract {term})"))
    if since or until:
        asked = f"({asked})"
    for sign, year in ((">=", since), ("<=", until)):
        asked += f" and date {sign} {year}" if year else ""
    answer = fetch_json(run, "inspire", "", {
        "q": asked, "size": limit, "sort": "mostcited",
        "fields": "titles,dois,arxiv_eprints,abstracts.value,first_author.full_name,publication_info.year,"
                  "publication_info.journal_title,citation_count,document_type,earliest_date"}, needs="hits")
    rows = []
    for paper in (hit["metadata"] for hit in answer["hits"]["hits"]):
        part = {name: (paper.get(name) or [{}])[0] for name in ("titles", "dois", "arxiv_eprints", "abstracts", "publication_info")}
        rows.append({"title": untagged(part["titles"].get("title")), "authors": given_first((paper.get("first_author") or {}).get("full_name") or ""),
                     "year": part["publication_info"].get("year") or int((paper.get("earliest_date") or "0")[:4]) or None,
                     "source": part["publication_info"].get("journal_title"), "type": "; ".join(paper.get("document_type") or []),
                     "cited_by_count": paper.get("citation_count"), **identify("arxiv:" + part["arxiv_eprints"].get("value", "")),
                     **identify(part["dois"].get("value", "")), "abstract": untagged(part["abstracts"].get("value"))})
    return asked, answer["hits"].get("total"), rows


SOURCES = {"openalex": from_openalex, "pubmed": from_pubmed, "europepmc": from_europepmc, "arxiv": from_arxiv,
           "econbiz": from_econbiz, "eric": from_eric, "s2": from_s2, "openaire": from_openaire, "core": from_core,
           "crossref": from_crossref, "inspire": from_inspire, "nep": from_nep, "trials": from_trials, "meaning": from_meaning}


def merge(lists):
    """Join the records of one paper. `lists` is [(source or None, records)]; None marks looked-up details.

    Records that share an identifier are one paper, also through a third record. The same title and first author
    join only with years at most 1 apart and without conflicting DOIs: a preprint and its article stay two rows that name each other.
    """
    records = [(source, record) for source, part in lists for record in part]
    parent = list(range(len(records)))

    def top(n):
        while parent[n] != n:
            n = parent[n]
        return n

    owner = {}
    for n, (_, record) in enumerate(records):
        for kind in ("id", *IDS):
            value = str(record.get(kind) or "").lower()
            if value and (kind != "id" or re.fullmatch(r"(?:w|nct)\d+", value)):
                parent[top(n)] = top(owner.setdefault((kind, value), n))
    groups = collections.defaultdict(list)
    for n in range(len(records)):
        groups[top(n)].append(n)

    titles = collections.defaultdict(list)
    for root, members in sorted(groups.items()):
        first = joined([records[n] for n in members])
        if len(name := key(first["title"])) < 20:
            continue  # "Editorial" or "Reply" says nothing
        for other in titles[name]:
            old = joined([records[n] for n in groups[other]])
            alike = "" != surname(old["authors"]) == surname(first["authors"])
            near = old["year"] and first["year"] and abs(old["year"] - first["year"]) <= 1
            if alike and near and not any(old[k] and first[k] and old[k] != first[k] for k in IDS):
                groups[other] += groups.pop(root)
                break
        else:
            titles[name].append(root)

    rows, place = [], {}
    for members in groups.values():
        row = joined([records[n] for n in members])
        if not row["found_in"]:
            continue  # looked up for a record that joined another paper
        place.update((n, len(rows)) for n in members)
        rows.append(row)
    same = collections.defaultdict(list)
    for row in rows:
        same[key(row["title"])].append(row)
    for name, alike in same.items():
        for row in alike if len(name) >= 20 else ():
            row["same_title_as"] = " ".join(other["id"] for other in alike if other is not row)
    rankings, n = [], 0
    for source, part in lists:
        if source:
            rankings.append(list(dict.fromkeys(place[at] for at in range(n, n + len(part)))))
        n += len(part)
    return [rows[at] for at in openalex.fused(*rankings)]


def joined(members):
    row = {column: next((record[column] for _, record in members if record.get(column)), "") for column in COLUMNS}
    row["cited_by_count"] = max((count for _, record in members if isinstance(count := record.get("cited_by_count"), int)), default="")
    row["is_retracted"] = any(record.get("is_retracted") for _, record in members)
    row["found_in"] = "+".join(dict.fromkeys(source for source, _ in members if source))
    if not row["id"]:
        row["id"] = row["doi"] or (f"pmid:{row['pmid']}" if row["pmid"] else row["pmcid"] or row["oa_url"] or row["title"])
    return row


def details(run, rows):
    """Looked-up records for what the found ones lack: OpenAlex ID, citations, abstract."""
    unknown = [row for row in rows if not re.fullmatch(r"W\d+", row["id"])]
    wanted = {"doi": [row["doi"] for row in unknown if row["doi"]],
              "pmid": [row["pmid"] for row in unknown if row["pmid"] and not row["doi"]]}
    bare = [f"(EXT_ID:{row['pmid']} AND SRC:MED)" if row["pmid"] else f'DOI:"{row["doi"]}"'
            for row in rows if not row["abstract"] and (row["pmid"] or row["doi"]) and "europepmc" not in row["found_in"]]

    def abstracts(batch):
        try:
            with guarded():
                return [europepmc_row(record) for record in europepmc(run, " OR ".join(batch), len(batch) * 2)["resultList"]["result"]]
        except Fail as problem:
            run.warn(f"some rows lack an abstract: {problem}")
            return []

    problems = []
    with ThreadPoolExecutor(4) as workers:
        parts = workers.map(abstracts, openalex.chunks(bare, BATCH))
        rows = []
        for work in openalex.known_works(run, wanted, ROW_FIELDS, problems):
            with suppress(Fail), guarded():
                rows.append(openalex_row(work))
        if problems:
            run.warn(f"some rows lack OpenAlex ID, citations or abstract: {problems[0]}")
        return [(None, part) for part in (rows, *parts)]


def source_of(file):
    """A text file of the user, or stdin for "-". Bytes that are not UTF-8 stay as surrogates, so that the file can be written back."""
    data = sys.stdin.buffer.read() if str(file) == "-" else Path(file).read_bytes()
    if data.startswith((b"%PDF", b"PK\3\4")) or b"\0" in data[:1000]:
        raise Fail(f"{file} is not a plain text file; save or export it as UTF-8 text")
    return data.decode("utf-8", "surrogateescape")


def readable(text):
    """Windows-1252 for the lines that are not UTF-8: one bad letter is no other encoding."""
    return "\n".join(line.encode("utf-8", "surrogateescape").decode("cp1252", "replace") if re.search("[\udc80-\udcff]", line) else line
                     for line in text.split("\n"))


def text_of(file):
    return readable(source_of(file)).lstrip("\ufeff")


def table(file, *columns):
    """The rows of a CSV file."""
    text = text_of(file)
    rows = cells(text, *columns) if text.strip() else []  # a search without a hit writes an empty file
    if rows is None:
        raise Fail(f"{file} needs the columns {' and '.join(columns)}")
    return rows


def cells(text, *columns):
    """The rows of a CSV text that has these columns, else None."""
    csv.field_size_limit(2**31 - 1)  # some abstracts are longer than the 131,072 characters allowed by default
    for sign in ",;\t":  # Excel writes a semicolon in many countries
        rows = csv.DictReader(io.StringIO(text, newline=""), delimiter=sign)
        if {*columns} <= {*(rows.fieldnames or ())}:
            return list(rows)
    return None


# ---------------------------------------------------------------- rank and similar

MARKS = ("include", "unsure", "exclude")


def whole(text):
    """A number from a file that another program wrote: 2001.0, or n.d."""
    try:
        return int(float(text or 0))
    except (ValueError, OverflowError):
        return 0


def screened(run, args):
    """The papers of the files, the marks as {id: (mark, reason)}, and for each paper the id of its mark or None."""
    lists = []
    for file in args.files:
        rows = table(file, "id", "title")
        for row in rows:  # a file holds text only; other programs write TRUE
            row.update(year=whole(row.get("year")) or None, cited_by_count=whole(row["cited_by_count"]) if row.get("cited_by_count") else None,
                       is_retracted=(row.get("is_retracted") or "").lower() == "true")
        lists.append((Path(file).stem, rows))
    marks = {}
    if args.marks and Path(args.marks).exists():
        for line, entry in enumerate(table(args.marks, "id", "mark"), 2):
            name, mark = (entry["id"] or "").strip().lower(), (entry["mark"] or "").strip().lower()
            if mark not in MARKS or not name:
                raise Fail(f"{args.marks} line {line}: it needs an id, and a mark that is include, exclude or unsure")
            marks.pop(name, None)  # the last mark of a paper counts, at its place
            marks[name] = mark, (entry.get("reason") or "").strip()
    names = {name: name for name in marks}  # every identifier of a marked paper: a later search can give it another id
    place = {name: n for n, name in enumerate(marks)}

    def last(row):
        return max((names[name] for name in numbers(row) & names.keys()), key=place.get, default=None)

    for row in (row for _, rows in lists for row in rows):
        if name := last(row):
            names.update(dict.fromkeys(numbers(row), name))
    papers = merge(lists)
    marked = [last(row) for row in papers]
    there = {name for row in papers for name in numbers(row)}
    if lost := {name for name in marks if name not in there and names[name] not in marked}:
        run.warn(f"marked, but not in the files and so without effect: {len(lost)}; give all files: {' '.join(sorted(lost)[:5])}" + " \u2026" * (len(lost) > 5))
    return papers, marks, marked


def cited_works(run, papers):
    """{position in `papers`: OpenAlex record with the works it cites and its authors}, for the papers that OpenAlex knows."""
    place, wanted = {}, collections.defaultdict(list)
    for n, paper in enumerate(papers):
        ids = {**identify(paper["id"]), **{kind: paper[kind] for kind in IDS if paper[kind]}}
        kind = next((kind for kind in ("openalex", "doi", "pmid") if ids.get(kind)), None)
        if kind:
            place[kind, ids[kind].lower()] = n
            wanted[kind].append(ids[kind])
    known = {}
    for work in openalex.known_works(run, wanted, "id,ids,doi,referenced_works,authorships"):
        for name in (("openalex", openalex.short(work["id"]).lower()), ("doi", bare_doi(work["doi"])),
                     ("pmid", (work["ids"].get("pmid") or "").rpartition("/")[2])):
            if name in place:
                known[place[name]] = work
    return known


def rank(run, args):
    """Papers without a mark, best first: near the included ones in words and cited works, far from the excluded ones, early in the files."""
    papers, marks, marked = screened(run, args)
    if args.only:
        known = {name: paper for paper in reversed(papers) for name in numbers(paper)}
        found = {raw: next((known[name] for name in (raw.lower(), *map(str.lower, identify(raw).values())) if name in known), None) for raw in args.only}
        if lost := [raw for raw, paper in found.items() if not paper]:
            run.warn(f"not in the files: {' '.join(lost)}")
        args.columns = args.columns or (None if args.out else "id,title,year,type,abstract")
        return openalex.write(run, args, list({id(paper): paper for paper in found.values() if paper}.values()))
    kinds = {mark: [n for n, name in enumerate(marked) if name and marks[name][0] == mark] for mark in MARKS}
    reasons = collections.Counter(marks[marked[n]][1] or "no reason" for n in kinds["exclude"])
    chosen = {(papers[n]["id"], surname(papers[n]["authors"])) for n in kinds["include"] if papers[n]["authors"]}
    twins = {n for n, name in enumerate(marked) if name is None and any(
        (other, surname(papers[n]["authors"])) in chosen for other in (papers[n].get("same_title_as") or "").split())}
    left = [n for n, name in enumerate(marked) if name is None and n not in twins]
    dry = next((n for n, (mark, _) in enumerate(reversed(marks.values())) if mark == "include"), len(marks))
    why = f" ({', '.join(f'{reason} {count}' for reason, count in reasons.most_common())})" if reasons else ""
    tell(f"{len(papers):,} papers: {len(kinds['include'])} included, {len(kinds['unsure'])} unsure, {len(kinds['exclude'])} excluded{why}, "
         f"{len(left):,} to screen; {dry} in a row not included")
    if twins:
        tell(f"{len(twins)} left out, another version of an included paper: {' '.join(papers[n]['id'] for n in sorted(twins))}")
    order = left
    if kinds["include"]:
        texts = {n: openalex.word_counts({"display_name": f"{row['title']} {row['abstract']}"}) for n, row in enumerate(papers)}
        likeness = openalex.similar(texts, set(kinds["include"]), {}, kinds["exclude"])
        try:
            works = cited_works(run, papers)
            links = {n: collections.Counter([works[n]["id"], *works[n]["referenced_works"]] if n in works else ()) for n in texts}
            for n, score in openalex.similar(links, set(kinds["include"]), {}, kinds["exclude"]).items():
                likeness[n] += score
            tell(f"cited works known for {sum(bool(work['referenced_works']) for work in works.values()):,} of {len(papers):,} papers")
        except Fail as problem:  # some of the lists alone would bend the order
            run.warn(f"ranked by title and abstract only, OpenAlex gave no cited works: {problem}")
        order = openalex.fused(left, sorted(left, key=lambda n: -likeness[n]))
    args.columns = args.columns or (None if args.out else "id,title,year")
    openalex.write(run, args, [papers[n] for n in order[:args.limit]])


def s2_batch(run, papers, fields):
    """One answer for each paper, None for an unknown one."""
    try:
        return fetch_json(run, "s2", "/paper/batch", {"fields": fields},
                          body={"ids": [f"DOI:{paper}" if paper.startswith("10.") else paper for paper in papers]})
    except Fail as problem:
        if problem.code in (400, 404):  # it knows none of them
            return [None] * len(papers)
        raise


def s2_name(paper):
    """The DOI, because Crossref knows nothing else, or the number in Semantic Scholar."""
    return ((paper.get("externalIds") or {}).get("DOI") or paper.get("paperId") or "").lower()


def s2_match(run, title, fields):
    """The paper with the nearest title, or None."""
    try:
        return first(fetch_json(run, "s2", "/paper/search/match", {"query": title, "fields": fields}, needs="data")["data"]) or None
    except Fail as problem:
        if absent(problem):
            return None
        raise


def s2_by_title(run, dois):
    """{DOI: number in Semantic Scholar}. It holds many much cited articles under the DOI of a working paper, or without any."""
    def number(record):
        wanted = crossref_row(record)
        try:
            paper = s2_match(run, wanted["title"], "title,authors")
        except Fail as problem:
            run.warn(f"Semantic Scholar gave no answer for {wanted['title']}: {problem}")
            return None
        if not paper:
            return None
        names = " ".join(author.get("name") or "" for author in paper.get("authors") or [])
        first = surname(wanted["authors"])
        return paper["paperId"] if first and key(paper["title"]) == key(wanted["title"]) and has_name(names, first) else None

    records = list(registered_works(run, dois, CROSSREF_FIELDS))
    with ThreadPoolExecutor(4) as workers:
        found = zip(records, workers.map(number, records))
    return {record["DOI"].lower(): one for record, one in found if one}


def reference_lists(run, works):
    """{work: names of the works it cites}, from Semantic Scholar, or from Crossref where that has none; and {work: its own name}."""
    lists, names = {}, {}
    for batch in openalex.chunks(works, LISTS):
        try:
            answers = s2_batch(run, batch, "externalIds,references.externalIds")
        except Fail as problem:
            run.warn(f"no reference lists from Semantic Scholar: {problem}")
            answers = [None] * len(batch)
        for work, paper in zip(batch, answers):
            lists[work] = {s2_name(other) for other in (paper or {}).get("references") or []} - {""}
            names[work] = s2_name(paper or {})
    for record in registered_works(run, [work for work in works if not lists[work]], "DOI,reference"):
        lists[record["DOI"].lower()] = {bare_doi(other.get("DOI")) for other in record.get("reference") or []} - {""}
    return lists, names


def s2_names(run, args):
    """{identifier as given: its name in Semantic Scholar, or None}."""
    names = {}
    for raw in openalex.given_ids(args):
        ids = identify(raw)
        if work := ids.get("openalex"):  # a lookup of one work costs nothing
            try:
                ids = openalex_row(openalex.call(run, f"/works/{work}", {"select": "id,ids,doi,display_name"}))
            except Fail as problem:
                run.warn(f"{raw}: {problem}")
        names[raw] = next((f"{kind.upper()}:{str(ids[kind]).removeprefix('PMC')}" for kind in reversed(IDS) if ids.get(kind)), None)
    return names


def new_ones(run, args, order, details, size=S2_BATCH):
    """The rows of the first papers; behind --exclude it reads on until enough of them are new."""
    rows = []
    for batch in openalex.chunks(order, size):
        try:
            rows += details(batch)
        except Fail as problem:
            if not rows:
                raise
            run.warn(f"fewer new papers than there are, run it again later: {problem}")
            break
        if not args.exclude or sum(numbers(row).isdisjoint(args.exclude) and not REPORT.match(row.get("title") or "") for row in rows) >= args.limit:
            break
    return rows


def citing(run, args):
    """(line for the log, rows) of the works that cite the seeds: first those that cite most of them, then by citations a year, which count three times for those that build on a seed."""
    def citers(name, tries):
        works, start = [], 0
        while start is not None and start < CITATIONS:
            answer = fetch_json(run, "s2", f"/paper/{urllib.parse.quote(name)}/citations", {
                "fields": "title,year,citationCount,isInfluential", "offset": start, "limit": min(1000, CITATIONS - start)}, tries=tries, needs="data")
            works += [{**link["citingPaper"], "builds_on": bool(link.get("isInfluential"))} for link in answer["data"] if link["citingPaper"].get("paperId")]
            start = answer.get("next")
        if start:
            run.warn(f"Semantic Scholar gives only {CITATIONS:,} of the works that cite {name}")
        return works

    def known(name, tries):
        try:
            return citers(name, tries)
        except Fail as problem:
            if not absent(problem):
                raise
        doi = name.removeprefix("DOI:").lower()
        number = s2_by_title(run, [doi]).get(doi) if name.startswith("DOI:") else None
        return citers(number, tries) if number else None

    names, works, seeds, lost, failed = s2_names(run, args), {}, collections.Counter(), [], {}
    busy = False
    for raw, name in names.items():
        try:
            found = known(name, 1 if busy else 0) if name else None  # a busy server gets its long wait once, not for each seed
        except Fail as problem:
            failed[raw], busy = problem, True
            continue
        busy = False
        if found is None:
            lost.append(raw)
        for work in found or []:
            works[work["paperId"]] = {**work, "builds_on": work["builds_on"] or work["paperId"] in works and works[work["paperId"]]["builds_on"]}
        seeds.update({work["paperId"] for work in found or []})  # one can stand on two pages
    if failed and not works:
        raise next(iter(failed.values()))
    if failed:
        run.warn(f"works that cite {' '.join(failed)} are missing, run it again later: {next(iter(failed.values()))}")
    if lost:
        run.warn(f"not in Semantic Scholar: {' '.join(lost)}")
    if len(lost) == len(names):
        raise Fail("Semantic Scholar knows no seed")
    this_year, ways = datetime.date.today().year, [[key(word) for word in way.split()] for way in (args.title or "").split(" OR ")]

    def rank(number):
        work = works[number]
        a_year = (work.get("citationCount") or 0) / max(this_year - (work.get("year") or this_year) + 1, 1)
        return -seeds[number], -a_year * (3 if work["builds_on"] else 1)

    wanted = sorted((number for number, work in works.items()
                     if (args.since or 0) <= (work.get("year") or this_year) <= (args.until or math.inf) and any(all(word in key(work.get("title")) for word in way) for way in ways)), key=rank)
    rows = new_ones(run, args, wanted, lambda batch: [s2_row(paper) for paper in s2_batch(run, batch, S2_FIELDS) if paper], S2_BATCH if args.exclude else args.limit)
    tell(f"s2 citations: {len(works):,} works cite them, best {len(rows)} of {len(wanted):,} that fit")
    return ("s2 citations", f"cite {' '.join(raw for raw in names if raw not in failed)}{f', title: {args.title}' if args.title else ''}", len(wanted), len(rows)), rows


def similar(run, args):
    """Papers that are cited together with the seeds, from the reference lists of Semantic Scholar and Crossref."""
    names = s2_names(run, args)
    asked = [raw for raw in names if names[raw]]

    def cited(ids):
        fields = "externalIds,citations.externalIds"
        answers = s2_batch(run, ids, fields) if ids else []
        if len(ids) > 1 and sum(len(paper.get("citations") or []) for paper in answers if paper) >= CITATIONS:
            answers = [s2_batch(run, [one], fields)[0] for one in ids]
        return answers

    seeds = dict(zip(asked, cited([names[raw] for raw in asked])))
    dois = {names[raw].partition(":")[2].lower(): raw for raw in asked if not seeds[raw] and names[raw].startswith("DOI:")}
    numbered = s2_by_title(run, list(dois))
    seeds.update(zip(map(dois.get, numbered), cited(list(numbered.values()))))
    if lost := [raw for raw in names if not seeds.get(raw)]:
        run.warn(f"not in Semantic Scholar: {' '.join(lost)}")

    known = {s2_name(paper) for paper in seeds.values() if paper} | numbered.keys()
    if not known:
        raise Fail("Semantic Scholar knows no seed")
    counts = collections.Counter(filter(None, (s2_name(work) for paper in seeds.values() if paper for work in paper.get("citations") or [])))
    citing = [work for work, _ in counts.most_common(CITERS)]

    lists, _ = reference_lists(run, citing)
    if empty := sum(not members for members in lists.values()):
        run.warn(f"{empty} of {len(citing)} citing works have no reference list in Semantic Scholar or Crossref")
    scores = openalex.cocited([{work, *members} for work, members in lists.items() if members], known)

    def details(batch):
        found = dict(zip(batch, s2_batch(run, batch, S2_FIELDS)))
        others = {record["DOI"].lower(): crossref_row(record)
                  for record in registered_works(run, [work for work in batch if not found[work]], CROSSREF_FIELDS)}
        return [s2_row(paper) if paper else others.get(work) or identify(work) for work, paper in found.items()]

    rows = new_ones(run, args, sorted(scores, key=lambda work: (-scores[work][0], work)), details)
    query = f"cited together with {' '.join(asked)}"
    tell(f"s2 citations: best {len(rows)} of {len(scores):,} read | {query}")
    deliver(run, args, [("s2 citations", query, len(scores), len(rows))], [("s2-citations", rows)], args.limit)


# ---------------------------------------------------------------- network and path

VIEWS = {"similar": "", "citing": "similar", "cited": "references", "important": "important", "recent": "recent", "reviews": "reviews",
         "authors": "authors", "journals": "journals", "institutions": "institutions"}  # ours: the name of the service


def inciteful(run, tool, **arguments):
    """The answer of one tool of Inciteful, a free public server for the citation graph of OpenAlex."""
    def content(raw):
        text = raw.decode()
        if not text.startswith("{"):  # a stream of events; the last one is the answer
            text = [line[5:] for line in text.splitlines() if line.startswith("data:")][-1]
        answer = json.loads(text)
        result = answer.get("result") or {}
        if result.get("isError") or "structuredContent" not in result:
            told = " ".join(part.get("text", "") for part in result.get("content") or []) or (answer.get("error") or {}).get("message")
            raise Fail(f"inciteful: {told or 'no result'}")
        return result["structuredContent"]

    try:
        return content(fetch(run, "inciteful", accept="application/json, text/event-stream", timeout=LONG_TIMEOUT, check=content, body={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}))
    except (ValueError, IndexError):
        raise Fail("inciteful: the answer is not JSON") from None


def inciteful_row(paper):
    return {"id": paper.get("openalex_id") or paper.get("paper_id"), "title": untagged(paper.get("title")),
            "year": paper.get("year") or paper.get("published_year"), "authors": people(paper.get("authors") or []),
            "source": paper.get("venue") or paper.get("journal"), "type": paper.get("type"), "cited_by_count": paper.get("cited_by_count"),
            **identify(paper.get("doi") or ""), "pmid": paper.get("pmid"), "pmcid": paper.get("pmcid"),
            "oa_url": (paper.get("best_oa") or {}).get("url"), "is_retracted": paper.get("is_retracted"), "abstract": untagged(paper.get("abstract"))}


def seed(raw):
    """An identifier as Inciteful reads it. It knows no PMCID, and says so."""
    ids = identify(raw)
    return ids.get("doi") or (f"pmid:{ids['pmid']}" if "pmid" in ids else ids.get("openalex") or raw.strip())


def network(run, args):
    """One view of the papers that cite the seeds or are cited by them, and of their neighbours."""
    most = S2_BATCH if args.show == "citing" else VIEW
    if args.limit > most:
        raise Fail(f"--limit is at most {most}")
    if args.show == "citing":
        try:
            line, rows = citing(run, args)
        except Fail as problem:
            if " OR " in (args.title or ""):  # Inciteful cannot take it
                raise
            run.warn(f"{problem}. Inciteful stands in with works near the seeds: not all of these cite them, and {VIEW} are the most")
        else:
            return deliver(run, args, [line], [("s2-citations", rows)], args.limit)
    people_view = args.show in ("authors", "journals", "institutions")
    filters = {name: value for name, value in (("year_from", args.since), ("year_to", args.until), ("title_all", (args.title or "").split())) if value}
    if filters and args.show in ("similar", "cited"):
        raise Fail(f"--show {args.show} takes no --since, --until and --title")
    if " OR " in (args.title or ""):
        raise Fail("Inciteful takes no OR in --title; only --show citing does")
    if people_view and (args.exclude or args.known or args.log):
        raise Fail(f"--exclude, --known and --log are for papers, not for --show {args.show}")
    seeds = [seed(raw) for raw in openalex.given_ids(args)]
    if args.show == "similar":
        answer = inciteful(run, "find_similar_papers", seeds=seeds, limit=VIEW)
    else:
        answer = inciteful(run, "explore_citation_network", seeds=seeds, analysis=VIEWS[args.show], limit=VIEW, **filters)
    if lost := [one["input"] for one in answer["diagnostics"].get("unresolved_seeds") or []]:
        run.warn(f"not in the network: {' '.join(lost)}")
    if len(lost) == len(seeds):
        raise Fail("Inciteful knows no seed")
    facts, rows = answer["provenance"], answer["rows"]
    graph = facts.get("graph") or {}
    size = graph.get("papers")
    if much := graph.get("seeds_not_expanded"):
        run.warn(f"{much} of the seeds are cited too often: the works that cite them are not in the network; use seeds with fewer citations")
    state = f"graph of {facts.get('recent_tier') or facts.get('graph_snapshot')}"
    tell(f"inciteful {args.show}: best {len(rows)}{f' in a network of {size:,} papers' if size else ''} | {state}")
    if people_view:
        tell("most papers first; weight: how central their papers are in the network, a single famous one can lead")

        def number(row):  # as oa list takes it; 0 stands for unknown
            for name, letter in (("author_id", "A"), ("affiliation_id", "I")):
                if str(row.get(name) or 0) != "0":
                    return f"{letter}{row[name]}"
            return ""

        openalex.write(run, args, [
            {"id": number(row), "name": row.get("author_name") or row.get("affiliation") or row.get("journal"), "papers": row["num_papers"],
             "weight": round(row["total_page_rank"], 4)}
            for row in sorted(rows, key=lambda row: (-row["num_papers"], -row["total_page_rank"]))[:args.limit]])
        return
    found = {row["id"]: row for row in map(inciteful_row, rows)}
    if found:
        try:  # abstract, open copy, retraction
            with guarded():
                found |= {row["id"]: row for row in map(inciteful_row, inciteful(run, "get_papers", ids=list(found))["rows"]) if row["id"] in found}
        except Fail as problem:
            run.warn(f"the rows lack details, also marks of retraction: {problem}")
    words = f", title: {args.title}" if args.title else ""
    deliver(run, args, [(f"inciteful {args.show}", f"{' '.join(seeds)}{words}, {state}", size or len(rows), len(rows))],
            [("inciteful", list(found.values()))], args.limit)


def path(run, args):
    """The shortest ways from one paper to the other, along citations in both directions."""
    answer = inciteful(run, "connect_papers", **{"from": seed(args.start), "to": seed(args.end), "extended": args.more})
    if lost := [one["input"] for one in answer["diagnostics"].get("unresolved_seeds") or []]:
        raise Fail(f"not in the network: {' '.join(lost)}")
    papers = {row["id"]: row for row in map(inciteful_row, answer["rows"])}
    cites = {(edge["citing"], edge["cited"]) for edge in answer["edges"]}
    rows = [{"path": number, "step": step, **{name: papers.get(work, {}).get(name, "") for name in ("title", "year", "doi")}, "id": work,
             "relation": "" if after is None else "cites the next" if (work, after) in cites else "is cited by the next"}
            for number, way in enumerate(answer["paths"], 1) for step, (work, after) in enumerate(zip(way, [*way[1:], None]), 1)]
    tell(f"inciteful: {len(answer['paths'])} paths | graph of {answer['provenance'].get('recent_tier')}")
    args.columns = "path,step,id,year,title,relation,doi"
    openalex.write(run, args, rows)


# ---------------------------------------------------------------- map

MAP = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Citation map</title><style>
:root{color-scheme:light dark;font:15px system-ui,sans-serif}body{margin:1.5rem auto;max-width:1200px;padding:0 1rem}svg{width:100%;height:auto}
path{fill:none;stroke:#888;opacity:.35}circle{fill:#2a78c8;stroke:Canvas}text{fill:CanvasText;font-size:11px}.axis{opacity:.65}
.dim a,.dim path{opacity:.08}.dim a.on{opacity:1}.dim path.on{opacity:.9;stroke:#d2601a}.pulled circle{fill:#c22}a:focus-visible circle{stroke:#d2601a;stroke-width:3}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:.3rem .6rem;border-bottom:1px solid #8885;vertical-align:top}</style>
<h1>Citation map</h1><p>COUNT. Each circle is a paper, larger when more of these papers cite it. From left to right: year. From bottom to top:
citations in all literature, on a log scale. A line joins a paper to one that it cites. Point at a paper to see only its lines.</p>
"""
MAP_SCRIPT = """<script>const s=document.querySelector('svg'),on=(a,v)=>{s.classList.toggle('dim',v);
s.querySelectorAll('.on').forEach(e=>e.classList.remove('on'));if(!v)return;a.classList.add('on');s.querySelectorAll('path').forEach(p=>{
const[x,y]=p.dataset.l.split(' ');if(x==a.id||y==a.id){p.classList.add('on');[x,y].forEach(i=>document.getElementById(i).classList.add('on'))}})};
s.querySelectorAll('a').forEach(a=>{['mouseenter','focus'].forEach(e=>a.addEventListener(e,()=>on(a,1)));
['mouseleave','blur'].forEach(e=>a.addEventListener(e,()=>on(a,0)))})</script>
"""


def citation_map(run, args):
    """A page with the papers of the files, or the included ones, and the citations between them."""
    papers, marks, marked = screened(run, args)
    seen = {name: marks[mark][0] if mark else "without a mark" for paper, mark in zip(papers, marked) for name in numbers(paper)}
    if args.marks:
        papers = [paper for paper, name in zip(papers, marked) if name and marks[name][0] == "include"]
    if not papers:
        raise Fail("no paper to draw")
    if len(papers) > MAPPED:
        raise Fail(f"{len(papers):,} papers are too many for a picture, {MAPPED} at most; take the included ones with --marks")
    known = None
    place = {name: n for n, paper in enumerate(papers) for name in numbers(paper)}
    try:
        known = cited_works(run, papers)  # lists: {position: names of the works it cites}
        lists = {n: set(work["referenced_works"]) for n, work in known.items()}
        place |= {work["id"]: n for n, work in known.items()}
    except Fail as problem:
        run.warn(f"citations from Semantic Scholar and Crossref, OpenAlex gave none: {problem}")
        works = [paper["doi"].lower() or (f"PMID:{paper['pmid']}" if paper["pmid"] else "") for paper in papers]
        cites, names = reference_lists(run, [work for work in works if work])
        lists = {n: cites[work] for n, work in enumerate(works) if work}
        place |= {names[work]: n for n, work in enumerate(works) if names.get(work)}  # there an article can bear the DOI of its preprint
    links = sorted({(n, place[other]) for n, members in lists.items() for other in members if place.get(other, n) != n})
    cited, citing = collections.Counter(b for _, b in links), collections.Counter(a for a, _ in links)
    missing = collections.Counter(other for members in lists.values() for other in members if other not in place and re.match(r"10\.|https:", other)
                                  and seen.get(openalex.short(other).lower()) != "exclude")
    for paper in papers:
        paper["cited_by_count"] = paper["cited_by_count"] or 0
    order = sorted(range(len(papers)), key=lambda n: (-cited[n], -papers[n]["cited_by_count"]))
    names = [f"{surname(paper['authors']).title() or 'No author'} {paper['year'] or ''}{' RETRACTED' if paper['is_retracted'] else ''}".strip()
             for paper in papers]
    base = ", ".join(f"{papers[n]['id']} {names[n]} ({cited[n]})" for n in order[:5] if cited[n])
    tell(f"map: {len(papers)} papers, {len(links)} citations between them; most cited here: {base or 'none'}")
    if common := {work: count for work, count in missing.most_common(MISSING) if count > 1}:
        told = []
        titles = named_works(run, common, known is not None)
        for work, count in common.items():
            name, title = titles.get(work) or (openalex.short(work), "")
            mark = seen.get(name.lower()) or seen.get(openalex.short(work).lower())
            if mark != "exclude":
                told.append(f"#   by {count}: {name} {title or '(no title known)'}" + (f" (in your files, {mark})" if mark else ""))
        if told:
            print("# not among them, but cited by several of them:", *told, sep="\n", file=sys.stderr)
    if apart := [f"{papers[n]['id']} {names[n]}" for n in order if not cited[n] + citing[n] and lists.get(n)]:
        tell(f"no link to the others: {', '.join(apart)}")
    if known is None:
        run.warn("retracted sources and shared authors not checked")
    else:
        origins(run, papers, names, known)
    if silent := [f"{papers[n]['id']} {names[n]}" for n in order if not lists.get(n)]:
        run.warn(f"no reference list, so lines are missing: {', '.join(silent)}")
    with openalex.whole_file(args.out) as stream:
        stream.write(drawn(papers, names, links, cited, citing, order))
    run.rows = len(papers)


def named_works(run, works, in_openalex):
    """{work: (its identifier, its title)}, for the works that a map misses."""
    try:
        if not in_openalex:
            return {record["DOI"].lower(): (record["DOI"].lower(), untagged(first(record.get("title"))))
                    for record in registered_works(run, list(works), "DOI,title", "some titles are missing")}
        found = openalex.known_works(run, {"openalex": list(map(openalex.short, works))}, "id,doi,display_name")
        return {work["id"]: (bare_doi(work["doi"]) or openalex.short(work["id"]), untagged(work["display_name"])) for work in found}
    except Fail as problem:
        run.warn(f"some titles are missing: {problem}")
        return {}


def origins(run, papers, names, works):
    """Notes on support that is not independent: retracted works that the papers cite, and papers joined by shared authors."""
    def named(members):
        return ", ".join(f"{papers[n]['id']} {names[n]}" for n in sorted(members))

    try:
        for batch in openalex.chunks(list(works), openalex.PAGE):
            ids = "|".join(openalex.short(works[n]["id"]) for n in batch)
            answer = openalex.call(run, "/works", {"filter": f"is_retracted:true,cited_by:{ids}",
                                                   "per_page": openalex.PAGE, "select": "id,doi,display_name"})
            if answer["meta"]["count"] > len(answer["results"]):
                run.warn(f"{answer['meta']['count']} retracted works are cited, only {len(answer['results'])} are named")
            for pulled in answer["results"]:
                members = [n for n in batch if pulled["id"] in works[n]["referenced_works"]]
                tell(f"retracted, but cited by {named(members)}: {bare_doi(pulled['doi']) or openalex.short(pulled['id'])} "
                     f"{untagged(pulled['display_name'])}")
    except Fail as problem:
        run.warn(f"retracted sources not checked: {problem}")
    teams = []  # [(author ids, papers)], no author in two of them
    for n, work in works.items():
        people, members = {(one.get("author") or {}).get("id") for one in work["authorships"]} - {None}, {n}
        for team in [team for team in teams if team[0] & people]:
            teams.remove(team)
            people, members = people | team[0], members | team[1]
        teams.append((people, members))
    for _, members in sorted(teams, key=lambda team: -len(team[1])):
        if len(members) >= TEAM:
            tell(f"joined by shared authors, {len(members)} of {len(papers)}: {named(members)}")


def drawn(papers, names, links, cited, citing, order):
    safe, width, height, edge = html.escape, 1160, 640, 50
    years = {year: at for at, year in enumerate(sorted({paper["year"] or 0 for paper in papers}))}
    peers = collections.defaultdict(list)
    for n in sorted(range(len(papers)), key=lambda n: papers[n]["cited_by_count"]):
        peers[papers[n]["year"] or 0].append(n)
    column = (width - 2 * edge) / len(years)
    top = math.log10(1 + max(paper["cited_by_count"] for paper in papers)) or 1

    def up(count):
        return height - edge - (height - 2 * edge) * math.log10(1 + count) / top

    def radius(n):
        return 4 + 2.5 * math.sqrt(cited[n])

    spot = {n: (edge + column * (at + (k + 0.5) / len(peers[year])), up(papers[n]["cited_by_count"]))
            for year, at in years.items() for k, n in enumerate(peers[year])}
    parts = [MAP.replace("COUNT", f"{len(papers)} papers, {len(links)} citations between them"),
             f'<svg viewBox="0 0 {width} {height}" role="group" aria-label="Map; the table below holds the same facts">']
    every = -(-len(years) // 25)
    parts += [f'<text class="axis" text-anchor="middle" x="{edge + column * (at + 0.5):.0f}" y="{height - 15}">{year or "no year"}</text>'
              for year, at in years.items() if at % every == 0]
    parts += [f'<text class="axis" x="2" y="{up(10 ** power):.0f}">{10 ** power:,}</text>' for power in range(int(top) + 1)]
    for a, b in links:
        (x, y), (u, v) = spot[a], spot[b]
        parts.append(f'<path data-l="p{a} p{b}" d="M{x:.0f} {y:.0f}Q{(x + u) / 2:.0f} {(y + v) / 2 - 30:.0f} {u:.0f} {v:.0f}"/>')
    labels = {}  # the most cited first; one that would cover another is left out
    for n in order:
        x, y, long = spot[n][0] + radius(n) + 2, spot[n][1] + 4, 6.5 * len(names[n])
        x = x if x + long < width else x - 2 * radius(n) - 4 - long  # at the right edge: on the other side
        end = x + long
        if all(abs(y - other[1]) > 11 or x > other[2] or end < other[0] for other in labels.values()):
            labels[n] = x, y, end
    links_to = {n: f"https://doi.org/{paper['doi']}" if paper["doi"] else f"https://openalex.org/{paper['id']}" if re.fullmatch(r"W\d+", paper["id"])
                else "" for n, paper in enumerate(papers)}
    for n, paper in enumerate(papers):
        x, y = spot[n]
        label = f'<text x="{labels[n][0]:.0f}" y="{labels[n][1]:.0f}">{safe(names[n])}</text>' if n in labels else ""
        target = f'href="{safe(links_to[n])}"' if links_to[n] else 'tabindex="0"'
        pulled = ' class="pulled"' if paper["is_retracted"] else ""
        parts.append(f'<a id="p{n}" {target}{pulled}><title>{safe(names[n])}: {safe(paper["title"])}</title><circle cx="{x:.0f}" cy="{y:.0f}" r="{radius(n):.1f}"/>{label}</a>')
    parts.append("</svg><table><tr><th>Paper<th>Title<th>Citations<th>Cited here by<th>Cites here</tr>")
    for n in order:
        title = safe(papers[n]["title"])
        parts.append(f"<tr><td>{safe(names[n])}<td>" + (f'<a href="{safe(links_to[n])}">{title}</a>' if links_to[n] else title)
                     + f"<td>{papers[n]['cited_by_count']:,}<td>{cited[n]}<td>{citing[n]}</tr>")
    return "\n".join([*parts, "</table>", MAP_SCRIPT])


# ---------------------------------------------------------------- search

RIS = re.compile(r"^(?:TY  |PMID)- ", re.M)


def exported(file):
    """The records of an export file: RIS, its PubMed form, or BibTeX."""
    text = text_of(file)
    records = [] if RIS.search(text) else [
        {**{name: [value] for name, value in entry.items()}, "AU": re.split(r"\s+and\s+", entry.get("author", ""))} for entry in bibtex(text)]
    return export_rows(records or ris(text), file)


def ris(text):
    """[{tag: [values]}] of RIS or its PubMed form."""
    records, last = [], None
    for line in text.splitlines():
        if tag := re.match(r"([A-Z][A-Z0-9 ]{3})-(?: |$)(.*)", line):
            name = tag[1].strip()
            if name in ("TY", "PMID"):
                records.append(collections.defaultdict(list))
            last = records[-1][name] if records else []
            last.append(tag[2].strip())
        elif line.strip() and last:
            last[-1] += " " + line.strip()  # a long value goes on in the next line
    return records


def export_rows(records, file):
    if not records:
        raise Fail(f"{file} is neither RIS nor BibTeX; export it again in one of these forms")

    def row(record):
        def value(*names):
            return next((" ".join(record[name][0].split()) for name in names if record.get(name) and record[name][0]), "")

        numbers = " ".join(record.get("LID", []) + record.get("AID", []))
        year = re.search(r"\d{4}", value("PY", "Y1", "DP", "DA", "year", "date"))
        return {"title": untagged(value("TI", "T1", "title")), "year": year and int(year[0]),
                "authors": people(map(given_first, filter(None, record.get("FAU") or record.get("AU") or record.get("A1") or []))),
                "source": value("JF", "T2", "JO", "JT", "TA", "journal", "journaltitle", "booktitle"), "type": value("PT", "TY", "M3").lower(),
                "pmid": value("PMID", "pmid"), "pmcid": pmcid(value("PMC")),
                **next(filter(None, map(identify, (bare_doi(value("DO", "doi") or numbers), value("UR", "url"), value("eprint")))), {}),
                "oa_url": value("UR", "url"), "abstract": untagged(value("AB", "N2", "abstract")),
                "volume": value("VL", "VI"), "pages": value("SP", "PG")}

    return [row(record) for record in records]


def search(run, args):
    straight = {0x201c: '"', 0x201d: '"', 0x201e: '"'}  # from a word processor
    args.query = args.query and args.query.translate(straight)
    own = {}
    for text in args.own:
        source, _, query = text.translate(straight).partition("=")
        if not query.strip():
            raise Fail(f"--own {source}= is empty")
        own[source] = query
    names = list(dict.fromkeys([*args.sources.split(","), *own])) if args.query or own or not args.add else []
    if wrong := [name for name in names if name not in SOURCES]:
        raise Fail(f"unknown source {', '.join(wrong)}; there are: {', '.join(SOURCES)}")
    if args.limit > MOST:
        raise Fail(f"--limit is at most {MOST} for each source; narrow the query, or use openalex.py for a large set")
    if not args.query and set(names) - own.keys():
        raise Fail("give a query, or --own SOURCE=QUERY for each source")
    translate(args.query or "")  # a broken query stops here, not once for each source
    stars = [token for token in TOKEN.findall(args.query or "") if "*" in token and '"' in together(token)]
    if stars and {"arxiv", "s2"} & (set(names) - own.keys()):
        run.warn(f"arXiv and Semantic Scholar ignore the star in {' '.join(stars)} and can miss most papers: write the forms with OR")
    added = [(Path(file).name, exported(file)) for file in args.add]

    def ask(name):
        try:
            with guarded():
                return SOURCES[name](run, args.query, own.get(name), args.since, args.until, args.limit)
        except Fail as problem:
            return problem

    with ThreadPoolExecutor(max(1, len(names))) as workers:
        answers = dict(zip(names, workers.map(ask, names)))
    good = {name: answer for name, answer in answers.items() if not isinstance(answer, Fail)}
    lines = []
    for name, answer in answers.items():
        if name in good:
            query, total, rows = answer
            tell(f"{name}: {len(rows):,} of {total or 0:,} read | {query}")
            lines.append((name, query, total, len(rows)))
        else:
            run.warn(f"NOT SEARCHED {name}: {answer}")
            lines.append((name, own.get(name) or args.query, "failed", 0))
    if names and not good:
        raise Fail("no source answered")
    lines += [(name, "export file", len(rows), len(rows)) for name, rows in added]
    deliver(run, args, lines, [(name, answer[2]) for name, answer in good.items()] + added)


def numbers(row):
    """All identifiers of a row, in lower case; a row without any has only its title."""
    return {str(row.get(kind) or "").lower() for kind in ("id", *IDS)} - {""}


REPORT = re.compile(r'(?:Review|Decision letter|Author response) for ["\u201c]|(?:Decision letter|Author response): |Peer Review #\d+ of ')  # published with a paper


def deliver(run, args, lines, lists, limit=None):
    """Merge, complete, compare with the known papers, log and write."""
    found = sum(len(rows) for _, rows in lists)
    lists = [(name, [row for row in rows if row.get("type") not in ("peer-review", "peer review") and not REPORT.match(row.get("title") or "")]) for name, rows in lists]
    if reports := found - sum(len(rows) for _, rows in lists):
        tell(f"{reports} review reports and letters left out")
    rows = merge(lists + details(run, merge(lists)))
    if args.known:
        present = set().union(*map(numbers, rows))
        lost = [raw for raw in args.known if not present & {raw.lower(), *map(str.lower, identify(raw).values())}]
        tell(f"known papers found: {len(args.known) - len(lost)} of {len(args.known)}")
        if lost:
            run.warn(f"known papers not found: {' '.join(lost)}")
    new = [row for row in rows if numbers(row).isdisjoint(args.exclude)][:limit]
    args.columns = args.columns or (None if args.out else BRIEF)
    openalex.write(run, args, new)
    if args.log:
        openalex.log(args, lines, f"{len(rows)} papers after removing duplicates{f' and {reports} review reports' if reports else ''}, {len(new)} new")


# ---------------------------------------------------------------- read

def jats(raw):
    """Lines of a journal article in JATS XML, without its reference list. Empty when only the abstract is there."""
    root = parse_xml(raw, "full text")
    lines = []

    def visit(node, depth):
        for child in node:
            tag = local(child)
            if tag in ("title", "article-title"):
                if text := plain(child):
                    lines.append(text if local(node) == "caption" else "#" * min(depth, 6) + " " + text)  # the text after a figure still belongs to the section
            elif tag in ("p", "disp-formula", "disp-quote", "verse-group", "term"):
                lines.append(plain(child))
            elif tag == "table-wrap":
                lines.append(" ".join(filter(None, [plain(child.find("{*}label")), plain(child.find("{*}caption"))])))
                for row in child.iter():
                    if local(row) == "tr":
                        lines.append(" | ".join(plain(cell) for cell in row))
                lines.append(plain(child.find("{*}table-wrap-foot")))
            elif tag not in ("ref-list", "label", "object-id", "graphic", "media", "alternatives"):
                visit(child, depth + (tag in ("sec", "app", "ack")))

    body = root.find(".//{*}body")
    if body is None or not plain(body):
        return []
    for summary in root.findall(".//{*}article-meta/{*}abstract"):
        if summary.get("abstract-type") in (None, "summary"):
            lines.append("## Abstract")
            visit(summary, 2)
    for part in (body, root.find(".//{*}floats-group"), root.find(".//{*}back")):
        if part is not None:
            lines += ["## Figures and tables"] if local(part) == "floats-group" else []
            visit(part, 1)
    return [line for line in lines if line]


class Page(HTMLParser):
    """Lines of an arXiv HTML paper."""

    BLOCKS = {"p", "div", "li", "tr", "figcaption", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "br"}
    HIDDEN = {"script", "style", "nav", "header", "footer", "button", "math", "svg", "head"}

    def __init__(self, text):
        super().__init__()
        self.lines, self.part, self.hidden, self.depth, self.mark = [], [], None, 0, ""
        self.feed(text)
        self.flush()
        self.lines = [re.sub(r"^#+ Abstract$", "## Abstract", line) for line in self.lines]

    def flush(self):
        if text := " ".join(raised("".join(self.part)).split()):
            self.lines.append(self.mark + text)
        self.part, self.mark = [], ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "body" and self.hidden == "head":  # its end tag can be left out
            self.hidden = None
        if self.hidden:
            self.depth += tag == self.hidden
        elif tag in self.HIDDEN or "ltx_bibliography" in (attrs.get("class") or ""):
            if tag == "math":
                self.part.append(attrs.get("alttext") or "")
            self.hidden, self.depth = tag, 1
        elif tag in self.BLOCKS:
            self.flush()
            if re.fullmatch(r"h\d", tag):
                self.mark = "#" * int(tag[1]) + " "
        elif tag in ("td", "th", "sup"):
            self.part.append("\0" if tag == "sup" else " | ")

    def handle_endtag(self, tag):
        if self.hidden:
            self.depth -= tag == self.hidden
            if not self.depth:
                self.hidden = None
        elif tag in self.BLOCKS:
            self.flush()

    def handle_data(self, data):
        if not self.hidden:
            self.part.append(data)


def web_lines(raw):
    """Lines of a web page or a plain text, from bytes in any encoding."""
    named = re.search(rb"<(?:meta|\?xml)[^>]*(?:charset|encoding)\s*=\s*[\"']?([\w-]+)", raw[:4096], re.I)
    for encoding in ("utf-8", named[1].decode() if named else "cp1252"):  # many pages name another encoding than they use
        with suppress(UnicodeDecodeError, LookupError):
            text = raw.decode(encoding)
            break
    else:
        text = raw.decode("cp1252", "replace")
    if b"\0" in raw[:1024] or len(re.findall("[\x80-\xff]", text)) > len(text) / 5:  # a picture or a Word file; Russian letters read as western ones
        raise Fail("no readable text", 403)  # so the user gets the address
    if not re.search(r"<(?:!doctype|html|head|body|title|h\d|p|div|br|pre)\b", text[:4096], re.I):
        return text_lines(text)
    lines = Page(text).lines
    return [] if lines and lines[-1].startswith("# ") else lines  # nothing behind the title: a script would load the text


PAGE = re.compile(r"\[page (\d+)\]")
DATA = re.compile(r"\b(?:osf\.io/(?!preprints|about|login)[a-z0-9]{5}\b(?:/?\?view_only=\w+)?|git(?:hub|lab)\.com/[\w.-]+/[\w.-]*\w"
                  r"|zenodo\.org/records?/\d+|openicpsr\.org/openicpsr/project/\d+|figshare\.com/articles/[\w/.-]*\d|data\.mendeley\.com/datasets/\w+|codeocean\.com/capsule/\w+"
                  r"|10\.(?:5281/zenodo\.\d+|7910/DVN/\w{6}|3886/\w+|6084/m9\.figshare\.[\w.]*\w|5061/dryad\.\w+|17632/\w+|24433/CO\.\w+))", re.I)  # where papers keep data and code
SECTION = re.compile(
    r"abstract|(?:general )?introduction|(?:materials? and |data and )?methods?|methodology|"
    r"(?:main |empirical |experimental )?results(?: and (?:discussion|analysis))?|(?:general )?discussion(?: and conclusions?)?|"
    r"(?:summary and |discussion and )?conclu(?:sions?|ding remarks)|(?:literature|theoretical|related|previous|experimental|research|study|"
    r"empirical|data|statistical) (?:review|background|framework|work|literature|design|strategy|analysis|approach)|acknowledge?ments?|"
    r"(references(?: cited)?|bibliography|literature cited)|(?:online |supplementary )?appendi(?:x|ces)(?: [a-z0-9])?", re.I)
NUMBERED = re.compile(r"(?:(\d{1,2})(?:\.(\d{1,2}(?:\.\d{1,2})?))?|([IVX]{1,4}))(?:[.:)]+\s*|\s+)(.*)")
ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]
APART = 8  # lines between two sections: affiliations and lists stand closer


def text_lines(text):
    """The lines of a text without the running headers of its pages, with `[page N]` where it has pages and marked headings."""
    pages = [[line.strip() for line in page.splitlines()] for page in with_letter_pairs(text or "").split("\f")]
    edges = []  # for each page: {place of a line at its edge: the forms in which other pages can have it}
    for number, page in enumerate(pages):
        full = [n for n, line in enumerate(page) if line]
        count = lambda m: f"<{int(m[0]) - number}>"  # a page number grows with the pages
        edges.append({n: {page[n], re.sub(r"\d{1,5}", count, page[n], count=1), re.sub(r"\d{1,5}(?=\D*$)", count, page[n])}
                      for n in full[:2] + full[-2:] if re.fullmatch(r"[-\u2013\u2014|\s]*\d+[-\u2013\u2014|\s]*", page[n])
                      or len(page[n]) >= 10 and not re.match(r"(?:table|fig)", page[n], re.I)})
    often = collections.Counter(form for edge in edges for form in set().union(*edge.values()))
    lines = []
    for number, (page, edge) in enumerate(zip(pages, edges), 1):
        kept = [line for n, line in enumerate(page) if not any(often[form] > 2 for form in edge.get(n, ()))]
        if any(kept):
            lines += (["", f"[page {number}]", ""] if len(pages) > 1 else []) + kept
    lines = without_line_numbers(lines)
    marks = headings(lines)
    return [marks.get(n, "") + line for n, line in enumerate(lines) if line]


def with_letter_pairs(text):
    """Papers from Scientific Word give "signi\u2026cant e\u00a4ect": each sign stands for two or three letters."""
    if not re.search(r"[a-z]\u00a4[a-z]", text):
        return text
    for sign, letters in ((r"(?<=[a-zA-Z])\u00a4", "ff"), (r"(?<=[a-zA-Z])\u00a2 ?(?=[a-z])", "ffi"),  # no word ends in ffi
                          (r"(?<![^\sa-zA-Z(\u201c-])\u2026(?=[a-z])", "fi"), (r"(?<![^\sa-zA-Z(\u201c-])\u2021(?=[a-z])", "fl")):
        text = re.sub(sign, letters, text)
    return text


def without_line_numbers(lines):
    """A manuscript can number its lines, through the whole text or anew on each page. The numbers would stand inside each quote."""
    waiting, runs = {}, []  # waiting: {next number: places of the run so far}
    for n, line in enumerate(lines):
        if re.fullmatch(r"\d{1,4}", line):
            number = int(line)
            run = next((waiting.pop(number - gap) for gap in range(3) if number - gap in waiting), None)
            if run is None and number <= 3:  # the first ones can be gone with the header of the page
                runs.append(run := [])
            if run is not None:
                run.append(n)
                waiting[number + 1] = run
    drop = {n for run in runs if len(run) >= 15 for n in run}
    if len(drop) < 60 or len(drop) < 0.2 * sum(map(bool, lines)) or min(drop) > len(lines) / 4 or max(drop) < len(lines) / 2:
        return lines  # the ranks of a table stand in one place; the references of a manuscript often have no line numbers
    return [line for n, line in enumerate(lines) if n not in drop]


def headings(lines):
    """{place: "## " or "### "} of the lines that are probably headings: known names, and numbers that run 1, 2, 3."""
    full = [n for n, line in enumerate(lines) if line and not PAGE.fullmatch(line)]
    free = lambda n: not 0 <= n < len(lines) or not lines[n]
    dense = "\n\n" not in re.sub(r"\n*\[page \d+\]\n*", "\n", "\n".join(lines)).strip("\n")  # some texts have no empty line within their pages
    joined_up = lambda n: re.sub(r"\b([A-Z]) (?=[A-Z]{2})", r"\1", lines[n])  # small capitals come out as I NTRODUCTION
    bare = lambda line: re.sub(r"^\W*\d+\W*|\d+", "", line)
    often = collections.Counter(bare(line) for line in lines if line)
    names, found = {}, []  # found: (place, place of the title, number, number below it, is Roman, weight)
    for this, after in zip(full, full[1:] + [len(lines)]):
        line = joined_up(this)
        if len(line) > 100:
            continue
        if (name := SECTION.fullmatch(line.rstrip(".: "))) and often[bare(lines[this])] < 4 and (dense or free(this - 1) or free(this + 1) or line.isupper()):
            names[this] = name
        if not (match := NUMBERED.match(line + " ")):
            continue
        at, title = this, match[4].strip()
        if not title and after - this < 3 and after < len(lines) and free(after + 1):  # the number has a line of its own
            at, title = after, joined_up(after)
        if (not re.match(r"[^\W\d_a-z][\w'\u2019-]*(?:\W|$)", title) or len(title) > 90 or title[-1] in ",;-" or often[bare(lines[at])] > 2
                or title[-1] == "." and len(title.split()) > 4 or sum(c.isalpha() or c in " -:,'\u2019" for c in title) < 0.9 * len(title)):
            continue
        number = int(match[1]) if match[1] else ROMAN.index(match[3]) if match[3] in ROMAN else -1
        found.append((this, at, number, match[2], bool(match[3]), 1 + free(this - 1) + free(at + 1) + 2 * bool(SECTION.fullmatch(title.rstrip(".: ")))))
    end = max((n for n, name in names.items() if name[1]), default=len(lines))  # the reference list has numbers too
    best = (0, [])
    for roman in (False, True):
        tops, runs = [one for one in found if one[4] == roman and not one[3] and one[0] < end], []  # runs: the heaviest one from each place on
        for one in reversed(tops):
            weight, rest = max((run for run in runs if run[1][0][2] == one[2] + 1 and run[1][0][0] - one[0] >= APART),
                               key=lambda run: run[0], default=(0, []))
            runs.append((weight + one[5], [one, *rest]))
        best = max([best, *(run for run in runs if len(run[1]) > 2 and run[1][0][2] in (0, 1, 2))], key=lambda run: run[0])
    marks = dict.fromkeys(names, "## ") | {one[1]: "## " for one in best[1]}
    for one in found:
        above = [top for top in best[1] if top[0] < one[0]]
        if one[3] and above and above[-1][2] == one[2] and one[0] < end:
            marks.setdefault(one[1], "### ")
    return marks


def legible(lines):
    """No lines when a bad scan left letter salad such as "nsibliilD": 19% and more of its words hold a capital behind a small letter, at most 4% in 188 real papers."""
    words = re.findall(r"[^\W\d_]{3,}", " ".join(lines))
    return [] if len(words) > 100 and sum(bool(re.search(r"[a-z][A-Z]", word)) for word in words) > len(words) / 10 else lines


def pdf_lines(file):
    """Text of a PDF file by pdftotext, empty for a scan, or None when the program is not installed."""
    if not shutil.which("pdftotext"):
        return None
    try:
        done = subprocess.run(["pdftotext", "-enc", "UTF-8", str(file), "-"], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise Fail(f"pdftotext needs too long for {file.name}") from None
    if done.returncode:
        raise Fail(f"pdftotext cannot read {file.name}")
    return legible(text_lines(done.stdout.decode("utf-8", "replace")))


def core_text(run, link, paper):
    """The text in CORE's record of a file. The file itself is behind a page that tests for people, also through its interface."""
    record = fetch_json(run, "core", f"/outputs/{CORE_FILE.match(link)[1]}") if secret("core") else {}
    lines = text_lines(record.get("fullText"))
    if not lines:
        raise Fail("core.ac.uk refuses programs", 403)
    if other_document(paper, lines):
        paper["strange"] = link
        return []
    return lines


def look_up(run, ids, troubles):
    """Add the other identifiers, title, abstract and links that Europe PMC and OpenAlex know."""
    paper = dict(ids)
    query = (f'DOI:"{ids["doi"]}"' if ids.get("doi") else f"PMCID:{ids['pmcid']}" if ids.get("pmcid")
             else f"EXT_ID:{ids['pmid']} AND SRC:MED" if ids.get("pmid") else "")

    def fill(row):
        if row.get("doi") and paper.get("doi") not in (None, "", row["doi"]):
            paper["other_version"] = row["doi"]  # OpenAlex keeps a preprint and its article in one record
        for name in ("title", "year", "authors", "abstract", "is_retracted", *IDS):
            paper[name] = paper.get(name) or row.get(name)

    paper["links"] = []

    def ask_openalex():
        kind = next((kind for kind in ("openalex", "doi", "pmid", "pmcid") if paper.get(kind)), None)
        name = paper[kind] if kind == "openalex" else f"{kind}:{paper[kind]}"
        try:
            fields = ROW_FIELDS + ",best_oa_location,locations"
            work = openalex.call(run, "/works/" + urllib.parse.quote(name, safe=":/"), {"select": fields})
        except Fail as problem:
            if not absent(problem):
                troubles.append(str(problem))
            return
        fill(openalex_row(work))
        for place in [work.get("best_oa_location") or {}, *(work.get("locations") or [])]:
            if place.get("is_oa"):
                address = place.get("landing_page_url") or ""
                links = list(filter(None, [place.get("pdf_url"), address if address.endswith(".pdf") else ""]))
                paper["links"] += links
                if place.get("version") == "submittedVersion" and work.get("type") == "article":
                    paper.setdefault("earlier", set()).update(links)
                page = identify(address)
                paper["preprint"] = paper.get("preprint") or page.get("arxiv")

    if not query:
        ask_openalex()
        query = f'DOI:"{paper["doi"]}"' if paper.get("doi") else ""
    if query:
        try:
            for record in europepmc(run, query, 5)["resultList"]["result"]:
                fill(europepmc_row(record))
                paper["links"] += [link["url"] for link in (record.get("fullTextUrlList") or {}).get("fullTextUrl") or []
                                   if link.get("documentStyle") == "pdf" and link.get("availabilityCode") in ("OA", "F")]
        except Fail as problem:
            troubles.append(str(problem))
    if "openalex" not in ids:
        ask_openalex()
    return paper


def preprint(run, doi):
    """The newest version of a preprint at bioRxiv or medRxiv."""
    for server in ("biorxiv", "medrxiv"):
        if versions := fetch_json(run, "biorxiv", f"/{server}/{doi}").get("collection"):
            return versions[-1]
    return None


def numbered(file):
    """a.txt, a_2.txt, a_3.txt and so on."""
    return itertools.chain([file], (file.with_name(f"{file.stem}_{n}{file.suffix}") for n in itertools.count(2)))


def kept(file, raw):
    """(a file with these bytes, is it new?). One with other bytes can be the user's: it stays, and the next number is taken."""
    for path in numbered(file):
        try:
            stream = open(path, "xb")  # never over a file that came in between
        except FileExistsError:
            if path.read_bytes() == raw:
                return path, False
            continue
        try:
            with stream:
                stream.write(raw)
        except BaseException:  # Ctrl-C too
            path.unlink()
            raise
        return path, True


def full_text(run, paper, folder, name, troubles):
    """(route, lines) of the first open copy that can be read; lines are None for a PDF without a converter."""
    def attempt(route, get, link=""):
        try:
            with guarded():
                lines = get()
                if lines is None or lines:
                    return f"{route} {urllib.parse.urlsplit(link).netloc}".strip(), lines
        except Fail as problem:
            if refused(problem):
                paper.setdefault("by_hand", link or route)
            elif not absent(problem):
                troubles.append(str(problem))

    def from_pmc():
        listing = fetch_xml(run, "pmc", "/", {"list-type": 2, "prefix": paper["pmcid"] + "."})
        files = [plain(node) for node in listing.iter() if local(node) == "Key" and plain(node).endswith(".xml")]
        newest = max(files, key=lambda file: int(re.search(r"\.(\d+)/", file)[1]), default=None)
        return jats(fetch(run, "pmc", "/" + newest)) if newest else []

    def from_biorxiv():
        newest = preprint(run, paper["doi"])
        return jats(fetch(run, newest["jatsxml"])) if newest else []

    def from_pdf(link):
        if CORE_FILE.match(link):
            return core_text(run, link, paper)
        raw = fetch(run, link, tries=2, timeout=20)  # one of many hosts; a slow one must not hold the rest
        if b"%PDF" not in raw[:1024]:
            if link != paper.get("page"):
                return []  # a landing page
            paper["web"] = True
            return web_lines(raw)
        file, new = kept(folder / f"{name}.pdf", raw)
        try:
            lines = pdf_lines(file)
        except Fail:
            if new:
                file.unlink()
            raise
        if lines is None:
            paper["pdf"] = str(file)
        if lines == []:
            paper.setdefault("scan", str(file))  # the user may have to read it
        elif lines and other_document(paper, lines):
            if new:
                file.unlink()
            paper["strange"] = link
            return []
        elif link in paper.get("earlier", ()):
            paper["text_note"] = "perhaps an earlier version than the article: compare the numbers"
        return lines

    def from_arxiv_page(number):
        lines = Page(fetch(run, "arxiv_papers", f"/html/{number}").decode("utf-8", "replace")).lines
        return lines[next((n for n, line in enumerate(lines, 1) if line.startswith("# ")), 0):]  # before the title: page controls

    def pdf_links():
        yield from paper["links"]
        if (email := os.environ.get("RESEARCH_EMAIL")) and paper.get("doi"):
            try:
                answer = fetch_json(run, "unpaywall", "/" + urllib.parse.quote(paper["doi"]), {"email": email})
                yield from filter(None, [place.get("url_for_pdf") for place in answer.get("oa_locations") or []])
            except Fail as problem:
                if not absent(problem):
                    troubles.append("unpaywall did not answer")  # the message could hold the email

    if paper.get("pmcid") and (found := attempt("PMC", from_pmc)):
        return found
    if number := paper.get("arxiv"):
        for route, get in (("arXiv", lambda: from_arxiv_page(number)),
                           ("arXiv PDF", lambda: from_pdf(f"{URLS['arxiv_papers']}/pdf/{number}"))):
            if found := attempt(route, get):
                return found
    if (paper.get("doi") or "").startswith(BIORXIV) and (found := attempt("bioRxiv/medRxiv", from_biorxiv)):
        return found
    for link in dict.fromkeys(pdf_links()):
        if found := attempt("PDF", lambda: from_pdf(link), link):
            return found
    if number := paper.get("preprint"):
        if found := attempt("arXiv preprint of the article", lambda: from_arxiv_page(number)):
            return found
    return None, []


def without_text(found):
    return [one for one in found if one["lines"] == [] and one["paper"].get("doi")]


def add_s2_texts(run, found, folder):
    """Try the open copies that Semantic Scholar knows, and take the abstracts; one request for up to 500 papers."""
    missing = without_text(found)

    def add(one):
        row = known.get(one["paper"]["doi"], {})
        for name in ("title", "year", "authors", "abstract"):
            one["paper"][name] = one["paper"].get(name) or row.get(name)
        link = row.get("oa_url") or ""
        if link and "doi.org/" not in link:
            part = {"links": [link], **{name: one["paper"].get(name) for name in ("title", "authors")}}
            one["route"], one["lines"] = full_text(run, part, folder, one["name"], one["troubles"])
            for note in ("by_hand", "scan", "strange", "pdf"):
                if part.get(note):
                    one["paper"].setdefault(note, part[note])

    known = {}
    for batch in openalex.chunks(missing, 500):
        dois = list(dict.fromkeys(one["paper"]["doi"] for one in batch))
        try:
            with guarded():
                known.update((doi, s2_row(paper)) for doi, paper in zip(dois, s2_batch(run, dois, S2_FIELDS)) if paper)
        except Fail as problem:
            run.warn(f"Semantic Scholar was not asked for open copies: {problem}")
            break
    with ThreadPoolExecutor(8) as workers:
        list(workers.map(add, missing))


def add_core_texts(run, found):
    """Ask CORE once for many papers without text: one request for each would wait 6 seconds every time."""
    missing = without_text(found)

    def ask(group):
        query = " OR ".join(f'doi:"{doi}"' for doi in dict.fromkeys(one["paper"]["doi"] for one in group))
        try:
            with guarded():
                return core(run, query, CORE_PAGE)["results"]
        except Fail as problem:
            for one in group:
                one["troubles"].append(str(problem))
            return []

    works = [work for group in openalex.chunks(missing, CORE_TEXTS) for work in ask(group)]
    for one in missing:
        mine = [work for work in works if bare_doi(work.get("doi")) == one["paper"]["doi"]]
        texts = [(work, lines) for work in mine if (lines := text_lines(work.get("fullText")))]
        if right := next((lines for _, lines in texts if not other_document(one["paper"], lines)), None):
            one.update(route="CORE", lines=right)
        elif texts:
            one["paper"]["strange"] = texts[0][0].get("downloadUrl") or "core.ac.uk"
        elif link := next((work["downloadUrl"] for work in mine if CORE_FILE.match(work.get("downloadUrl") or "")), ""):
            try:
                if lines := core_text(run, link, one["paper"]):
                    one.update(route="CORE", lines=lines)
            except Fail as problem:
                if refused(problem) or absent(problem):
                    one["paper"].setdefault("by_hand", link)
                else:
                    one["troubles"].append(str(problem))


def add_given_pages(run, found, folder):
    """The page that the user named, when nothing else was found. Not earlier: most publishers refuse programs or show only a summary."""
    for one in without_text(found):
        raw, paper = one["raw"], one["paper"]
        if re.match(r"https?://(?!(?:dx\.)?doi\.org/)", raw) and identify(raw).get("doi") and not (paper.get("abstract") or paper.get("working_paper")):
            part = {"links": [raw], "page": raw, **{name: paper.get(name) for name in ("title", "authors")}}
            route, lines = full_text(run, part, folder, one["name"], [])
            if lines != []:
                one.update(route=route, lines=lines, paper={**part, **paper})


def add_working_papers(run, found):
    """For an article that no program could open: the DOI of its working paper."""
    def add(one):
        paper = one["paper"]
        names = [{"family": name.split()[-1]} for name in (paper.get("authors") or "").split("; ") if name and name[0] != "+"]
        with suppress(Fail), guarded():  # only a hint
            paper["working_paper"] = namesake(run, {"DOI": paper["doi"], "title": paper.get("title"), "author": names}, is_working_paper)

    missing = [one for one in without_text(found) if not one["troubles"]]
    titles_ahead(run, [untagged(one["paper"].get("title")) for one in missing])
    with ThreadPoolExecutor(4) as workers:
        list(workers.map(add, missing))


def other_document(paper, lines):
    """Is neither the title nor an author at the start of the text? Repositories file a few texts under the DOI of another paper."""
    start, title = " ".join(lines)[:6000], key((paper.get("title") or "").split(":")[0])
    names = [name.split()[-1] for name in (paper.get("authors") or "").split("; ") if name and name[0] != "+"]
    if title.isascii() and len(re.findall("[a-zA-Z]", start)) < len(re.findall(r"[^\W\d_]", start)) / 2:
        return False  # the indexes translate the title of a Russian or Chinese paper
    return bool(names) and len(title) >= 15 and title not in key(start) and not any(has_name(start, name) for name in names)


def read(run, args):
    folder, ids = Path(args.folder), openalex.given_ids(args)
    names, taken = {}, set()
    for raw in ids:
        own = raw.lower().endswith(".pdf") and Path(raw).is_file()
        name = re.sub(r"[^\w.-]+", "_", Path(raw).stem if own else raw.strip()).strip("._")[-100:]
        source = str(Path(raw).resolve()) if own else raw  # paper.pdf can be in many folders
        for file in numbered(folder / f"{name}.txt"):  # the text of another input stays
            if file.name.lower() not in taken and (not file.exists() or file.read_text(
                    encoding="utf-8", errors="replace").partition("\n")[2].startswith(f"{source} | ")):
                break
        taken.add(file.name.lower())
        names[raw] = own, file.stem, source
    library = os.environ.get("LIBRARY_LINK", "")

    def get(raw):
        """What `report` needs, or a finished row."""
        row = {"input": raw, "status": "not an identifier", "route": "", "words": 0, "file": "", "sections": "", "data": "", "link": "",
               "note": ""}
        own, name, source = names[raw]
        troubles, route = [], "own file"
        try:
            with guarded():
                if own:
                    paper, lines = {"pdf": raw, "scan": raw}, pdf_lines(Path(raw))
                else:
                    known, address = identify(raw), re.match(r"https?://", raw)
                    if not known and not address:
                        return row
                    paper = look_up(run, known, troubles) if known else {"links": [], "page": raw}
                    if address and (not known or raw.lower().endswith(".pdf")):
                        paper["links"].insert(0, raw)
                    route, lines = full_text(run, paper, folder, name, troubles)
        except Fail as problem:
            return {**row, "status": "unknown", "note": str(problem)}
        return {"raw": raw, "name": name, "source": source, "row": row, "troubles": troubles, "paper": paper, "route": route, "lines": lines}

    def report(raw, name, source, row, troubles, paper, route, lines):
        if lines is None:
            return {**row, "status": "PDF file", "route": route, "file": paper["pdf"],
                    "note": "read the PDF itself, or install pdftotext (poppler) for text"}
        if doi := paper.get("doi"):
            row["link"] = library.replace("{doi}", doi) if "{doi}" in library else library + "https://doi.org/" + doi
        web = lines and paper.get("web")
        route = "web page" if web else route
        row.update(route=route or "", status="web page" if web else "full text" if lines else "abstract only" if paper.get("abstract") else "nothing")
        words = sum(len(line.split()) for line in lines)
        if web:
            row["note"] = "look whether the whole text is there, or only a summary"
        elif lines and words < 300:
            row["note"] = "very little text: probably a scan or a cover page"
        places = list(dict.fromkeys(f"https://{'doi.org/' * found.startswith('10.')}{found}" for found in DATA.findall("\n".join(lines))))
        row["data"] = " ".join(places[:10]) + f" and {len(places) - 10} more" * (len(places) > 10)
        if lines and paper.get("text_note"):
            row["note"] = "; ".join(filter(None, [row["note"], paper["text_note"]]))
        if lines and paper.get("other_version") and route == "PMC":
            row["note"] = f"this is the text of {paper['other_version']}: cite that version"
        if not lines:
            earlier = paper.get("working_paper") or ""
            row["note"] = "; ".join(filter(None, [
                (scan := paper.get("scan")) and f"no readable text in {scan}, probably a scan: look at its pages, or run OCR (ocrmypdf -q --force-ocr IN.pdf OUT.pdf) and papers read OUT.pdf",
                paper.get("strange") and f"a copy was left out, neither title nor author is at its start: {paper['strange']}",
                paper.get("by_hand") and f"no program can read an open copy, open it by hand: {paper['by_hand']}",
                earlier and ("an earlier version, often free: https://doi.org/" if earlier.startswith("10.2139/")  # SSRN refuses programs
                             else "an earlier version: papers read ") + earlier])) or (
                    "no open copy known: search the web for the title with pdf" if paper.get("title") else "no index asked knows it: see whether papers check finds it")
        if not lines and troubles:
            row.update(status="unknown", note="try again later: " + "; ".join(dict.fromkeys(troubles)))
        if not lines and paper.get("abstract"):
            lines = ["## Abstract", paper["abstract"]]
        if lines:
            head = [f"# {untagged(paper.get('title')) or Path(raw).stem}",
                    f"{source} | {route or 'abstract only'} | {datetime.date.today()}"]
            text = head + lines
            file = folder / f"{name}.txt"
            with openalex.whole_file(file) as stream:
                stream.write("\n".join(text) + "\n")
            row.update(file=str(file), words=words or len(paper["abstract"].split()), sections="; ".join(
                f"{at} {line.lstrip('# ')[:60]}" for at, line in enumerate(text, 1) if line.startswith("## ")))
        return row

    with ThreadPoolExecutor(8) as workers:
        found = list(workers.map(get, ids))
    pending = [one for one in found if "lines" in one]
    add_s2_texts(run, pending, folder)
    if secret("core"):  # without a key it refuses nearly always
        add_core_texts(run, pending)
    add_working_papers(run, pending)
    add_given_pages(run, pending, folder)
    rows = [report(**one) if "lines" in one else one for one in found]
    openalex.write(run, args, rows)
    if failed := [row["input"] for row in rows if row["status"] not in ("full text", "web page", "PDF file")]:
        run.warn(f"no full text for {len(failed)} of {len(rows)}: {' '.join(failed)}")


# ---------------------------------------------------------------- quotes

def essence(text):
    """Text without spaces, case and punctuation, but with the signs that change a number."""
    text = unicodedata.normalize("NFKC", text).lower().replace("\u00ad", "")
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", text)
    text = re.sub(r"(?<!\d)[.,]|[.,](?!\d)", "", text)
    text = re.sub(r"(?<=[^\W\d_])-|-(?!\d)", "", text)  # keeps -0.3 and 5-2
    return re.sub(r"[^\w.,<>=%-]|_", "", text)


def figures(text, continental=False):
    """The numbers written in digits. A name such as COVID-19 or CO2 holds none, and 2-5 is a range."""
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", text))
    text = re.sub(r"((?:\[|\bF\d? ?\()\d+)[, ](?=\d+[\])])", r"\1; ", text)  # [3,5] and F(1,24) hold two numbers
    if continental:  # 191 000 is 191000 and 8,5 is 8.5, but 12,345 stays English and 8,5,3 a list
        text = re.sub(r"(?<![\w.,])[1-9]\d{0,2}(?:[ '\u2019]\d{3})+(?!\d)", lambda match: re.sub(r"\D", "", match[0]), text)
        text = re.sub(r"(?<![\w.,])(0?|\d+(?!,\d{3}(?!\d))),(?=\d+(?![.,]?\d))", r"\1.", text)
    found = re.findall(r"(?<![^\W\d_])(?<![^\W\d_]-)(?<![\d.])((?:(?<![\d%])-)?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:[eE][+-]?\d+)?)(?!\d)", text)
    return {float(number.replace(",", "")): number for number in found if re.match(r"-?\.?\d", number)}


MINUS = re.compile(r"(?<![\d%)\]\s])(\s*)\u2212\s+(?=\.?\d)")  # PDF texts print "\u2212 0.11"; behind a number it is a minus between two


ONES = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def in_words(text):
    """The numbers from two to ninety-nine that a text writes as words, as a sentence does at its start. "One" is mostly no number."""
    gap, ones = r"[-\u2010\u2011\s]+", "|".join(ONES[:9])
    found = re.findall(
        rf"(?<!hundred )(?<!hundred and )(?<!thousand )(?<!thousand and )\b(?:({'|'.join(TENS)})(?:{gap}({ones})|(?!{gap}(?:{ones})\b))|({'|'.join(ONES[1:])}))\b"
        rf"(?!{gap}(?:hundred|thousand|million|billion|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)\b)", text.replace("\u00ad", "").lower())
    return {(TENS.index(ten) * 10 + 20 if ten else 0) + (ONES.index(one or small) + 1 if one or small else 0) for ten, one, small in found}


def nearest(quote, text, starts, lines):
    """(line, passage) of the text where the longest part of a quote stands, or None when that is no more than a few words."""
    quoted, size, at = essence(quote), 14, None
    for start in range(len(quoted)):
        while start + size < len(quoted) and (place := text.find(quoted[start:start + size + 1])) >= 0:
            size, at = size + 1, max(place - start, 0)  # where the quote would begin
    if at is None:
        return None
    line = bisect.bisect_right(starts, at)
    passage = " ".join(part for part in lines[line - 1:line + 9] if not PAGE.fullmatch(part))
    spot = re.search(r"[\W_]*".join(map(re.escape, text[at:at + 14])), passage, re.I)
    return line, passage[max(spot.start() - 30, 0) if spot else 0:][:len(quote) + 150].strip()


LEFT_OUT = 5_000  # letters that the ellipses of one quote may skip: one to two pages


def place_of(parts, text):
    """Where a quote begins, or -1. Its parts follow each other; the earliest next one leaves most room for the rest."""
    most, start = sum(map(len, parts)) + LEFT_OUT, text.find(parts[0]) if parts else -1
    while start >= 0:
        at = start
        for part in parts:
            at = text.find(part, at, start + most)
            if at < 0:
                break
            at += len(part)
        else:
            return start
        start = text.find(parts[0], start + 1)
    return -1


def quotes(run, args):
    texts, bad = {}, 0
    folder = Path(args.table).parent
    entries = table(args.table, "file", "quote")
    if not entries:
        raise Fail(f"{args.table} has no rows")
    rows = []
    for number, entry in enumerate(entries, 1):
        name, quote = entry["file"] or "", entry["quote"] or ""
        if name not in texts:
            path = next((path for path in (Path(name), folder / name) if path.is_file()), None)
            lines = text_of(path).splitlines() if path else []
            starts, pages, heads, text = [], [""], [""], ""  # one string, because a sentence can run over the end of a line or a page
            for line in lines:
                starts.append(len(text))
                turn = PAGE.fullmatch(line)
                pages.append(turn[1] if turn else pages[-1])
                heads.append(line.lstrip("# ") if line.startswith(("## ", "### ")) else heads[-1])
                text += "" if turn else essence(line)
            texts[name] = path, starts, pages, heads, text, lines
        path, starts, pages, heads, text, lines = texts[name]
        first = place_of(list(filter(None, map(essence, re.split(r"\[?(?:\.\s?\.\s?\.|\u2026)\]?", quote)))), text)
        if any(entry.get(None) or ()):
            verdict = "more cells than columns: put quotation marks around a text with a comma"
        elif not path:
            verdict = "no such file"
        elif len(re.findall(r"[\u3040-\u9fff]|\S+", quote)) < 4:
            verdict = "too short"
        else:
            verdict = "found" if first >= 0 else "missing"
        there = {*in_words(quote)}
        for signed in (quote, MINUS.sub(r"\1-", quote)):
            # a PDF can give 11, 600; but 100, 200 and 300 is a list
            for form in (signed, re.sub(r"\d(?:, \d{3}\b)+(?!, \d{3}\b|,? (?:and|or|&) \d{3}\b(?!, \d{3}\b))", lambda match: match[0].replace(" ", ""), signed)):
                there |= {*figures(form), *figures(form, True)}
        claim = re.sub(r"(?<![\d.,])\d+\([a-zA-Z]\)", "", entry.get("claim") or "")  # 401(k) is a name
        other = min(([number for value, number in figures(claim, way).items() if value not in there] for way in (True, False)), key=len)
        if verdict == "found" and other:
            verdict = f"number not in quote: {' '.join(other)}"
        bad += verdict != "found"
        line = bisect.bisect_right(starts, first) if first >= 0 else 0
        near = nearest(quote, text, starts, lines) if verdict == "missing" else None
        rows.append({"row": number, "verdict": verdict, "file": name, "page": pages[line], "section": heads[line], "line": line or "", "quote": quote[:80],
                     "nearest": f"{f'page {pages[near[0]]}, ' if pages[near[0]] else ''}line {near[0]}: {near[1]}" if near else ""})
    openalex.write(run, args, rows)
    if bad:
        raise Look(f"{bad} of {len(rows)} quotes are not in their file or lack a number of the claim; correct them or drop the claim")


# ---------------------------------------------------------------- check and cite

# The letters that TeX writes as a command, except \i and \j, which can stand under an accent
TEX_LETTERS = {"o": "\u00f8", "O": "\u00d8", "l": "\u0142", "L": "\u0141", "ss": "\u00df", "ae": "\u00e6", "AE": "\u00c6", "oe": "\u0153", "OE": "\u0152",
               "aa": "\u00e5", "AA": "\u00c5", "dj": "\u0111", "DJ": "\u0110", "dh": "\u00f0", "DH": "\u00d0", "th": "\u00fe", "TH": "\u00de",
               "textless": "<", "textgreater": ">", "textquoteleft": "\u2018", "textquoteright": "\u2019", "textquotedblleft": "\u201c",
               "textquotedblright": "\u201d", "textendash": "\u2013", "textemdash": "\u2014"}
# Mathematics, which stays; then a change of font, or a command before its argument
TEX_WORDS = r"(?<!\\)\$[^$]*\$|\\\(.*?\\\)|\\(?:em|it|bf|sc|rm|sl|tt|sf|itshape|bfseries|scshape|upshape|normalfont|protect)(?![a-zA-Z])\s*|\\[a-zA-Z]+(?=\{(?!\}))"


# The key, and the comma after it, can be missing. A "(" opens an entry only before "key, name =": "@NASA (2019, May 3)" is text.
NO_ENTRIES = ("string", "comment", "preamble")
ENTRY = re.compile(r"""@(\w+)\s*(?:\{(?:\s*([^,{}="]*?)\s*(?:,|(?=\n)))?|(\()\s*([^,(){}="]*?)\s*,(?=\s*[\w-]+\s*=))""")


Entry = collections.namedtuple("Entry", "kind key at after start end fields")  # text[at:after] is the key, text[start:end] the entry; end is 0 when it is not closed
GAP = r"(?:[\s,]|%.*\n)*"  # between two fields
BRACES = "[{}]"


def scan(text):
    """The entries of a BibTeX file with their places. A field is (name, start, end, value); the value still has its TeX."""
    def read(at, braces):
        """The value that starts here, and the place after it. Its parts are joined by #."""
        parts = []
        while True:
            if text[at:at + 1] in ("{", '"'):
                begin, quoted, depth = at, text[at] == '"', 0
                for sign in re.compile(braces + '|"' if quoted else braces).finditer(text, at + quoted):
                    depth += {"{": 1, "}": -1}.get(sign[0], 0)
                    at = sign.end()
                    if not depth and (sign[0] == '"' or not quoted):
                        break
                else:
                    at = len(text) + 1  # never closed
                parts.append(text[begin + 1:at - 1])
            else:
                plain_value = bare.match(text, at)
                at = plain_value.end()
                parts.append(names.get(plain_value[0].strip().lower(), plain_value[0]))
            more = re.compile(r"\s*#\s*").match(text, at)
            if not more:
                return "".join(parts), at
            at = more.end()

    names = {}  # those that @string defines
    for start in ENTRY.finditer(text):
        kind, group, close = start[1].lower(), *((4, ")") if start[3] else (2, "}"))
        bare = re.compile(rf"(?:(?!\n\s*@)[^,}}#{close}])*")  # an entry that is not closed takes nothing from the next
        fields, end = [], 0
        if kind in ("comment", "preamble"):
            end = start.end() if start[3] else read(text.index("{", start.start()), BRACES)[1]
        else:
            # BibTeX counts \{ as a brace. Where that does not work, a second reading leaves it out; the entry still counts as not closed
            for braces in (BRACES, r"(?<!\\)[{}]"):
                at, found = start.end(), []
                while field := re.compile(GAP + r"([\w.:+-]+)\s*=\s*").match(text, at):
                    value, at = read(field.end(), braces)
                    found.append((field[1].lower(), field.end(), at, value))
                    if kind == "string":
                        names[field[1].lower()] = value
                closed = re.compile(GAP + re.escape(close) + r"(?!\s*,\s*[\w.:+-]+\s*=)").match(text, at)
                fields = found if closed else fields or found
                if closed:
                    end = closed.end() if braces == BRACES else 0
                    break
        place = start.span(group) if start[group] is not None else (start.end(),) * 2
        yield Entry(kind, start[group] or "", *place, start.start(), end if end <= len(text) else 0, fields)


def bibtex(text):
    """[{key, field: value}] of a BibTeX file."""
    return [plain_entry(found.key, ((name, value) for name, _, _, value in found.fields)) for found in scan(text) if found.kind not in NO_ENTRIES and (found.key or found.fields)]


def plain_entry(key, fields):
    """{key, field: value} without TeX."""
    entry = {"key": key}
    for name, value in fields:
        if name in ("author", "editor"):
            value = replaced(value, r"\s+and\s+", " & ", inside=True)  # a name such as {Office on Drugs and Crime}
        value = re.sub(rf"\\({'|'.join(TEX_LETTERS)})(?![a-zA-Z])\s*", lambda m: TEX_LETTERS[m[1]], value)
        value = re.sub(r"\\(?:[`'^\"~=.]|[uvHcdbrk](?![a-zA-Z]))\s*\{?\\?([a-zA-Z])\}?", r"\1", value)
        value = re.sub(r"\\([ij])(?![a-zA-Z])\s*", r"\1", value)
        value = re.sub(TEX_WORDS, lambda m: m[0] if m[0].startswith(("$", "\\(")) else "", value)
        entry[name] = " ".join(re.sub(r"[{}]|\\(?=[&%$#_])", "", value).split())
    return entry


def replaced(text, pattern, new, inside):
    """`new` for each match of the pattern, only inside or only outside braces. HTML entities stay whole."""
    depth, out = 0, []
    for part in re.split(rf"((?<!\\)[{{}}]|&#?\w+;|{pattern})", text):
        depth += {"{": 1, "}": -1}.get(part, 0)
        out.append(new if re.fullmatch(pattern, part) and (depth > 0) == inside else part)
    return "".join(out)


def reference(raw):
    """One line of a reference list, or an identifier."""
    pmid = re.search(r"\bPMID:?\s*(\d+)", raw, re.I)
    ids = identify(raw) or ({"pmid": pmid[1]} if pmid else {})
    only = ids and len(re.sub(r"^\s*(?:doi|pmid|pmcid|arxiv|openalex)\b:?", "", raw, flags=re.I).split()) == 1
    return {"key": raw if only else raw[:60], **ids, **({} if only else {"raw": raw})}


def table_entry(row):
    """A row of a file that this skill, Zotero or Scopus wrote."""
    row = {name: value.strip() for name, value in row.items() if name and value}
    ids = {"pmid": row["pmid"]} if row.get("pmid", "").isdigit() else {}
    ids = next(filter(None, (identify(row.get(name, "")) for name in ("doi", "id", "input"))), ids)
    if not ids and not row.get("title"):
        return reference(" ".join(row.values()))
    return {**row, "doi": "", **ids, "key": row.get("id") or row.get("input") or "", "author": (row.get("author") or row.get("authors") or "").split("; +")[0].replace("; ", " and "),
            "year": row.get("year") or row.get("publication year") or "", "source": row.get("source") or row.get("publication title") or row.get("source title") or ""}


def read_references(args):
    entries = []
    for item in args.items:
        if item != "-" and (not os.path.exists(item) or os.path.isdir(item)):  # a pipe is no file, but can be read
            entry = reference(item)
            if os.path.isdir(item):
                raise Fail(f"{item} is a folder; name the file")
            if entry.keys() <= {"key", "raw"} and (
                    len(item.split()) < 2 or "://" not in item and re.search(r"\.(?:bib|ris|nbib|txt|csv)$", item, re.I)):
                raise Fail(f"{item}: no such file, and no identifier or reference")
            entries.append(entry)
            continue
        text = text_of(item)
        if RIS.search(text):
            read = [{**{kind: row.get(kind) or "" for kind in IDS}, "key": "", "title": row["title"], "author": row["authors"].split("; +")[0].replace("; ", " and "),
                     "year": str(row["year"] or ""), "volume": row["volume"], "pages": row["pages"], "source": row["source"]} for row in export_rows(ris(text), item)]
        elif rows := next(filter(None, (cells(text.partition("\n")[0].lower() + "\n" + text.partition("\n")[2], name) for name in ("title", "doi", "id"))), None):
            read = list(map(table_entry, rows))
        else:
            read = []
            for entry in bibtex(text):
                ids = [identify(entry.get(field, "")) for field in ("doi", "url", "eprint")]
                if entry.get("pmid"):
                    ids.append({"pmid": entry["pmid"]})
                read.append({**entry, "doi": "", **next(filter(None, ids), {})})
        for entry in read:
            entry["title"] = split_mark(untagged(entry.get("title")))[1]
            entry["key"] = entry["key"] or entry["title"][:60] or "an entry without key and title"
        entries += read or [reference(line.strip()) for line in text.splitlines() if line.strip()]
    return entries


def close(one, two):
    one, two = key(one), key(two)
    if not one or not two:
        return False
    if min(len(one), len(two)) >= 15 and (one.startswith(two) or two.startswith(one)):
        return True  # with and without the subtitle
    return difflib.SequenceMatcher(None, one, two, autojunk=False).ratio() >= 0.9


def holds(line, title):
    """Does a reference line hold this title, up to small differences in spelling?"""
    text, title = key(line), key(title)
    if title and title in text:
        return True
    if len(title) < 15:
        return False
    same = difflib.SequenceMatcher(None, text, title, autojunk=False).find_longest_match(0, len(text), 0, len(title))
    start = max(0, same.a - same.b)
    return difflib.SequenceMatcher(None, text[start:start + len(title)], title, autojunk=False).ratio() >= 0.9


def names_title(line, title):
    """The line holds the whole title, or the part before the colon and no other subtitle after it."""
    if holds(line, title):
        return True
    main = title.split(":")[0]
    if main == title or not holds(line, main):
        return False
    return not re.search(r"\W+".join(re.findall(r"\w+", main)) + r"\s*(?::|\s[-\u2013\u2014]\s)", line, re.I)


def registered(run, doi):
    """The registry record of a DOI, or None when no registry has it."""
    path, form = "/" + urllib.parse.quote(doi, safe="/"), "application/vnd.citationstyles.csl+json"
    try:
        if not doi.lower().startswith("10.48550/"):  # arXiv is at DataCite
            return fetch_json(run, "crossref", path)["message"]
    except Fail as problem:
        if not absent(problem):
            raise
    with suppress(Fail):  # the same record as from doi.org, which takes up to 9 seconds for it
        record = fetch_json(run, "datacite", path, accept=form, tries=1)
        for name in record.get("author") or []:  # most repositories send the whole name
            family, comma, given = (name.get("literal") or "").partition(", ")
            if comma and re.fullmatch(r"(?:[a-z]+ )*\S+", family):  # not "Ministry of Health, Labour and Welfare"
                name.update(family=family, given=given)
                del name["literal"]
        return record
    try:  # mEDRA and others
        return fetch_json(run, "doi", path, accept=form)
    except Fail as problem:
        if not absent(problem):
            raise
    return None


def never_registered(run, doi):
    """Does doi.org itself not know it? Some agencies, such as the Chinese one, have the DOI but give no record."""
    try:
        fetch_json(run, "doi", "/api/handles/" + urllib.parse.quote(doi, safe="/"))
    except Fail as problem:
        return absent(problem)
    return False


def registry_of(run, dois, fields):
    """{DOI: its Crossref record} when one request for all is faster; the caller asks `registered` for each DOI that is not in it."""
    dois = sorted(set(map(bare_doi, dois)))
    return {bare_doi(record["DOI"]): record for record in registered_works(
        run, dois if len(dois) > SINGLE else [], fields, "asking for one paper at a time")}


def add_dois(run, entries):
    """The DOIs of the entries that have only another identifier, in one request. An entry that stays without one is looked up alone."""
    bare = [entry for entry in entries if not entry.get("doi") and (entry.get("openalex") or entry.get("pmid"))]
    with suppress(Fail), guarded():  # the lookup of one paper has a second source, and tells what is wrong
        for n, work in cited_works(run, [{"id": entry.get("openalex") or "", **{kind: entry.get(kind) or "" for kind in IDS}} for entry in bare]).items():
            if work["doi"]:
                bare[n]["doi"] = bare_doi(work["doi"])


def asked_title(title):
    title = unicodedata.normalize("NFKC", title)  # text from a PDF can hold an accent as a character of its own
    return " ".join(re.sub(r"[^\w\s.'\u2019-]", " ", title).split())[:300]


def search_titles(run, asked, size, page=1):
    return openalex.call(run, "/works", {"filter": "display_name.search:" + "|".join(asked), "per_page": size, "page": page,
                                         "select": "doi,display_name,publication_year,authorships,type,locations,is_retracted,cited_by_count"})


def titles_ahead(run, titles):
    """Get what `titled` will ask for: a search costs the same $0.001 for one title and for many."""
    def words(text):
        return set(map(key, re.findall(r"\w+", unicodedata.normalize("NFKC", text))))

    def ask(asked):
        if len(asked) < 2:
            return  # `titled` asks for one
        try:
            answer = search_titles(run, asked, openalex.PAGE)
            if openalex.PAGE < answer["meta"]["count"] <= 3 * openalex.PAGE:  # two pages cost less than a division
                for page in range(2, math.ceil(answer["meta"]["count"] / openalex.PAGE) + 1):
                    answer["results"] += search_titles(run, asked, openalex.PAGE, page)["results"]
        except Fail as problem:
            if problem.code not in (400, 414):
                return  # `titled` meets the same problem and tells the caller
            answer = None
        works = [(work, words(work["display_name"] or "")) for work in answer["results"]] if answer else []
        # half of the words, because the search also finds other forms of a word
        fitting = {one: [work for work, has in works if 2 * len(words(one) & has) >= len(words(one))] for one in asked}
        common = max(asked, key=lambda one: len(fitting[one]))
        if answer and answer["meta"]["count"] <= 3 * openalex.PAGE:
            run.titles.update((key(one), found) for one, found in fitting.items())
        elif 2 * len(fitting[common]) > len(works):  # it pushes out the others; `titled` asks for it alone
            ask([one for one in asked if one != common])
        else:
            ask(asked[::2])
            ask(asked[1::2])

    asked = sorted({key(title): asked_title(title) for title in titles if key(title) not in run.titles and len(key(title)) >= 15}.values())  # a shorter one is in too many titles
    with openalex.pool() as workers:
        list(workers.map(ask, openalex.chunks(asked, TITLES)))


def titled(run, title):
    """What OpenAlex has under a title, in the form of registry records: one for each DOI, those of a journal first."""
    asked = asked_title(title)
    records = []
    for work in run.titles[key(asked)] if key(asked) in run.titles else search_titles(run, [asked], 10)["results"]:
        record = {"title": work["display_name"], "issued": {"date-parts": [[work["publication_year"]]]},
                  "is_retracted": work.get("is_retracted"), "citations": work.get("cited_by_count") or 0,
                  "author": [{"family": openalex.name(a, "author").split()[-1]} for a in work["authorships"] if openalex.name(a, "author")]}
        kinds = {}
        for place in sorted(work.get("locations") or [], key=lambda place: (place.get("source") or {}).get("type") not in ("journal", "conference")):
            kind = {"journal": "journal-article", "conference": "proceedings-article", "repository": "posted-content"}.get((place.get("source") or {}).get("type"))
            if doi := identify(place.get("landing_page_url") or "").get("doi"):
                kinds.setdefault(doi, (work["type"] if work["type"] in ("dataset", *CONTAINERS) else kind or work["type"], openalex.name(place, "source") or ""))
        kinds = kinds or {bare_doi(work["doi"]): (work["type"], "")}
        records += [{**record, "DOI": doi, "type": kind, "container-title": source} for doi, (kind, source) in kinds.items()]
    return records


def book_or_journal(record):
    """Crossref names the series first and the book last."""
    within = record.get("container-title")
    return untagged(first(within[::-1] if isinstance(within, list) else within))


def first(value):
    return (value[0] if value else "") if isinstance(value, list) else value or ""


def first_number(value):
    """The first number of a volume or a page range: 67 of S67-81."""
    found = re.search(r"\d+", str(value or ""))
    return int(found[0]) if found else None


# Publishers and indexes write it before or after the title
MARK = re.compile(r"^(?:\[\s*(?:retracted|withdrawn)\s*\]|(?:notice of retraction|(?:retracted|withdrawn)(?:\s+(?:article|paper|chapter))?)\s*:)\s*(?=\S)"
                  r"|\s*\((?:retracted|withdrawn)\s+(?:article|paper|chapter)\b[^()]*\)$", re.I)


def split_mark(title):
    """("RETRACTED ARTICLE:", the title without it)"""
    found = MARK.search(title)
    return (found[0].strip(), MARK.sub("", title, count=1)) if found else ("", title)


def persons(record, role="author"):
    return [name for name in record.get(role) or [] if "&NA;" not in (name.get("name"), name.get("family"))]  # what some journals send for "no author"


def year_in(date):
    """The year of a date of Crossref, which can be empty at each level."""
    return (((date or {}).get("date-parts") or [[]])[0] or [None])[0]


def held_on(record):
    """The year of the meeting. Crossref has no other date for some proceedings, such as those of the ASEE."""
    return year_in((record.get("event") or {}).get("start"))


def facts(record):
    names = [author.get("family") or author.get("literal") or author.get("name") or "" for author in persons(record)]
    years = {year_in(record.get(field))
             for field in ("issued", "published", "published-print", "published-online", "approved")} - {None} or {held_on(record)}  # approved: for a thesis
    main, extra = untagged(first(record.get("title"))), untagged(first(record.get("subtitle")))
    full = re.sub(r"(?:\s+|(?<=[a-z]{3}))[*\u2020\u2021]+$", "", main)  # of a footnote
    full = f"{full}: {extra}" if extra and key(extra) not in key(full) else full
    mark, title = split_mark(full)
    if extra and ":" in (short := split_mark(main)[1]):
        title = short  # nobody cites a third level
    within = record.get("container-title")
    return {"title": title, "mark": mark, "full": full, "names": names,
            "years": sorted(int(year) for year in years if year), "volume": first_number(record.get("volume")),
            "versions": record.get("type") in ("dataset", "software", "database")  # the manuals of R are a database
            and not (record.get("DOI") or "").startswith("10.1037/"),  # PsycEXTRA files papers as data
            "pages": {first_number(record.get(field)) for field in ("page", "article-number")} - {None},
            "page": " or ".join(filter(None, (record.get(field) for field in ("page", "article-number")))),
            "journals": [untagged(name) for name in (within if isinstance(within, list) else [within]) if name]}


# Groups: a bare ":" or ",", which can also stand before years; start; end. Not the days of a month (English or German).
PAGES = re.compile(r"(?:\d\)?\s*:|\d\),|\bpp?\b\.?|\bpages?\b|([:,]))\s*[A-Za-z]?(\d+)\s*[-\u2010-\u2015]+\s*[A-Za-z]?(\d+)\b(?!\s+(?:Jan(?:uary?)?|Feb(?:ruary?)?"
                   r"|Mar(?:ch)?|M\u00e4rz?|Apr(?:il)?|Ma[iy]|Jun[ei]?|Jul[iy]?|Aug(?:ust)?|Sept?(?:ember)?|O[ck]t(?:ober)?|Nov(?:ember)?|De[cz](?:ember)?)\b)")


NO_PAGES = rf"\S*{DOI}|https?://\S+|IS[SB]N\D*(?:1[03]\D+)?[\dXx-]+|\d+(?:[-\u2010-\u2015]\d+){{2,}}"  # the last one is a date


def wrong_year(years, known):
    """The registry has the year of the first release of a program; a citation has that of the version."""
    return bool(known["years"]) and years.isdisjoint(known["years"]) and not (known["versions"] and max(years) > known["years"][0])


def wrong_page(page, known):
    """1 is the page of a paper that is online first, or of an article with a number."""
    return bool(page and known["pages"]) and page not in known["pages"] and 1 not in {page, *known["pages"]}


def placed(entry, known):
    """How much of the place in the record the reference names: 2 for its volume and its first page."""
    given = {int(number) for number in re.findall(r"\d+", entry.get("raw") or f"{entry.get('volume')} {entry.get('pages')}")}
    return (known["volume"] in given) + bool(known["pages"] & given)


def title_only(entry, title):
    """Is the line nothing but this title, perhaps with a year, an address or a DOI behind it?"""
    line = re.sub(rf"https?://\S+|(?:\b(?:dx\.)?doi(?:\.org/|:?\s*))?{DOI}", "", entry.get("raw") or "", flags=re.I)
    return any(key(part) in (key(title), key(title.split(":")[0])) for part in (line, re.sub(r"\b(?:1[6-9]|20)\d\d\W*$", "", line)) if key(part))


def same_journal(given, name):
    """Also "J. Econ. Behav. Organ.", "PNAS", "British Medical Journal" for BMJ, and a name with more words than the other."""
    def words(text):
        text = unicodedata.normalize("NFKD", re.sub(r"\(.*?\)|\[.*?\]|[\u2010-\u2015]", " ", text)).encode("ascii", "ignore").decode().lower()
        return [word for word in re.findall(r"[a-z0-9]+", text) if word not in ("the", "of", "and", "for", "in", "on", "a", "an", "to", "u", "s", "usa", "lond", "london")]

    def spells(short, letters):
        left = iter(letters)
        return short[0] == letters[0] and all(letter in left for letter in short)

    def within(some, others):
        left = iter(others)
        return all(any(spells(word, other) for other in left) for word in some) or len(some) == 1 and spells(some[0], "".join(others))

    one, two = words(given), words(name)
    return not one or not two or within(one, two) or within(two, one)


def compare(entry, known):
    """What the reference says differently from the registry."""
    wrong = []
    if key(entry.get("raw")):
        rest = re.sub(r"https?://\S+|\b\d{4}\.\d{4,5}(?:v\d+)?\b|" + re.escape(entry.get("doi") or "\0"), " ", entry["raw"], flags=re.I)  # an address, an arXiv number or a DOI can hold a year or a name
        if key(known["title"]) and not names_title(rest, known["title"]) and not close(rest, known["title"]):
            wrong.append("title")
        years = {int(year) for year in re.findall(r"\b((?:1[6-9]|20)\d\d)[a-z]?\b", rest)}
        if years and wrong_year(years, known):
            wrong.append("year")
        if known["names"] and len(rest.split()) > 3 and not title_only(entry, known["title"]) and not has_author(rest, known["names"][0]):
            wrong.append("first author")
        line = re.sub(NO_PAGES, " ", entry["raw"])
        titled = {found[1:] for found in PAGES.findall(f": {known['title']}")}
        starts = [int(start) for bare, start, end in PAGES.findall(line) if (start, end) not in titled and not (bare and 1500 < int(start) < 2100)]
        if starts and all(wrong_page(start, known) for start in starts) and known["pages"].isdisjoint(map(int, re.findall(r"\d+", line))):
            wrong.append(f"page: registry has {known['page']}")
        return wrong
    if entry.get("title") and not close(entry["title"], known["title"]) and key(entry["title"]) != key(known["title"].split(":")[0]):  # the main title alone, however short
        wrong.append("title")
    if (year := re.search(r"\d{4}", entry.get("year") or entry.get("date") or "")) and wrong_year({int(year[0])}, known):
        wrong.append("year")
    if entry.get("author") and known["names"]:
        author = re.split(r"\s+and\s+", entry["author"])[0]
        if not has_author(author, known["names"][0]):
            wrong.append("first author")
    volume = first_number(entry.get("volume"))
    if volume and known["volume"] and volume != known["volume"] and not {volume, known["volume"]} & set(known["years"]):  # some count by year
        wrong.append(f"volume: registry has {known['volume']}")
    if wrong_page(first_number(entry.get("pages")), known):
        wrong.append(f"page: registry has {known['page']}")
    return wrong


CONTAINERS = {"proceedings", "proceedings-series", "journal", "journal-volume", "journal-issue", "book-series", "book-set",
              "report-series", "component", "paratext"}  # the last one is a type of OpenAlex


def is_cited(line, record):
    """Is this record the paper that the line cites, and not the volume that the paper is said to be in?"""
    title = facts(record)["title"]
    main = title.split(":")[0]
    matched = title if holds(line, title) else main  # a few letters alone are in many lines
    if record.get("type") in CONTAINERS or not names_title(line, title):
        return False
    if len(key(matched)) < 15:
        return is_short_title(line, matched, facts(record))
    before = re.split(r"\W+".join(re.findall(r"\w+", main)), line, maxsplit=1, flags=re.I)[0]
    return bool(record.get("author")) or before == line or not re.search(r"\bIn\b:?\s|\b[a-z]+\s+$", before)  # "x" inside "The economics of x"


def is_short_title(line, title, known):
    """A title such as "Bowling alone" counts behind the authors and the year only, and with the name and a year of the record, or its volume, page and year."""
    found = re.search(r"(?:^|[.?!)\"\u201c:]\s*)(" + r"\W+".join(re.findall(r"\w+", title)) + r")\s*(?:[.,?!\"\u201d:;(]|$)", line, re.I)
    if not found or len(key(title)) < 5 or not any(str(year) in line for year in known["years"]):
        return False
    if placed({"raw": line}, known) == 2:
        return True  # also with a wrong author
    name = first(known["names"])
    if not key(name) or not has_name(line[:found.start(1)], name):
        return False
    before = [part for part in sentences(line[:found.start(1)]) if re.search(r"[^\W\d_]{3}", part)]
    return all(has_name(part, name) or initials(part) for part in before) and not compare({"raw": line}, known)


def sentences(text):
    return [" ".join(part.split()).rstrip(".") for part in re.split(r"[.?!]\s|[\"\u201c\u201d]|\(\d{4}[a-z]?\)|https?://\S+", text) if part.strip(" .,:;")]


def initials(part):
    """Is it a list of people?"""
    return 3 * len(re.findall(r"\b[A-Z]{1,2}\b", part)) >= len(re.findall(r"\w+", part))


NTH = r"(?:\d+(?:st|nd|rd|th)|rev|new|second|third|fourth|fifth|sixth)"
EDITION = rf"\s*\({NTH}[^()]*\bed(?:s|n|ition)?\b[^()]*\)|,\s*{NTH}(?:ised|\.)?\s(?:[\w.]+\s)?ed(?:n|ition)?\b"


def title_parts(entry):
    """What can be the title in a reference: its field, or the two likeliest parts of the line."""
    if entry.get("title"):
        return [re.sub(EDITION, "", entry["title"], flags=re.I)]

    def journal(part):
        return len(re.findall(r"\d+", part)) > 2  # volume and pages

    raw = re.sub(EDITION, "", entry.get("raw") or "", flags=re.I)
    after = sentences("".join(re.split(r"\(\d{4}[a-z]?\)[.,:]?\s", raw, maxsplit=1)[1:]))  # mostly the title comes next
    title = after[:1] + list(itertools.takewhile(lambda part: not journal(part), after[1:]))
    likely = [part for part in (" ".join(title), *title[:1]) if len(key(part)) >= (8 if " " in part else 15) and not (journal(part) and len(part.split()) < 8)]
    if not after:  # no year behind the author: the first part that is no name
        likely = [part for part in [part for part in sentences(raw)[1:] if " " in part and not initials(part)][:1] if not journal(part)]
    longest = sorted((part for part in sentences(raw) if len(part.split()) > 3 and not ("," in part and initials(part))), key=len, reverse=True)
    return list(dict.fromkeys(likely + [part for part in longest if not journal(part)]))[:2 if after else 3] or longest[:1]


def fits(entry, record):
    """Is this the paper that the reference names?"""
    return close(entry["title"], facts(record)["title"]) if entry.get("title") else is_cited(entry.get("raw") or "", record)


def found_by_title(run, entry, parts):
    """The OpenAlex record that the reference names, if possible one without a difference."""
    near = None
    for part in parts:
        for record in sorted(titled(run, part), key=lambda record: (
                key(entry["raw"]) != key(record["title"]), -record["citations"]) if title_only(entry, record["title"]) else (2, 0)):
            if record["author"] and fits(entry, record):  # a volume has no author there
                if not compare(entry, facts(record)):
                    return record
                near = near or record
        if near:
            break
    return near


def in_journal(entry):
    """Does the reference name a place in a journal?"""
    return bool(entry.get("volume") or entry.get("journal") or entry.get("journaltitle") or PAGES.search(re.sub(NO_PAGES, " ", entry.get("raw") or "")))


def book(run, entry):
    """The record of a book with this title and author in Open Library, which knows the years of its editions; the nearest when it has several."""
    if entry.get("author"):
        author = surname(given_first(re.split(r"\s+and\s+", entry["author"])[0]))
    else:
        author = (re.match(r"[^\W\d_][^,(.&]+?(?=,|\s[A-Z]{1,3}[.,])", entry.get("raw") or "") or [""])[0]
    cited, found = re.search(r"\b(?:1[5-9]|20)\d\d\b", entry.get("year") or entry.get("date") or entry.get("raw") or ""), []
    for part in title_parts(entry) if author else ():
        main, _, more = map(str.strip, part.partition(":"))
        asked = {"title": main, "author": author, "fields": "title,subtitle,author_name,first_publish_year,publish_year", "limit": 20}
        for one in fetch_json(run, "openlibrary", "", asked, needs="docs")["docs"]:
            names, title = one.get("author_name") or [], ": ".join(filter(None, [one["title"], one.get("subtitle")]))
            if key(title.split(":")[0]) == key(main) and has_name(" ".join(names[:1]), author):
                year = int(cited[0]) if cited and int(cited[0]) in (one.get("publish_year") or []) else one.get("first_publish_year")
                found.append({"title": title if ":" in title or not more else part, "type": "book", "issued": {"date-parts": [[year]]},
                              "author": [{"family": given_first(name).split()[-1]} for name in names if name.strip()], "main_only": bool(more) and ":" not in title})
        if found:
            break
    return min(found, key=lambda record: (len(compare(entry, facts(record))), record["main_only"]), default=None)


def find_reference(run, entry, lookup):
    """The record of a reference without a usable DOI, or None. Raises when an index did not answer and none matched."""
    found = problem = other = None
    try:
        found = find_paper(run, entry, lookup)
    except Fail as failure:
        problem = failure
    wrong = compare(entry, facts(found)) if found else ["paper"]
    if wrong and not in_journal(entry) and not any(entry.get(name) for name in ("institution", "school", "booktitle")):
        try:  # a book: the indexes of papers have its reviews, and few of its editions
            other = book(run, entry)
        except Fail as failure:
            problem = problem or failure
            if found:
                run.warn(f"Open Library did not answer, so a review can stand for the book: {(entry.get('raw') or entry.get('title'))[:80]}")
        left = compare(entry, facts(other)) if other else wrong
        if other and (not left or not problem and (not found or len(left) < len(wrong))):
            if not facts(other)["years"]:
                run.warn(f"year not checked, Open Library has none: {other['title']}")
            return other
    if problem and not found:
        raise problem
    return found


def found_in_s2(run, entry):
    """(the record that the reference names or None, a similar title)."""
    other = ""
    for part in title_parts(entry):
        if paper := s2_match(run, part, S2_FIELDS):
            row = s2_row(paper)
            record = {"title": row["title"], "issued": {"date-parts": [[row["year"]]]}, "DOI": row.get("doi", ""), "type": "",
                      "author": [{"family": name.split()[-1]} for author in paper.get("authors") or [] if (name := author.get("name") or "").strip()]}
            if fits(entry, record):
                return record, ""
            other = row["title"]
    return None, other


def find_paper(run, entry, lookup):
    """The record in OpenAlex or Crossref; Semantic Scholar stands in for a silent OpenAlex."""
    text = entry.get("raw") or " ".join(filter(None, [entry.get("title"), entry.get("author"), entry.get("year")]))
    if not text:
        return None
    near = problem = None
    # Crossref takes 1 to 9 seconds for a line, OpenAlex half a second for a title: Crossref gets what is left.
    try:
        if near := found_by_title(run, entry, title_parts(entry)):
            record = near["DOI"] and lookup(near["DOI"]) or near  # the registry knows a retraction, and often a second year
            if near["DOI"] and not (compare(entry, facts(near)) and compare(entry, facts(record))):
                return record
    except Fail as failure:
        problem = Fail(f"Crossref does not have it, and the second index did not answer: {failure}")
    try:
        answer = fetch_json(run, "crossref", "", {"query.bibliographic": text[:500], "rows": 20})
    except Fail:
        if near and not near["DOI"] and not compare(entry, facts(near)):  # with a DOI, the registry may know a retraction
            return near
        raise
    fitting = sorted((record for record in answer["message"]["items"][:5] if fits(entry, record)),  # further down stand similar titles of other works
                     key=lambda record: (len(compare(entry, facts(record))), -placed(entry, facts(record)), -(record.get("is-referenced-by-count") or 0)))  # not a reprint or a comment
    silent = "Semantic Scholar did not answer either"
    if problem and not near and not (fitting and not compare(entry, facts(fitting[0]))) and silent not in run.warnings:  # a minute of trying is enough
        try:
            near, similar = found_in_s2(run, entry)
            problem = Fail(f"Crossref does not have it, OpenAlex did not answer, Semantic Scholar has only a similar title: {similar}") if similar else None
            run.warn("OpenAlex did not answer, so Semantic Scholar was asked: it holds fewer books and reports. Check `not found` again later")
        except Fail:
            run.warn(silent)
    if fitting and not (near and len(compare(entry, facts(near))) < len(compare(entry, facts(fitting[0])))):
        return fitting[0]
    if near:
        return near["DOI"] and lookup(near["DOI"]) or near
    if problem:
        raise problem
    entry["nearest"] = nearest_work(text, answer["message"]["items"])
    return None


def nearest_work(text, records):
    """For a note such as "Kahneman Tversky prospect theory 1979": the record that holds most of its words, in words. The note must name its first author; of equal records the most cited."""
    words = {key(word) for word in re.findall(r"\w{3,}", text)} - {"the", "and", "for"}

    def share(known):
        held = key(" ".join(map(str, [known["full"], *known["names"], *known["years"], *known["journals"]])))
        return sum(word in held for word in words) / max(len(words), 1)

    near = [(share(known), record.get("is-referenced-by-count") or 0, f"{known['full']} ({first(known['names'])}, {' or '.join(map(str, known['years']))}) {bare_doi(record['DOI'])}")
            for record in records for known in [facts(record)] if known["names"] and has_name(text, known["names"][0])]
    return max((one for one in near if one[0] >= 0.7), default=("",))[-1]


def notices(record):
    """Retractions, corrections and concerns about the paper; `update-to` says that the DOI is itself a notice."""
    out = [f"{update['type'].replace('_', ' ')} {date_of(update)} {update.get('DOI', '')}".strip()
           for update in record.get("updated-by") or [] if "version" not in update.get("type", "version")]
    out += [f"IS A NOTICE: {update.get('type', 'update')} of {update.get('DOI')}"
            for update in record.get("update-to") or [] if "version" not in update.get("type", "version")]
    return list(dict.fromkeys(out))


def date_of(update):
    parts = (update.get("updated") or {}).get("date-parts") or [[]]
    return "-".join(f"{part:02}" for part in parts[0] if part)


SERIES = re.compile(r"\b(?:working|discussion) (?:papers?|series)\b", re.I)


def is_working_paper(record):
    doi = bare_doi(record.get("DOI"))
    series = untagged(first(record.get("container-title")))  # the World Bank registers them as books, the IMF as articles
    return (bool(SERIES.search(series)) or record.get("type") in ("posted-content", "report", "report-component") or doi.startswith("10.2139/")  # SSRN, as journal articles
            or "arxiv" in identify(doi))


def namesake(run, record, wanted):
    """The DOI of a `wanted` record with the title and the first author of this one. No registry links most of them."""
    known = facts(record)
    title, names = known["title"], [key(name) for name in known["names"]]
    if len(key(title)) < 15 or not names or not names[0]:
        return ""

    def same(other):
        two, people = other["title"], [key(name) for name in other["names"]]
        if key(two) == key(title):
            return names[0] in people
        main = min(title, two, key=len)  # only one has a subtitle
        return len(key(main)) >= 15 and key(max(title, two, key=len).split(":")[0]) == key(main) and sorted(names) == sorted(people)

    main = title.split(":")[0]
    for asked in dict.fromkeys([title, main if len(main.split()) > 3 else title]):  # often only the working paper has a subtitle
        try:  # it found 21 of 40 in 2 seconds, Crossref 17 in 250
            found = titled(run, asked)
        except Fail:
            if asked != title:
                break
            found = fetch_json(run, "crossref", "", {"query.title": asked[:300], "query.author": known["names"][0], "rows": 10,
                                                     "select": "DOI,type,title,subtitle,author,issued,published,container-title"})["message"]["items"]
        for one in sorted(found, key=lambda one: bare_doi(one["DOI"]).startswith("10.2139/")):  # SSRN last: it refuses programs
            if wanted(one) and same(facts(one)) and bare_doi(one["DOI"]) != bare_doi(record.get("DOI")):
                return bare_doi(one["DOI"])
    return ""


def article_of(run, record):
    year = min(facts(record)["years"], default=0)
    return namesake(run, record, lambda one: one.get("type") in ("journal-article", "proceedings-article") and not is_working_paper(one)
                    and max(facts(one)["years"], default=0) >= year - 1)


def replications(run, dois):
    """{DOI: its known replications and reproductions} from FLoRA, which gets only the start of a hash of each DOI."""
    prefixes = sorted({hashlib.md5(doi.encode(), usedforsecurity=False).hexdigest()[:3] for doi in dois})
    found = {}
    for batch in openalex.chunks(prefixes, PREFIXES):
        answer = fetch_json(run, "flora", body={"prefixes": batch}, needs="results")
        for paper in (paper for papers in answer["results"].values() for paper in papers):
            if (doi := bare_doi(paper["doi"])) in dois:
                studies = (paper["record"].get("replications") or []) + (paper["record"].get("reproductions") or [])
                found[doi] = "; ".join(f"{study['type']} {study.get('year') or ''}".strip() + f" of a study in it: {study.get('outcome') or 'no result given'}, "
                                       f"{study.get('doi') or study.get('url') or 'no address'}" for study in studies)
    return found


def data_of(run, records):
    """{DOI: the DOI or address of a public data set or program that carries the title of the paper and shares an author}."""
    def package(doi, results):
        known, dois, links = facts(records[doi]), [], []
        for one in results:
            people = {key(author.get("surname")) for author in one.get("authors") or []} - {""}
            if key(known["title"]) in key(one.get("mainTitle")) and people & {key(name) for name in known["names"]}:
                dois += [bare_doi(number["value"]) for number in one.get("pids") or [] if number["scheme"] == "doi" and not number["value"].startswith("10.1037/")]  # PsycEXTRA
                if doi in dois:
                    return ""  # the paper is itself a data set
                links += [link for copy in one.get("instances") or [] for link in copy.get("urls") or []]
        return min(dois, key=lambda one: (len(one), one), default="") or next(iter(links), "")  # a file in the package has a longer DOI

    def ask(group):
        try:
            answer = fetch_json(run, "openaire", "", [("type", "dataset"), ("type", "software"), ("mainTitle", " OR ".join(f"({titles[doi]})" for doi in group)), ("pageSize", 50)])
            alone = answer["header"]["numFound"] > 50  # one title can push out the others
        except Fail as problem:
            alone = problem.code in (400, 414)
            if not alone or len(group) < 2:
                run.warn(f"data and code not checked: {problem}")
                return {}
        if alone and len(group) > 1:
            return {doi: data for one in group for doi, data in ask([one]).items()}
        return {doi: package(doi, answer["results"]) for doi in group}

    titles = {doi: " ".join(re.findall(r"\w+", facts(record)["title"].lower())) for doi, record in records.items()}
    asked = [doi for doi, title in titles.items() if len(key(title)) >= 15]
    with ThreadPoolExecutor(4) as workers:
        answers = workers.map(ask, openalex.chunks(asked, OPERATORS + 1))
        return {doi: data for answer in answers for doi, data in answer.items()}


def arxiv_articles(run, dois):
    """{DOI of an arXiv paper: the DOI of its article, or ""}, for those that arXiv knows."""
    numbers = [number for doi in dois if (number := identify(doi).get("arxiv"))]
    found = {}
    for batch in openalex.chunks(numbers, LISTS):
        feed = fetch_xml(run, "arxiv", "", {"id_list": ",".join(batch), "max_results": LISTS})
        found.update((identify(plain(entry.find("{*}id"))).get("doi"), bare_doi(plain(entry.find("{*}doi")))) for entry in feed.findall("{*}entry"))
    return found


def published_version(run, doi, record, articles):
    for link in (record.get("relation") or {}).get("is-preprint-of") or []:
        if link.get("id-type") == "doi":
            return bare_doi(link["id"])
    if doi.startswith(BIORXIV):
        if newest := preprint(run, doi):
            return bare_doi(newest.get("published"))
    return (articles if doi in articles else arxiv_articles(run, [doi])).get(doi, "")


CHECKED = ("DOI,type,title,subtitle,author,issued,event,approved,published,published-print,published-online,container-title,relation,"
           "updated-by,update-to,volume,page,article-number")  # what facts, notices, is_working_paper and published_version read


def name_repeated(entries, rows):
    """Add to `notices` which other rows lead to the same paper."""
    same = collections.defaultdict(set)
    for n, row in enumerate(rows):
        if row["verdict"] == "ok" or entries[n].get("doi"):  # a doubtful match by title is not the same paper
            for doi in {row["doi"], row["published_version"]} - {""}:
                same[doi].add(n)
    for n, row in enumerate(rows):
        twins = same[row["doi"]] | same[row["published_version"]]
        if n in twins and (others := twins - {n}):
            row["notices"] = "; ".join(filter(None, [row["notices"], "same paper as " + ", ".join(rows[other]["input"] for other in sorted(others))]))


def check(run, args):
    def marks(dois):
        """Add to `works` what OpenAlex has: more retraction marks, and the article of a preprint."""
        works.update(openalex.resolve(run, "works", {doi: "doi:" + doi for doi in dois}, "doi,is_retracted"))

    blank = dict.fromkeys(("input", "verdict", "differs", "notices", "published_version", "replications", "data", "doi", "title", "year", "author"), "")

    def checked(entry):
        try:
            with guarded():
                return one(entry)
        except Fail as problem:
            return {**blank, "input": entry["key"], "verdict": "unknown", "notices": str(problem)}

    def one(entry):
        row, dead, paper = {**blank, "input": entry["key"]}, False, {}
        try:
            doi = entry.get("doi")
            if not doi and (ids := {k: entry[k] for k in ("pmid", "pmcid", "openalex") if entry.get(k)}):
                troubles = []
                paper = look_up(run, ids, troubles)
                doi = paper.get("doi")
                if not doi and not paper.get("title") and troubles:
                    raise Fail(troubles[0])
            record = known_record(doi) if doi else None
            if not doi and paper.get("title"):  # many older papers have no DOI
                record = {"title": paper["title"], "author": [{"family": (paper["authors"] or "").split(";")[0].split(" ")[-1]}],
                          "issued": {"date-parts": [[paper["year"]]]}}
            dead = bool(doi and not record and not doi.startswith(CRAN)) and never_registered(run, doi)
            record = record or find_reference(run, entry, known_record)
        except Fail as problem:
            return {**row, "verdict": "unknown", "differs": "DOI does not exist" if dead else "", "notices": f"try again: {problem}"}
        if not record:
            return {**row, "verdict": "not found", "differs": "DOI does not exist" if dead else "", "doi": doi or "", "notices": entry.get("nearest") and f"nearest, perhaps another work: {entry['nearest']}" or ""}
        known = facts(record)
        doi = bare_doi(record.get("DOI") or doi)
        wrong = (["DOI does not exist"] if dead else []) + compare(entry, known)
        row.update(verdict="differs" if wrong else "ok", differs=", ".join(wrong), doi=doi, title=known["title"],
                   year=" or ".join(map(str, known["years"])), author=first(known["names"]))
        by_title = not entry.get("doi") and not paper
        if by_title and {"year", "first author"} <= {*wrong} and key(known["title"].split(":")[0]) not in key(entry.get("raw") or entry.get("title")):
            return {**blank, "input": entry["key"], "verdict": "not found"}  # a similar title by others
        found = []
        journal = entry.get("journal") or entry.get("journaltitle") or entry.get("source")
        if journal and known["journals"] and not any(same_journal(journal, name) for name in known["journals"]):
            found.append(f"journal in the registry: {known['journals'][0]}")  # no difference in the verdict: a journal has many names
        if entry.get("doi") and not dead and "title" in wrong:
            with suppress(Fail):  # only a hint
                if (right := find_reference(run, entry, known_record)) and right.get("DOI") and not compare(entry, facts(right)):
                    found.append(f"this title has the DOI {bare_doi(right['DOI'])}")
        named = any(key(name) in key(entry.get("raw")) for name in known["journals"])  # "Applied Economics" without a volume
        if by_title and "first author" in wrong and not in_journal(entry) and not named and "book" not in record.get("type", "").replace("book-review", ""):
            found.append("perhaps a review of the cited book")
        if by_title and wrong and is_working_paper(record) and in_journal(entry) and not SERIES.search(
                " ".join(entry.get(field) or "" for field in ("journal", "journaltitle", "raw"))):
            found.append("the match is a working paper, not the cited article")
        if record.get("main_only"):
            found.append("Open Library has the main title only: look for the subtitle")
        found += notices(record) + (["marked as retracted"] if not doi and (paper.get("is_retracted") or record.get("is_retracted")) else [])
        if known["mark"] and not any("retraction" in text for text in found):
            found.append(f"the registry has the title as {known['mark']}")
        if doi:
            if doi not in works:  # found by its title, or the question for all failed; alone it is free
                try:
                    marks([doi])
                except Fail as problem:
                    run.warn(f"OpenAlex retraction marks not checked: {problem}")
            work = works.get(doi) or {}
            try:
                version = published_version(run, doi, record, articles)
                if not version and (record.get("type") == "posted-content" or "arxiv" in identify(doi)):
                    version = bare_doi(work.get("doi")).replace(doi, "")  # OpenAlex joins a preprint with its article
                if not version and is_working_paper(record):
                    version = article_of(run, record)
                if version:
                    row["published_version"] = version
                    article = known_record(version) or {}
                    found += [f"published version: {text}" for text in notices(article) or filter(None, [facts(article)["mark"]])]
            except Fail as problem:
                found.append(f"published version not checked: {problem}")
            if work.get("is_retracted") and not any("retraction" in text for text in found):
                found.append("marked as retracted in OpenAlex")
            records[doi] = record
        return {**row, "notices": "; ".join(found)}

    entries = read_references(args)
    if not entries:
        raise Fail("no reference found in the input")
    add_dois(run, entries)
    dois = sorted({bare_doi(entry["doi"]) for entry in entries if entry.get("doi")})
    works, articles, records, registry = {}, {}, {}, {}

    def known_record(doi):
        return registry[bare_doi(doi)] if bare_doi(doi) in registry else registered(run, doi)

    def add_record(doi):
        with suppress(Fail), guarded():  # `one` asks again, and tells what is wrong
            registry[doi] = registered(run, doi)

    def without_article(doi, record):
        linked = (record.get("relation") or {}).get("is-preprint-of") or articles.get(doi)
        return is_working_paper(record) and not linked and bare_doi((works.get(doi) or {}).get("doi")) in ("", doi)

    def found_ahead(entry):
        return found_by_title(run, entry, [part for part in title_parts(entry) if key(asked_title(part)) in run.titles])

    with ThreadPoolExecutor(4) as workers, suppress(Fail), guarded():  # it only saves requests: `one` asks again for what is missing
        marks_read = workers.submit(marks, dois)
        registry.update(registry_of(run, dois, CHECKED))
        list(workers.map(add_record, [doi for doi in dois if doi not in registry]))
        with suppress(Fail):
            articles.update(arxiv_articles(run, [doi for doi in dois if registry.get(doi)]))
        marks_read.exception()  # waits
        plain_ones = [entry for entry in entries if not any(entry.get(kind) for kind in ("doi", "pmid", "pmcid", "openalex"))]
        titles_ahead(run, [part for entry in plain_ones for part in title_parts(entry)[:1]]
                     + [facts(record)["title"] for doi, record in registry.items() if record and without_article(doi, record)])
        titles_ahead(run, [part for entry in plain_ones if not found_ahead(entry) for part in title_parts(entry)[1:]])
        ahead = [(entry, found_ahead(entry)) for entry in plain_ones]
        found = [bare_doi(record["DOI"]) for _, record in ahead if record and record["DOI"]]
        registry.update(registry_of(run, [doi for doi in found if doi not in registry], CHECKED))
        with suppress(Fail):
            marks([doi for doi in dict.fromkeys(found) if doi not in works])
        left = sum(not record or bool(compare(entry, facts(record))) for entry, record in ahead)
        left += sum(registry.get(bare_doi(entry.get("doi")), True) is None for entry in entries)
        if left >= 20:
            tell(f"{left} references need a search in Crossref, which answers one at a time: up to {math.ceil(left / 40)} min. "
                 "If the command is stopped, run it again: it goes on from the saved answers.")
    with ThreadPoolExecutor(4) as workers:
        rows = list(workers.map(checked, entries))
    name_repeated(entries, rows)
    try:
        with guarded():
            packages = data_of(run, records)
        for row in rows:
            row["data"] = packages.get(row["doi"], "")
    except Fail as problem:
        run.warn(f"data and code not checked: {problem}")
    try:
        with guarded():
            known = replications(run, {row[name] for row in rows for name in ("doi", "published_version")} - {""})
        for row in rows:
            row["replications"] = "; ".join(filter(None, [known.get(row["doi"]), known.get(row["published_version"])]))
    except Fail as problem:
        run.warn(f"replications not checked: {problem}")
    openalex.write(run, args, rows)
    verdicts, counts = collections.Counter(row["verdict"] for row in rows), collections.Counter()
    counts["retracted"] = sum(bool(re.search(r"(?:^|; )(?:retraction|withdrawal|removal|marked as retracted|the registry has the title)", row["notices"])) for row in rows)
    for name, text in (("published_version", "with an article"), ("replications", "replicated"), ("data", "with data or code")):
        counts[text] = sum(bool(row[name]) for row in rows)
    tell("; of these ".join(filter(None, (", ".join(f"{count} {name}" for name, count in part.items() if count) for part in (verdicts, counts)))))
    look = [row["input"] for row in rows if row["verdict"] != "ok" or row["notices"]]
    if look:
        raise Look(f"{len(look)} of {len(rows)}: {' | '.join(look[:20])}")


STYLES = ("bibtex", "ris", "csl", "apa")  # written here; the registry writes every other style
CITED = ("DOI,type,title,subtitle,author,editor,issued,event,approved,degree,published-print,container-title,volume,issue,page,article-number,publisher,ISBN,ISSN,URL")
KINDS = {  # type in Crossref, OpenAlex or CSL: type in CSL, BibTeX and RIS
    **dict.fromkeys(("journal-article", "article-journal", "article", "review", "letter", "editorial"), ("article-journal", "article", "JOUR")),
    **dict.fromkeys(("proceedings-article", "paper-conference"), ("paper-conference", "inproceedings", "CPAPER")),
    **dict.fromkeys(("book", "monograph", "edited-book", "reference-book"), ("book", "book", "BOOK")),
    **dict.fromkeys(("book-chapter", "book-section", "chapter", "reference-entry"), ("chapter", "incollection", "CHAP")),
    **dict.fromkeys(("dissertation", "thesis"), ("thesis", "phdthesis", "THES")),
    **dict.fromkeys(("report", "report-component"), ("report", "techreport", "RPRT")),
    "dataset": ("dataset", "misc", "DATA")}


def issued(record):
    """The date of the volume. Crossref has the first one, often a year earlier and online."""
    dates = [record.get(field) for field in ("issued", "published-print")]
    first_year, in_print = map(year_in, dates)
    if not first_year and record.get("approved"):  # a thesis
        return record["approved"]
    if not first_year and (year := held_on(record)):
        return {"date-parts": [[year]]}
    return dates[1] if record.get("volume") and first_year and in_print and int(in_print) > int(first_year) else dates[0]


def small(name):
    """SPRUYT as Spruyt. Not LI, which can be initials, nor MCDONALD and Y\u0130\u011e\u0130T, whose small letters are not plain."""
    plain_name = name.isupper() and re.search(r"[^\W\d_]{4}", name) and not re.search(r"\bMA?C|\u0130", name)
    return re.sub(r"[^\W\d_]+", lambda word: word[0].capitalize(), name) if plain_name else name


def lean(record):
    """The fields that a citation program uses; Crossref adds references, licences and more."""
    fields = ("volume", "issue", "page", "article-number", "publisher", "DOI", "ISBN", "ISSN", "URL", "version", "language")
    kind, known = record.get("type"), facts(record)
    if kind in ("article", "article-journal") and not record.get("container-title"):
        kind = "preprint"  # what arXiv calls an article
    row = {"id": record.get("DOI") or record.get("id"), "type": KINDS.get(kind, [kind if kind == "software" else "document"])[0],
           "title": untagged(known["full"]), "container-title": book_or_journal(record), "issued": issued(record),  # some titles are escaped twice
           **{field: first(record.get(field)) for field in fields}}
    row["publisher"] = untagged(row["publisher"])
    if isinstance(row["version"], dict):  # of a preprint
        row["version"] = row["version"].get("version")
    degree = " ".join(record.get("degree") or [])
    row["genre"] = ("Doctoral dissertation" if re.search(r"\bdo[ck]?[tu]t?or|\bph\.? ?d|\bdr\b", degree, re.I)
                    else "Master's thesis" if re.search(r"\bma(?:st|gist)|\bmest|\bm\.?[as]\b", degree, re.I) else "Thesis" if row["type"] == "thesis" else "")
    for role in ("author", "editor"):
        row[role] = [{part: text for part in ("family", "given", "literal", "suffix") if (text := (name.get(part) or "").strip(" ,;"))}
                     or {"literal": name.get("name") or "?"} for name in persons(record, role)]
        for name in row[role]:
            if name.get("given") and name.get("family", "").isupper():  # alone it can be UNICEF; else capitals in the given name are initials
                name.update({part: small(name[part]) for part in ("family", "given") if part in name})
    if not known["years"]:
        del row["issued"]  # pandoc refuses a file with an empty date
    if paper := re.fullmatch(r"10\.3386/([wth]\d+)", bare_doi(record.get("DOI"))):
        row["number"] = paper[1]  # NBER does not register it
    return {field: value for field, value in row.items() if value}


# Mathematics, or a command with its arguments. Not the money in "$5 and $10" or "A$/US$".
# shortcut: "US$ and A$ bond" and "$5\% and $10\%" read as mathematics; refuse a letter before the sign if such a title turns up, which costs H$_2$O
# shortcut: one command inside another, not three; a parser if such a title turns up
TEX = r"(?<!\\)\$\$(.+?)\$\$|(?<!\\)\$(?!\s*/|[^$\\^_]*\$\d)([^$]*[^$/])\$|\\\((.+?)\\\)|(\\[a-zA-Z]+(?:\s*\{(?:[^{}]|\{[^{}]*\})*\})*)"


def escaped(text):
    """Text for BibTeX. Mathematics and commands stay, in braces because the styles would lower them."""
    def one(match):
        *kept, power, sign = match.groups()
        if power:
            return f"$^{{{power}}}$"
        if sign:
            return "\\" + sign
        display, inline, latex, command = (part and re.sub(r"(?<!\\)([&%#])", r"\\\1", part) for part in kept)
        if maths := display or inline or latex:
            return f"{{${maths.strip()}$}}"
        return f"{{{{{command}}}}}"  # in one pair of braces a command still gets its text lowered

    return re.sub(rf"{TEX}|(?<=\d)\^([-\u2212]?\d+)|(?<!\\)([&%$#_])", one, str(text))


def shielded(title):
    """Braces around words that need their capitals, because BibTeX styles lower the rest: DNA, AlphaFold, and names in a title written like a sentence."""
    title = unicodedata.normalize("NFC", title)  # an accent of its own would stand outside the braces
    plain = re.sub(TEX, " ", title)
    if not any(c.islower() for c in plain):
        return title
    words = re.findall(r"[^\W\d_]{4,}", plain)[1:]
    sentence = 2 * sum(word[0].islower() for word in words) > len(words)

    def one(match):
        if match.lastindex:  # TeX
            return match[0]
        word, before = match[0], title[:match.start()].rstrip()
        inside = before and before[-1] != ":"  # the styles keep a capital at the start and after a colon
        named = inside and word[0].isupper() and (sentence or len(word) == 1 and word != "A")
        return f"{{{word}}}" if named or any(c.isupper() for c in word[1:]) else word

    return re.sub(TEX + r"|[^\W_]+(?:['\u2019][^\W_]+)*", one, title)


def written(row, style):
    """One CSL record as BibTeX or RIS."""
    _, bib, ris = next((kinds for kinds in KINDS.values() if kinds[0] == row["type"]), ("", "misc", "GEN"))
    year = year_in(row.get("issued"))
    within, pages = row.get("container-title", ""), str(row.get("page") or row.get("article-number") or "")
    if style == "ris":
        start, _, end = pages.partition("-")
        people = [(tag, name.get("literal") or ", ".join(filter(None, [name.get("family"), name.get("given"), name.get("suffix")])))
                  for tag, role in (("AU", "author"), ("ED", "editor")) for name in row.get(role, [])]
        lines = [("TY", ris), *people, ("TI", row.get("title")), ("T2", within), ("PY", year), ("VL", row.get("volume")), ("IS", row.get("issue") or row.get("number")),
                 ("SP", start), ("EP", end), ("PB", row.get("publisher")), ("SN", row.get("ISBN") or row.get("ISSN")), ("DO", row.get("DOI")), ("UR", row.get("URL"))]
        return "\n".join(f"{tag}  - {value}" for tag, value in lines if value) + "\nER  - \n"

    def person(name):
        if "literal" in name or len(name) == 1:  # in braces an institution stays one name
            return f"{{{escaped(next(iter(name.values())))}}}"
        parts = filter(None, (name.get("family"), name.get("suffix"), name.get("given")))
        return escaped(", ".join(f"{{{part}}}" if "," in part else part for part in parts))

    place = {"article": "journal", "inproceedings": "booktitle", "incollection": "booktitle"}.get(bib, "howpublished")
    maker = {"techreport": "institution", "phdthesis": "school", "misc": "publisher" if within else "howpublished"}.get(bib, "publisher")
    fields = {**{role: " and ".join(map(person, row.get(role, []))) for role in ("author", "editor")},
              "title": shielded(escaped(row.get("title", ""))), place: escaped(within),
              "volume": escaped(row.get("volume", "")), "number": escaped(row.get("issue") or row.get("number", "")),
              "pages": escaped(re.sub(r"(?<=\w)[-\u2013](?=\w)", "--", pages)), "year": year, maker: escaped(row.get("publisher", "")),
              "isbn": row.get("ISBN"), "doi": row.get("DOI"), "url": row.get("URL")}
    return f"@{bib}{{x,\n" + ",\n".join(f"  {field}={{{value}}}" for field, value in fields.items() if value) + "\n}"


def in_apa(row):
    """One CSL record in the style of APA 7, as plain text. Titles keep the capitals of the registry."""
    def initials_of(given):
        def one(word):
            if word.isupper() and 1 < len(word) < 4:  # JM
                return " ".join(f"{letter}." for letter in word)
            return f"{word[0].upper()}." if word[0].upper() != word[0].lower() else word  # Chinese has no capitals
        words = re.sub(r"\([^()]*\)|[\"\u201c\u201d]|\.(?![-\u2010\u2011])", " ", given).replace(".", "").split()
        return " ".join(word if word.islower() and not given.islower() else "-".join(one(part) for part in re.split(r"[-\u2010\u2011]", word) if part)
                        for word in words)  # van stays

    def people(role, family_first=True):
        names = []
        for name in row[role]:
            family, given = name.get("family"), initials_of(name.get("given", ""))
            order = [family, given, name.get("suffix")] if family_first else [" ".join(filter(None, [given, family])), name.get("suffix")]
            names.append(name.get("literal") or ", ".join(filter(None, order)))
        if len(names) > 20:
            return f"{', '.join(names[:19])}, \u2026 {names[-1]}"
        if len(names) < 2:
            return "".join(names)
        return f"{', '.join(names[:-1])}{',' if family_first or len(names) > 2 else ''} & {names[-1]}"

    def sentence(text):
        return text if re.search(r"[.?!][\"'\u201d\u2019]?$", text) else text + "."

    row = {**row, **{role: [name for name in row.get(role, []) if name.get("literal") != "?"] for role in ("author", "editor")}}
    kind, title, within, doi = row["type"], row.get("title", "").rstrip(" ."), row.get("container-title", ""), bare_doi(row.get("DOI"))
    eds = "(Ed.)" if len(row["editor"]) == 1 else "(Eds.)"
    lead = people("author") or kind == "book" and row["editor"] and f"{people('editor')} {eds}"
    year = f"({year_in(row.get('issued')) or 'n.d.'})."
    more = [f"Version {re.sub(r'^v(?=[0-9])', '', str(row['version']))}" if row.get("version") else "", f"No. {row['number']}" if row.get("number") else ""]
    title += "".join(f" ({part})" for part in more if part) + {"dataset": " [Data set]", "software": " [Computer software]", "thesis": f" [{row.get('genre')}]"}.get(kind, "")
    number, pages = str(row.get("article-number") or ""), re.sub(r"(?<=\w)-+(?=\w)", "\u2013", str(row.get("page") or ""))
    pages = re.sub(r"^(\w+)\u2013\1$", r"\1", pages)
    if number and pages in ("", number) or re.fullmatch(r"e\d+", pages):
        pages = f"Article {number or pages}"
    publisher = "SSRN" if doi.startswith("10.2139/") else row.get("publisher", "")
    if kind == "article-journal":
        issue = f"({row['issue']})" if row.get("issue") else ""
        place = [", ".join(filter(None, [within, f"{row.get('volume', '')}{issue}", pages]))]
    elif kind in ("chapter", "paper-conference") and within:
        editors = f"{people('editor', False)} {eds}, " if row["editor"] else ""
        sign = "pp." if "\u2013" in pages else "p."
        place = [f"In {editors}{within}" + (f" ({sign} {pages})" if pages and not pages.startswith("Article") else ""), publisher]
    else:
        place = [within if kind != "book" else "", publisher if publisher != within else ""]  # the series of a book is left out
    start = [lead, year, title] if lead else [title, year]
    return " ".join([*(sentence(part) for part in [*start, *place] if part), f"https://doi.org/{doi}" if doi else row.get("URL", "")]).strip()


def unregistered(run, ids):
    """The record of a paper without a DOI, from OpenAlex."""
    kind = next(kind for kind in ("openalex", "pmid", "pmcid") if ids.get(kind))
    work = openalex.call(run, "/works/" + ("" if kind == "openalex" else kind + ":") + ids[kind],
                         {"select": "id,doi,display_name,publication_year,type,authorships,primary_location,biblio"})
    place, more = work.get("primary_location") or {}, work.get("biblio") or {}
    group = re.compile(r"\b(?:organi[sz]ation|collaboration|consortium|committee|council|commission|association|society|network|bank|ministry|department|institute|university|agency|group)\b", re.I)
    split = lambda name: {"literal": name} if group.search(name) else {"family": name.split()[-1], "given": " ".join(name.split()[:-1])}
    return {"id": openalex.short(work["id"]), "DOI": bare_doi(work["doi"]), "type": work["type"], "title": work["display_name"],
            "issued": {"date-parts": [[work["publication_year"]]]}, "container-title": openalex.name(place, "source"),
            "author": [split(name) for name in (openalex.name(a, "author") or a.get("raw_author_name") for a in work["authorships"]) if name],
            "volume": more.get("volume"), "issue": more.get("issue"), "page": "-".join(filter(None, [more.get("first_page"), more.get("last_page")])),
            "URL": place.get("landing_page_url") or work["id"]}


def add_last_pages(run, rows):
    """Many records of JSTOR hold the first page only; Semantic Scholar has the range for about half of them. Elsewhere one number is mostly that of an article."""
    short = [row for row in rows if (row.get("DOI") or "").startswith("10.2307/") and re.fullmatch(r"\d+", str(row.get("page") or ""))]
    if not short:
        return
    with suppress(Fail), guarded():  # the warning tells it
        dois = list(dict.fromkeys(row["DOI"] for row in short))
        found = {doi: (paper or {}).get("journal") or {} for doi, paper in zip(dois, s2_batch(run, dois, "journal"))}
        for row in short:
            pages = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", found[row["DOI"]].get("pages") or "")
            if pages and pages[1] == str(row["page"]) and int(pages[2]) > int(pages[1]):
                row["page"] = f"{pages[1]}-{pages[2]}"
    if left := dict.fromkeys(row["DOI"] for row in short if "-" not in str(row["page"])):
        run.warn(f"the registry has only the first page, look up the last one: {' '.join(left)}")


def cite(run, args):
    ids = openalex.given_ids(args)
    entries = [{"key": raw, **identify(raw)} for raw in ids]
    add_dois(run, entries)
    registry = registry_of(run, [entry["doi"] for entry in entries if entry.get("doi")], CITED) if args.style in STYLES else {}
    missing, used, out, written_as = [], set(), [], {}

    def one(entry):
        """The DOI or other ID, and a CSL record or the text in a named style."""
        try:
            with guarded():
                doi = entry.get("doi")
                if args.style not in STYLES:
                    doi = doi or len(entry) > 1 and look_up(run, {kind: value for kind, value in entry.items() if kind != "key"}, []).get("doi")
                    if not doi:
                        return doi, None
                    text = fetch(run, "doi", "/" + urllib.parse.quote(doi, safe="/"), accept=f"text/x-bibliography; style={args.style}").decode("utf-8", "replace").strip()
                    text = re.sub(r"(?<=https://doi\.org/)\S+", lambda match: match[0].lower(), text)
                    text = re.sub(r"(\S*/\S*)|--", lambda match: match[1] or "\u2013", text)  # not in an address
                    return doi, text
                if not doi and len(entry) > 1:
                    record = unregistered(run, entry)
                    if not record["DOI"]:
                        run.warn(f"{entry['key']} has no DOI: the entry comes from OpenAlex, compare it with the paper")
                else:
                    record = doi and (registry.get(bare_doi(doi)) or registered(run, doi))
                return doi or record and record["id"], record and lean(record)
        except Fail as problem:
            hint = f"; the registry may not know the style {args.style}" if problem.code == 406 else ""
            run.warn(f"{entry['key']}: {problem}{hint}")
        return None, None

    with ThreadPoolExecutor(4) as workers:
        answers = list(workers.map(one, entries))
    add_last_pages(run, [found for _, found in answers if isinstance(found, dict)])
    for raw, (paper, found) in zip(ids, answers):
        if not found or isinstance(found, str) and found.startswith("<!"):
            missing.append(raw)
            continue
        earlier = written_as.setdefault(paper.lower(), raw)
        if earlier != raw:
            tell(f"{raw}: same paper as {earlier}, written once")
            continue
        try:
            with guarded():
                if args.style == "bibtex":
                    found = keyed(written(found, "bibtex"), used)
                elif args.style == "ris":
                    found = written(found, "ris")
                elif args.style == "apa":
                    found = in_apa(found)
                elif args.style != "csl":
                    found = untagged(found.replace("&Amp;", "&")).replace(" Portico. ", " ")  # doi.org capitalises the entity; Portico is an archive, not a publisher
                    found = re.sub(r"(?:\s|(?<=[a-z]{3}))\*(?=\. )", "", found)  # of a footnote
                    if re.match(r"(?:\[1\])?\W*eds?(?:itors?)?\b", found, re.I) or "(, Ed" in found:
                        run.warn(f"{raw}: doi.org left out the author, a group or nobody; compare --style csl")
                    found = re.sub(r" \(, Eds?\.\)|\(Editors?\), ", "", found)  # of an editor without a name
        except Fail as problem:
            run.warn(f"{raw}: {problem}")
            missing.append(raw)
            continue
        out.append(found)
        run.rows += 1
    if not out:  # before an old file is touched
        raise Fail(f"no citation for: {' '.join(missing) or 'an empty list'}")
    text = json.dumps(out, ensure_ascii=False, indent=1) if args.style == "csl" else "\n".join(out)
    if args.out:
        with openalex.whole_file(args.out) as stream:
            stream.write(text + "\n")
    else:
        print(text)
    if missing:
        raise Fail(f"no citation for: {' '.join(missing)}")


def keyed(text, used):
    """A new entry with a readable key such as piwowar2018state."""
    name = fresh_key((bibtex(re.sub(r"\{[^,]*,", "{x,", text, count=1)) or [{}])[0], used)
    return re.sub(r"\{[^,]*,", lambda _: "{" + name + ",", text, count=1)


def key_parts(entry):
    """Family name, year and first word of the title, in letters that every TeX reads."""
    author = re.split(r"\s+and\s+", entry.get("author") or entry.get("editor") or "anon")[0]
    family = author.split(",")[0] if "," in author else author.split()[-1]
    word = next((w for w in re.findall(r"\w+", entry.get("title", "").lower()) if w not in ("a", "an", "the", "on", "of", "in")), "")
    return ["".join(c for c in key(part) if c.isascii()) for part in (family, year_of(entry) or "nd", word)]


def year_of(entry):
    return entry.get("year") or entry.get("date", "")[:4]


def fresh_key(entry, used):
    name = "".join(key_parts(entry))
    found = next(name + more for more in itertools.chain(["", *"bcdefghijklmnopqrstuvwxyz"], map(str, itertools.count(2))) if name + more not in used)
    used.add(found)
    return found


# ---------------------------------------------------------------- tidy

WORK = ("author|editor", "title", "publisher", "year|date")
THESIS = ("author", "title", "school|institution", "year|date")
PART = ("author", "title", "booktitle", "year|date")
REQUIRED = {"article": ("author", "title", "journal|journaltitle", "year|date"), "book": WORK, "inbook": WORK, "inproceedings": PART, "conference": PART,
            "incollection": (*PART, "publisher"), "phdthesis": THESIS, "mastersthesis": THESIS, "thesis": THESIS,
            "techreport": ("author", "title", "institution", "year|date"), "report": ("author", "title", "institution", "year|date"), "misc": ("title", "year|date")}
WELCOME = {"article": ("volume", "pages", "doi"), "book": ("isbn",), "inproceedings": ("pages",)}
PLACES = {"volume", "number", "pages", "chapter", "url", "howpublished", "doi", "eprint"}  # where a paper stands
LINKS = ("crossref", "xref", "xdata", "related", "entryset")  # fields that hold keys
LAYOUT = ("author", "editor", "title", "booktitle", "journal", "journaltitle", "year", "date", "month", "volume", "number", "pages", "publisher", "address",
          "location", "edition", "series", "school", "institution", "organization", "howpublished", "doi", "url", "isbn", "issn", "note", "abstract", "keywords")


def whole_range(pages):
    """1123-30 as 1123--1130. What can be something else stays: 045101-1 and 10500-1 are article numbers, 10-1 is a page of chapter 10."""
    pages = re.sub(r"^\s*pp?\.\s*", "", pages, flags=re.I)
    found = re.fullmatch(r"\s*([A-Za-z]*)(\d+)\s*(?:-{1,3}|[\u2013\u2014\udc96\udc97])\s*([A-Za-z]*)(\d+)\s*", pages)
    if not found or found[1] != found[3]:
        return pages
    start, end = found[2], found[4]
    if 3 <= len(start) <= 5 and 0 < len(start) - len(end) <= 3 and not found[1] and start[0] != "0":
        end = start[:-len(end)] + end
    return f"{found[1]}{start}--{found[3]}{end}" if int(end) >= int(start) else pages


def joined_names(names):
    """Names with `and` between them, where ; or & stood. Braces keep {Smith & Co} together."""
    joined = replaced(names, r"\s*;\s*|\s*,?\s+&\s+", " and ", inside=False)
    return names if joined == names else re.sub(r"^\s*and\s+|\s+and\s*$", "", re.sub(r"(?:\s+and)+\s+(?=and\s)", " ", joined))


REPAIRS = {"pages": whole_range, "author": joined_names, "editor": joined_names,
           "doi": lambda doi: re.sub(r"^\s*(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|doi:\s*)+", "", doi, flags=re.I)}


class Record:
    """One entry of the file: its source, and what shall change in it."""

    def __init__(self, text, found):
        self.text, self.found, self.key = text, found, found.key
        self.fields = [[name, text[start:end], value] for name, start, end, value in found.fields]  # name, source, value; those of a removed entry follow

    @property
    def plain(self):
        return plain_entry(self.key, ((name, readable(value)) for name, _, value in self.fields))

    def change(self, names, repair):
        """Applies `repair` to values that are one text in braces or quotes, not joined or named ones. Returns how many changed."""
        changed = 0
        for field in self.fields:
            name, raw, value = field
            if name in names and raw[:1] in ("{", '"') and raw[1:-1] == value and (new := repair(value)) != value:
                field[1:] = raw[0] + new + raw[-1], new
                changed += 1
        return changed

    def gaps(self):
        """What stands between the values, and around them."""
        edges = [self.found.after, *(place for field in self.found.fields for place in field[1:3]), self.found.end]
        return [self.text[start:end] for start, end in zip(edges[::2], edges[1::2])]

    def source(self, layout):
        found, text, gaps = self.found, self.text, self.gaps()
        if layout and not any("%" in gap for gap in gaps):
            fields = sorted(self.fields, key=lambda field: LAYOUT.index(field[0]) if field[0] in LAYOUT else len(LAYOUT))
            width = max((len(field[0]) for field in fields), default=0)
            return f"@{found.kind}{{{self.key},\n" + ",\n".join(f"  {name:<{width}} = {raw.strip()}" for name, raw, _ in fields) + "\n}"
        if self.key and not gaps[0].lstrip().startswith(","):
            gaps[0] = "," + gaps[0]
        middle = "".join(gap + field[1] for gap, field in zip(gaps, self.fields[:len(found.fields)]))
        added = "".join(f",\n  {name} = {raw.strip()}" for name, raw, _ in self.fields[len(found.fields):])
        return text[found.start:found.at] + self.key + middle + added + gaps[-1]


def needs(record):
    """What is wrong with an entry, and what it could also have."""
    entry, kind = record.plain, record.found.kind
    has = {name for name, value in entry.items() if value}
    wrong, more = [], []
    if not has & {"crossref", "xdata"}:
        lost = [names.split("|")[0] for names in REQUIRED.get(kind, ()) if not has.intersection(names.split("|"))]
        wrong += [f"no {', '.join(lost)}"] if lost else []
        more = [name for name in WELCOME.get(kind, ()) if name not in has]
    if "year" in has and not re.fullmatch(r"(?:1[5-9]|20)\d\d", entry["year"]):
        wrong.append(f"year is {entry['year']}")
    if "doi" in has and not re.fullmatch(r"10\.\d{4,9}/\S+", REPAIRS["doi"](entry["doi"])):
        wrong.append(f"doi is {entry['doi']}")
    for name, _, value in record.fields:
        if name in ("author", "editor"):
            value = joined_names(value)
            while value != (value := re.sub(r"\{[^{}]*\}", "", value)):
                pass
            if any(person.count(",") > 2 for person in re.split(r"\s+and\s+", value)):
                wrong.append("a name has too many commas")
    return wrong, more


def given_names(names):
    """[(family name, [given names or initials], is there an accent?)]"""
    for name in re.split(r"\s+and\s+", joined_names(names).strip()):
        *given, family = given_first(plain_entry("", [("author", name)])["author"]).split() or [""]  # {\v S}tefan is one name
        parts = [list(part) if part.isupper() and len(part) < 4 else [part] for part in re.split(r"[\s.-]+", " ".join(given))]  # AB is A. B.
        yield key(family), [key(part) for group in parts for part in group if key(part)], bool(re.search(r"[^\W\d_a-zA-Z]|\\", name))


def fuller(one, two):
    """Has every person in the first list each given name of the second, at least as long, and the accents?"""
    return all(len(here) >= len(there) and all(len(a) >= len(b) for a, b in zip(here, there)) and accent >= other
               for (_, here, accent), (_, there, other) in zip(given_names(one), given_names(two)))


def capitals(names):
    return names.replace(" and ", " ").isupper()


def same_people(one, two):
    """Are these the same names, one of them perhaps with initials? No when each list has a fuller name: one of these would get lost."""
    here, there = list(given_names(one)), list(given_names(two))
    return len(here) == len(there) and (fuller(one, two) or fuller(two, one)) and all(
        a == b and bool(x) == bool(y) and all(m == n or 1 in (len(m), len(n)) and m[0] == n[0] for m, n in zip(x, y))
        for (a, x, _), (b, y, _) in zip(here, there))


def differences(record, other):
    """Names the fields in which two entries disagree. A field that one of them lacks is no difference."""
    one, two = record.plain, other.plain

    def said(entry, name):
        return " ".join(REPAIRS.get(name, str)(entry.get(name) or "").casefold().split())

    pairs = {name: (said(one, name), said(two, name)) for name in one if name not in ("key", "title")
             and not (name in ("author", "editor") and two.get(name) and same_people(one[name], two[name]))}
    pairs["year"] = year_of(one), year_of(two)
    pairs["journal"] = [said(entry, "journal") or said(entry, "journaltitle") for entry in (one, two)]
    pairs["title"] = key(one.get("title")) or "none", key(two.get("title")) or "none"
    pairs["type"] = record.found.kind, other.found.kind
    return [name for name, (left, right) in pairs.items() if left and right and left != right] + ["remark"] * any("%" in gap for gap in record.gaps())


TWIN = "title, author and year"


def apart(one, two):
    """Can two entries with the same title, author and year be two papers? Yes when each has a place that the other lacks, and they share none."""
    here, there = ({name for name in PLACES if entry.get(name)} for entry in (one, two))
    return here and there and not here & there


def repeated(records):
    """(entry, earlier entry, what they share, the fields in which they disagree)."""
    seen = {}
    for record in records:
        entry = record.plain
        title, names, year = key(entry.get("title")), surname(given_first(re.split(r"\s+and\s+", entry.get("author") or entry.get("editor") or "")[0])), year_of(entry)
        if len(title) < 15:  # "Editorial" says nothing, unless the whole entry is the same
            title, names = "", str(sorted((name, value) for name, value in entry.items() if name != "key")) if title and names else ""
        shared = {"DOI": bare_doi(entry.get("doi")), "key": record.key.lower(), TWIN: (title, names, year) if names and year else "", "title": title}
        old = []
        for what, value in shared.items():
            if old and what in (TWIN, "title"):
                break  # a common DOI or key counts more
            for other in seen.get((what, value), ()) if value else ():
                differ = ["paper"] if what == "title" else differences(record, other)
                if what != TWIN or not differ and not apart(entry, other.plain):
                    old.append((other, what, differ))
        other, what, differ = min(old, key=lambda found: bool(found[2]), default=(None, "", []))
        if other:
            yield record, other, what, differ
        for what, value in shared.items():  # a copy leads later ones to the first entry
            seen.setdefault((what, value), []).append(record if differ or not other else other)


def in_order(pieces, records, args):
    """The sorted file. BibTeX wants each @string before its use, and an entry that others name in crossref after them."""
    kept = dict.fromkeys(records)
    first, blank, rest = pieces[0][0].rpartition("\n\n")
    head, blocks = [first if blank else rest], []
    for at, (before, piece) in enumerate(pieces):
        before = (before if at else rest if blank else "").strip()
        before += "\n" if before else ""
        if isinstance(piece, str):
            head.append(before + piece)
        elif piece in kept:
            blocks.append((piece, before + piece.source(args.layout)))
        else:
            head.append(before)  # a remark on a removed entry
    parents = {value.strip() for record in kept for name, _, value in record.fields if name == "crossref"}

    def sort_key(block):
        entry = block[0].plain
        author = key_parts(entry)[0] if entry.get("author") or entry.get("editor") else ""
        return {"key": block[0].key.lower(), "year": year_of(entry), "author": author, "title": letters(entry.get("title"))}[args.sort]

    blocks.sort(key=sort_key, reverse=args.descending)
    blocks.sort(key=lambda block: (block[0].key in parents, not sort_key(block)))
    return "\n\n".join(filter(None, [part.strip() for part in head] + [source for _, source in blocks]))


def merge_repeated(records, dedupe):
    """Names repeated entries. Returns {removed entry: the one that stays}, and the entries to look at."""
    gone, bad = {}, {}
    for record, other, what, differ in repeated(records):
        if differ or not dedupe:
            tell(f"{record.key}: same {what} as {other.key}" + ("" if what == "title" else f", but another {', '.join(differ)}" if differ else "; --dedupe removes it"))
            if what not in (TWIN, "title"):
                bad[record] = record.key
            continue
        gone[record] = other
        has, entry = {field[0]: field for field in other.fields}, record.plain
        for name, raw, value in record.fields:
            if raw[1:-1] != value and raw.strip() != value.strip():
                raw = f"{{{value}}}"  # a name from @string can be defined further down
            if name not in has:
                other.fields.append([name, raw, value])
            elif entry[name] and not other.plain[name] or name in ("author", "editor") and (
                    not fuller(has[name][2], value) or fuller(value, has[name][2]) and capitals(has[name][2]) and not capitals(value)):  # initials give way to names
                has[name][1:] = raw, value
        tell(f"{record.key}: removed, same {what} as {other.key}")
    return gone, bad


def rekey(records):
    """Gives each entry the key of `papers cite`, and returns {old key: new key}."""
    used, stay, renamed = set(), set(), {}
    for record in records:  # a key of this form stays, so that a second run changes nothing
        family, year, word = key_parts(record.plain)
        if record.key and record.key not in used and (not family + word or re.fullmatch(rf"{family}{year}{word}(?:[b-z]|\d+)?", record.key)):
            used.add(record.key)
            stay.add(record)
            renamed[record.key] = record.key
    for record in records:
        if record not in stay:
            old, record.key = record.key, fresh_key(record.plain, used)
            renamed.setdefault(old, record.key)
            tell(f"{old or 'no key'} -> {record.key}")
    return renamed


def tidy(run, args):
    run.rows = None  # no request, so no line about rows and cost
    source = source_of(args.file)
    mark, text = re.fullmatch("(\ufeff?)(.*)", source, re.S).groups()
    windows = "\n" in text and text.count("\n") == text.count("\r\n")
    text, pieces, last, skip = text.replace("\r\n", "\n") if windows else text, [], 0, 0  # pieces: (text before, an entry or the text of a @string)
    for found in scan(text):
        if found.start < skip or "%" in text[skip:found.start].rpartition("\n")[2] or not (found.key or found.fields or found.kind in NO_ENTRIES):
            continue  # inside another entry, commented out, or no entry
        if not found.end:
            raise Fail(f"line {text.count(chr(10), 0, found.start) + 1}: cannot read the entry {found.key} to its end; look for a missing brace or comma. Nothing is written")
        skip = found.end
        if found.kind != "comment":
            pieces.append((text[last:found.start], text[found.start:found.end] if found.kind in NO_ENTRIES else Record(text, found)))
            last = found.end
    records, tail = [piece for _, piece in pieces if isinstance(piece, Record)], text[last:]
    if not records:
        raise Fail(f"no BibTeX entry in {args.file}")

    total = len(records)
    repaired = {} if args.no_fix else {name: sum(record.change((name,), repair) for record in records) for name, repair in REPAIRS.items()}
    if args.protect:
        repaired["title"] = sum(record.change(("title",), lambda title: title if re.search(r"[{\\$]", title) else shielded(title)) for record in records)
    gone, bad = merge_repeated(records, args.dedupe)
    records = [record for record in records if record not in gone]
    welcome = collections.defaultdict(list)
    for record in records:
        wrong, more = needs(record)
        if wrong:
            bad[record] = record.key or record.plain.get("title", "")[:60]
            tell(f"{record.key or 'no key'}: {'; '.join(wrong)}")
        for name in more:
            welcome[name].append(record.key or "no key")
    for name, keys in welcome.items():
        tell(f"could add {name}{' (papers check names it)' * (name == 'doi')}: {', '.join(keys[:10])}" + (f" and {len(keys) - 10} more" if len(keys) > 10 else ""))
    kept = {record.key for record in records}
    renamed = rekey(records) if args.rekey else {}
    for record, other in gone.items():
        if record.key and record.key not in kept and record.key not in renamed:
            renamed[record.key] = other.key
            tell(f"{record.key} -> {other.key}")
    for record in records:
        record.change(LINKS, lambda keys: re.sub(r"[^\s,]+", lambda m: renamed.get(m[0], m[0]), keys))

    if args.sort:
        text = in_order(pieces, records, args) + "\n\n" + tail.strip()
        text = text.rstrip() + "\n"
    else:
        text = "".join(before.rstrip() if piece in gone else before + (piece if isinstance(piece, str) else piece.source(args.layout)) for before, piece in pieces) + tail
    data = (mark + (text.replace("\n", "\r\n") if windows else text)).encode("utf-8", "surrogateescape")
    if args.out:
        with openalex.whole_file(args.out, binary=True) as stream:
            stream.write(data)
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
    fixed = ", ".join(f"{name} {count}" for name, count in repaired.items() if count)
    tell(f"{total:,} entries" + (f", {len(gone):,} removed" if gone else "") + (f" | repaired: {fixed}" if fixed else "") + (f" | written to {args.out}" if args.out else ""))
    if bad:
        raise Look(f"{len(bad)} of {total}: {' | '.join(bad.values())}")


# ---------------------------------------------------------------- command line

def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--out", help="write to this file")
    shared.add_argument("--fresh", action="store_true", help="ignore answers saved in the last 24 hours")

    finder = argparse.ArgumentParser(add_help=False)
    finder.add_argument("--exclude", action="append", default=[], metavar="FILE", help="leave out papers of an earlier --out file")
    finder.add_argument("--known", nargs="+", default=[], metavar="ID", help="papers that a good query must find; names the lost ones")
    finder.add_argument("--log", metavar="FILE", help="append date, source, exact query and hits to this Markdown table")
    columns = f"from {', '.join(COLUMNS)}; if left out, all with --out"

    one = commands.add_parser("search", parents=[shared, finder], help="one query to several sources, merged")
    one.add_argument("query", nargs="?", help='words, "phrases", AND OR NOT, brackets; looks in title and abstract')
    one.add_argument("--sources", default="openalex,openaire,s2,pubmed", help=f"from {', '.join(SOURCES)}")
    one.add_argument("--own", action="append", default=[], metavar="SOURCE=QUERY",
                     help="a query in the source's own language, for example with MeSH terms; meaning=SENTENCE adds a search by meaning")
    one.add_argument("--since", type=int, metavar="YEAR")
    one.add_argument("--until", type=int, metavar="YEAR")
    one.add_argument("--limit", type=openalex.positive, default=100, help="rows read from each source, 100 if left out")
    one.add_argument("--add", action="append", default=[], metavar="FILE",
                     help="merge an export of the user (RIS or BibTeX, for example from Scopus, PsycINFO or Zotero); works without a query too")
    one.add_argument("--columns", help=f"{columns}, else {BRIEF}")
    one.set_defaults(run=search)

    six = commands.add_parser("rank", parents=[shared], help="the next papers to screen, best first, from the marks made so far")
    six.add_argument("files", nargs="+", help="--out files of search, similar or snowball")
    six.add_argument("--marks", metavar="FILE", help="CSV file with the columns id, mark (include, exclude or unsure) and reason")
    six.add_argument("--only", nargs="+", metavar="ID", help="print these rows with their abstracts and order nothing, for the titles that you chose from a list")
    six.add_argument("--limit", type=openalex.positive, default=50, help="50 if left out")
    six.add_argument("--columns", help=f"{columns}, else id,title,year")
    six.set_defaults(run=rank)

    seven = commands.add_parser("similar", parents=[shared, finder], help="papers that are cited together with known papers")
    seven.add_argument("ids", nargs="+", help="DOI, PMID, PMCID, arXiv or OpenAlex ID; - reads stdin")
    seven.add_argument("--limit", type=openalex.positive, default=200, help="200 if left out, 500 at most")
    seven.add_argument("--columns", help=f"{columns}, else {BRIEF}")
    seven.set_defaults(run=similar)

    eight = commands.add_parser("network", parents=[shared, finder], help="what surrounds known papers: later work, basic papers, reviews, people")
    eight.add_argument("ids", nargs="+", help="DOI, PMID (pmid:…), arXiv or OpenAlex ID; - reads stdin")
    eight.add_argument("--show", choices=VIEWS, default="similar",
                       help="similar: linked by citations, in a second; citing: the works that cite them, first those that cite most of them, then by citations a year, three times as much for those that build on them; cited: their references, "
                            "by fame; important: what the field around them rests on; recent: the same for the last 3 years; reviews: papers that "
                            "cite much of the field; authors, journals, institutions")
    eight.add_argument("--title", metavar="WORDS", help="each word, or start of a word, must be in the title; with --show citing also a OR b")
    eight.add_argument("--since", type=int, metavar="YEAR")
    eight.add_argument("--until", type=int, metavar="YEAR")
    eight.add_argument("--limit", type=openalex.positive, default=50, help=f"50 if left out, {VIEW} at most, {S2_BATCH} for citing")
    eight.add_argument("--columns", help=f"{columns}, else {BRIEF}")
    eight.set_defaults(run=network)

    nine = commands.add_parser("path", parents=[shared], help="how two papers are linked through citations")
    nine.add_argument("start", help="DOI, PMID (pmid:…), arXiv or OpenAlex ID")
    nine.add_argument("end")
    nine.add_argument("--more", action="store_true", help="longer ways too")
    nine.set_defaults(run=path)

    ten = commands.add_parser("map", parents=[shared], help="a picture of papers and the citations between them, as a web page")
    ten.add_argument("files", nargs="+", help="--out files of search, similar, network or snowball")
    ten.add_argument("--marks", metavar="FILE", help="draw only the papers marked include")
    ten.set_defaults(run=citation_map)

    two = commands.add_parser("read", parents=[shared], help="save the open full text of papers as text files")
    two.add_argument("ids", nargs="+", help="DOI, PMID (pmid:…), PMCID, arXiv or OpenAlex ID, or your own PDF file; - reads stdin")
    two.add_argument("--folder", default="papers", help="where the text files go")
    two.set_defaults(run=read)

    three = commands.add_parser("quotes", parents=[shared],
                                help="is every quote in its file, with the numbers of its claim? gives page and line; exit 1 if not. An ellipsis can skip one to two pages")
    three.add_argument("table", help="CSV file with the columns file and quote, and claim for the check of numbers")
    three.set_defaults(run=quotes)

    four = commands.add_parser("check", parents=[shared], help="do references exist, are they right, were they retracted?")
    four.add_argument("items", nargs="+", help="a BibTeX, RIS or CSV file, a text file with one reference in each line, or IDs; - reads stdin")
    four.set_defaults(run=check)

    five = commands.add_parser("cite", parents=[shared], help="references from the DOI registry")
    five.add_argument("ids", nargs="+", help="DOI, PMID, PMCID, arXiv or OpenAlex ID; - reads stdin")
    five.add_argument("--style", default="bibtex", help="bibtex, ris, csl, apa, or the name of another CSL style such as ieee")
    five.set_defaults(run=cite)

    last = commands.add_parser("tidy", help="repair, sort and deduplicate a BibTeX file without a request; names missing fields; exit 1 if an entry needs a look")
    last.add_argument("file", help="a BibTeX file; - reads stdin. It changes only when --out names it")
    last.add_argument("--out", help="write to this file")
    last.add_argument("--dedupe", action="store_true", help="remove the later of two entries for one paper when they disagree in no field; the first gets the fields it lacks")
    last.add_argument("--rekey", action="store_true", help="give keys such as piwowar2018state, and print old -> new, because your text cites the old ones")
    last.add_argument("--sort", choices=("key", "year", "author", "title"))
    last.add_argument("--descending", action="store_true", help="with --sort: last first")
    last.add_argument("--layout", action="store_true", help="one field on each line, in one order; else the text stays as it is")
    last.add_argument("--protect", action="store_true", help="braces around names and words such as DNA in titles, because BibTeX styles write them small; titles with braces stay")
    last.add_argument("--no-fix", action="store_true", help="do not repair pages, DOIs and the signs between names")
    last.set_defaults(run=tidy, fresh=False)
    parser.set_defaults(select=None, columns=None)  # for openalex.write
    args = parser.parse_args(argv)
    if args.command == "map" and not args.out:
        parser.error("map needs --out FILE.html")
    return args


def main(argv=None):
    args = arguments(argv)
    run = openalex.Run(args.fresh)
    openalex.drop_old_answers()
    try:
        if args.command == "read":  # --out can be in it
            Path(args.folder).mkdir(parents=True, exist_ok=True)
        openalex.check_targets(args)
        if getattr(args, "exclude", None):  # read once, it can be a pipe
            args.exclude = set().union(*(numbers(row) for file in args.exclude for row in table(file, "id")))
        args.run(run, args)
    except (Fail, OSError) as problem:
        run.report()
        if isinstance(problem, OSError) and problem.filename and problem.strerror:
            problem = f"{problem.filename}: {problem.strerror}"
        print(f"{'LOOK' if isinstance(problem, Look) else 'ERROR'}: {problem}", file=sys.stderr)
        return 1
    run.report()
    return 0


if __name__ == "__main__":
    openalex.start(main)
