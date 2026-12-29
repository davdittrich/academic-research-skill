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
import json
import math
import os
import random
import re
import shutil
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
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext, suppress
from html.parser import HTMLParser
from pathlib import Path

import openalex
from openalex import Fail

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
    "doi": "https://doi.org",
    "inciteful": "https://incitefulmed.com/academic/mcp",
}
GAPS = {"pubmed": 0.4, "arxiv": 3, "arxiv_papers": 3, "crossref": 1, "crossref/": 0.25, "doi": 0.25, "inspire": 0.4, "s2": 1.5, "core": 6, "inciteful": 0.5,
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
CITATIONS = 9_999  # Semantic Scholar cuts an answer here without a word
SINGLE = 15  # records that Crossref gives faster one by one (0.4 s each) than in one list (5 to 19 s)
LISTS = 50  # works in one request for reference lists or registry records; Semantic Scholar cuts longer answers without a word
OPERATORS = 4  # OpenAIRE refuses a query with more
PREFIXES = 200  # in one request for replications
BATCH = 40  # identifiers in one Europe PMC query
MOST = 1_000  # rows of one source
COLUMNS = ("id", "title", "year", "authors", "source", "type", "cited_by_count", "doi", "pmid", "pmcid", "arxiv",
           "oa_url", "is_retracted", "found_in", "same_title_as", "abstract")
BRIEF = "id,title,year,source,cited_by_count,found_in"
IDS = ("doi", "pmid", "pmcid", "arxiv")
DOI = r"10\.\d{4,9}/[^\s\"<>{}]+"
ARXIV = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})"

# ---------------------------------------------------------------- requests

next_turn, turns = {}, threading.Lock()
alone = dict.fromkeys(("crossref", "doi"), threading.Lock())  # Crossref allows one open request, and doi.org passes most to it


class Redirect(urllib.request.HTTPRedirectHandler):
    """CORE forbids programs to fetch its files in any way but its interface, and disables keys for it."""

    def redirect_request(self, request, stream, code, message, headers, target):
        if CORE_FILE.match(target) and not request.full_url.startswith(URLS["core"]) and not CORE_FILE.match(request.full_url):
            raise Fail("core.ac.uk refuses programs", 403)
        return super().redirect_request(request, stream, code, message, headers, target)


opener = urllib.request.build_opener(Redirect)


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
    url = URLS.get(service, service) + path + ("?" + urllib.parse.urlencode(params) if params else "")
    if not re.match(r"https?://", url):
        raise Fail(f"not a web address: {url}")
    host = urllib.parse.urlsplit(url).netloc
    file = openalex.cache_folder() / hashlib.sha256(json.dumps([url, accept] + ([body] if body else [])).encode()).hexdigest()
    if not run.fresh:
        with suppress(OSError, EOFError):
            if time.time() - file.stat().st_mtime < openalex.KEEP:
                raw = gzip.decompress(file.read_bytes())
                run.reused += 1
                return raw
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "academic-research-skill"})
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
                    raw = response.read(LARGEST + 1)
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
        except (OSError, http.client.HTTPException, ValueError) as error:
            problem = Fail(f"{host}: {error}")
        if attempt < tries - 1:
            time.sleep(wait)
    raise problem


def fetch_json(run, service, path="", params=None, accept="application/json", body=None, tries=0):
    try:
        return json.loads(fetch(run, service, path, params, accept, tries, body=body))
    except ValueError:  # some hosts answer 200 with a page for people
        raise Fail(f"{service}: the answer is not JSON") from None


def parse_xml(raw, service):
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise Fail(f"{service}: the answer is not XML") from None


def absent(problem):
    """The host answered, and has no such record. Any other failure proves nothing."""
    return problem.code in (404, 410)


def refused(problem):
    return problem.code in (400, 401, 403)


# ---------------------------------------------------------------- identifiers and text

def bare_doi(text):
    text = text or ""
    if text.startswith("http"):
        text = re.sub(r"(10\.\d{4,9}/[^\s?#&]*)[?#&]\S*", r"\1", text)  # what follows the DOI in an address
    found = re.search(DOI, urllib.parse.unquote(text))
    if not found:
        return ""
    doi = found[0].rstrip(".,;:'")
    while doi.endswith((")", "]")) and doi.count(doi[-1]) > doi.count("(" if doi[-1] == ")" else "["):
        doi = doi[:-1].rstrip(".,;:'")
    if doi.startswith(("10.1101/", "10.64898/")):
        doi = re.sub(r"(?<=\d)v\d+(\.\w.*)?$", "", doi)  # the version in an address of bioRxiv or medRxiv
    return doi.lower()


def identify(raw):
    """{kind: value} for one identifier or address; empty when it is none."""
    text = raw.strip()
    if doi := bare_doi(text):
        paper = re.fullmatch(rf"10\.48550/arxiv\.({ARXIV.lower()})(v\d+)?", doi, re.I)
        return {"doi": f"10.48550/arxiv.{paper[1]}", "arxiv": paper[1]} if paper else {"doi": doi}
    if found := re.fullmatch(rf"(?:https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/|arxiv:)?({ARXIV})(v\d+)?(?:\.pdf)?",
                             text, re.I):
        return {"arxiv": found[1], "doi": f"10.48550/arxiv.{found[1].lower()}"}
    if found := re.search(r"\bPMC\d+", text, re.I):
        return {"pmcid": found[0].upper()}
    if found := re.fullmatch(r"(?:pmid:\s*|https?://pubmed\.ncbi\.nlm\.nih\.gov/)(\d+)/?", text, re.I):
        return {"pmid": found[1]}
    if found := re.fullmatch(r"(?:https?://(?:api\.)?openalex\.org/(?:works/)?)?(W\d+)", text, re.I):
        return {"openalex": found[1].upper()}
    return {}


def plain(node, skip=("tex-math",)):
    """The text of an XML node on one line."""
    def parts(node):
        yield node.text or ""
        for child in node:
            if local(child) not in skip:
                yield from parts(child)
            yield child.tail or ""

    return " ".join("".join(parts(node)).split()) if node is not None else ""


def local(node):
    return node.tag.rpartition("}")[2] if isinstance(node.tag, str) else ""


def untagged(text):
    return " ".join(html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>", "", text or "")).split())


def key(text):
    """Letters and digits only, without accents, to compare titles and names."""
    text = unicodedata.normalize("NFKD", untagged(text)).lower().replace("&", "and")
    return "".join(c for c in text if c.isalnum())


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

def translate(query, term=str, negation="NOT"):
    """Write the query for one source: `term` marks each word or phrase, and side by side means AND."""
    out = []
    for token in re.findall(r'"[^"]*"|[()]|[^\s()"]+', query):
        if token in ("and", "or", "not"):
            raise Fail("write AND, OR and NOT in capital letters")
        if token == "NOT" and out[-1:] == ["AND"]:
            out.pop()
        if token not in ("AND", "OR", "NOT", ")") and out and out[-1] not in ("AND", "OR", negation, "("):
            out.append("AND")
        out.append(negation if token == "NOT" else token if token in ("AND", "OR", "(", ")") else term(token))
    if query.count('"') % 2 or query.count("(") != query.count(")"):
        raise Fail("a quotation mark or a bracket is not closed")
    levels = [set()]
    for token in out:
        if token == "(":
            levels.append(set())
        elif token == ")":
            levels.pop()
        elif token in ("AND", "OR", negation):
            levels[-1].add(token == "OR")
        if len(levels[-1]) > 1:
            raise Fail("AND beside OR needs brackets, as in (a OR b) AND c: the sources read it differently. Words side by side mean AND")
    return re.sub(r"\( | \)", lambda m: m[0].strip(), " ".join(out))


def from_openalex(run, query, own, since, until, limit):
    asked = own or translate(query)
    params = {"search.title_abstract_keywords": asked, "rerank": "true",
              "select": openalex.WORK_FIELDS + ",ids,abstract_inverted_index"}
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


def openalex_row(work):
    ids = work.get("ids") or {}
    row = openalex.compact_work(work, True)
    doi = identify(row["doi"] or "")
    return {**row, "pmid": (ids.get("pmid") or "").rpartition("/")[2], "pmcid": pmcid(ids.get("pmcid")),
            "doi": doi.get("doi", ""), "arxiv": doi.get("arxiv", "")}


def pmcid(text):
    digits = re.sub(r"\D", "", (text or "").rpartition("/")[2])
    return "PMC" + digits if digits else ""


def from_pubmed(run, query, own, since, until, limit):
    asked = own or translate(query, lambda term: term + "[tiab]")
    if since or until:
        asked = f"({asked}) AND {since or 1000}:{until or 3000}[dp]"
    found = fetch_json(run, "pubmed", "/esearch.fcgi", {
        "db": "pubmed", "term": asked, "retmax": limit, "retmode": "json", "sort": "relevance"}).get("esearchresult", {})
    if "ERROR" in found or "idlist" not in found:
        raise Fail(f"pubmed: {found.get('ERROR', 'no result list')}")
    lost = [phrase for group in ("errorlist", "warninglist") for name, phrases in (found.get(group) or {}).items()
            if name != "outputmessages" for phrase in phrases]
    if lost:
        run.warn(f"pubmed ignored: {'; '.join(lost)}")
    rows = []
    for start in range(0, len(found["idlist"]), 200):
        ids = ",".join(found["idlist"][start:start + 200])
        answer = fetch(run, "pubmed", "/efetch.fcgi", {"db": "pubmed", "id": ids, "retmode": "xml"})
        rows += map(pubmed_row, parse_xml(answer, "pubmed").findall("PubmedArticle"))
    return asked, int(found["count"]), rows


def pubmed_row(article):
    ids = {node.get("IdType"): (node.text or "").strip()
           for node in article.findall("PubmedData/ArticleIdList/ArticleId")}
    paper = article.find("MedlineCitation/Article")
    dates = [plain(paper.find(path)) for path in ("Journal/JournalIssue/PubDate", "ArticleDate")]
    year = re.search(r"\b(1[6-9]|20)\d\d", " ".join(dates))
    kinds = [plain(node) for node in paper.findall("PublicationTypeList/PublicationType")]
    sections = [": ".join(filter(None, [node.get("Label"), plain(node)])) for node in paper.findall("Abstract/AbstractText")]
    authors = [plain(a.find("CollectiveName")) or f"{plain(a.find('ForeName'))} {plain(a.find('LastName'))}"
               for a in paper.findall("AuthorList/Author")]
    return {"title": plain(paper.find("ArticleTitle")), "year": year and int(year[0]), "authors": people(authors),
            "source": plain(paper.find("Journal/Title")), "type": "; ".join(kinds[:3]).lower(),
            "doi": bare_doi(ids.get("doi")), "pmid": plain(article.find("MedlineCitation/PMID")),
            "pmcid": pmcid(ids.get("pmc")), "is_retracted": "Retracted Publication" in kinds,
            "abstract": " ".join(sections)}


def europepmc(run, query, limit, **more):
    answer = fetch_json(run, "europepmc", "", {"query": query, "format": "json", "resultType": "core",
                                               "pageSize": limit, **more})
    if "resultList" not in answer:
        raise Fail(f"europepmc: {answer.get('errMsg', 'no result list')}")
    return answer


def from_europepmc(run, query, own, since, until, limit):
    asked = own or translate(query, lambda term: f"TITLE_ABS:{term}")
    if since or until:
        asked = f"({asked}) AND PUB_YEAR:[{since or 1000} TO {until or 3000}]"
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
    asked = own or translate(query, lambda term: "all:" + (term if term[0] == '"' or "-" not in term else f'"{term}"'),
                             "ANDNOT")
    if since or until:
        asked = f"({asked}) AND submittedDate:[{since or 1991}01010000 TO {until or 2100}12312359]"
    feed = parse_xml(fetch(run, "arxiv", "", {"search_query": asked, "max_results": limit}), "arxiv")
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
    asked = own or translate(query)
    if since or until:
        asked = f"({asked}) AND date:[{since or 1000} TO {until or 3000}]"
    answer = fetch_json(run, "econbiz", "", {"q": asked, "size": limit})
    if "hits" not in answer:
        raise Fail("econbiz: no result list")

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
    asked = own or translate(query, lambda term: f"(title:{term} OR description:{term})")
    if since or until:
        asked = f"({asked}) AND publicationdateyear:[{since or 1000} TO {until or 3000}]"
    answer = fetch_json(run, "eric", "", {"search": asked, "format": "json", "rows": limit}).get("response")
    if not answer:
        raise Fail("eric: no result list")
    rows = [{"title": untagged(doc.get("title")), "year": doc.get("publicationdateyear"),
             "authors": people(map(given_first, doc.get("author") or [])), "source": doc.get("source"),
             "type": "; ".join(doc.get("publicationtype") or []).lower(), **identify(bare_doi(doc.get("url") or "")),
             "abstract": untagged(doc.get("description"))} for doc in answer["docs"]]
    return asked, answer["numFound"], rows


def from_s2(run, query, own, since, until, limit):
    signs = {"AND ": "+ ", "OR ": "| ", "NOT ": "-"}
    asked = own or re.sub(r'"[^"]*"|(?<![^\s(])(?:AND|OR|NOT) ', lambda m: signs.get(m[0], m[0]),
                          translate(query, lambda term: term if term[0] == '"' or "-" not in term else f'"{term}"'))
    params = {"query": asked, "sort": "citationCount:desc",  # its default order is by paper number
              "fields": S2_FIELDS}
    if since or until:
        params["year"] = f"{since or ''}-{until or ''}"
    answer = fetch_json(run, "s2", "/paper/search/bulk", params)
    if "data" not in answer:
        raise Fail("s2: no result list")
    return asked, answer.get("total"), [s2_row(paper) for paper in answer["data"][:limit]]


S2_FIELDS = "title,year,authors,venue,publicationTypes,citationCount,externalIds,openAccessPdf,abstract"


def s2_row(paper):
    ids = paper.get("externalIds") or {}
    kinds = paper.get("publicationTypes") or []
    return {"title": untagged(paper.get("title")), "year": paper.get("year"), "source": paper.get("venue"),
            "authors": people(author.get("name") for author in paper.get("authors") or []),
            "type": re.sub(r"\B(?=[A-Z])", " ", "; ".join(kinds[:3])).lower(), "cited_by_count": paper.get("citationCount"),
            **identify("arxiv:" + ids.get("ArXiv", "")), **identify(ids.get("DOI", "")), "pmid": ids.get("PubMed"),
            "pmcid": pmcid("/" + ids.get("PubMedCentral", "")), "oa_url": (paper.get("openAccessPdf") or {}).get("url"),
            "abstract": untagged(paper.get("abstract"))}


def at_top(query, word):
    """Split at the ANDs or the ORs outside all brackets. A NOT starts a part too, and stays with it."""
    parts, depth = [[]], 0
    for token in re.findall(r'"[^"]*"|[()]|[^\s()"]+', query):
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
        return inner if part[0] == "(" and all(inner[:n].count("(") >= inner[:n].count(")") for n in range(len(inner))) else part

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
        for page in range(1, -(-limit // size) + 1):
            answer = fetch_json(run, "openaire", "", {"search": part, "page": page, **params})
            if page == 1:
                totals.append(answer["header"]["numFound"])
            yield from ((record["id"], openaire_row(record)) for record in answer["results"])  # only roughly in order; sorting finds less
            if len(answer["results"]) < size:
                return

    rows = {}
    for name, row in heapq.merge(*map(walk, parts), key=lambda pair: -pair[1]["cited_by_count"]):  # reads a page when it needs it
        rows.setdefault(name, row)
        if len(rows) == limit:
            break
    return asked + (f" (asked in {len(parts)} parts, a hit can count in each)" if len(parts) > 1 else ""), sum(totals), list(rows.values())


def openaire_row(record):
    """One record stands for all versions of a paper."""
    copies, ids = record.get("instances") or [], {}
    for one in [record, *copies]:
        for number in (one.get("pids") or []) + (one.get("alternateIdentifiers") or []):
            found = {"pmid": number["value"]} if number["scheme"] == "pmid" else identify(number["value"]) if number["scheme"] in ("doi", "pmc", "arXiv") else {}
            ids = {**found, **ids}
    return {"title": untagged(record.get("mainTitle")), "year": int((record.get("publicationDate") or "0")[:4]) or None,
            "authors": people(given_first(one["fullName"]) for one in record.get("authors") or []),
            "source": (record.get("container") or {}).get("name") or "", "type": (copies[0].get("type") or "").lower() if copies else "",
            "cited_by_count": int(((record.get("indicators") or {}).get("citationImpact") or {}).get("citationCount") or 0), **ids,
            "abstract": untagged(max(filter(None, record.get("descriptions") or []), key=len, default=""))}


def core(run, query, limit, **more):
    # 301 without the last slash; two tries, because a query that is too much for it takes 30 seconds to fail
    answer = fetch_json(run, "core", "/search/works/", {"q": query, "limit": limit, **more}, tries=2)
    if "results" not in answer:
        raise Fail(f"core: {answer.get('message', 'no result list')}")
    return answer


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
            feed = parse_xml(fetch(run, "nep", f"/nep-{code}.rss.xml"), "nep")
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


CROSSREF_FIELDS = "DOI,title,subtitle,author,issued,container-title,type,is-referenced-by-count,abstract"


def from_crossref(run, query, own, since, until, limit):
    """It has no AND, OR and NOT: it ranks by the words, so the first rows are the good ones."""
    asked = own or " ".join(dict.fromkeys(re.findall(r'[^\s()"]+', re.sub(
        r'\bNOT\s+("[^"]*"|\([^)]*\)|\S+)|\b(?:AND|OR)\b', " ", query))))
    params = {"query.bibliographic": asked, "rows": limit,
              "select": CROSSREF_FIELDS}
    if since or until:
        params["filter"] = ",".join(f"{side}-pub-date:{year}" for side, year in (("from", since), ("until", until)) if year)
    answer = fetch_json(run, "crossref", "", params)["message"]
    return asked, answer.get("total-results"), [crossref_row(record) for record in answer["items"]]


def registered_works(run, works, fields, lost="some papers or their reference lists are missing"):
    """The Crossref records of the DOIs among the works. `lost` says what a silent Crossref means for the caller."""
    dois = [work for work in works if work.startswith("10.") and "," not in work]  # a comma parts the filters
    for start in range(0, len(dois), LISTS):
        batch = dois[start:start + LISTS]
        try:
            yield from fetch_json(run, "crossref", "", {"filter": ",".join(f"doi:{doi}" for doi in batch), "rows": len(batch),
                                                        "select": fields})["message"]["items"]
        except Fail as problem:
            run.warn(f"Crossref did not answer, {lost}: {problem}")
            return


def crossref_row(record):
    known = facts(record)
    names = [" ".join(filter(None, [name.get("given"), name.get("family") or name.get("name")])) for name in record.get("author") or []]
    return {"title": known["title"], "year": next(iter(known["years"]), None), "authors": people(names),
            "source": untagged(first(record.get("container-title"))), "type": (record.get("type") or "").replace("-", " "),
            "cited_by_count": record.get("is-referenced-by-count"), **identify(record["DOI"]), "abstract": untagged(record.get("abstract"))}


def from_inspire(run, query, own, since, until, limit):
    asked = own or re.sub(r'"[^"]*"|\b(?:AND|OR|NOT)\b', lambda m: m[0] if m[0][0] == '"' else m[0].lower(),
                          translate(query, lambda term: f"(title {term} or abstract {term})"))
    for sign, year in ((">=", since), ("<=", until)):
        asked += f" and date {sign} {year}" if year else ""
    answer = fetch_json(run, "inspire", "", {
        "q": asked, "size": limit, "sort": "mostcited",
        "fields": "titles,dois,arxiv_eprints,abstracts.value,first_author.full_name,publication_info.year,"
                  "publication_info.journal_title,citation_count,document_type,earliest_date"})
    if "hits" not in answer:
        raise Fail("inspire: no result list")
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
           "crossref": from_crossref, "inspire": from_inspire, "nep": from_nep}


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
        for kind in IDS:
            if value := str(record.get(kind) or "").lower():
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
    row["cited_by_count"] = max((record.get("cited_by_count") or 0 for _, record in members), default=0)
    row["is_retracted"] = any(record.get("is_retracted") for _, record in members)
    row["found_in"] = "+".join(dict.fromkeys(source for source, _ in members if source))
    if not row["id"]:
        row["id"] = row["doi"] or (f"pmid:{row['pmid']}" if row["pmid"] else row["pmcid"] or row["oa_url"] or row["title"])
    return row


def details(run, rows):
    """Looked-up records for what the found ones lack: OpenAlex ID, citations, abstract."""
    lists = []

    def batches(values, size):
        return [values[start:start + size] for start in range(0, len(values), size)]

    jobs = []
    unknown = [row for row in rows if not re.fullmatch(r"W\d+", row["id"])]
    for kind, values in (("doi", [row["doi"] for row in unknown if row["doi"] and not re.search(r"[,|]", row["doi"])]),
                         ("pmid", [row["pmid"] for row in unknown if row["pmid"] and not row["doi"]])):
        jobs += [("openalex", f"{kind}:{'|'.join(batch)}", len(batch)) for batch in batches(values, openalex.PAGE)]
    bare = [f"(EXT_ID:{row['pmid']} AND SRC:MED)" if row["pmid"] else f'DOI:"{row["doi"]}"'
            for row in rows if not row["abstract"] and (row["pmid"] or row["doi"])]
    jobs += [("europepmc", " OR ".join(batch), len(batch) * 2) for batch in batches(bare, BATCH)]

    def look(job):
        service, query, size = job
        try:
            if service == "openalex":
                fields = openalex.WORK_FIELDS + ",ids,abstract_inverted_index"
                answer = openalex.call(run, "/works", {"filter": query, "per_page": size, "select": fields})
                return [openalex_row(work) for work in answer["results"]]
            return [europepmc_row(record) for record in europepmc(run, query, size)["resultList"]["result"]]
        except Fail as problem:
            run.warn(f"some rows lack details: {problem}")
            return []

    with ThreadPoolExecutor(4) as workers:
        lists += [(None, part) for part in workers.map(look, jobs)]
    return lists


def table(file, *columns):
    """The rows of a CSV file. Excel puts a mark before the first column name."""
    with open(file, newline="", encoding="utf-8-sig") as stream:
        rows = csv.DictReader(stream)
        if not {*columns} <= {*(rows.fieldnames or ())}:
            raise Fail(f"{file} needs the columns {' and '.join(columns)}")
        return list(rows)


def listed_ids(files):
    """Every identifier in the id columns of earlier result files."""
    return set().union(*(numbers(row) for file in files for row in table(file, "id")))


# ---------------------------------------------------------------- rank and similar

MARKS = ("include", "unsure", "exclude")


def screened(run, args):
    """The papers of the files, the marks as {id: (mark, reason)}, and for each paper the id of its mark or None."""
    lists = []
    for file in args.files:
        rows = table(file, "id", "title")
        for row in rows:  # a file holds text only
            row.update(year=int(row.get("year") or 0) or None, cited_by_count=int(row.get("cited_by_count") or 0),
                       is_retracted=row.get("is_retracted") == "True")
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
    for row in (row for _, rows in lists for row in rows):
        for mark in numbers(row) & marks.keys():
            names.update(dict.fromkeys(numbers(row), mark))
    papers = merge(lists)
    marked = [next((names[name] for name in sorted(numbers(row)) if name in names), None) for row in papers]
    if lost := marks.keys() - set(marked):
        run.warn(f"marked, but not in the files: {' '.join(sorted(lost))}")
    return papers, marks, marked


def cited_works(run, papers):
    """{position in `papers`: OpenAlex record with the works it cites and its authors}, for the papers that OpenAlex knows."""
    place, wanted = {}, collections.defaultdict(list)
    for n, paper in enumerate(papers):
        ids = {**identify(paper["id"]), **{kind: paper[kind] for kind in IDS if paper[kind]}}
        kind = next((kind for kind in ("openalex", "doi", "pmid") if ids.get(kind) and not re.search(r"[,|]", ids[kind])), None)
        if kind:
            place[kind, ids[kind].lower()] = n
            wanted[kind].append(ids[kind])
    asked = [f"{kind}:{'|'.join(values[start:start + openalex.PAGE])}"
             for kind, values in wanted.items() for start in range(0, len(values), openalex.PAGE)]

    def look(query):
        return openalex.call(run, "/works", {"filter": query, "per_page": openalex.PAGE, "select": "id,ids,doi,referenced_works,authorships"})["results"]

    with openalex.pool() as workers:
        works = [work for part in workers.map(look, asked) for work in part]
    known = {}
    for work in works:
        for name in (("openalex", openalex.short(work["id"]).lower()), ("doi", bare_doi(work["doi"])),
                     ("pmid", (work["ids"].get("pmid") or "").rpartition("/")[2])):
            if name in place:
                known[place[name]] = work
    return known


def rank(run, args):
    """Papers without a mark, best first: near the included ones in words and cited works, far from the excluded ones, early in the files."""
    papers, marks, marked = screened(run, args)
    kinds = {mark: [n for n, name in enumerate(marked) if name and marks[name][0] == mark] for mark in MARKS}
    reasons = collections.Counter(marks[marked[n]][1] or "no reason" for n in kinds["exclude"])
    left = [n for n, name in enumerate(marked) if name is None]
    dry = next((n for n, (mark, _) in enumerate(reversed(marks.values())) if mark == "include"), len(marks))
    why = f" ({', '.join(f'{reason} {count}' for reason, count in reasons.most_common())})" if reasons else ""
    print(f"# {len(papers):,} papers: {len(kinds['include'])} included, {len(kinds['unsure'])} unsure, {len(kinds['exclude'])} excluded{why}, "
          f"{len(left):,} to screen; {dry} in a row not included", file=sys.stderr)
    order = left
    if kinds["include"]:
        texts = {n: openalex.word_counts({"display_name": f"{row['title']} {row['abstract']}"}) for n, row in enumerate(papers)}
        likeness = openalex.similar(texts, set(kinds["include"]), {}, kinds["exclude"])
        try:
            works = cited_works(run, papers)
            links = {n: collections.Counter([works[n]["id"], *works[n]["referenced_works"]] if n in works else ()) for n in texts}
            for n, score in openalex.similar(links, set(kinds["include"]), {}, kinds["exclude"]).items():
                likeness[n] += score
            print(f"# cited works known for {sum(bool(work['referenced_works']) for work in works.values()):,} of {len(papers):,} papers", file=sys.stderr)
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


def reference_lists(run, works):
    """{work: names of the works it cites}, from Semantic Scholar, or from Crossref where that has none; and {work: its own name}."""
    lists, names = {}, {}
    for start in range(0, len(works), LISTS):
        batch = works[start:start + LISTS]
        for work, paper in zip(batch, s2_batch(run, batch, "externalIds,references.externalIds")):
            lists[work] = {s2_name(other) for other in (paper or {}).get("references") or []} - {""}
            names[work] = s2_name(paper or {})
    for record in registered_works(run, [work for work in works if not lists[work]], "DOI,reference"):
        lists[record["DOI"].lower()] = {bare_doi(other.get("DOI")) for other in record.get("reference") or []} - {""}
    return lists, names


def similar(run, args):
    """Papers that are cited together with the seeds, from the reference lists of Semantic Scholar and Crossref."""
    names = {}
    for raw in dict.fromkeys(sys.stdin.read().split() if args.ids == ["-"] else args.ids):
        ids = identify(raw)
        if work := ids.get("openalex"):  # a lookup of one work costs nothing
            try:
                ids = openalex_row(openalex.call(run, f"/works/{work}", {"select": "id,ids,doi,display_name"}))
            except Fail as problem:
                run.warn(f"{raw}: {problem}")
        names[raw] = next((f"{kind.upper()}:{str(ids[kind]).removeprefix('PMC')}" for kind in reversed(IDS) if ids.get(kind)), None)

    asked = [raw for raw in names if names[raw]]
    fields = "externalIds,citations.externalIds"
    answers = s2_batch(run, [names[raw] for raw in asked], fields) if asked else []
    if len(asked) > 1 and sum(len(paper.get("citations") or []) for paper in answers if paper) >= CITATIONS:
        answers = [s2_batch(run, [names[raw]], fields)[0] for raw in asked]
    seeds = dict(zip(asked, answers))
    if lost := [raw for raw in names if not seeds.get(raw)]:
        run.warn(f"not in Semantic Scholar: {' '.join(lost)}")

    known = {s2_name(paper) for paper in seeds.values() if paper}
    if not known:
        raise Fail("Semantic Scholar knows no seed")
    counts = collections.Counter(filter(None, (s2_name(work) for paper in seeds.values() if paper for work in paper.get("citations") or [])))
    citing = [work for work, _ in counts.most_common(CITERS)]

    lists, _ = reference_lists(run, citing)
    if empty := sum(not members for members in lists.values()):
        run.warn(f"{empty} of {len(citing)} citing works have no reference list in Semantic Scholar or Crossref")
    scores = openalex.cocited([{work, *members} for work, members in lists.items() if members], known)
    order = sorted(scores, key=lambda work: (-scores[work][0], work))[:MOST // 2]  # one request takes 500
    answers = s2_batch(run, order, S2_FIELDS) if order else []
    found = dict(zip(order, answers))
    others = {record["DOI"].lower(): crossref_row(record)
              for record in registered_works(run, [work for work in order if not found[work]], CROSSREF_FIELDS)}
    rows = [s2_row(paper) if paper else others.get(work) or identify(work) for work, paper in found.items()]
    query = f"cited together with {' '.join(asked)}"
    print(f"# s2 citations: best {len(rows)} of {len(scores):,} read | {query}", file=sys.stderr)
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
    people_view = args.show in ("authors", "journals", "institutions")
    filters = {name: value for name, value in (("year_from", args.since), ("year_to", args.until), ("title_all", (args.title or "").split())) if value}
    if args.limit > VIEW:
        raise Fail(f"--limit is at most {VIEW}")
    if filters and args.show in ("similar", "cited"):
        raise Fail(f"--show {args.show} takes no --since, --until and --title")
    if people_view and (args.exclude or args.known or args.log):
        raise Fail(f"--exclude, --known and --log are for papers, not for --show {args.show}")
    seeds = [seed(raw) for raw in dict.fromkeys(sys.stdin.read().split() if args.ids == ["-"] else args.ids)]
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
    print(f"# inciteful {args.show}: best {len(rows)}{f' in a network of {size:,} papers' if size else ''} | {state}", file=sys.stderr)
    if people_view:
        def number(row):  # as oa list takes it; 0 stands for unknown
            for name, letter in (("author_id", "A"), ("affiliation_id", "I")):
                if str(row.get(name) or 0) != "0":
                    return f"{letter}{row[name]}"
            return ""

        openalex.write(run, args, [
            {"id": number(row), "name": row.get("author_name") or row.get("affiliation") or row.get("journal"), "papers": row["num_papers"],
             "weight": round(row["total_page_rank"], 4)} for row in rows[:args.limit]])
        return
    found = {row["id"]: row for row in map(inciteful_row, rows)}
    if found:
        try:  # abstract, open copy, retraction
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
    print(f"# inciteful: {len(answer['paths'])} paths | graph of {answer['provenance'].get('recent_tier')}", file=sys.stderr)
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
    if args.marks:
        papers = [paper for paper, name in zip(papers, marked) if name and marks[name][0] == "include"]
    if not papers:
        raise Fail("no paper to draw")
    if len(papers) > MAPPED:
        raise Fail(f"{len(papers):,} papers are too many for a picture, {MAPPED} at most; take the included ones with --marks")
    known, lists = None, {}  # lists: {position: names of the works it cites}
    place = {name: n for n, paper in enumerate(papers) for name in numbers(paper)}
    try:
        known = cited_works(run, papers)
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
    missing = collections.Counter(other for members in lists.values() for other in members if other not in place and re.match(r"10\.|https:", other))
    order = sorted(range(len(papers)), key=lambda n: (-cited[n], -papers[n]["cited_by_count"]))
    names = [f"{surname(paper['authors']).title() or 'No author'} {paper['year'] or ''}{' RETRACTED' if paper['is_retracted'] else ''}".strip()
             for paper in papers]
    base = ", ".join(f"{papers[n]['id']} {names[n]} ({cited[n]})" for n in order[:5] if cited[n])
    print(f"# map: {len(papers)} papers, {len(links)} citations between them; most cited here: {base or 'none'}", file=sys.stderr)
    if common := {work: count for work, count in missing.most_common(MISSING) if count > 1}:
        print("# not among them, but cited by several of them:", file=sys.stderr)
        titles = named_works(run, common, known is not None)
        for work, count in common.items():
            print(f"#   by {count}: {' '.join(titles.get(work) or [openalex.short(work)])}", file=sys.stderr)
    if apart := [f"{papers[n]['id']} {names[n]}" for n in order if not cited[n] + citing[n] and lists.get(n)]:
        print(f"# no link to the others: {', '.join(apart)}", file=sys.stderr)
    if known is None:
        run.warn("retracted sources and shared authors not checked")
    else:
        origins(run, papers, names, known)
    if silent := [f"{papers[n]['id']} {names[n]}" for n in order if not lists.get(n)]:
        run.warn(f"no reference list, so lines are missing: {', '.join(silent)}")
    Path(args.out).write_text(drawn(papers, names, links, cited, citing, order), encoding="utf-8")
    run.rows = len(papers)


def named_works(run, works, in_openalex):
    """{work: (its identifier, its title)}, for the works that a map misses."""
    try:
        if not in_openalex:
            return {record["DOI"].lower(): (record["DOI"].lower(), untagged(first(record.get("title"))))
                    for record in registered_works(run, list(works), "DOI,title", "some titles are missing")}
        found = openalex.call(run, "/works", {"filter": f"openalex:{'|'.join(map(openalex.short, works))}", "per_page": openalex.PAGE,
                                              "select": "id,doi,display_name"})["results"]
        return {work["id"]: (bare_doi(work["doi"]) or openalex.short(work["id"]), untagged(work["display_name"])) for work in found}
    except Fail as problem:
        run.warn(f"some titles are missing: {problem}")
        return {}


def origins(run, papers, names, works):
    """Notes on support that is not independent: retracted works that the papers cite, and papers joined by shared authors."""
    def named(members):
        return ", ".join(f"{papers[n]['id']} {names[n]}" for n in sorted(members))

    try:
        ids = [openalex.short(work["id"]) for work in works.values()]
        for start in range(0, len(ids), openalex.PAGE):
            answer = openalex.call(run, "/works", {"filter": f"is_retracted:true,cited_by:{'|'.join(ids[start:start + openalex.PAGE])}",
                                                   "per_page": openalex.PAGE, "select": "id,doi,display_name"})
            if answer["meta"]["count"] > len(answer["results"]):
                run.warn(f"{answer['meta']['count']} retracted works are cited, only {len(answer['results'])} are named")
            for pulled in answer["results"]:
                members = [n for n in list(works)[start:start + openalex.PAGE] if pulled["id"] in works[n]["referenced_works"]]
                print(f"# retracted, but cited by {named(members)}: {bare_doi(pulled['doi']) or openalex.short(pulled['id'])} "
                      f"{untagged(pulled['display_name'])}", file=sys.stderr)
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
            print(f"# joined by shared authors, {len(members)} of {len(papers)}: {named(members)}", file=sys.stderr)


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
        x, y, end = spot[n][0] + radius(n) + 2, spot[n][1] + 4, spot[n][0] + radius(n) + 2 + 6.5 * len(names[n])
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

def exported(file):
    """The records of an export file: RIS, its PubMed form, or BibTeX."""
    text = Path(file).read_text(encoding="utf-8-sig", errors="replace")
    records, last = [], None
    if re.match(r"\s*@", text):
        for entry in bibtex(text):
            records.append({**{name: [value] for name, value in entry.items()}, "AU": re.split(r"\s+and\s+", entry.get("author", ""))})
    for line in text.splitlines() if not records else ():
        if tag := re.match(r"([A-Z][A-Z0-9 ]{3})-(?: |$)(.*)", line):
            name = tag[1].strip()
            if name in ("TY", "PMID"):
                records.append(collections.defaultdict(list))
            last = records[-1][name] if records else []
            last.append(tag[2].strip())
        elif line.strip() and last:
            last[-1] += " " + line.strip()  # a long value goes on in the next line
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
                **identify(bare_doi(value("DO", "doi") or numbers)), "pmid": value("PMID", "pmid"), "pmcid": pmcid("/" + value("PMC")),
                "oa_url": value("UR", "url"), "abstract": untagged(value("AB", "N2", "abstract"))}

    return [row(record) for record in records]


def search(run, args):
    own = {}
    for text in args.own:
        source, _, query = text.partition("=")
        own[source] = query
    names = list(dict.fromkeys([*args.sources.split(","), *own])) if args.query or own or not args.add else []
    if wrong := [name for name in names if name not in SOURCES]:
        raise Fail(f"unknown source {', '.join(wrong)}; there are: {', '.join(SOURCES)}")
    if args.limit > MOST:
        raise Fail(f"--limit is at most {MOST} for each source; narrow the query, or use openalex.py for a large set")
    if not args.query and set(names) - own.keys():
        raise Fail("give a query, or --own SOURCE=QUERY for each source")
    translate(args.query or "")  # a broken query stops here, not once for each source
    added = [(Path(file).name, exported(file)) for file in args.add]

    def ask(name):
        try:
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
            print(f"# {name}: {len(rows):,} of {total or 0:,} read | {query}", file=sys.stderr)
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


def deliver(run, args, lines, lists, limit=None):
    """Merge, complete, compare with the known papers, log and write."""
    read = listed_ids(args.exclude)
    rows = merge(lists + details(run, merge(lists)))
    if args.known:
        present = set().union(*map(numbers, rows))
        lost = [raw for raw in args.known if not present & {str(v).lower() for v in identify(raw).values()}]
        print(f"# known papers found: {len(args.known) - len(lost)} of {len(args.known)}", file=sys.stderr)
        if lost:
            run.warn(f"known papers not found: {' '.join(lost)}")
    new = [row for row in rows if not numbers(row) & read][:limit]
    if args.log:
        log(args, lines, len(rows), len(new))
    args.columns = args.columns or (None if args.out else BRIEF)
    openalex.write(run, args, new)


def log(args, lines, merged, new):
    """Append what a methods section needs."""
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
    since, until = getattr(args, "since", None), getattr(args, "until", None)
    span = f"{since or ''}-{until or ''}" if since or until else "all"
    header = not Path(args.log).exists()
    with open(args.log, "a", encoding="utf-8") as stream:
        if header:
            stream.write("| UTC | Source | Query as sent | Years | Hits | Read |\n|---|---|---|---|---|---|\n")
        for name, query, total, count in lines:
            stream.write(f"| {today} | {name} | `{query.replace('|', chr(92) + '|')}` | {span} | {total} | {count} |\n")
        stream.write(f"| {today} | merged | {merged} papers after removing duplicates, {new} new | | | |\n")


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
                    lines.append("#" * min(depth, 6) + " " + text)
            elif tag in ("p", "disp-formula", "disp-quote", "verse-group"):
                lines.append(plain(child))
            elif tag == "table-wrap":
                lines.append(" ".join(filter(None, [plain(child.find("{*}label")), plain(child.find("{*}caption"))])))
                for row in child.iter():
                    if local(row) == "tr":
                        lines.append(" | ".join(plain(cell) for cell in row))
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
        start = next((n for n, line in enumerate(self.lines) if line.startswith("# ")), -1)  # before it: page controls
        self.lines = [re.sub(r"^#+ Abstract$", "## Abstract", line) for line in self.lines[start + 1:]]

    def flush(self):
        if text := " ".join("".join(self.part).split()):
            self.lines.append(self.mark + text)
        self.part, self.mark = [], ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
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
        elif tag in ("td", "th"):
            self.part.append(" | ")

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


PAGE = re.compile(r"\[page (\d+)\]")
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
    pages = [[line.strip() for line in page.splitlines()] for page in (text or "").split("\f")]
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
    marks = headings(lines)
    return [marks.get(n, "") + line for n, line in enumerate(lines) if line]


def headings(lines):
    """{place: "## " or "### "} of the lines that are probably headings: known names, and numbers that run 1, 2, 3."""
    full = [n for n, line in enumerate(lines) if line and not PAGE.fullmatch(line)]
    free = lambda n: not 0 <= n < len(lines) or not lines[n]
    bare = lambda line: re.sub(r"^\W*\d+\W*|\d+", "", line)
    often = collections.Counter(bare(line) for line in lines if line)
    names, found = {}, []  # found: (place, place of the title, number, number below it, is Roman, weight)
    for this, after in zip(full, full[1:] + [len(lines)]):
        line = re.sub(r"\b([A-Z]) (?=[A-Z]{2})", r"\1", lines[this])  # small capitals come out as I NTRODUCTION
        if len(line) > 100:
            continue
        if (name := SECTION.fullmatch(line.rstrip(".: "))) and often[bare(lines[this])] < 4 and (free(this - 1) or free(this + 1) or line.isupper()):
            names[this] = name
        if not (match := NUMBERED.match(line + " ")):
            continue
        at, title = this, match[4].strip()
        if not title and after - this < 3 and after < len(lines) and free(after + 1):  # the number has a line of its own
            at, title = after, re.sub(r"\b([A-Z]) (?=[A-Z]{2})", r"\1", lines[after])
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


def pdf_lines(file):
    """Text of a PDF file by pdftotext, or None when the program is not installed."""
    if not shutil.which("pdftotext"):
        return None
    try:
        done = subprocess.run(["pdftotext", "-enc", "UTF-8", str(file), "-"], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise Fail(f"pdftotext needs too long for {file.name}") from None
    if done.returncode:
        raise Fail(f"pdftotext cannot read {file.name}")
    return text_lines(done.stdout.decode("utf-8", "replace"))


def core_text(run, link):
    """The text in CORE's record of a file. The file itself is behind a page that tests for people, also through its interface."""
    record = fetch_json(run, "core", f"/outputs/{CORE_FILE.match(link)[1]}") if secret("core") else {}
    if lines := text_lines(record.get("fullText")):
        return lines
    raise Fail("core.ac.uk refuses programs", 403)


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
            fields = openalex.WORK_FIELDS + ",ids,abstract_inverted_index,best_oa_location,locations"
            work = openalex.call(run, "/works/" + urllib.parse.quote(name, safe=":/"), {"select": fields})
        except Fail as problem:
            if not absent(problem):
                troubles.append(str(problem))
            return
        fill(openalex_row(work))
        for place in [work.get("best_oa_location") or {}, *(work.get("locations") or [])]:
            if place.get("is_oa"):
                address = place.get("landing_page_url") or ""
                paper["links"] += filter(None, [place.get("pdf_url"), address if address.endswith(".pdf") else ""])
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


def full_text(run, paper, folder, name, troubles):
    """(route, lines) of the first open copy that can be read; lines are None for a PDF without a converter."""
    def attempt(route, get, link=""):
        try:
            lines = get()
            if lines is None or lines:
                return route, lines
        except Fail as problem:
            if refused(problem):
                paper.setdefault("by_hand", link or route)
            elif not absent(problem):
                troubles.append(str(problem))

    def from_pmc():
        listing = parse_xml(fetch(run, "pmc", "/", {"list-type": 2, "prefix": paper["pmcid"] + "."}), "pmc")
        files = [plain(node) for node in listing.iter() if local(node) == "Key" and plain(node).endswith(".xml")]
        newest = max(files, key=lambda file: int(re.search(r"\.(\d+)/", file)[1]), default=None)
        return jats(fetch(run, "pmc", "/" + newest)) if newest else []

    def from_biorxiv():
        for server in ("biorxiv", "medrxiv"):
            versions = fetch_json(run, "biorxiv", f"/{server}/{paper['doi']}").get("collection") or []
            if versions:
                return jats(fetch(run, versions[-1]["jatsxml"]))
        return []

    def from_pdf(link):
        if CORE_FILE.match(link):
            return core_text(run, link)
        raw = fetch(run, link, tries=2, timeout=20)  # one of many hosts; a slow one must not hold the rest
        if b"%PDF" not in raw[:1024]:
            return []  # a landing page
        file = folder / f"{name}.pdf"
        file.write_bytes(raw)
        return pdf_lines(file)

    def from_arxiv_page(number):
        return Page(fetch(run, "arxiv_papers", f"/html/{number}").decode("utf-8", "replace")).lines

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
    if re.match(r"10\.(1101|64898)/", paper.get("doi") or "") and (found := attempt("bioRxiv/medRxiv", from_biorxiv)):
        return found
    for link in dict.fromkeys(pdf_links()):
        if found := attempt(f"PDF {urllib.parse.urlsplit(link).netloc}", lambda: from_pdf(link), link):
            return found
    if number := paper.get("preprint"):
        if found := attempt("arXiv preprint of the article", lambda: from_arxiv_page(number)):
            return found
    return None, []


def without_text(found):
    return [one for one in found if one["lines"] == [] and one["paper"].get("doi")]


def add_s2_texts(run, found, folder):
    """Try the open copies that Semantic Scholar knows, asked for in one request for up to 500 papers."""
    missing = without_text(found)

    def add(one):
        link = links.get(one["paper"]["doi"]) or ""
        if link and "doi.org/" not in link:
            part = {"links": [link]}
            one["route"], one["lines"] = full_text(run, part, folder, one["name"], one["troubles"])
            if part.get("by_hand"):
                one["paper"].setdefault("by_hand", part["by_hand"])

    links = {}
    for start in range(0, len(missing), 500):
        dois = list(dict.fromkeys(one["paper"]["doi"] for one in missing[start:start + 500]))
        try:
            answer = fetch_json(run, "s2", "/paper/batch", {"fields": "openAccessPdf"}, body={"ids": ["DOI:" + doi for doi in dois]})
        except Fail as problem:
            if problem.code not in (400, 404):  # it knows none of them
                run.warn(f"Semantic Scholar was not asked for open copies: {problem}")
            break
        links.update((doi, ((paper or {}).get("openAccessPdf") or {}).get("url")) for doi, paper in zip(dois, answer))
    with ThreadPoolExecutor(8) as workers:
        list(workers.map(add, missing))


def add_core_texts(run, found):
    """Ask CORE once for many papers without text: one request for each would wait 6 seconds every time."""
    missing = without_text(found)

    def ask(group):
        query = " OR ".join(f'doi:"{doi}"' for doi in dict.fromkeys(one["paper"]["doi"] for one in group))
        try:
            return core(run, query, CORE_PAGE)["results"]
        except Fail as problem:
            for one in group:
                one["troubles"].append(str(problem))
            return []

    def add(one):
        mine = [work for work in works if bare_doi(work.get("doi")) == one["paper"]["doi"]]
        if lines := next(filter(None, (text_lines(work.get("fullText")) for work in mine)), []):
            one.update(route="CORE", lines=lines)
        elif link := next((work["downloadUrl"] for work in mine if CORE_FILE.match(work.get("downloadUrl") or "")), ""):
            try:
                one.update(route="CORE", lines=core_text(run, link))
            except Fail as problem:
                if refused(problem) or absent(problem):
                    one["paper"].setdefault("by_hand", link)
                else:
                    one["troubles"].append(str(problem))

    works = [work for start in range(0, len(missing), CORE_TEXTS) for work in ask(missing[start:start + CORE_TEXTS])]
    for one in missing:
        add(one)


def add_working_papers(run, found):
    """For an article without any address of an open copy: the address of its working paper, for the user to open."""
    def add(one):
        paper = one["paper"]
        names = [{"family": name.split()[-1]} for name in (paper.get("authors") or "").split("; ") if name and name[0] != "+"]
        with suppress(Fail):  # only a hint
            paper["working_paper"] = namesake(run, {"DOI": paper["doi"], "title": paper.get("title"), "author": names}, is_working_paper)

    with ThreadPoolExecutor(4) as workers:
        list(workers.map(add, [one for one in without_text(found) if not one["paper"].get("by_hand") and not one["troubles"]]))


def read(run, args):
    folder = Path(args.folder)
    folder.mkdir(parents=True, exist_ok=True)
    ids = list(dict.fromkeys(sys.stdin.read().split() if args.ids == ["-"] else args.ids))
    names, used = {}, collections.Counter()
    for raw in ids:
        own = raw.lower().endswith(".pdf") and Path(raw).is_file()
        name = re.sub(r"[^\w.-]+", "_", Path(raw).stem if own else raw.strip()).strip("._")[-100:]
        used[name.lower()] += 1
        names[raw] = own, name if used[name.lower()] == 1 else f"{name}_{used[name.lower()]}"
    library = os.environ.get("LIBRARY_LINK", "")
    failed = []

    def get(raw):
        """What `report` needs, or a finished row."""
        row = {"input": raw, "status": "not an identifier", "route": "", "words": 0, "file": "", "sections": "", "link": "",
               "note": ""}
        troubles, paper = [], {}
        own, name = names[raw]
        if own:
            try:
                route, lines = "own file", pdf_lines(Path(raw))
            except Fail as problem:
                return {**row, "status": "unknown", "note": str(problem)}
            pdf = raw
        else:
            known, address = identify(raw), re.match(r"https?://", raw)
            if not known and not address:
                return row
            paper = look_up(run, known, troubles) if known else {"links": []}
            if address and (not known or raw.lower().endswith(".pdf")):
                paper["links"].insert(0, raw)
            route, lines = full_text(run, paper, folder, name, troubles)
            pdf = str(folder / f"{name}.pdf")
        return {"raw": raw, "name": name, "row": row, "troubles": troubles, "paper": paper, "route": route, "lines": lines, "pdf": pdf}

    def report(raw, name, row, troubles, paper, route, lines, pdf):
        if lines is None:
            return {**row, "status": "PDF file", "route": route, "file": pdf,
                    "note": "read the PDF itself, or install pdftotext (poppler) for text"}
        if doi := paper.get("doi"):
            row["link"] = library.replace("{doi}", doi) if "{doi}" in library else library + "https://doi.org/" + doi
        row.update(route=route or "", status="full text" if lines else "abstract only" if paper.get("abstract") else "nothing")
        words = sum(len(line.split()) for line in lines)
        if lines and words < 300:
            row["note"] = "very little text: probably a scan or a cover page"
        if lines and paper.get("other_version") and route == "PMC":
            row["note"] = f"this is the text of {paper['other_version']}: cite that version"
        if not lines and paper.get("by_hand"):
            row["note"] = f"an open copy refuses programs, open it by hand: {paper['by_hand']}"
        if not lines and paper.get("working_paper"):
            row["note"] = f"an earlier version, often free: https://doi.org/{paper['working_paper']}"
        if not lines and troubles:
            row.update(status="unknown", note="try again later: " + "; ".join(dict.fromkeys(troubles)))
        if not lines and paper.get("abstract"):
            lines = ["## Abstract", paper["abstract"]]
        if lines:
            head = [f"# {untagged(paper.get('title')) or Path(raw).stem}",
                    f"{raw} | {route or 'abstract only'} | {datetime.date.today()}"]
            text = head + lines
            file = folder / f"{name}.txt"
            file.write_text("\n".join(text) + "\n", encoding="utf-8")
            row.update(file=str(file), words=words or len(paper["abstract"].split()), sections="; ".join(
                f"{at} {line.lstrip('# ')[:40]}" for at, line in enumerate(text, 1) if line.startswith("## ")))
        return row

    with ThreadPoolExecutor(8) as workers:
        found = list(workers.map(get, ids))
    pending = [one for one in found if "lines" in one]
    add_s2_texts(run, pending, folder)
    if secret("core"):  # without a key it refuses nearly always
        add_core_texts(run, pending)
    add_working_papers(run, pending)
    rows = [report(**one) if "lines" in one else one for one in found]
    for row in rows:
        if row["status"] not in ("full text", "PDF file"):
            failed.append(row["input"])
    args.columns = None
    openalex.write(run, args, rows)
    if failed:
        run.warn(f"no full text for {len(failed)} of {len(rows)}: {' '.join(failed)}")


# ---------------------------------------------------------------- quotes

def essence(text):
    """Text without spaces, case and punctuation, but with the signs that change a number."""
    text = unicodedata.normalize("NFKC", text).lower().replace("\u00ad", "")
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", text)
    text = re.sub(r"(?<!\d)[.,]|[.,](?!\d)", "", text)
    text = re.sub(r"(?<=[^\W\d_])-|-(?!\d)", "", text)  # keeps -0.3 and 5-2
    return re.sub(r"[^\w.,<>=%-]|_", "", text)


def figures(text):
    """The numbers written in digits. A name such as COVID-19 or CO2 holds none, and 2-5 is a range."""
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", text))
    found = re.findall(r"(?<![^\W\d_])(?<![^\W\d_]-)(?<![\d.])((?:(?<!\d)-)?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:[eE][+-]?\d+)?)(?!\d)", text)
    return {float(number.replace(",", "")): number for number in found if re.search(r"\d", number)}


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
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path else []
            starts, pages, text = [], [""], ""  # one string, because a sentence can run over the end of a line or a page
            for line in lines:
                starts.append(len(text))
                turn = PAGE.fullmatch(line)
                pages.append(turn[1] if turn else pages[-1])
                text += "" if turn else essence(line)
            texts[name] = path, starts, pages, text
        path, starts, pages, text = texts[name]
        parts = [essence(part) for part in re.split(r"\[?(?:\.\.\.|\u2026)\]?", quote)]
        at, first = 0, None
        for part in filter(None, parts):
            at = text.find(part, at)
            if at < 0:
                break
            first = at if first is None else first
            at += len(part)
        verdict = ("no such file" if not path else "too short" if len(quote.split()) < 4 else
                   "missing" if at < 0 or first is None else "found")
        there = figures(quote)
        if verdict == "found" and (other := [number for value, number in figures(entry.get("claim") or "").items() if value not in there]):
            verdict = f"number not in quote: {' '.join(other)}"
        bad += verdict != "found"
        line = bisect.bisect_right(starts, first) if first is not None and at >= 0 else 0
        rows.append({"row": number, "verdict": verdict, "file": name, "page": pages[line], "line": line or "", "quote": quote[:80]})
    args.columns = None
    openalex.write(run, args, rows)
    if bad:
        raise Fail(f"{bad} of {len(rows)} quotes are not in their file or lack a number of the claim; correct them or drop the claim")


# ---------------------------------------------------------------- check and cite

def bibtex(text):
    """[{key, field: value}] of a BibTeX file."""
    entries = []
    for start in re.finditer(r"@(\w+)\s*\{\s*([^,\s{}]+)\s*,", text):
        if start[1].lower() in ("comment", "string", "preamble"):
            continue
        entry, at = {"key": start[2]}, start.end()
        while field := re.compile(r"[\s,]*([\w-]+)\s*=\s*").match(text, at):
            at = begin = field.end()
            if text[at:at + 1] in ("{", '"'):
                quoted, depth = text[at] == '"', 0
                while at < len(text):
                    depth += {"{": 1, "}": -1}.get(text[at], 0) if text[at - 1] != "\\" else 0
                    at += 1
                    if not depth and (text[at - 1] == '"' and at - 1 > begin if quoted else True):
                        break
                value = text[begin + 1:at - 1]
            else:
                at = re.compile(r"[^,}]*").match(text, at).end()
                value = text[begin:at]
            value = re.sub(r"\\[`'^\"~=.uvHcdbrk]\s*\{?\\?([a-zA-Z])\}?", r"\1", value)
            entry[field[1].lower()] = " ".join(re.sub(r"[{}]|\\(?=[&%$#_])", "", value).split())
        entries.append(entry)
    return entries


def reference(raw):
    """One line of a reference list, or an identifier."""
    ids = identify(raw)
    only = ids and len(raw.split()) == 1
    return {"key": raw if only else raw[:60], **ids, **({} if only else {"raw": raw})}


def read_references(args):
    entries = []
    for item in args.items:
        if item == "-" or Path(item).is_file():
            text = sys.stdin.read() if item == "-" else Path(item).read_text(encoding="utf-8")
            if re.search(r"@\w+\s*\{", text):
                for entry in bibtex(text):
                    ids = [identify(entry.get(field, "")) for field in ("doi", "url", "eprint")]
                    if entry.get("pmid"):
                        ids.append({"pmid": entry["pmid"]})
                    entries.append({**entry, "doi": "", **next(filter(None, ids), {})})
            else:
                entries += [reference(line.strip()) for line in text.splitlines() if line.strip()]
        else:
            entries.append(reference(item))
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
    """The registry record of a DOI, or None when neither Crossref nor doi.org has it."""
    try:
        return fetch_json(run, "crossref", "/" + urllib.parse.quote(doi, safe="/"))["message"]
    except Fail as problem:
        if not absent(problem):
            raise
    try:  # DOIs of DataCite, mEDRA and others
        return fetch_json(run, "doi", "/" + urllib.parse.quote(doi, safe="/"), accept="application/vnd.citationstyles.csl+json")
    except Fail as problem:
        if not absent(problem):
            raise
    return None


def registry_of(run, dois, fields):
    """{DOI: its Crossref record} when one request for all is faster; the caller asks `registered` for each DOI that is not in it."""
    dois = sorted(set(map(bare_doi, dois)))
    return {bare_doi(record["DOI"]): record for record in registered_works(
        run, dois if len(dois) > SINGLE else [], fields, "asking for one paper at a time")}


def add_dois(run, entries):
    """The DOIs of the entries that have only another identifier, in one request. An entry that stays without one is looked up alone."""
    bare = [entry for entry in entries if not entry.get("doi") and (entry.get("openalex") or entry.get("pmid"))]
    with suppress(Fail):  # the lookup of one paper has a second source, and tells what is wrong
        for n, work in cited_works(run, [{"id": entry.get("openalex") or "", **{kind: entry.get(kind) or "" for kind in IDS}} for entry in bare]).items():
            if work["doi"]:
                bare[n]["doi"] = bare_doi(work["doi"])


def titled(run, title):
    """What OpenAlex has under a title, in the form of registry records: one for each DOI, those of a journal first."""
    words = " ".join(re.sub(r"[^\w\s.'\u2019-]", " ", title).split())[:300]
    records = []
    for work in openalex.call(run, "/works", {"filter": f"display_name.search:{words}", "per_page": 10,
                                              "select": "doi,display_name,publication_year,authorships,type,locations"})["results"]:
        record = {"title": work["display_name"], "issued": {"date-parts": [[work["publication_year"]]]},
                  "author": [{"family": openalex.name(a, "author").split()[-1]} for a in work["authorships"] if openalex.name(a, "author")]}
        kinds = {}
        for place in sorted(work.get("locations") or [], key=lambda place: (place.get("source") or {}).get("type") not in ("journal", "conference")):
            kind = {"journal": "journal-article", "conference": "proceedings-article", "repository": "posted-content"}.get((place.get("source") or {}).get("type"))
            if doi := identify(place.get("landing_page_url") or "").get("doi"):
                kinds.setdefault(doi, work["type"] if work["type"] in ("dataset", *CONTAINERS) else kind or work["type"])
        kinds = kinds or {bare_doi(work["doi"]): work["type"]}
        records += [{**record, "DOI": doi, "type": kind} for doi, kind in kinds.items()]
    return records


def first(value):
    return (value[0] if value else "") if isinstance(value, list) else value or ""


def facts(record):
    names = [author.get("family") or author.get("literal") or author.get("name") or "" for author in record.get("author") or []]
    years = {(record.get(field) or {}).get("date-parts", [[None]])[0][0]
             for field in ("issued", "published", "published-print", "published-online")}
    title, extra = untagged(first(record.get("title"))), untagged(first(record.get("subtitle")))
    return {"title": f"{title}: {extra}" if extra and key(extra) not in key(title) else title, "names": names,
            "years": sorted(int(year) for year in years if year)}


def compare(entry, known):
    """What the reference says differently from the registry."""
    wrong = []
    if raw := key(entry.get("raw")):
        rest = entry["raw"].replace(entry.get("doi") or "\0", "")
        if key(known["title"]) and not names_title(rest, known["title"]) and not close(rest, known["title"]):
            wrong.append("title")
        years = {int(year) for year in re.findall(r"\b((?:1[6-9]|20)\d\d)[a-z]?\b", rest)}
        if years and known["years"] and not years & set(known["years"]):
            wrong.append("year")
        if known["names"] and len(rest.split()) > 3 and key(known["names"][0]) not in raw:
            wrong.append("first author")
        return wrong
    if entry.get("title") and not close(entry["title"], known["title"]):
        wrong.append("title")
    if (year := re.search(r"\d{4}", entry.get("year") or entry.get("date") or "")) and known["years"] and int(year[0]) not in known["years"]:
        wrong.append("year")
    if entry.get("author") and known["names"]:
        author = re.split(r"\s+and\s+", entry["author"])[0]
        if key(known["names"][0]) not in key(author):
            wrong.append("first author")
    return wrong


CONTAINERS = {"proceedings", "proceedings-series", "journal", "journal-volume", "journal-issue", "book-series", "book-set",
              "report-series", "component", "paratext"}  # the last one is a type of OpenAlex


def is_cited(line, record):
    """Is this record the paper that the line cites, and not the volume that the paper is said to be in?"""
    title = facts(record)["title"]
    main = title.split(":")[0]
    matched = title if holds(line, title) else main  # a few letters alone are in many lines
    if len(key(matched)) < 15 or record.get("type") in CONTAINERS or not names_title(line, title):
        return False
    before = re.split(r"\W+".join(re.findall(r"\w+", main)), line, maxsplit=1, flags=re.I)[0]
    return bool(record.get("author")) or before == line or not re.search(r"\bIn\b:?\s", before)


def find_reference(run, entry):
    """(record, None) of a reference without a usable DOI. Raises when an index did not answer and none matched."""
    text = entry.get("raw") or " ".join(filter(None, [entry.get("title"), entry.get("author"), entry.get("year")]))
    if not text:
        return None
    title, problem = entry.get("title"), None

    def fits(record):
        return close(title, facts(record)["title"]) if title else is_cited(text, record)

    # Crossref takes 5 to 9 seconds for a line, OpenAlex half a second for a title: Crossref gets what is left.
    parts = [title] if title else sorted((" ".join(part.split()) for part in re.split(
        r"[.?!]\s|[\"\u201c\u201d]|\(\d{4}[a-z]?\)|https?://\S+", text) if len(part.split()) > 3), key=len, reverse=True)[:2]
    near = None
    try:
        for part in parts:
            for record in titled(run, part):
                if record["author"] and fits(record):  # a volume has no author there
                    if not compare(entry, facts(record)):
                        return record["DOI"] and registered(run, record["DOI"]) or record  # the registry knows a retraction
                    near = near or record
    except Fail as failure:
        problem = Fail(f"Crossref does not have it, and the second index did not answer: {failure}")
    answer = fetch_json(run, "crossref", "", {"query.bibliographic": text[:500], "rows": 5})
    for record in answer["message"]["items"]:
        if fits(record):
            return record
    if near:
        return near["DOI"] and registered(run, near["DOI"]) or near
    if problem:
        raise problem
    return None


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


def is_working_paper(record):
    doi = bare_doi(record.get("DOI"))
    return (record.get("type") in ("posted-content", "report", "report-component") or doi.startswith("10.2139/")  # SSRN, as journal articles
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

    try:  # it found 21 of 40 in 2 seconds, Crossref 17 in 250
        found = titled(run, title)
    except Fail:
        found = fetch_json(run, "crossref", "", {"query.title": title[:300], "query.author": known["names"][0], "rows": 10,
                                                 "select": "DOI,type,title,subtitle,author,issued,published"})["message"]["items"]
    for one in found:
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
    for start in range(0, len(prefixes), PREFIXES):
        answer = fetch_json(run, "flora", body={"prefixes": prefixes[start:start + PREFIXES]})
        if "results" not in answer:
            raise Fail("flora: no result list")
        for paper in (paper for papers in answer["results"].values() for paper in papers):
            if (doi := bare_doi(paper["doi"])) in dois:
                studies = (paper["record"].get("replications") or []) + (paper["record"].get("reproductions") or [])
                found[doi] = "; ".join(f"{study['type']} {study.get('year') or ''}".strip() + f": {study.get('outcome') or 'no result given'}, "
                                       f"{study.get('doi') or study.get('url') or 'no address'}" for study in studies)
    return found


def data_of(run, record):
    """The DOI or address of a public data set or program that carries the title of the paper and shares an author."""
    known = facts(record)
    words = " ".join(re.findall(r"\w+", known["title"].lower()))
    dois, links = [], []
    if len(key(words)) < 15:
        return ""
    for one in fetch_json(run, "openaire", "", [("type", "dataset"), ("type", "software"), ("mainTitle", words), ("pageSize", 10)])["results"]:
        people = {key(author.get("surname")) for author in one.get("authors") or []} - {""}
        if key(known["title"]) in key(one.get("mainTitle")) and people & {key(name) for name in known["names"]}:
            dois += [bare_doi(number["value"]) for number in one.get("pids") or [] if number["scheme"] == "doi"]
            if bare_doi(record.get("DOI")) in dois:
                return ""  # the paper is itself a data set
            links += [link for copy in one.get("instances") or [] for link in copy.get("urls") or []]
    return min(dois, key=len, default="") or next(iter(links), "")  # a file in the package has a longer DOI


def published_version(run, doi, record):
    for link in (record.get("relation") or {}).get("is-preprint-of") or []:
        if link.get("id-type") == "doi":
            return bare_doi(link["id"])
    if re.match(r"10\.(1101|64898)/", doi):
        for server in ("biorxiv", "medrxiv"):
            versions = fetch_json(run, "biorxiv", f"/{server}/{doi}").get("collection") or []
            if versions:
                return bare_doi(versions[-1].get("published"))
    if number := identify(doi).get("arxiv"):
        feed = parse_xml(fetch(run, "arxiv", "", {"id_list": number, "max_results": 1}), "arxiv")
        return bare_doi(plain(feed.find("{*}entry/{*}doi")))
    return ""


CHECKED = ("DOI,type,title,subtitle,author,issued,published,published-print,published-online,container-title,relation,"
           "updated-by,update-to")  # what facts, notices, is_working_paper and published_version read


def check(run, args):
    def one(entry):
        row = dict.fromkeys(("input", "verdict", "differs", "notices", "published_version", "replications", "data", "doi", "title", "year", "author"), "")
        row["input"], dead, paper = entry["key"], False, {}
        try:
            doi = entry.get("doi")
            if not doi and (ids := {k: entry[k] for k in ("pmid", "pmcid", "openalex") if entry.get(k)}):
                troubles = []
                paper = look_up(run, ids, troubles)
                doi = paper.get("doi")
                if not doi and not paper.get("title") and troubles:
                    raise Fail(troubles[0])
            record = (registry.get(bare_doi(doi)) or registered(run, doi)) if doi else None
            if not doi and paper.get("title"):  # many older papers have no DOI
                record = {"title": paper["title"], "author": [{"family": (paper["authors"] or "").split(";")[0].split(" ")[-1]}],
                          "issued": {"date-parts": [[paper["year"]]]}}
            dead = bool(doi and not record)
            record = record or find_reference(run, entry)
        except Fail as problem:
            return {**row, "verdict": "unknown", "differs": "DOI does not exist" if dead else "", "notices": f"try again: {problem}"}
        if not record:
            return {**row, "verdict": "not found", "doi": doi or ""}
        known = facts(record)
        doi = bare_doi(record.get("DOI") or doi)
        wrong = (["DOI does not exist"] if dead else []) + compare(entry, known)
        row.update(verdict="differs" if wrong else "ok", differs=", ".join(wrong), doi=doi, title=known["title"],
                   year=" or ".join(map(str, known["years"])), author=first(known["names"]))
        found = notices(record) + (["marked as retracted"] if not doi and paper.get("is_retracted") else [])
        if doi:
            try:
                work = openalex.call(run, "/works/doi:" + urllib.parse.quote(doi, safe="/"), {"select": "doi,is_retracted"})
            except Fail as problem:
                work = {}
                if not absent(problem):
                    run.warn(f"OpenAlex retraction marks not checked: {problem}")
            try:
                version = published_version(run, doi, record)
                if not version and (record.get("type") == "posted-content" or "arxiv" in identify(doi)):
                    version = bare_doi(work.get("doi")).replace(doi, "")  # OpenAlex joins a preprint with its article
                if not version and is_working_paper(record):
                    version = article_of(run, record)
                if version:
                    row["published_version"] = version
                    found += [f"published version: {text}" for text in notices(registered(run, version) or {})]
            except Fail as problem:
                found.append(f"published version not checked: {problem}")
            if work.get("is_retracted") and not any("retraction" in text for text in found):
                found.append("marked as retracted in OpenAlex")
            try:
                row["data"] = data_of(run, record)
            except Fail as problem:
                run.warn(f"data and code not checked: {problem}")
        return {**row, "notices": "; ".join(found)}

    entries = read_references(args)
    if not entries:
        raise Fail("no reference found in the input")
    add_dois(run, entries)
    registry = registry_of(run, [entry["doi"] for entry in entries if entry.get("doi")], CHECKED)
    with ThreadPoolExecutor(4) as workers:
        rows = list(workers.map(one, entries))
    try:
        known = replications(run, {row[name] for row in rows for name in ("doi", "published_version")} - {""})
        for row in rows:
            row["replications"] = "; ".join(filter(None, [known.get(row["doi"]), known.get(row["published_version"])]))
    except Fail as problem:
        run.warn(f"replications not checked: {problem}")
    args.columns = None
    openalex.write(run, args, rows)
    counts = collections.Counter(row["verdict"] for row in rows)
    for name, text in (("published_version", "with an article"), ("replications", "replicated"), ("data", "with data or code")):
        counts[text] = sum(bool(row[name]) for row in rows)
    print("# " + ", ".join(f"{count} {verdict}" for verdict, count in counts.items() if count), file=sys.stderr)
    look = [row["input"] for row in rows if row["verdict"] != "ok" or row["notices"]]
    if look:
        raise Fail(f"look at {len(look)} of {len(rows)}: {' | '.join(look[:20])}")


STYLES = ("bibtex", "ris", "csl")  # written here; the registry writes every other style
CITED = ("DOI,type,title,subtitle,author,editor,issued,container-title,volume,issue,page,article-number,publisher,ISBN,ISSN,URL")
KINDS = {  # type in Crossref, OpenAlex or CSL: type in CSL, BibTeX and RIS
    **dict.fromkeys(("journal-article", "article-journal", "article", "review", "letter", "editorial"), ("article-journal", "article", "JOUR")),
    **dict.fromkeys(("proceedings-article", "paper-conference"), ("paper-conference", "inproceedings", "CPAPER")),
    **dict.fromkeys(("book", "monograph", "edited-book", "reference-book"), ("book", "book", "BOOK")),
    **dict.fromkeys(("book-chapter", "book-section", "chapter", "reference-entry"), ("chapter", "incollection", "CHAP")),
    **dict.fromkeys(("dissertation", "thesis"), ("thesis", "phdthesis", "THES")),
    **dict.fromkeys(("report", "report-component"), ("report", "techreport", "RPRT")),
    "dataset": ("dataset", "misc", "DATA")}


def lean(record):
    """The fields that a citation program uses; Crossref adds references, licences and more."""
    fields = ("volume", "issue", "page", "article-number", "publisher", "DOI", "ISBN", "ISSN", "URL", "version", "language")
    kind = record.get("type")
    row = {"id": record.get("DOI") or record.get("id"), "type": KINDS.get(kind, [kind if kind == "software" else "document"])[0],
           "title": facts(record)["title"], "container-title": untagged(first(record.get("container-title"))), "issued": record.get("issued"),
           **{field: first(record.get(field)) for field in fields}}
    for role in ("author", "editor"):
        row[role] = [{part: name[part] for part in ("family", "given", "literal", "suffix") if name.get(part)}
                     or {"literal": name.get("name") or "?"} for name in record.get(role) or []]
    return {field: value for field, value in row.items() if value}


def written(row, style):
    """One CSL record as BibTeX or RIS."""
    _, bib, ris = next((kinds for kinds in KINDS.values() if kinds[0] == row["type"]), ("", "misc", "GEN"))
    year = ((row.get("issued") or {}).get("date-parts") or [[None]])[0][0]
    within, pages = row.get("container-title", ""), str(row.get("page") or row.get("article-number") or "")
    if style == "ris":
        start, _, end = pages.partition("-")
        people = [(tag, name.get("literal") or ", ".join(filter(None, [name.get("family"), name.get("given"), name.get("suffix")])))
                  for tag, role in (("AU", "author"), ("ED", "editor")) for name in row.get(role, [])]
        lines = [("TY", ris), *people, ("TI", row.get("title")), ("T2", within), ("PY", year), ("VL", row.get("volume")), ("IS", row.get("issue")),
                 ("SP", start), ("EP", end), ("PB", row.get("publisher")), ("SN", row.get("ISBN") or row.get("ISSN")), ("DO", row.get("DOI")), ("UR", row.get("URL"))]
        return "\n".join(f"{tag}  - {value}" for tag, value in lines if value) + "\nER  - \n"
    safe = lambda value: re.sub(r"(?<!\\)([&%$#_])", r"\\\1", str(value))
    people = {role: " and ".join(f"{{{safe(name['literal'])}}}" if "literal" in name else safe(", ".join(filter(None, [name.get("family"), name.get("suffix"), name.get("given")])))
                                 for name in row.get(role, [])) for role in ("author", "editor")}
    fields = {**people, "title": safe(row.get("title", "")), {"article": "journal", "inproceedings": "booktitle", "incollection": "booktitle"}.get(bib, "howpublished"): safe(within),
              "volume": row.get("volume"), "number": row.get("issue"), "pages": re.sub(r"(?<=\w)[-\u2013](?=\w)", "--", pages), "year": year,
              {"techreport": "institution", "phdthesis": "school"}.get(bib, "publisher"): safe(row.get("publisher", "")),
              "isbn": row.get("ISBN"), "doi": row.get("DOI"), "url": row.get("URL")}
    return f"@{bib}{{x,\n" + ",\n".join(f"  {field}={{{value}}}" for field, value in fields.items() if value) + "\n}"


def unregistered(run, ids):
    """The record of a paper without a DOI, from OpenAlex."""
    kind = next(kind for kind in ("openalex", "pmid", "pmcid") if ids.get(kind))
    work = openalex.call(run, "/works/" + ("" if kind == "openalex" else kind + ":") + ids[kind],
                         {"select": "id,doi,display_name,publication_year,type,authorships,primary_location,biblio"})
    place, more = work.get("primary_location") or {}, work.get("biblio") or {}
    split = lambda name: {"family": name.split()[-1], "given": " ".join(name.split()[:-1])}
    return {"id": openalex.short(work["id"]), "DOI": bare_doi(work["doi"]), "type": work["type"], "title": work["display_name"],
            "issued": {"date-parts": [[work["publication_year"]]]}, "container-title": openalex.name(place, "source"),
            "author": [split(name) for name in (openalex.name(a, "author") or a.get("raw_author_name") for a in work["authorships"]) if name],
            "volume": more.get("volume"), "issue": more.get("issue"), "page": "-".join(filter(None, [more.get("first_page"), more.get("last_page")])),
            "URL": place.get("landing_page_url") or work["id"]}


def cite(run, args):
    ids = sys.stdin.read().split() if args.ids == ["-"] else args.ids
    entries = [{"key": raw, **identify(raw)} for raw in ids]
    add_dois(run, entries)
    registry = registry_of(run, [entry["doi"] for entry in entries if entry.get("doi")], CITED) if args.style in STYLES else {}
    missing, used, out = [], collections.Counter(), []

    def one(entry):
        """A CSL record, or the text in a named style."""
        try:
            doi = entry.get("doi")
            if args.style not in STYLES:
                doi = doi or len(entry) > 1 and look_up(run, {kind: value for kind, value in entry.items() if kind != "key"}, []).get("doi")
                return doi and fetch(run, "doi", "/" + urllib.parse.quote(doi, safe="/"),
                                     accept=f"text/x-bibliography; style={args.style}").decode("utf-8", "replace").strip()
            if not doi and len(entry) > 1:
                record = unregistered(run, entry)
                if not record["DOI"]:
                    run.warn(f"{entry['key']} has no DOI: the entry comes from OpenAlex, compare it with the paper")
                return lean(record)
            record = doi and (registry.get(bare_doi(doi)) or registered(run, doi))
            return record and lean(record)
        except Fail as problem:
            hint = f"; the registry may not know the style {args.style}" if problem.code == 406 else ""
            run.warn(f"{entry['key']}: {problem}{hint}")

    with ThreadPoolExecutor(4) as workers:
        for raw, found in zip(ids, workers.map(one, entries)):
            if not found or isinstance(found, str) and found.startswith("<!"):
                missing.append(raw)
                continue
            if args.style == "bibtex":
                found = tidy(written(found, "bibtex"), used)
            elif args.style == "ris":
                found = written(found, "ris")
            elif args.style != "csl":
                found = untagged(found.replace("&Amp;", "&")).replace(" Portico. ", " ")  # doi.org capitalises the entity; Portico is an archive, not a publisher
            out.append(found)
            run.rows += 1
    text = json.dumps(out, ensure_ascii=False, indent=1) if args.style == "csl" else "\n".join(out)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    if missing:
        raise Fail(f"no citation for: {' '.join(missing)}")


def tidy(text, used):
    """A readable key such as piwowar2018state, no markup, and a safe ampersand."""
    text = html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>", "", text))
    text = re.sub(r"(?<!\\) & ", r" \& ", text)
    entry = (bibtex(re.sub(r"\{[^,]*,", "{x,", text, count=1)) or [{}])[0]
    author = re.split(r"\s+and\s+", entry.get("author") or entry.get("editor") or "anon")[0]
    family = author.split(",")[0] if "," in author else author.split()[-1]
    word = next((w for w in re.findall(r"\w+", entry.get("title", "").lower()) if w not in ("a", "an", "the", "on", "of", "in")), "")
    name = "".join(c for c in key(family) if c.isascii()) + (entry.get("year") or "nd") + "".join(c for c in key(word) if c.isascii())
    used[name] += 1
    if used[name] > 1:
        name += chr(ord("a") + used[name] - 1)
    return re.sub(r"\{[^,]*,", lambda _: "{" + name + ",", text, count=1)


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
                     help="a query in the source's own language, for example with MeSH terms")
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
                       help="similar: linked by citations, in a second; citing: later work, first what cites most of them; cited: their references, "
                            "by fame; important: what the field around them rests on; recent: the same for the last 3 years; reviews: papers that "
                            "cite much of the field; authors, journals, institutions")
    eight.add_argument("--title", metavar="WORDS", help="each word must be in the title")
    eight.add_argument("--since", type=int, metavar="YEAR")
    eight.add_argument("--until", type=int, metavar="YEAR")
    eight.add_argument("--limit", type=openalex.positive, default=50, help=f"50 if left out, {VIEW} at most")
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
                                help="is every quote in its file, with the numbers of its claim? gives page and line; exit 1 if not")
    three.add_argument("table", help="CSV file with the columns file and quote, and claim for the check of numbers")
    three.set_defaults(run=quotes)

    four = commands.add_parser("check", parents=[shared], help="do references exist, are they right, were they retracted?")
    four.add_argument("items", nargs="+", help="a BibTeX file, a text file with one reference in each line, or IDs; - reads stdin")
    four.set_defaults(run=check)

    five = commands.add_parser("cite", parents=[shared], help="references from the DOI registry")
    five.add_argument("ids", nargs="+", help="DOI, PMID, PMCID, arXiv or OpenAlex ID; - reads stdin")
    five.add_argument("--style", default="bibtex", help="bibtex, ris, csl, or a CSL style name such as apa")
    five.set_defaults(run=cite)
    args = parser.parse_args(argv)
    args.select = None
    if args.command == "map" and not args.out:
        parser.error("map needs --out FILE.html")
    return args


def main(argv=None):
    args = arguments(argv)
    run = openalex.Run(args.fresh)
    openalex.drop_old_answers()
    try:
        args.run(run, args)
    except (Fail, OSError) as problem:
        run.report()
        print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    run.report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
