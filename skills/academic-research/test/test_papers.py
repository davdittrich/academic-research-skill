"""Runs papers.py against a local stand-in for every source.

  python3 -m unittest discover -s skills/academic-research/test

PAPERS_LIVE=1 also asks the real sources (free, about 25 requests).
"""

import collections
import contextlib
import csv
import datetime
import gzip
import io
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, unquote, urlsplit

SKILL = Path(__file__).parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import openalex  # noqa: E402
import papers  # noqa: E402

TITLE = "Trust and reciprocity in small societies"


def pubmed(pmid, title, doi="", kind="Journal Article"):
    return (f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article><Journal><JournalIssue><PubDate><Year>2019</Year>"
            f"<Month>Jun</Month></PubDate></JournalIssue><Title>Journal</Title></Journal><ArticleTitle>{title}</ArticleTitle><Abstract>"
            f"<AbstractText Label='AIM'>We <i>ask</i>.</AbstractText></Abstract><AuthorList><Author><LastName>Berg</LastName>"
            f"<ForeName>Joyce</ForeName></Author></AuthorList><PublicationTypeList><PublicationType>{kind}</PublicationType>"
            f"</PublicationTypeList></Article></MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType='doi'>{doi}"
            f"</ArticleId></ArticleIdList><ReferenceList><Reference><ArticleIdList><ArticleId IdType='doi'>10.1000/other"
            f"</ArticleId></ArticleIdList></Reference></ReferenceList></PubmedData></PubmedArticle>")


def work(number, title, doi, **more):
    return {"id": f"https://openalex.org/W{number}", "display_name": title, "doi": f"https://doi.org/{doi}",
            "publication_year": 2019, "cited_by_count": 7, "authorships": [{"author": {"display_name": "Joyce Berg"}}], **more}


def crossref(doi, title=TITLE, **more):
    return {"DOI": doi, "title": [title], "author": [{"given": "Joyce", "family": "Berg"}], "type": "journal-article",
            "issued": {"date-parts": [[2019, 5]]}, **more}


def essence_of(lines):
    return papers.essence(" ".join(lines).replace("#", ""))


ARTICLE = """<article xmlns:mml="m"><front><article-meta><abstract><p>Short.</p></abstract></article-meta></front><body>
<sec><title>Methods</title><p>We asked 28.5% of the people <inline-formula><alternatives><tex-math>JUNK</tex-math>
<mml:math>x</mml:math></alternatives></inline-formula>.</p><sec><title>Sample</title><p>Forty.</p></sec>
<table-wrap><label>Table 1</label><table><tr><td>a</td><td>b</td></tr></table></table-wrap></sec></body>
<back><ref-list><ref>A reference</ref></ref-list></back></article>"""
PAGE = """<html><head><title>T</title></head><body><nav>menu</nav><p>Report an issue</p><h1>Paper</h1><h6>Abstract</h6>
<p>We <math alttext="x^2"><mi>x</mi><mn>2</mn></math> it.</p><h2>1 Methods</h2><p>Done.</p>
<section class="ltx_bibliography"><h2>References</h2><section>inner</section><p>old</p></section><p>After.</p></body></html>"""

REGISTRY = {
    "10.1000/good": crossref("10.1000/good"),
    "10.1000/pulled": crossref("10.1000/pulled", **{"updated-by": [
        {"type": "retraction", "DOI": "10.1000/notice", "updated": {"date-parts": [[2020, 2, 6]]}}, {"type": "new_version"}]}),
    "10.1000/notice": crossref("10.1000/notice", "Retraction notice", **{"update-to": [{"type": "retraction", "DOI": "10.1000/pulled"}]}),
    "10.3386/w1": crossref("10.3386/w1", type="report"),
    "10.1000/draft": crossref("10.1000/draft", type="posted-content",
                           relation={"is-preprint-of": [{"id-type": "doi", "id": "10.1000/pulled"}]}),
}


DATACITE = {f"10.48550/arxiv.1901.0000{n}": {**crossref(f"10.48550/ARXIV.1901.0000{n}", title, type="article"), "title": title} for n, title in enumerate(
    ("Trust between strangers in a large city", "The money that villages lend in bad years", "A promise and its price among friends"), 1)}


def cites(number, doi, *works, by=()):
    """An OpenAlex record with the works it cites and its authors."""
    return {"id": f"https://openalex.org/W{number}", "doi": f"https://doi.org/10.1000/{doi}", "ids": {},
            "referenced_works": [f"https://openalex.org/W{work}" for work in works],
            "authorships": [{"author": {"id": f"https://openalex.org/A{person}", "display_name": "Wei Wang"}} for person in by]}


def places(title, *dois, kind="article", by=("Joyce Berg",), year=2019):
    """An OpenAlex record with its copies: (DOI, kind of the source)."""
    return {"doi": f"https://doi.org/{dois[0][0]}" if dois else None, "display_name": title, "publication_year": year, "type": kind,
            "authorships": [{"author": {"display_name": name}} for name in by],
            "locations": [{"landing_page_url": f"https://doi.org/{doi}", "source": {"type": source}} for doi, source in dois]}


class Sources(BaseHTTPRequestHandler):
    """Answers like the live sources did on 2026-12-28 for what the script relies on."""

    def log_message(self, *_):
        pass

    def reply(self, body, code=200, **headers):
        self.send_response(code)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode())

    def do_POST(self):
        self.body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.do_GET()

    def do_GET(self):
        url, server = urlsplit(self.path), self.server
        path, params = unquote(url.path), dict(parse_qsl(url.query))
        server.seen.append((path, params, dict(self.headers)))
        server.times.append(time.monotonic())
        for part, code in server.broken.items():
            if part in path and code:  # a list holds the codes of the next answers
                return self.reply("<html>busy</html>", code.pop() if isinstance(code, list) else code)
        root, _, rest = path[1:].partition("/")
        return getattr(self, "on_" + root)(rest, params)

    def on_openalex(self, rest, params):
        if name := rest.partition("/")[2].removeprefix("doi:"):
            found = self.server.works.get(name)
            return self.reply(found) if found else self.reply({"message": "no"}, 404)
        kind, _, wanted = params.get("filter", "").rpartition(":")
        if kind == "display_name.search":
            if self.server.common and self.server.common in wanted:  # more works than one page holds
                return self.reply({"meta": {"count": 5_000}, "results": [one for one in self.server.titled if one["display_name"] == self.server.common] * 3})
            return self.reply({"meta": {"count": len(self.server.titled)}, "results": self.server.titled})
        if params.get("select") == "id,doi,is_retracted":  # papers check
            rows = [self.server.works[name] for name in wanted.split("|") if name in self.server.works]
            return self.reply({"meta": {"count": len(rows)}, "results": rows})
        if params.get("select") == "id,doi,display_name" and kind == "openalex":  # titles for papers map
            rows = [{"id": f"https://openalex.org/{name}", "doi": f"https://doi.org/10.1000/{name}", "display_name": f"The work {name}"} for name in wanted.split("|")]
            return self.reply({"meta": {"count": len(rows)}, "results": rows})
        if "referenced_works" in params.get("select", "") or "is_retracted" in kind:
            names = {name.lower() for name in wanted.split("|")}
            rows = [paper for paper in self.server.network if names & {paper["id"][21:].lower(), paper["doi"][16:], paper["ids"].get("pmid", "")[32:]}] if kind in ("openalex", "doi", "pmid") else self.server.pulled
            return self.reply({"meta": {"count": len(rows)}, "results": rows})
        rows = self.server.results if "search.title_abstract_keywords" in params else []
        if "search.semantic" in params:
            rows = [work(3, "Paid donors stay away", "10.1000/c")]
        if "filter" in params and "|" not in params["filter"] and params["filter"] == "doi:10.1000/b":
            rows = [work(2, "Another paper about money", "10.1000/b")]
        self.reply({"meta": {"count": len(rows)}, "results": rows})

    def on_pubmed(self, rest, params):
        if "esearch" in rest:
            return self.reply({"esearchresult": {"count": "812", "idlist": ["11", "12"], "warninglist": {
                "quotedphrasesnotfound": ['"odd phrase"'], "outputmessages": ["x"]}}})
        self.reply("<PubmedArticleSet>" + pubmed(11, TITLE + ".", "10.1000/A") + pubmed(
            12, "Another paper about money", "10.1000/b", "Retracted Publication") + "</PubmedArticleSet>")

    def on_europepmc(self, rest, params):
        self.reply({"hitCount": len(self.server.epmc), "resultList": {"result": self.server.epmc}})

    def on_arxiv(self, rest, params):
        if "id_list" in params:  # one entry for each known paper, with the DOI of its article
            return self.reply('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="a">' + "".join(
                f"<entry><id>http://arxiv.org/abs/{number}v3</id><title>T</title>" + f"<arxiv:doi>{self.server.articles[number]}</arxiv:doi>" * bool(self.server.articles[number])
                + "</entry>" for number in params["id_list"].split(",") if number in self.server.articles) + "</feed>")
        self.reply('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:o="o"><o:totalResults>1</o:totalResults><entry>'
                   f"<id>http://arxiv.org/abs/1901.00001v2</id><title>{TITLE}</title><published>2019-01-01</published>"
                   "<summary>Text</summary><author><name>Joyce Berg</name></author></entry></feed>")

    def on_econbiz(self, rest, params):
        self.reply({"hits": {"total": 1, "hits": [{"title": TITLE, "creator": ["Berg, Joyce"], "date": ["2019"]}]}})

    def on_eric(self, rest, params):
        self.reply({"response": {"numFound": 1, "docs": [{"title": "Social skills in a class of thirty", "author": ["Li, Bo"],
                                                           "publicationdateyear": 2020}]}})

    def on_trials(self, rest, params):
        self.reply({"totalCount": 42, "studies": [
            {"protocolSection": {"identificationModule": {"nctId": "NCT01", "briefTitle": "Money for blood"}, "statusModule": {"overallStatus": "NOT_YET_RECRUITING", "startDateStruct": {"date": "2025-09"}},
                                 "sponsorCollaboratorsModule": {"leadSponsor": {"name": "A hospital"}}, "descriptionModule": {"briefSummary": "We ask."}, "designModule": {"enrollmentInfo": {"count": 144, "type": "ESTIMATED"}}}, "hasResults": True},
            {"protocolSection": {"identificationModule": {"nctId": "NCT02"}}}]})

    def on_core(self, rest, params):
        if rest == "moved":
            return self.reply("", 302, Location="/files/moved")
        if rest.startswith("outputs/"):
            return self.reply({"fullText": "Methods\nWe asked." if rest == "outputs/7" else None})
        if "doi:" in params["q"]:
            return self.reply({"totalHits": 3, "results": [
                {"doi": "10.1000/A", "fullText": " ", "downloadUrl": ""}, {"doi": "10.1000/a", "fullText": "Methods\n \nWe asked."},
                {"doi": "10.1000/b", "fullText": "", "downloadUrl": "https://core.ac.uk/download/77.pdf"},
                {"doi": "10.1000/d", "fullText": None, "downloadUrl": "https://core.ac.uk/download/7.pdf"},
                {"doi": "10.1000/other", "fullText": "Not asked for."}]})
        start = int(params.get("offset", 0))
        self.reply({"totalHits": 103, "results": [
            {"title": f"{TITLE} {n}", "authors": [{"name": "Berg, Joyce"}], "yearPublished": 2019, "doi": None, "abstract": "Text",
             "downloadUrl": f"https://core.ac.uk/download/{n}.pdf"} for n in range(start, min(start + int(params["limit"]), 103))]})

    def on_nep(self, rest, params):
        code = rest.removeprefix("nep-").removesuffix(".rss.xml")
        if code not in ("exp", "lab"):
            return self.reply("<html>no</html>", 404)
        items = "".join(f"<r:item><r:title>{title}</r:title><r:link>https://d.repec.org/n?u=RePEc:x:y:{n}&amp;r=&amp;r={code}</r:link>"
                        f"<r:description>Text</r:description><dc:creator>Joyce Berg</dc:creator><dc:date>{year}</dc:date></r:item>"
                        for n, title, year in ((1, TITLE, 2026), (2, f"An old paper of the report {code}", 1999)))
        self.reply(f'<rdf xmlns:r="http://purl.org/rss/1.0/" xmlns:dc="d"><r:channel><dc:date>2026-12-21</dc:date></r:channel>{items}</rdf>')

    def on_s2(self, rest, params):
        if rest == "paper/batch":
            self.server.batches.append(self.body["ids"])
            if "citations" in params["fields"]:
                return self.reply([{"paperId": "s1", "externalIds": {"DOI": "10.1000/SEED"},
                                    "citations": [{"paperId": f"c{n}", "externalIds": {"DOI": f"10.1000/c{n}"}} for n in range(60)] + [{"paperId": None}]},
                                   {"paperId": "s2", "citations": [{"paperId": "x7", "externalIds": {"DOI": "10.1000/C7"}}]}, None][:len(self.body["ids"])])
            if "references" in params["fields"]:  # c7 cites both seeds, so its other references count most
                lists = {"c7": ["s1", "s2", "p1", "p3"], "c1": ["s1", "p2"], "c2": ["s1", "p2"]}
                dois = {"s1": {"DOI": "10.1000/seed"}, "p1": {"DOI": "10.1000/p1"}, "p2": {"DOI": "10.1000/p2"}}
                return self.reply([{"references": [{"paperId": name, "externalIds": dois.get(name)} for name in lists[one]] if one in lists else None}
                                   for one in (one.rpartition("/")[2] for one in self.body["ids"])])
            if "title" in params["fields"]:
                names = [one.rpartition("/")[2] for one in self.body["ids"]]
                files = {"s": f"http://{self.headers['Host']}/files/paper.pdf", "t": "https://doi.org/10.1000/t"}
                return self.reply([{"title": f"The paper with the name {name}", "year": 2019, "externalIds": {"DOI": f"10.1000/{name}"},
                                    "openAccessPdf": {"url": files.get(name, "")}} if name != "c3" else None for name in names])
        self.reply({"total": 1, "data": [
            {"title": TITLE, "year": 2019, "venue": "Journal", "citationCount": 9, "abstract": None, "authors": [{"name": "Joyce Berg"}],
             "externalIds": {"DOI": "10.1000/A", "PubMed": "11", "PubMedCentral": "5"}, "openAccessPdf": {"url": ""},
             "publicationTypes": ["JournalArticle"]}]})

    def on_crossref(self, rest, params):
        if params.get("select") == "DOI,reference":  # only the registry has the list of c3
            return self.reply({"message": {"items": [{"DOI": "10.1000/C3", "reference": [
                {"DOI": "10.1000/SEED"}, {"DOI": "10.1000/P9"}, {"unstructured": "A book"}]}]}})
        if "10.1000/c3" in params.get("filter", ""):  # which Semantic Scholar does not know
            return self.reply({"message": {"items": [crossref("10.1000/C3", "A paper that only the registry knows")]}})
        if "query.title" in params:
            return self.reply({"message": {"items": self.server.namesakes}})
        if params.get("filter", "").startswith("doi:"):
            asked = [one.removeprefix("doi:") for one in params["filter"].split(",")]
            return self.reply({"message": {"items": [REGISTRY[one] for one in asked if one in REGISTRY]}})
        if not rest:
            return self.reply({"message": {"items": self.server.lines or list(REGISTRY.values())[:1]}})
        self.reply({"message": REGISTRY[rest]}) if rest in REGISTRY else self.reply("Resource not found.", 404)

    def on_openlibrary(self, rest, params):
        found = [book for book in self.server.books if params["author"].lower() in " ".join(book["author_name"]).lower()]
        self.reply({"numFound": len(found), "docs": found})

    def on_openaire(self, rest, params):
        if "mainTitle" in params:
            return self.reply({"header": {"numFound": self.server.many or len(self.server.packages)}, "results": self.server.packages})
        first, page, size = params["search"].split(" ")[0].strip("("), int(params["page"]), int(params["pageSize"])
        most = 230 if len(first) == 1 else 0  # for (a OR b): 230 papers of its own
        self.reply({"header": {"numFound": most}, "results": [
            {"id": f"{first}{n}" if n else "both", "mainTitle": f"{TITLE} {first} {n}", "descriptions": ["Text", None], "publicationDate": "2019-05-01",
             "authors": [{"fullName": "Berg, Joyce"}], "container": {"name": "Journal"}, "pids": [{"scheme": "doi", "value": f"10.1000/{first}{n}"}],
             "instances": [{"type": "Article", "alternateIdentifiers": [{"scheme": "pmid", "value": f"{ord(first)}{n}"}]}],
             "indicators": {"citationImpact": {"citationCount": 1000 - n * (1 if first == "a" else 100)}}}
            for n in range((page - 1) * size, min(page * size, most))]})

    def on_flora(self, rest, params):
        self.server.prefixes.append(self.body["prefixes"])
        study = {"type": "replication", "year": 2015, "outcome": "failed", "doi": "10.1000/again", "url": None}
        self.reply({"results": {"abc": [{"doi": "10.1000/Good", "record": {"replications": [study], "reproductions": [
            {"type": "reproduction", "year": None, "outcome": "robust", "doi": None, "url": "https://osf.io/x"}]}},
            {"doi": "10.1000/stranger", "record": {"replications": [study], "reproductions": []}}]}})

    def on_inspire(self, rest, params):
        self.reply({"hits": {"total": 1, "hits": [{"metadata": {
            "titles": [{"title": TITLE}], "dois": [{"value": "10.1000/A"}], "arxiv_eprints": [{"value": "1901.00001"}],
            "first_author": {"full_name": "Berg, Joyce"}, "publication_info": [{"year": 2019, "journal_title": "Phys.Rev.D"}],
            "citation_count": 3, "document_type": ["article"], "abstracts": [{"value": "We <i>ask</i>."}]}}]}})

    def on_doi(self, rest, params):
        accept = self.headers["Accept"]
        if "10.5000/data" in rest and "csl" in accept:
            return self.reply(crossref("10.5000/data", "A data set about trust in 40 countries"))
        if rest not in REGISTRY:
            return self.reply("<!doctype html>", 404)
        if "bibtex" in accept:
            return self.reply(" @article{Berg_2019, title={Trust <i>and</i> R&amp;D & more}, author={Bërg, Joyce and Li, Bo}, year={2019} }")
        if "csl" in accept:
            return self.reply({**REGISTRY[rest], "reference": [1], "license": [2]})
        self.reply("Berg, J. (2019). Trust &Amp; more. PeerJ, 6. Portico. https://doi.org/10.1000/good")

    def on_datacite(self, rest, params):
        self.reply(DATACITE[rest]) if rest in DATACITE else self.reply({"errors": []}, 404)

    def on_pmc(self, rest, params):
        if rest:
            return self.reply(ARTICLE if ".10/" in rest else "<article><front/></article>")
        keys = "".join(f"<Contents><Key>{params['prefix']}{n}/PMC5.{n}.xml</Key></Contents>" for n in (2, 10, 9))
        self.reply(f'<ListBucketResult xmlns="s">{keys}</ListBucketResult>')

    def on_arxiv_papers(self, rest, params):
        self.reply(PAGE)

    def on_biorxiv(self, rest, params):
        self.reply({"collection": self.server.versions})

    def on_inciteful(self, rest, params):
        """An MCP server without sessions: one request, one answer, sometimes as an event stream."""
        tool, asked = self.body["params"]["name"], self.body["params"]["arguments"]
        self.server.tools.append((tool, asked))
        if self.server.busy:
            return self.reply({"result": {"isError": True, "content": [{"type": "text", "text": self.server.busy.pop()}]}})
        facts = {"provenance": {"graph": {"papers": 12243, "seeds_not_expanded": 1}, "graph_snapshot": "2026-10-31", "recent_tier": "2026-12-28"},
                 "diagnostics": {"unresolved_seeds": [{"input": "10.1000/none", "reason": "not_found"}] if "10.1000/none" in asked.get("seeds", []) else []}}
        if tool == "get_papers":  # in an order of its own, and without the second
            rows = [{"openalex_id": name, "doi": f"10.1000/{name}", "title": f"The paper with the number {name}", "year": 2024, "venue": "Journal",
                     "authors": ["Joyce Berg"], "cited_by_count": 9, "is_retracted": name == "W3", "abstract": "Text", "pmid": None, "pmcid": None,
                     "best_oa": {"url": "https://example.org/x"}, "type": "peer-review" if name == self.server.report else "article"} for name in sorted(asked["ids"], reverse=True) if name != "W2"]
        elif tool == "connect_papers":
            rows = [{"paper_id": f"W{n}", "doi": f"10.1000/{n}", "title": f"Paper {n}", "published_year": 2020 + n} for n in (1, 2, 3)]
            facts |= {"paths": [["W1", "W2", "W3"]], "edges": [{"citing": "W2", "cited": "W1"}, {"citing": "W2", "cited": "W3"}]}
        elif asked.get("analysis") == "authors":
            rows = [{"author_id": "507", "author_name": "Joyce Berg", "num_papers": 2, "total_page_rank": 0.0235},
                    {"author_id": "0", "author_name": "E. Unknown", "num_papers": 1, "total_page_rank": 0.01}]
        elif asked.get("analysis") == "references":
            rows = [{"openalex_id": "W4", "doi": None, "title": "An old paper", "year": 1950, "cited_by_count": 5}]
        else:
            rows = [{"paper_id": f"W{n}", "doi": f"10.1000/{n}", "title": 'Peer Review #1 of "A paper"' if n == self.server.untyped else f"The paper with the number {n}", "published_year": 2024, "journal": "Journal",
                     "authors": ["Joyce Berg"], "num_cited_by": 1} for n in (2, 3, 1)]
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"rows": rows, **facts}}})
        self.reply(body if tool != "get_papers" else f"event: message\ndata: {body}\n\n")

    def on_files(self, rest, params):
        if rest == "to-core":
            return self.reply("", 302, Location="https://core.ac.uk/download/7.pdf")
        self.reply(b"%PDF-1.4 text" if rest.endswith("paper.pdf") else "<html>Buy this</html>")


class PapersTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Sources)
        self.server.seen, self.server.broken, self.server.works, self.server.epmc = [], {}, {}, []
        self.server.network, self.server.pulled = [], []
        self.server.batches, self.server.times, self.server.packages, self.server.prefixes, self.server.namesakes = [], [], [], [], []
        self.server.lines, self.server.tools, self.server.busy, self.server.titled, self.server.common = [], [], [], [], ""
        self.server.books = []
        self.server.articles, self.server.many, self.server.report, self.server.untyped, self.server.versions = {}, 0, "", 0, []
        self.server.results = [work(1, TITLE, "10.1000/a", ids={"pmid": "https://pubmed.ncbi.nlm.nih.gov/11"})]
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        environment = {"XDG_CACHE_HOME": folder.name, "XDG_CONFIG_HOME": folder.name, "PATH": os.environ["PATH"]}
        for patch in (mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(papers.time, "sleep"),
                      mock.patch.dict(papers.URLS, {name: f"{self.base}/{name}" for name in papers.URLS}),
                      mock.patch.object(openalex, "API", self.base + "/openalex")):
            patch.start()
            self.addCleanup(patch.stop)

    def run_cli(self, *argv):
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline=""), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = papers.main([str(arg) for arg in argv])
        out.flush()
        self.err = err.getvalue()
        return code, out.buffer.getvalue().decode()

    def rows(self, *argv, code=0):
        got, out = self.run_cli(*argv)
        self.assertEqual(got, code, self.err)
        return list(csv.DictReader(io.StringIO(out)))

    def asked(self, name):
        return [params for path, params, _ in self.server.seen if path.startswith("/" + name)]

    # search

    def test_a_word_with_a_hyphen_stays_one_word(self):
        self.assertEqual(papers.translate('COVID-19 AND ("well-being" OR e-learn* OR trust)'), '"COVID-19" AND ("well-being" OR e-learn* OR trust)')
        for source, name, form in ((papers.from_arxiv, "search_query", 'all:"e-learn*"'), (papers.from_s2, "query", '"e-learn*"')):  # both ignore the star, and find nothing without the quotes
            source(openalex.Run(True), "e-learn*", None, None, None, 5)
            self.assertEqual(self.server.seen[-1][1][name], form)
        for query, source, told in (("e-learn* trust*", "s2", True), ('"trust gam*"', "arxiv", True), ("e-learn*", "pubmed", False), ("trust*", "s2", False)):
            self.rows("search", query, "--sources", source)
            self.assertEqual("ignore the star" in self.err, told, query)

    def test_pubmed_reports_and_chapters(self):
        def book(pmid, title, chapter=""):
            return (f"<PubmedBookArticle><BookDocument><PMID>{pmid}</PMID><ArticleIdList><ArticleId IdType='doi'>10.1000/{pmid}</ArticleId></ArticleIdList>"
                    f"<Book><Publisher><PublisherName>NIHR</PublisherName></Publisher><BookTitle>{title}</BookTitle><PubDate><Year>2015</Year></PubDate>"
                    "<AuthorList><Author><LastName>Li</LastName><ForeName>Bo</ForeName></Author></AuthorList></Book>"
                    f"{chapter and f'<ArticleTitle>{chapter}</ArticleTitle>'}<Abstract><AbstractText>We ask.</AbstractText></Abstract>"
                    "<PublicationType>Review</PublicationType></BookDocument></PubmedBookArticle>")
        answer = f"<PubmedArticleSet>{book(21, 'A report')}{pubmed(11, TITLE)}{book(22, 'A book', 'A chapter')}</PubmedArticleSet>"
        with mock.patch.object(Sources, "on_pubmed", lambda self, rest, _: self.reply(
                {"esearchresult": {"count": "3", "idlist": ["21", "11", "22"]}} if "esearch" in rest else answer)):
            rows = papers.from_pubmed(openalex.Run(False), "trust", None, None, None, 9)[2]
        self.assertEqual([row["title"] for row in rows], ["A report", TITLE, "A chapter"])
        self.assertEqual([rows[0][name] for name in ("year", "authors", "source", "type", "doi", "pmid", "abstract")],
                         [2015, "Bo Li", "NIHR", "review", "10.1000/21", "21", "We ask."])

    def test_output_is_utf8_on_every_system(self):
        table = self.folder / "found.csv"
        table.write_text("id,title\nW1,\u0141\u00f3d\u017a\n", encoding="utf-8")
        done = subprocess.run([sys.executable, SKILL / "scripts/papers.py", "rank", table], capture_output=True,
                              env={**os.environ, "PYTHONIOENCODING": "cp1252"})
        self.assertIn("\u0141\u00f3d\u017a", done.stdout.decode("utf-8"), done.stderr)
        bib = self.folder / "old.bib"
        bib.write_bytes("@misc{m\u00fcller, title={T}}".encode("cp1252"))
        done = subprocess.run([sys.executable, SKILL / "scripts/papers.py", "tidy", bib, "--out", self.folder / "new.bib"], capture_output=True)
        self.assertNotIn(b"Traceback", done.stderr)

    def test_a_table_saved_again_by_another_program(self):
        table = self.folder / "found.csv"
        table.write_text("id,title,year,cited_by_count,is_retracted\nW1,One,2001.0,12.0,TRUE\nW2,Two,,,\n")
        rows = self.rows("rank", table, "--columns", "id,year,cited_by_count,is_retracted")
        self.assertEqual([list(row.values()) for row in rows], [["W1", "2001", "12", "True"], ["W2", "", "", "False"]])

    def test_registered_trials(self):
        first, second = self.rows("search", '"blood donor*" NOT plasma', "--sources", "trials", "--since", "2024", "--known", "nct01", "--columns", "id,title,year,source,type,abstract")
        self.assertEqual(list(first.values()), ["NCT01", "Money for blood", "2025", "ClinicalTrials.gov, A hospital", "trial not yet recruiting, with results", "144 participants planned. We ask."])
        self.assertEqual((second["id"], second["type"]), ("NCT02", "trial unknown"))
        asked = self.asked("trials")[0]["query.term"]
        self.assertIn('AREA[Condition]"blood donor*"', asked)
        self.assertRegex(asked, r"NOT \(AREA\[BriefTitle\]plasma .* AND AREA\[StartDate\]RANGE\[2024-01-01, MAX\]$")
        self.assertIn("2 of 42 read", self.err)
        self.assertIn("known papers found: 1 of 1", self.err)

    def test_rank_prints_chosen_rows(self):
        found = self.folder / "found.csv"
        found.write_text("id,title,doi,abstract\nW1,One,10.1000/X,We ask\nW2,Two,,Nothing\nW3,Three,,\n")
        rows = self.rows("rank", found, "--only", "w3", "https://doi.org/10.1000/x", "W1", "W9")
        self.assertEqual([(row["id"], row["abstract"]) for row in rows], [("W3", ""), ("W1", "We ask")])
        self.assertIn("not in the files: W9", self.err)
        self.assertEqual(self.server.seen, [])

    def test_the_last_mark_counts_under_any_identifier(self):
        found, marks = self.folder / "found.csv", self.folder / "marks.csv"
        found.write_text("id,title,doi,openalex\nW1,One,10.1000/x,\n10.1000/x,One,10.1000/x,\nW2,Two,,\n")
        for last, other in (("W1", "10.1000/x"), ("10.1000/x", "W1")):
            marks.write_text(f"id,mark\n{other},unsure\n{last},include\n")
            self.rows("rank", found, "--marks", marks)
            self.assertIn("1 included, 0 unsure", self.err)
            self.assertNotIn("not in the files", self.err)
        row = f"{TITLE},Joyce Berg,2019"
        found.write_text(f"id,doi,title,authors,year\nW2,10.1000/x,{row}\nW1,,{row}\n")  # one paper by its title
        marks.write_text("id,mark\nW1,exclude\n")
        self.rows("rank", found, "--marks", marks)
        self.assertRegex(self.err, "not in the files.*: 1; give all files: w1")
        found.write_text("id,title,doi\nW2,One,10.1000/x\nW1,One,10.1000/x\nW2,One,10.1000/x\n")  # three exports
        marks.write_text("id,mark\nW2,exclude\nW1,include\n")
        self.rows("rank", found, "--marks", marks)
        self.assertIn("1 included, 0 unsure, 0 excluded", self.err)

    def test_identifiers_in_an_address(self):
        for end in ("/full", "/abstract", "/pdf", "/epdf", "/full/html"):
            self.assertEqual(papers.bare_doi("https://www.frontiersin.org/articles/10.3389/fpsyg.2018.01234" + end), "10.3389/fpsyg.2018.01234")
        self.assertEqual(papers.bare_doi("10.1000/full"), "10.1000/full")
        for address, doi in (("https://iopscience.iop.org/article/10.1088/1742-6596/12/1/012/meta", "10.1088/1742-6596/12/1/012"),
                             ("https://link.springer.com/content/pdf/10.1007/s11127-008-9300-1.pdf", "10.1007/s11127-008-9300-1"),
                             ("https://academic.oup.com/qje/article/10.1162/003355300554926/1839999?login=false", "10.1162/003355300554926"),
                             ("https://academic.oup.com/qje/article/doi/10.1162/003355300554926", "10.1162/003355300554926"),
                             ("https://doi.org/10.1088/1742-6596/12/1/012", "10.1088/1742-6596/12/1/012")):
            self.assertEqual(papers.bare_doi(address), doi)
        file = self.folder / "own"
        for text, doi in (("TY  - JOUR\nTI  - One\nUR  - https://doi.org/10.1000/one\nER  - \n", "10.1000/one"),
                          ("@misc{a, title={Two}, eprint={1706.03762}, archivePrefix={arXiv}}", "10.48550/arxiv.1706.03762"),
                          ("@misc{a, title={Two}, url={https://arxiv.org/abs/1706.03762}}", "10.48550/arxiv.1706.03762"),
                          ("@misc{a, title={Two}, url={https://academic.oup.com/aje/article/10.1093/aje/kwaa123/5868593}}", "10.1093/aje/kwaa123")):
            file.write_text(text)
            self.assertEqual(papers.exported(file)[0].get("doi"), doi)

    def test_a_book_in_place_of_an_abstract_is_cut_on_screen_only(self):
        texts = {"Long": "x" * 200_000, "Normal": "y" * 6_000}
        table = self.folder / "found.csv"
        with table.open("w", newline="") as stream:
            csv.writer(stream).writerows([("id", "title", "abstract"), *((name, name, text) for name, text in texts.items())])
        long, normal = (row["abstract"] for row in self.rows("rank", table, "--columns", "title,abstract"))
        self.assertEqual(normal, texts["Normal"])
        self.assertLess(len(long), 6_100)
        self.assertRegex(long, r"x \[194,000 more characters, --out FILE keeps more\]$")
        self.run_cli("rank", table, "--out", self.folder / "ranked.csv")
        self.assertIn("x" * 100_000 + " [100,000 more", (self.folder / "ranked.csv").read_text())

    def test_and_beside_or_needs_brackets(self):  # the sources read `a OR b AND c` differently
        for query in ("a OR b AND c", "a b OR c", "a OR b NOT c", "x AND (a OR b c)"):
            with self.subTest(query), self.assertRaisesRegex(papers.Fail, "brackets.*quotes"):
                papers.translate(query)
        for query in ("(a OR b) AND c", "a OR (b c)", "(a OR b) NOT (c OR d) e"):
            papers.translate(query)

    def test_an_operator_needs_a_word_on_each_side(self):
        for query in ("trust game AND", "OR trust", "trust AND (x OR)", "trust AND AND game", "()", "trust ()", "a NOT", "(NOT) a", "AND NOT a", "a AND AND NOT b", "a NOT NOT b"):
            for negation in ("NOT", "ANDNOT"):
                with self.subTest(query), self.assertRaisesRegex(papers.Fail, "a word is missing"):
                    papers.translate(query, negation=negation)
        for query, wanted in (("a AND NOT b", "a NOT b"), ("a NOT b", "a NOT b"), ("NOT a", "NOT a"), ("(NOT a) AND b", "(NOT a) AND b"),
                              ("a - b", 'a AND "-" AND b'), ("a & b", 'a AND "&" AND b'), ('"AND" b', '"AND" AND b'), ("", "")):
            self.assertEqual(papers.translate(query), wanted)

    def test_a_long_query_is_divided_without_loss(self):
        def finds(query, words):
            python = re.sub(r"[a-z]", lambda m: str(m[0] in words), re.sub("(?<=.) NOT ", " AND NOT ", query))
            return eval(re.sub("AND|OR|NOT", lambda m: m[0].lower(), python))  # noqa: S307

        for query in ("(a OR b OR c OR d) AND (e OR f OR g)", "a OR b OR c OR d OR e OR f OR g", "(a OR (b c) OR d) (e OR f) NOT (g OR h)",
                      "(a OR b) AND (c OR (d AND (e OR f OR g)))", "a b", "NOT a AND (b OR c OR d OR e OR f)"):
            asked = papers.translate(query)
            parts = papers.divide(asked)
            with self.subTest(query, parts=parts):
                self.assertLessEqual(max(len(re.findall("AND|OR|NOT", part)) for part in parts), 4)
                for number in range(2 ** 8):
                    words = {word for n, word in enumerate("abcdefgh") if number >> n & 1}
                    self.assertEqual(finds(asked, words), any(finds(part, words) for part in parts), (words, parts))
        with self.assertRaisesRegex(papers.Fail, "openaire"):
            papers.divide("a AND b AND c AND d AND e AND f")

    def test_openaire_joins_the_parts_by_citations(self):
        rows = self.rows("search", "(a OR b OR c OR d OR e OR f)", "--sources", "openaire", "--since", "2010", "--limit", "150",
                         "--columns", "id,title,year,authors,source,type,cited_by_count,pmid,abstract")
        self.assertEqual(len(rows), 150)
        self.assertEqual(rows[1], {"id": "10.1000/a1", "title": TITLE + " a 1", "year": "2019", "authors": "Joyce Berg", "source": "Journal",
                                   "type": "article", "cited_by_count": "999", "pmid": "971", "abstract": "Text"})
        asked = self.asked("openaire")
        self.assertEqual([one["page"] for one in asked], ["1", "1", "2"])  # the second part has nothing more to give
        self.assertEqual({one["fromPublicationDate"] for one in asked}, {"2010-01-01"})
        self.assertIn("2 parts", self.err)

    def test_openaire_takes_a_query_of_its_own(self):
        self.rows("search", "--own", "openaire=a AND b AND c AND d AND e AND f", "--sources", "openaire", "--limit", "5")
        self.assertEqual([one["search"] for one in self.asked("openaire")], ["a AND b AND c AND d AND e AND f"])

    def test_query_in_the_language_of_each_source(self):
        query = '("trust game" OR reciprocity) culture NOT monkeys'
        self.assertEqual(papers.translate(query), '("trust game" OR reciprocity) AND culture NOT monkeys')
        self.assertEqual(papers.translate(query, lambda t: "all:" + t, "ANDNOT"),
                         '(all:"trust game" OR all:reciprocity) AND all:culture ANDNOT all:monkeys')
        self.assertEqual(papers.translate("a AND NOT b"), "a NOT b")
        self.assertEqual(papers.translate("a AND (b OR c)"), "a AND (b OR c)")

    def test_a_broken_query_is_refused_before_any_request(self):
        for query in ("(a OR b", '"a b', "a or b"):
            with self.subTest(query):
                self.assertEqual(self.run_cli("search", query)[0], 1)
                self.assertEqual(self.server.seen, [])

    def test_sources_are_merged_and_completed(self):
        self.server.epmc = [{"id": "12", "pmid": "12", "title": "Another paper about money", "abstractText": "<h4>Aim</h4>Found."}]
        self.server.results[0]["abstract_inverted_index"] = {"Known": [0]}
        out = self.folder / "found.csv"
        self.assertEqual(self.run_cli("search", "trust", "--out", out)[0], 0, self.err)
        rows = list(csv.DictReader(out.open()))
        self.assertEqual([(r["id"], r["found_in"], r["abstract"]) for r in rows],
                         [("W1", "openalex+s2+pubmed", "Known"), ("W2", "pubmed", "AIM: We ask.")])
        self.assertEqual([r["is_retracted"] for r in rows], ["False", "True"])
        self.assertEqual(self.rows("search", "trust", "--sources", "pubmed", "--columns", "year"), [{"year": "2019"}] * 2)
        self.assertIn("# pubmed: 2 of 812 read | trust[tiab]", self.err)
        self.assertIn('pubmed ignored: "odd phrase"', self.err)

    def test_years_reach_every_source(self):
        self.rows("search", "trust", "--sources", "openalex,pubmed,europepmc,arxiv,econbiz,eric,crossref,inspire", "--since", "2010", "--until", "2020")
        self.assertEqual(self.asked("openalex")[0]["filter"], "publication_year:2010-2020")
        self.assertIn("2010:2020[dp]", self.asked("pubmed")[0]["term"])
        self.assertIn("PUB_YEAR:[2010 TO 2020]", self.asked("europepmc")[0]["query"])
        self.assertIn("submittedDate:[201001010000 TO 202012312359]", self.asked("arxiv")[0]["search_query"])
        self.assertIn("date:[2010 TO 2020]", self.asked("econbiz")[0]["q"])
        self.assertIn("publicationdateyear:[2010 TO 2020]", self.asked("eric")[0]["search"])
        self.assertEqual(self.asked("crossref")[0]["filter"], "from-pub-date:2010,until-pub-date:2020")
        self.assertTrue(self.asked("inspire")[0]["q"].endswith("and date >= 2010 and date <= 2020"))

    def test_crossref_and_inspire(self):
        rows = self.rows("search", '("trust game" OR reciprocity) AND culture NOT (monkeys OR apes)', "--sources", "crossref,inspire")
        self.assertEqual(self.asked("crossref")[0]["query.bibliographic"], "trust game reciprocity culture")
        self.assertEqual(self.asked("inspire")[0]["q"], '((title "trust game" or abstract "trust game") or (title reciprocity or abstract '
                         "reciprocity)) and (title culture or abstract culture) not ((title monkeys or abstract monkeys) or (title apes or abstract apes))")
        self.assertEqual({row["found_in"] for row in rows}, {"crossref", "inspire"})
        self.assertIn("Phys.Rev.D", [row["source"] for row in rows])

    def test_semantic_scholar_belongs_to_the_default(self):
        self.rows("search", "trust")
        self.assertIn("# s2: 1 of 1 read", self.err)

    def test_exports_of_the_user_join_the_search(self):
        ris, nbib, bib, wrong = (self.folder / name for name in ("scopus.ris", "ovid.nbib", "own.bib", "table.txt"))
        ris.write_text("\ufeffTY  - JOUR\nTI  - A study that only Scopus\n knows\nAU  - Li, Bo\nPY  - 2020/05/01\nJO  - Journal\n"
                       "DO  - https://doi.org/10.1000/ONLY\nAB  - Text\nER  - \n\nTY  - JOUR\nT1  - Another paper about money\nDO  - 10.1000/b\nER  - \n",
                       encoding="utf-8")
        nbib.write_text("PMID- 11\nTI  - Trust and reciprocity in\n      small societies.\nFAU - Berg, Joyce\nAU  - Berg J\nDP  - 2019 Jun\n"
                        "LID - 10.1000/a [doi]\n")
        bib.write_text("@article{x, title={A paper of my own library}, author={Li, Bo and Berg, Joyce}, year={2018}, doi={10.1000/own}}")
        log = self.folder / "log.md"
        out = self.folder / "all.csv"
        self.assertEqual(self.run_cli("search", "trust", "--sources", "pubmed", "--add", ris, "--add", nbib, "--add", bib, "--log", log,
                                      "--out", out)[0], 0, self.err)
        rows = {row["doi"]: row for row in csv.DictReader(out.read_text().splitlines())}
        self.assertEqual({doi: row["found_in"] for doi, row in rows.items()},
                         {"10.1000/a": "pubmed+ovid.nbib", "10.1000/b": "pubmed+scopus.ris", "10.1000/only": "scopus.ris", "10.1000/own": "own.bib"})
        self.assertEqual([rows["10.1000/only"][name] for name in ("title", "authors", "year", "source", "abstract")],
                         ["A study that only Scopus knows", "Bo Li", "2020", "Journal", "Text"])
        self.assertEqual(rows["10.1000/own"]["authors"], "Bo Li; Joyce Berg")
        self.assertIn("| scopus.ris | `export file` | all | 2 | 2 |", log.read_text())
        self.server.seen.clear()
        self.assertEqual(len(self.rows("search", "--add", ris, "--known", "10.1000/only")), 2)
        self.assertEqual(self.asked("pubmed"), [])
        self.assertIn("known papers found: 1 of 1", self.err)
        wrong.write_text("a;b;c")
        self.rows("search", "--add", wrong, code=1)
        self.assertIn("neither RIS nor BibTeX", self.err)

    # network, path and map

    def test_network_shows_what_surrounds_the_seeds(self):
        log = self.folder / "log.md"
        rows = self.rows("network", "10.1000/seed", "pmid:7", "arXiv:1706.03762", "--show", "recent", "--since", "2024", "--title", "trust game",
                         "--log", log, "--columns", "id,title,year,doi,oa_url,is_retracted,cited_by_count,abstract,found_in")
        self.assertEqual(self.server.tools, [
            ("explore_citation_network", {"seeds": ["10.1000/seed", "pmid:7", "10.48550/arxiv.1706.03762"], "analysis": "recent", "limit": 100,
                                          "year_from": 2024, "title_all": ["trust", "game"]}),
            ("get_papers", {"ids": ["W2", "W3", "W1"]})])
        self.assertEqual([row["id"] for row in rows], ["W2", "W3", "W1"])  # the order of the view, not of the records
        self.assertEqual([row["is_retracted"] for row in rows], ["False", "True", "False"])
        self.assertEqual({**rows[1]}, {"id": "W3", "title": "The paper with the number W3", "year": "2024", "doi": "10.1000/w3", "oa_url":
                         "https://example.org/x", "is_retracted": "True", "cited_by_count": "9", "abstract": "Text", "found_in": "inciteful"})
        self.assertRegex(self.err, "12,243 papers.*2026-12-28")
        self.assertRegex(log.read_text(), r"inciteful recent \| `.*trust game.*2026-12-28.*` \| 2024- \| 12243 \| 3 \|")
        self.assertEqual(self.asked("openalex"), [])  # the records are complete

    def test_network_reads_the_works_that_cite(self):
        """First those that cite most seeds, then by citations a year, which count three times for those that build on a seed."""
        real, year = Sources.on_s2, datetime.date.today().year
        lists = {"DOI:10.1000/seed": [("a", year - 9, 100), ("b", year, 20), ("c", year - 2, 1), ("old", 2001, 900), ("e", year, 15), ("f", year, 0), ("a", year - 9, 100), ("e", year, 15)], "PMID:7": [("c", year - 2, 1)]}

        def on_s2(handler, rest, params):
            if not rest.endswith("/citations"):
                return real(handler, rest, params)
            cited = lists.get(rest.removeprefix("paper/").removesuffix("/citations"))
            if cited is None:
                return handler.reply({"error": "none"}, 404)
            start = int(params["offset"])
            part = [{"citingPaper": {"paperId": name, "title": f"Trust {name}", "year": when, "citationCount": n}, "isInfluential": name in "ef" and (name, start) != ("e", 6)} for name, when, n in cited[start:start + 2]]
            handler.reply({"data": part + [{"citingPaper": {"paperId": None}}], **({"next": start + 2} if len(cited) > start + 2 else {})})

        seeds = ("10.1000/seed", "pmid:7", "--show", "citing")
        with mock.patch.object(Sources, "on_s2", on_s2):
            self.assertEqual([row["id"] for row in self.rows("network", *seeds)], [f"10.1000/{name}" for name in ("c", "e", "old", "b", "a", "f")])
            self.assertIn("6 works cite them", self.err)
            self.assertEqual([row["id"] for row in self.rows("network", *seeds, "--since", "2010", "--title", "nobody OR trus", "--limit", "2")], ["10.1000/c", "10.1000/e"])
            self.rows("network", "10.1000/seed", "pmid:8", "--show", "citing")
            self.assertIn("not in Semantic Scholar: pmid:8", self.err)
            excluded = self.file("read.csv", "id,doi\n" + "".join(f"10.1000/{name},10.1000/{name}\n" for name in ("c", "e")))
            with mock.patch.object(papers, "S2_BATCH", 2):  # all of the first request are known
                self.assertEqual([row["id"] for row in self.rows("network", *seeds, "--limit", "2", "--exclude", excluded)], ["10.1000/old", "10.1000/b"])
            batches = [[{"id": "a", "title": "A"}, {"id": "b", "title": 'Review for "A"'}], [{"id": "c", "title": "C"}]]
            self.assertEqual(len(papers.new_ones(openalex.Run(), mock.Mock(exclude={"x"}, limit=2), [0, 1], lambda batch: batches[batch[0]], 1)), 3)  # a report is no paper
            log = self.folder / "log.md"
            for busy, left in (("PMID:7", "10.1000/seed"), ("DOI:10.1000/seed", "pmid:7")):
                self.server.seen.clear()
                with mock.patch.object(Sources, "on_s2", lambda handler, rest, params: handler.reply({}, 429) if busy in rest else on_s2(handler, rest, params)):
                    self.assertIn("10.1000/c", [row["id"] for row in self.rows("network", *seeds, "--title", "none OR trust", "--fresh", "--log", log)])
                self.assertRegex(self.err, "WARNING: works that cite .* are missing, run it again later: .*429")
                self.assertIn(f"`cite {left}, title", log.read_text())
            tries = collections.Counter()

            def one_slow(handler, rest, params):
                tries[rest] += 1
                last = rest.startswith("paper/PMID:9") and tries[rest] == 1
                return handler.reply({}, 429) if "PMID:8" in rest or last else on_s2(handler, rest, params)
            lists["PMID:9"] = lists["PMID:7"]
            with mock.patch.object(Sources, "on_s2", one_slow):
                self.rows("network", "pmid:8", *seeds[:2], "pmid:9", "--show", "citing", "--title", "none OR trust", "--fresh")
            self.assertIn("works that cite pmid:8 are missing", self.err)  # the last seed had its second try
            with mock.patch.object(Sources, "on_s2", lambda handler, rest, params: handler.reply({"message": "busy"}) if rest == "paper/batch" else on_s2(handler, rest, params)):
                self.rows("network", *seeds, "--title", "none OR trust", "--fresh", code=1)  # an object in place of the list
                self.assertIn("ERROR: s2: the answer is no record", self.err)
        with mock.patch.object(Sources, "on_s2", lambda handler, *_: handler.reply({}, 429)):
            self.assertEqual([row["id"] for row in self.rows("network", *seeds, "--fresh")], ["W2", "W3", "W1"])
            self.assertIn("not all of these cite", self.err)
            with mock.patch("sys.stdin", io.StringIO("10.1000/seed\npmid:7\n")):  # the second server needs them too
                self.assertEqual([row["id"] for row in self.rows("network", "-", "--show", "citing", "--fresh")], ["W2", "W3", "W1"])

    def test_the_journal_of_a_reference(self):
        for given, registry, right in (
                ("J. Econ. Behav. Organ.", "Journal of Economic Behavior & Organization", True), ("PNAS", "Proceedings of the National Academy of Sciences", True),
                ("Proceedings of the National Academy of Sciences of the United States of America", "Proceedings of the National Academy of Sciences", True),
                ("PLoS Medicine", "PLOS Medicine", True), ("Journal of Political Economy", "The Economic Journal", False), ("Nature", "Science", False),
                ("Quarterly Journal of Economics", "Advances in Behavioral Economics", False), ("J. Polit. Econ.", "Journal of Public Economics", False),
                ("Proc Natl Acad Sci U S A", "Proceedings of the National Academy of Sciences", True), ("Journal of the American Medical Association", "JAMA", True),
                ("British Medical Journal", "BMJ", True), ("REStud", "The Review of Economic Studies", True), ("F1000 Research", "F1000Research", True), ("Arch Otolaryngol Head Neck Surg", "Archives of Otolaryngology\u2013Head & Neck Surgery", True)):
            self.assertEqual(papers.same_journal(given, registry), right, given)
        record = crossref("10.1000/good", **{"container-title": ["The Economic Journal"]})
        real = Sources.on_crossref
        for name, text in (("j.bib", "@article{a, title={%s}, author={Berg, Joyce}, year={2019}, doi={10.1000/good}, journal={Nature}}" % TITLE),
                           ("j.ris", f"TY  - JOUR\nTI  - {TITLE}\nAU  - Berg, Joyce\nPY  - 2019\nDO  - 10.1000/good\nJF  - Nature\nER  - \n"),
                           ("j.csv", f"title,author,year,doi,publication title\n{TITLE},Joyce Berg,2019,10.1000/good,Nature\n")):
            with mock.patch.object(Sources, "on_crossref", lambda handler, rest, params: handler.reply({"message": record}) if rest else real(handler, rest, params)):
                row, = self.rows("check", self.file(name, text), "--fresh", code=1)
            self.assertEqual((row["verdict"], row["notices"]), ("ok", "journal in the registry: The Economic Journal"), name)

    def test_a_doi_of_another_paper(self):
        self.server.lines = [crossref("10.1000/good")]
        bib = self.file("w.bib", "@article{a, title={%s}, author={Berg, Joyce}, year={2019}, doi={10.1000/other}}" % TITLE)
        other = crossref("10.1000/other", "Something else altogether", author=[{"family": "Li"}])
        real = Sources.on_crossref
        with mock.patch.object(Sources, "on_crossref", lambda handler, rest, params: handler.reply({"message": other}) if "other" in rest else real(handler, rest, params)):
            row, = self.rows("check", bib, code=1)
        self.assertIn("this title has the DOI 10.1000/good", row["notices"])

    def test_letter_pairs_of_old_word_processors(self):
        text = "The e\u00a4ect is signi\u2026cant and di\u00a4ers; we \u2026nd o\u00a2cial re\u2021ections of a\u00a4ected pupils, coe\u00a2 cients of sta\u00a4 for 5\u00a2 a day"
        self.assertEqual(papers.text_lines(text), ["The effect is significant and differs; we find official reflections of affected pupils, coefficients of staff for 5\u00a2 a day"])
        self.assertEqual(papers.text_lines("wait\u2026what"), ["wait\u2026what"])

    def test_a_review_report_is_no_paper(self):
        self.server.report = "W3"
        self.assertEqual([row["id"] for row in self.rows("network", "10.1000/seed", "--show", "reviews")], ["W2", "W1"])
        self.server.untyped = 2  # one without a record, and so without a type
        self.assertEqual([row["id"] for row in self.rows("network", "10.1000/seed", "--show", "reviews", "--fresh")], ["W1"])

    def test_a_preprint_is_read_from_its_server(self):
        self.server.versions = [{"jatsxml": "http://127.0.0.1:1/old"}, {"jatsxml": papers.URLS["pmc"] + "/PMC5.10/"}]
        row, = self.rows("read", "10.1101/2026.01.01.1", "--folder", self.folder)
        self.assertEqual((row["status"], row["route"]), ("full text", "bioRxiv/medRxiv"))

    def test_network_names_people_and_lost_seeds(self):
        rows = self.rows("network", "10.1000/seed", "10.1000/none", "--show", "authors")
        self.assertEqual(rows, [{"id": "A507", "name": "Joyce Berg", "papers": "2", "weight": "0.0235"},
                                {"id": "", "name": "E. Unknown", "papers": "1", "weight": "0.01"}])
        self.assertRegex(self.err, "WARNING: 1 of the seeds .* too often")
        self.assertIn("not in the network: 10.1000/none", self.err)

    def test_network_refuses_what_a_view_cannot_do(self):
        for argv in (["--show", "similar", "--since", "2020"], ["--show", "cited", "--title", "x"], ["--show", "recent", "--title", "x OR y"], ["--show", "authors", "--exclude", "x.csv"],
                     ["--limit", "101"]):
            with self.subTest(argv):
                self.rows("network", "10.1000/seed", *argv, code=1)
        self.assertEqual(self.server.tools, [])
        self.rows("network", "10.1000/seed")
        self.assertEqual(self.server.tools[0], ("find_similar_papers", {"seeds": ["10.1000/seed"], "limit": 100}))

    def test_an_unexpected_answer_is_told_in_one_line(self):
        with mock.patch.object(papers, "inciteful", return_value={"rows": []}):
            self.rows("network", "10.1000/seed", "--show", "recent", code=1)
        self.assertIn("ERROR: unexpected answer, KeyError: 'diagnostics'", self.err)

    def test_a_limit_above_one_request(self):
        for limit, size, wanted in ((800, 500, [500, 500]), (200, 500, [500]), (50, 50, [50])):  # the unknown one costs no second request
            asked = []
            papers.new_ones(openalex.Run(), mock.Mock(exclude=[], limit=limit), range(2000), lambda batch: asked.append(len(batch)) or [{"id": n} for n in batch[1:]], size)
            self.assertEqual(asked, wanted)

    def test_a_folder_that_takes_no_text_is_named_before_any_call(self):
        with mock.patch.object(papers.os, "access", return_value=False):
            self.rows("read", "10.1000/good", "--folder", self.folder, code=1)
        self.assertIn(f"{self.folder}: the folder takes no new file", self.err)
        self.assertEqual(self.server.seen, [])

    def test_a_refusal_is_not_saved(self):
        self.server.busy = ["Rate limit reached"]
        self.rows("network", "10.1000/seed", code=1)
        self.assertIn("Rate limit reached", self.err)
        self.assertEqual(len(self.rows("network", "10.1000/seed")), 3)

    def test_path_names_the_direction_of_each_citation(self):
        rows = self.rows("path", "10.1000/1", "10.1000/3")
        self.assertEqual([(row["path"], row["step"], row["id"], row["relation"]) for row in rows],
                         [("1", "1", "W1", "is cited by the next"), ("1", "2", "W2", "cites the next"), ("1", "3", "W3", "")])

    def test_map_draws_the_citations_between_the_included_papers(self):
        found, marks, out = (self.folder / name for name in ("found.csv", "marks.csv", "map.html"))
        with found.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, papers.COLUMNS)
            writer.writeheader()
            for name, year in (("c7", 2020), ("p1", 2010), ("p3", 2011), ("c1", 2021), ("alone", 2015)):
                writer.writerow({"id": f"10.1000/{name}", "doi": f"10.1000/{name}", "title": f"A <script> in the title of {name}", "year": year,
                                 "authors": "Joyce Berg; Bo Li", "cited_by_count": 9, "is_retracted": str(name == "p3")})
        self.server.broken = {"/openalex/works": 400}
        self.assertEqual(self.run_cli("map", found, "--out", out)[0], 0, self.err)
        self.assertRegex(self.err, "WARNING: citations from Semantic Scholar and Crossref.*400")
        page = out.read_text(encoding="utf-8")
        self.assertEqual(page.count("<path "), 1)  # c7 cites p1; p3 has no DOI there; what c1 cites is not in the file
        self.assertNotIn("<script> in", page)
        self.assertRegex(page, r'class="pulled"><title>Berg 2011 RETRACTED:')
        self.assertNotRegex(page, r"(?:src|@import)[=\s]")
        self.assertIn("# map: 5 papers, 1 citations between them", self.err)
        self.assertIn("# no link to the others: 10.1000/c1 Berg 2021\n", self.err)
        self.assertRegex(self.err, "no reference list.*10.1000/alone")
        self.assertIn("not among them, but cited by several of them:\n#   by 2: 10.1000/seed", self.err)  # c1 and c7 cite it
        marks.write_text("id,mark\n10.1000/c7,include\n10.1000/c1,exclude\n")
        self.assertEqual(self.run_cli("map", found, "--marks", marks, "--out", out)[0], 0, self.err)
        self.assertEqual(out.read_text(encoding="utf-8").count("<circle "), 1)

    def test_map_takes_the_citations_from_openalex_alone(self):
        found, out = self.folder / "found.csv", self.folder / "map.html"
        found.write_text("id,doi,title,authors,cited_by_count,year,is_retracted\n"
                         + "".join(f"W{n},10.1000/{n},Paper {n},Joyce Berg,1,2019,False\n" for n in (1, 2, 3, 4)))
        self.server.network = [cites(1, "1", 2, 8, 9), cites(2, "2", 8), cites(3, "3", 7), cites(4, "4")]
        self.assertEqual(self.run_cli("map", found, "--out", out)[0], 0, self.err)
        self.assertEqual(out.read_text(encoding="utf-8").count("<path "), 1)
        self.assertIn("not among them, but cited by several of them:\n#   by 2: 10.1000/w8 The work W8\n", self.err)
        self.assertIn("# no link to the others: W3 Berg 2019\n", self.err)  # nobody knows whether W4 cites one
        self.assertIn("so lines are missing: W4 Berg 2019\n", self.err)
        self.assertEqual(self.asked("crossref") + self.asked("s2"), [])

    # rank

    def screening(self):
        texts = {"a": "Trust game in villages", "b": "Protein folding of yeast", "c": "Trust game with farmers", "d": "Protein folding in mice",
                 "e": "Weather of the past", "f": "Trust game among farmers", "g": "Weather and rain"}
        found = self.folder / "found.csv"
        with found.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, papers.COLUMNS)
            writer.writeheader()
            writer.writerows({"id": f"10.1000/{name}", "doi": f"10.1000/{name}", "title": text, "year": 2019, "is_retracted": "False",
                              "abstract": text} for name, text in texts.items())
        return found, self.folder / "marks.csv"

    def ranked(self, *argv):
        return "".join(row["id"][-1] for row in self.rows("rank", *argv))

    def test_marks_decide_what_comes_next(self):
        found, marks = self.screening()
        self.assertEqual(self.ranked(found, "--marks", marks), "abcdefg")  # nothing marked: the order of the search
        marks.write_text("id,mark,reason\n10.1000/a,include,\n10.1000/b,exclude,topic\n10.1000/e,Unsure,\n")
        self.assertEqual(self.ranked(found, "--marks", marks, "--limit", "2"), "cf")
        self.assertIn("7 papers: 1 included, 1 unsure, 1 excluded (topic 1), 4 to screen; 2 in a row not included", self.err)
        self.assertEqual(self.ranked(found, "--marks", marks), "cfdg")
        marks.write_text("id,mark\n10.1000/a,exclude\n10.1000/b,include\n10.1000/a,exclude\n")
        self.ranked(found, "--marks", marks)
        self.assertIn("; 1 in a row not included", self.err)
        marks.write_text("id,mark\n10.1000/a,perhaps\n")
        self.rows("rank", found, "--marks", marks, code=1)
        self.assertIn("include, exclude or unsure", self.err)
        marks.write_text("id,mark\n10.1000/nowhere,include\n")
        self.ranked(found, "--marks", marks)
        self.assertRegex(self.err, "not in the files.*: 10.1000/nowhere")

    def test_rank_uses_shared_references(self):
        found, marks = self.screening()
        self.assertEqual(self.ranked(found, "--marks", marks), "abcdefg")
        self.assertFalse([path for path, *_ in self.server.seen if "openalex" in path])  # nothing to learn from yet
        self.server.network = [cites(1, "a", 90, 91), cites(4, "d", 92), cites(7, "g", 90, 91)]
        marks.write_text("id,mark\n10.1000/a,include\n10.1000/b,exclude\n")
        self.assertEqual(self.ranked(found, "--marks", marks)[:2], "cg")  # the words alone: c, f, e, d, g
        self.assertIn("cited works known for 3 of 7 papers", self.err)

    def test_rank_reads_an_abstract_of_any_length(self):
        found = self.folder / "long.csv"
        found.write_text(f"id,title,abstract\n10.1000/a,Trust,{'word ' * 40_000}\n")
        self.assertEqual([row["id"] for row in self.rows("rank", found)], ["10.1000/a"])

    def test_rank_goes_on_without_openalex(self):
        found, marks = self.screening()
        marks.write_text("id,mark\n10.1000/a,include\n10.1000/b,exclude\n")
        self.server.broken["openalex"] = 403
        self.assertEqual(self.ranked(found, "--marks", marks), "cfedg")
        self.assertRegex(self.err, "WARNING: ranked by title and abstract only")

    def test_map_names_retracted_sources_and_teams(self):
        found, out = self.screening()[0], self.folder / "map.html"
        self.server.network = [cites(1, "a", 90, 91, by=(1, 2)), cites(2, "b", 91, by=(2, 3)), cites(3, "c", 90, by=(3,)), cites(4, "d", by=(4,))]
        self.server.pulled = [{"id": "https://openalex.org/W90", "doi": "https://doi.org/10.1000/w90", "display_name": "Made-up data"}]
        self.assertEqual(self.run_cli("map", found, "--out", out)[0], 0, self.err)
        self.assertIn("# retracted, but cited by 10.1000/a No author 2019, 10.1000/c No author 2019: 10.1000/w90 Made-up data", self.err)
        self.assertIn("# joined by shared authors, 3 of 7: 10.1000/a No author 2019, 10.1000/b No author 2019, 10.1000/c No author 2019\n", self.err)
        self.server.broken["openalex"] = 403
        self.assertEqual(self.run_cli("map", found, "--out", out, "--fresh")[0], 0, self.err)
        self.assertRegex(self.err, "WARNING: retracted sources and shared authors not checked")

    def test_a_mark_holds_when_a_later_search_gives_the_paper_another_id(self):
        found, marks = self.screening()
        later = self.folder / "later.csv"
        later.write_text("id,doi,title,year,is_retracted\nW9,10.1000/a,Trust game in villages,2019,True\n")
        marks.write_text("id,mark\n10.1000/a,include\n")
        rows = self.rows("rank", later, found, "--marks", marks, "--columns", "id,found_in,is_retracted")
        self.assertNotIn("W9", [row["id"] for row in rows])
        self.assertEqual({row["is_retracted"] for row in rows}, {"False"})
        marks.write_text("id,mark\nW9,exclude\n")
        self.assertNotIn("a", self.ranked(later, found, "--marks", marks))

    def test_tables_saved_by_excel(self):
        found, marks = self.screening()
        found.write_text(found.read_text(), encoding="utf-8-sig")
        marks.write_text("id,mark\n10.1000/a,include\n", encoding="utf-8-sig")
        self.assertEqual(len(self.ranked(found, "--marks", marks)), 6)
        self.assertEqual(self.rows("search", "trust", "--sources", "s2", "--exclude", found), [])
        (self.folder / "a.txt").write_text("we asked 128 people in all")
        marks.write_text("file,quote\na.txt,asked 128 people in all\n", encoding="utf-8-sig")
        self.assertEqual(self.rows("quotes", marks)[0]["verdict"], "found")

    # second round of 2027-01-01: what a trial and a review found

    def test_a_failure_in_a_good_answer_is_not_saved(self):
        good = Sources.on_pubmed
        bad = {"pubmed": {"esearchresult": {"ERROR": "Search Backend failed"}}, "eric": "<html>Are you human?</html>", "arxiv": "<html>busy",
               "europepmc": {"errMsg": "down"}, "core": {"message": "down"}, "inspire": {"message": "down"}}
        for source, answer in bad.items():
            with self.subTest(source), mock.patch.dict(os.environ, {"CORE_API_KEY": "k"}):
                with mock.patch.object(Sources, "on_" + source, lambda self, *_: self.reply(answer)):
                    self.rows("search", "trust", "--sources", source, code=1)
                self.assertIn(f"NOT SEARCHED {source}", self.err)
                self.assertTrue(self.run_cli("search", "trust", "--sources", source)[1].count("\n") or "0 rows" in self.err, self.err)
                self.assertNotIn("NOT SEARCHED", self.err)
        self.assertIs(Sources.on_pubmed, good)

    def test_a_doi_in_markdown(self):
        for text in ("[https://doi.org/10.1038/nature12373](https://doi.org/10.1038/nature12373)", "**10.1038/nature12373**", "`10.1038/nature12373`.",
                     "[10.1038/nature12373](https://doi.org/10.1038/nature12373)"):
            self.assertEqual(papers.bare_doi(text), "10.1038/nature12373", text)
        self.assertEqual(papers.bare_doi("10.1007/s10797-019-09565-6.pdf"), "10.1007/s10797-019-09565-6")

    def test_ranges_of_percentages(self):
        for text, numbers in (("between 10%\u201315% of adults", {10, 15}), ("(95% CI 0.2%-0.5%)", {95, 0.2, 0.5}), ("fell by -5 %, (\u22120.3)", {-5, -0.3})):
            self.assertEqual(set(papers.figures(text)), numbers, text)

    def test_titles_with_more_or_less_of_the_subtitle(self):
        known = papers.facts(crossref("10.1000/x", "Judgment under Uncertainty: Heuristics and Biases", subtitle=["Biases in judgments reveal some heuristics."],
                                      issued={"date-parts": [[1974]]}, author=[{"family": "Tversky"}]))
        line = "Tversky, A., & Kahneman, D. (1974). Judgment under uncertainty: Heuristics and biases. Science, 185(4157), 1124-1131."
        self.assertEqual(papers.compare({"raw": line}, known), [])
        self.assertIn("reveal some", known["full"])
        short = papers.facts(crossref("10.1000/y", "Bowling Alone: America's Declining Social Capital"))
        self.assertEqual(papers.compare({"title": "Bowling Alone"}, short), [])
        self.assertEqual(papers.compare({"title": "Trust: Evidence from Italy"}, papers.facts(crossref("10.1000/z", "Trust"))), ["title"])
        self.assertEqual(papers.compare({"title": "Bowling Together"}, short), ["title"])
        self.assertEqual(papers.compare({"title": "Bowling alone: A reply"}, short), ["title"])

    def test_the_record_with_the_volume_and_page_of_the_reference(self):
        title = "Judgment under uncertainty: Heuristics and biases"
        draft = crossref("10.1037/e301492005-001", title, type="dataset", issued={"date-parts": [[1973]]})
        article = crossref("10.1126/science.185.4157.1124", title, volume="185", page="1124-1131", issued={"date-parts": [[1974]]})
        self.server.lines = [draft, article]
        bib = self.folder / "t.bib"
        bib.write_text(f"@article{{t, author={{Berg, Joyce}}, title={{{title}}}, journal={{Science}}, volume={{185}}, year={{1999}}}}")
        line = f"Berg, J. (1981). {title}. Science, 185(4157), 1124-1131."
        for given in (bib, line):
            row, = self.rows("check", given, code=1)
            self.assertEqual((row["differs"], row["doi"]), ("year", "10.1126/science.185.4157.1124"))

    def test_notes_of_a_table_are_kept(self):
        xml = ("<article><body><p>Text.</p><table-wrap><caption><p>Table 1</p></caption><table><tr><td>a</td></tr></table><table-wrap-foot><fn><p>* p &lt; 0.05. "
               "N = 412.</p></fn></table-wrap-foot></table-wrap><def-list><def-item><term>ITT</term><def><p>intention to treat</p></def></def-item></def-list></body></article>")
        self.assertEqual(papers.jats(xml), ["Text.", "Table 1", "a", "* p < 0.05. N = 412.", "ITT", "intention to treat"])
        figure = "<fig><caption><title>Trust by age</title><p>Bars.</p></caption></fig>"
        xml = f"<article><body><sec><title>Results</title>{figure}<p>More.</p></sec></body><floats-group>{figure}</floats-group></article>"
        self.assertEqual(papers.jats(xml), ["## Results", "Trust by age", "Bars.", "More.", "## Figures and tables", "Trust by age", "Bars."])

    def test_an_empty_result_file_holds_no_papers(self):
        empty = self.folder / "none.csv"
        empty.write_text("")
        found, _ = self.screening()
        self.assertEqual(self.ranked(found, empty), self.ranked(found))
        self.assertEqual(len(self.rows("search", "trust", "--sources", "s2", "--exclude", empty)), 1)
        self.rows("quotes", empty, code=1)

    def test_an_address_with_a_space(self):
        papers.fetch(openalex.Run(True), f"{self.base}/files/a b\u00e9%20c.pdf?x=1&y=%2F")
        self.assertEqual(self.server.seen[-1][:2], ("/files/a b\u00e9 c.pdf", {"x": "1", "y": "/"}))

    def test_tidy_leaves_a_field_without_a_value(self):
        bib = self.folder / "x.bib"
        bib.write_text("@article{a, title={X y z}, author={A B}, pages = , year=2001}\n")
        self.assertIn("pages = ,", self.run_cli("tidy", bib)[1])

    def test_the_placeholder_for_no_author(self):
        record = crossref("10.1000/na", author=[{"name": "&NA;", "sequence": "first"}])
        with mock.patch.dict(REGISTRY, {"10.1000/na": record}):
            self.assertNotIn("NA", self.run_cli("cite", "10.1000/na")[1].replace("10.1000/na", ""))
        self.assertEqual(papers.compare({"author": "Li, Bo"}, papers.facts(record)), [])

    def test_no_empty_date_for_pandoc(self):
        with mock.patch.dict(REGISTRY, {"10.1000/undated": crossref("10.1000/undated", issued={"date-parts": [[None]]})}):
            self.assertNotIn("issued", json.loads(self.run_cli("cite", "10.1000/undated", "--style", "csl")[1])[0])

    def test_books_come_from_open_library(self):
        self.server.books = [{"title": "Nudge", "subtitle": "Improving Decisions About Health", "author_name": ["Richard H. Thaler", "Cass R. Sunstein"], "first_publish_year": 2007, "publish_year": [2008, 2009]}]
        self.server.lines = [crossref("10.1000/review", "Nudge: Improving decisions about health", author=[{"family": "Adkisson"}], issued={"date-parts": [[2008]]})]
        line = "Thaler, R. H., & Sunstein, C. R. (2008). Nudge: Improving decisions about health (2nd ed.). New Haven, CT: Yale University Press."
        row, = self.rows("check", line)
        self.assertEqual([row[name] for name in ("verdict", "doi", "title", "year", "author")], ["ok", "", "Nudge: Improving Decisions About Health", "2008", "Thaler"])
        bib = self.folder / "b.bib"
        bib.write_text("@book{n, author={Thaler, Richard H. and Sunstein, Cass R.}, title={Nudge: Improving decisions about health}, publisher={Yale}, year={2009}}")
        self.assertEqual(self.rows("check", bib)[0]["verdict"], "ok")
        row, = self.rows("check", line.replace("2008", "1950"), code=1)
        self.assertEqual(row["differs"], "year")
        fake = "Thaler, R. H. (2008). Nudge: How supermarkets fool the shoppers. Yale University Press."
        self.assertEqual(self.rows("check", fake, code=1)[0]["differs"], "title")
        del self.server.books[0]["subtitle"]
        row, = self.rows("check", fake, "--fresh", code=1)
        self.assertEqual((row["verdict"], row["notices"]), ("ok", "Open Library has the main title only: look for the subtitle"))
        self.server.broken = {"/openalex": 503, "/crossref": 503}  # only a book that fits can answer for the indexes
        self.assertEqual([self.rows("check", line.replace("2008", year), "--fresh", code=1)[0]["verdict"] for year in ("2008", "1950")], ["ok", "unknown"])
        self.server.broken, self.server.lines = {"/openlibrary": 503}, [crossref("10.1000/r", "Nudge: Improving decisions about health", author=[{"family": "Thaler"}])]
        self.assertEqual(self.rows("check", line, "--fresh", code=1)[0]["differs"], "year")
        self.server.broken, self.server.lines = {}, []
        for wrong in (line.replace("Nudge", "Push"), line.replace("Thaler", "Hartwell")):
            with mock.patch.object(Sources, "on_crossref", lambda self, *_: self.reply({"message": {"items": []}})):
                self.assertEqual(self.rows("check", wrong, "--fresh", code=1)[0]["verdict"], "not found")
        asked = len(self.asked("openlibrary"))
        self.rows("check", "Hartwell, Q. (2008). Trust in many villages of the high Alps. Journal of Trust, 12(3), 45-67.", code=1)
        self.assertEqual(len(self.asked("openlibrary")), asked)  # an article is no book

    def test_an_edition_is_no_part_of_the_title(self):
        for more, kept in (("(2nd ed.)", ""), ("(Third edition, Vol. 1)", ""), ("(fifth grade education in Norway)", " (fifth grade education in Norway)")):
            self.assertEqual(papers.title_parts({"title": f"Class size and income {more}"}), ["Class size and income" + kept])

    def test_open_library_does_not_answer(self):
        self.server.broken = {"/openlibrary": 500}
        with mock.patch.object(Sources, "on_crossref", lambda self, *_: self.reply({"message": {"items": []}})):
            row, = self.rows("check", "Thaler, R. H. (2008). Nudge: Improving decisions about health. Yale University Press.", code=1)
        self.assertEqual(row["verdict"], "unknown")

    def test_a_match_that_is_a_review_or_a_working_paper(self):
        self.server.lines = [crossref("10.1000/review", "Nudge: Improving decisions about health", author=[{"family": "Adkisson"}])]
        row, = self.rows("check", "Thaler, R. H. (2019). Nudge: Improving decisions about health. Yale University Press.", code=1)
        self.assertEqual((row["differs"], row["notices"]), ("first author", "perhaps a review of the cited book"))
        self.server.lines[0]["type"] = "book"
        row, = self.rows("check", "Thaler, R. H. (2019). Nudge: Improving decisions about health. Yale University Press.", "--fresh", code=1)
        self.assertEqual((row["differs"], row["notices"]), ("first author", ""))
        self.server.lines = [crossref("10.3386/w4509", "Minimum wages and employment in fast food", type="report")]
        line = "Berg, J. (2021). Minimum wages and employment in fast food. American Economic Review, 84(4), 772-793."
        row, = self.rows("check", line, code=1)
        self.assertEqual((row["differs"], row["notices"]), ("year", "the match is a working paper, not the cited article"))

    def test_a_short_title_at_the_cited_place(self):
        self.server.lines = [crossref("10.1023/a", "Random Forests", author=[{"family": "Breiman"}], volume="45", page="5-32", issued={"date-parts": [[2001]]})]
        row, = self.rows("check", "Cutler, A. (2001). Random forests. Machine Learning, 45(1), 5-32.", code=1)
        self.assertEqual((row["verdict"], row["differs"], row["author"]), ("differs", "first author", "Breiman"))
        row, = self.rows("check", "Cutler, A. (2001). Random forests. Machine Learning, 46(1), 5-32.", code=1)
        self.assertEqual(row["verdict"], "not found")

    def test_a_web_page(self):
        pages = {"old": "<html><body><h2>Chapter VII</h2><p>He \u201csaved\u201d a third</body>".encode("cp1252"), "new": "<p>Caf\u00e9".encode()}
        with mock.patch.object(Sources, "on_files", lambda source, rest, _: source.reply(pages[rest])):
            old, new = self.rows("read", f"{self.base}/files/old", f"{self.base}/files/new", "--folder", self.folder)
        self.assertEqual((old["status"], old["route"], old["sections"]), ("web page", "web page", "3 Chapter VII"))
        self.assertIn("only a summary", old["note"])
        self.assertIn("He \u201csaved\u201d a third", Path(old["file"]).read_text(encoding="utf-8"))
        self.assertIn("Caf\u00e9", Path(new["file"]).read_text(encoding="utf-8"))
        self.assertNotIn("WARNING", self.err)
        self.server.works["10.1000/s"] = {**work(9, TITLE, "10.1000/s"), "best_oa_location": {"is_oa": True, "pdf_url": f"{self.base}/files/landing"}}
        row, = self.rows("read", "10.1000/s", "--folder", self.folder)  # the page before a PDF is no text
        self.assertEqual(row["words"], "0")

    def test_what_is_read_as_a_web_page(self):
        russian = "\u0427\u0443\u0436\u043e\u0435 \u043d\u0435\u0431\u043e"
        for raw, lines in ((f'<meta http-equiv=x content="text/html; charset=windows-1251"><p>{russian}'.encode("cp1251"), [russian]),
                           (b"1. Introduction\nOne line\nThe next", ["1. Introduction", "One line", "The next"]),
                           (b"<html><head><title>T</title><body><p>Text", ["Text"]),
                           (b"<html><body><p>Before</p><h1>T</h1><p>After</p>", ["Before", "# T", "After"]),
                           (b"<html><body><div>Menu</div><h1>T</h1><div id=app></div>", [])):
            self.assertEqual(papers.web_lines(raw), lines)
        for raw in (b"PK\3\4\0\0", russian.encode("cp1251")):
            with self.assertRaises(papers.Fail):
                papers.web_lines(raw)

    def test_a_registered_doi_without_a_record(self):
        usual = Sources.on_doi
        with mock.patch.object(Sources, "on_doi", lambda source, rest, params: source.reply({"responseCode": 1}) if "handles" in rest else usual(source, rest, params)):
            row, = self.rows("check", "10.1000/gone", code=1)
        self.assertEqual((row["verdict"], row["differs"]), ("not found", ""))

    def test_a_failed_batch_keeps_the_others(self):
        self.server.works = {f"10.1000/{n}": work(n, f"Paper {n}", f"10.1000/{n}") for n in range(1, 5)}
        usual = Sources.on_openalex
        del self.server.works["10.1000/2"]
        for code, expected in ((503, (1, 1)), (400, (2, 0))):  # one malformed identifier refuses a batch: then each is asked alone
            def half(source, rest, params):
                if "filter" not in params:
                    return usual(source, rest, params)
                return source.reply({"message": "no"}, code) if "10.1000/1" in params["filter"] else source.reply({"results": [work(3, "Paper 3", "10.1000/3")]})
            problems = []
            with mock.patch.object(Sources, "on_openalex", half), mock.patch.object(openalex, "PAGE", 2):
                found = openalex.known_works(openalex.Run(True), {"doi": [f"10.1000/{n}" for n in range(1, 5)]}, "id", problems)
            self.assertEqual((len(found), len(problems)), expected, code)
        with mock.patch.object(Sources, "on_openalex", half):  # the answer that a work is unknown is not saved
            self.server.seen.clear()
            found = dict(openalex.resolve(openalex.Run(True), "works", {"a": "doi:10.1000/1", "b": "doi:10.1000/2"}, "id"))
        self.assertEqual((bool(found["a"]), found["b"], sum("10.1000/2" in path for path, _, _ in self.server.seen)), (True, None, 1))

    def test_a_failure_leaves_the_old_file(self):
        old = self.folder / "old.bib"
        old.write_text("mine")
        self.server.broken = {"/crossref": 404, "/datacite": 404, "/doi": 404}
        self.assertEqual(self.run_cli("cite", "10.1000/none", "--out", old)[0], 1)
        self.assertEqual(old.read_text(), "mine")

    def test_wrong_file_names_are_told_before_the_requests(self):
        (self.folder / "x.csv").write_text("title\nA\n")
        for option, file in (("--exclude", "none.csv"), ("--exclude", "x.csv"), ("--out", "no/x.csv"), ("--log", "no/log.md")):
            self.assertEqual(self.run_cli("search", "trust", option, self.folder / file)[0], 1, file)
            self.assertIn(str(self.folder / file), self.err)
        self.assertEqual(self.server.seen, [])
        self.assertEqual(self.run_cli("read", "10.1000/none", "--folder", self.folder / "new", "--out", self.folder / "new/read.csv")[0], 0, self.err)

    def test_an_unexpected_answer_costs_one_item(self):
        def odd(source, rest, params):
            source.reply({"response": {"docs": []}})
        out = self.folder / "found.csv"
        self.server.results[0]["display_name"] = "Trust \ud83d in strangers"
        with mock.patch.object(Sources, "on_eric", odd):
            self.assertEqual(self.run_cli("search", "trust", "--sources", "openalex,eric", "--out", out)[0], 0, self.err)
        self.assertIn("NOT SEARCHED eric: unexpected answer, KeyError", self.err)
        self.assertIn("Trust ? in strangers", out.read_text())
        rows = self.rows("read", "http://[bad", "10.1000/none", "--folder", self.folder / "p")
        self.assertEqual([row["status"] for row in rows], ["unknown", "nothing"])
        self.assertEqual(papers.facts({"issued": {"date-parts": [[]]}, "event": {"start": {"date-parts": []}}})["years"], [])
        usual = papers.facts
        with mock.patch.object(papers, "facts", lambda record: usual(record) if record["DOI"] != "10.1000/b" else 1 / 0), \
                mock.patch.object(papers, "registered", lambda run, doi: {"DOI": doi, "title": "Trust"}):
            rows = self.rows("check", "10.1000/a", "10.1000/b", code=1)
        self.assertEqual([row["verdict"] for row in rows], ["ok", "unknown"])

    def test_a_pdf_of_the_user_stays(self):
        folder = self.folder / "p"
        folder.mkdir()
        mine = folder / "10.1000_s.pdf"
        mine.write_bytes(b"mine")
        self.server.works["10.1000/s"] = {**work(9, TITLE, "10.1000/s"), "locations": [{"is_oa": True, "pdf_url": f"{self.base}/files/paper.pdf"}]}
        for text, files in ((["Design for Pereira", "Paula Grajales"] * 200, 1), ([TITLE, "Joyce Berg"] * 200, 2), ([TITLE, "Joyce Berg"] * 200, 2)):
            with mock.patch.object(papers, "pdf_lines", lambda _: text):
                self.rows("read", "10.1000/s", "--folder", folder)
            self.assertEqual((mine.read_bytes(), len(list(folder.glob("*.pdf")))), (b"mine", files))
        with mock.patch.object(Path, "exists", return_value=False):  # it came in after the look
            self.assertEqual(papers.kept(mine, b"new")[0].name, "10.1000_s_3.pdf")
        self.assertEqual(mine.read_bytes(), b"mine")
        with self.assertRaises(TypeError):
            papers.kept(folder / "half.pdf", "no bytes")
        self.assertFalse((folder / "half.pdf").exists())

    def test_texts_of_two_files_with_one_name_in_two_runs(self):
        for name in ("a", "b"):
            (self.folder / name).mkdir()
            (self.folder / name / "paper.pdf").write_bytes(b"%PDF")
        with mock.patch.object(papers, "pdf_lines", lambda file: [f"text of {file.parent.name}"]):
            files = [self.rows("read", self.folder / name / "paper.pdf", "--folder", self.folder / "p")[0]["file"] for name in "aba"]
        self.assertEqual([Path(file).read_text().splitlines()[-1] for file in files], ["text of a", "text of b", "text of a"])
        self.assertEqual(files[0], files[2])

    def test_an_ellipsis_skips_no_chapter(self):
        text, far = "wefindthatthetreatment", "x" * 20_000
        self.assertEqual(papers.place_of([text, "hasnoeffect"], text + far + "hasnoeffect"), -1)
        self.assertEqual(papers.place_of([text, "hasnoeffect"], text + far + text + "onwealthhasnoeffect"), len(text + far))
        self.assertEqual(papers.place_of([], text), -1)

    def test_addresses_of_data_in_a_text(self):
        text = ("<p>Data: https://osf.io/9av87/?view_only=8bb92, code (https://github.com/me/trust-game). Also https://doi.org/10.7910/DVN/MJK1L5related,"
                "osf.io/preprints/abc and again https://osf.io/9av87/?view_only=8bb92</p>")
        with mock.patch.object(Sources, "on_files", lambda source, *_: source.reply(text)):
            row, = self.rows("read", f"{self.base}/files/page", "--folder", self.folder)
            named = [f"{self.base}/files/10.1000/nowhere", "10.1000/nowhere"]  # no index knows this DOI
            self.assertEqual([one["status"] for one in self.rows("read", *named, "--folder", self.folder)], ["web page", "nothing"])
        other = {"raw": f"{self.base}/files/10.1000/paper.pdf", "name": "other", "lines": [], "route": None, "paper": {"doi": "10.1000/paper", "title": TITLE, "authors": "Joyce Berg"}}
        index = {**other, "raw": f"{self.base}/files/12345", "name": "index"}  # a page such as that of PubMed
        with mock.patch.object(papers, "pdf_lines", lambda _: ["The ecology of moss", "Ann Lee"]):
            papers.add_given_pages(openalex.Run(), [other, index], self.folder)
        self.assertEqual((other["lines"], index["lines"]), ([], []))
        self.assertEqual(row["data"], "https://osf.io/9av87/?view_only=8bb92 https://github.com/me/trust-game https://doi.org/10.7910/DVN/MJK1L5")

    def test_without_budget_works_are_asked_alone(self):
        usual = Sources.on_openalex

        def spent(source, rest, params):
            if "filter" in params or "search" in str(params):
                return source.reply({"message": "Daily budget used up. Resets at 07:14 UTC.", "reason": "daily_budget"}, 429)
            usual(source, rest, params)
        self.server.works = {"10.1000/a": {**work(1, TITLE, "10.1000/a"), "cited_by_count": 77, "is_retracted": True}}
        with mock.patch.object(Sources, "on_openalex", spent):
            rows = self.rows("search", "trust", "--sources", "pubmed", "--columns", "id,cited_by_count")
            self.assertIn({"id": "W1", "cited_by_count": "77"}, rows)
            self.assertNotIn("some rows lack", self.err)
            self.server.works["10.1000/good"] = {**work(2, TITLE, "10.1000/good"), "is_retracted": True}
            row, _ = self.rows("check", "10.1000/good", "10.1000/found", code=1)
            self.assertIn("marked as retracted in OpenAlex", row["notices"])
            with mock.patch.object(openalex, "ALONE", 1):
                self.rows("search", "trust", "--sources", "pubmed")
                self.assertIn("some rows lack OpenAlex ID, citations or abstract: HTTP 429", self.err)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Windows has no such pipe")
    def test_references_from_a_pipe(self):
        pipe = self.folder / "pipe"
        os.mkfifo(pipe)
        threading.Thread(target=lambda: pipe.write_text("10.1000/good\n"), daemon=True).start()
        self.assertEqual([row["doi"] for row in self.rows("check", pipe)], ["10.1000/good"])

    def test_a_host_that_wants_its_cookie_back(self):
        def files(source, *_):
            if "seen=1" in (source.headers["Cookie"] or ""):
                return source.reply("<p>The text")
            source.reply("", 302, Location=source.path, Set_Cookie="seen=1")
        with mock.patch.object(Sources, "on_files", files):
            row, = self.rows("read", f"{self.base}/files/page", "--folder", self.folder)
        self.assertEqual(row["status"], "web page")

    def test_a_doi_that_does_not_exist(self):
        row, = self.rows("check", "10.1000/gone", code=1)
        self.assertEqual((row["verdict"], row["differs"]), ("not found", "DOI does not exist"))

    def test_a_journal_without_volume_is_no_book(self):
        self.server.lines = [crossref("10.1000/w", "Works councils, wages and job satisfaction", author=[{"family": "Grund"}], **{"container-title": ["Applied Economics"]})]
        for line, notice in (("Applied Economics.", ""), ("Routledge.", "perhaps a review of the cited book")):
            row, = self.rows("check", f"Pfeifer, C. (2019). Works councils, wages and job satisfaction. {line}", code=1)
            self.assertEqual((row["differs"], row["notices"]), ("first author", notice))

    def test_proceedings_without_a_date(self):
        record = crossref("10.1000/p", type="proceedings-article", issued={"date-parts": [[None]]}, event={"start": {"date-parts": [[2009, 6, 14]]}})
        self.assertEqual(papers.facts(record)["years"], [2009])
        self.assertEqual(papers.issued(record), {"date-parts": [[2009]]})

    def test_letter_salad_is_no_text(self):
        salad = "nzlA issut)I SHHM gnbftoW isqs nsibliilD iodsd aBout " * 60
        good = "We asked many people who live in small villages, and some students with a PhD, how they write. " * 60
        self.assertEqual([bool(papers.legible(text.splitlines())) for text in (salad, good, "nzlA short")], [False, True, True])
        with mock.patch.object(papers.subprocess, "run", lambda *_, **__: mock.Mock(returncode=0, stdout=salad.encode())), \
                mock.patch.object(papers.shutil, "which", lambda _: "yes"):
            own = self.folder / "scan.pdf"
            own.write_bytes(b"%PDF")
            row, = self.rows("read", own, "--folder", self.folder / "out")
            self.assertEqual(row["status"], "nothing")
            self.assertIn("probably a scan", row["note"])
            self.server.works["10.1000/s"] = {**work(9, TITLE, "10.1000/s"), "best_oa_location": {"is_oa": True, "pdf_url": f"{self.base}/files/paper.pdf"}}
            row, = self.rows("read", "10.1000/s", "--folder", self.folder / "out")
            self.assertEqual(row["status"], "nothing")
            self.assertIn("10.1000_s.pdf", row["note"])

    def test_the_text_of_an_earlier_version(self):
        self.server.works["10.1000/s"] = {**work(9, TITLE, "10.1000/s"), "type": "article", "locations": [
            {"is_oa": True, "version": "submittedVersion", "pdf_url": f"{self.base}/files/paper.pdf"}]}
        with mock.patch.object(papers, "pdf_lines", lambda _: ["Joyce Berg asked."] * 200):
            row, = self.rows("read", "10.1000/s", "--folder", self.folder / "out")
            self.assertIn("perhaps an earlier version", row["note"])
            with mock.patch.object(papers, "pdf_lines", lambda _: ["Berg asked."]):
                note = self.rows("read", "10.1000/s", "--folder", self.folder / "out")[0]["note"]
            self.assertTrue("very little text" in note and "earlier version" in note, note)
            self.server.works["10.1000/s"]["locations"][0]["version"] = "publishedVersion"
            self.assertEqual(self.rows("read", "10.1000/s", "--folder", self.folder / "out", "--fresh")[0]["note"], "")

    def test_tidy_joins_entries_that_say_the_same(self):
        def left(*entries):
            bib = self.folder / "d.bib"
            bib.write_text("\n".join(f"@article{{{name}, author={{{author}}}, title={{{title}}}, journal={{{journal}}}, year={{1979}}}}" for name, author, title, journal in entries))
            return self.run_cli("tidy", bib, "--dedupe")[1]

        short = "Prospect theory"[:14]
        self.assertEqual(left(("a", "Kahneman, Daniel", short, "J"), ("b", "Kahneman, Daniel", short, "J")).count("@"), 1)
        self.assertEqual(left(("a", "Kahneman, Daniel", short, "J"), ("b", "Kahneman, D.", short, "J")).count("@"), 2)
        text = left(("a", "Kahneman, D. and Tversky, A", TITLE, "J"), ("b", "Daniel Kahneman and Tversky, Amos", TITLE, "J"))
        self.assertEqual(text.count("@"), 1)
        self.assertIn("Daniel Kahneman and Tversky, Amos", text)
        self.assertIn("Ben", left(("a", "Sch\u00f6lkopf, Ben", TITLE, "J"), ("b", 'Sch{\\"o}lkopf, B.', TITLE, "J")))
        self.assertEqual(left(("a", "Krueger, AB", TITLE, "J"), ("b", "Krueger, Alan B.", TITLE, "J")).count("@"), 1)
        for one, two in (("Li, Xia", "Li, Xiaoming"), ("Smith", "Smith, Kate"), ("Card, David and Krueger, A. B.", "Card, D. and Krueger, Alan")):
            self.assertEqual(left(("a", one, TITLE, "J"), ("b", two, TITLE, "J")).count("@"), 2, one)
        for other in ("Kahneman, Eva and Tversky, A", "Kahneman, D.", "Kahneman, D. and Li, A"):
            self.assertEqual(left(("a", "Kahneman, Daniel and Tversky, Amos", TITLE, "J"), ("b", other, TITLE, "J")).count("@"), 2, other)
        self.assertEqual(left(("k", "Kahneman, D.", TITLE, "J"), ("k", "Kahneman, Daniel", TITLE, "J")).count("@"), 1)
        self.assertNotIn("another author", self.err)

    def test_tidy_protects_capitals(self):
        bib = self.folder / "p.bib"
        bib.write_text("@misc{a, title={Mapping DNA in Germany with care and time}, year={2001}}\n@misc{b, title={The {EU} and DNA}, year={2001}}\n")
        text = self.run_cli("tidy", bib, "--protect", "--out", self.folder / "q.bib") and (self.folder / "q.bib").read_text()
        self.assertIn("{Mapping {DNA} in {Germany} with care and time}", text)
        self.assertIn("{The {EU} and DNA}", text)
        self.run_cli("tidy", self.folder / "q.bib", "--protect", "--out", self.folder / "r.bib")
        self.assertEqual((self.folder / "r.bib").read_text(), text)
        self.assertEqual(papers.shielded("The fall of Mu\u0308nchen and what it did to people in small villages"), "The fall of {M\u00fcnchen} and what it did to people in small villages")
        self.assertIn("with DNA", self.run_cli("tidy", bib)[1].replace("Mapping DNA", "with DNA"))

    def test_holes_in_a_styled_citation(self):
        with mock.patch.object(Sources, "on_doi", lambda self, *_: self.reply("Card, D. (1993). Minimum Wages (, Ed.). NBER.")):
            self.assertEqual(self.run_cli("cite", "10.1000/good", "--style", "apa-6th-edition")[1], "Card, D. (1993). Minimum Wages. NBER.\n")
        for text, told in (("[1], Ed., \u201cEstimating,\u201d Science, 2015.", True), (", editor. Estimating. 2015.", True), ("[1] B. Edwards, Estimating.", False)):
            with mock.patch.object(Sources, "on_doi", lambda self, *_: self.reply(text)):
                self.run_cli("cite", "10.1000/good", "--style", "ieee", "--fresh")
            self.assertEqual("left out the author" in self.err, told, text)
        text = "Berg, J. (2019). Trust. Games, 10(1), 1--9. https://doi.org/10.1000/GOOD--A doi:10.1000/A--B"
        with mock.patch.object(Sources, "on_doi", lambda self, *_: self.reply(text)):
            self.assertEqual(self.run_cli("cite", "10.1000/good", "--style", "ieee", "--fresh")[1],
                             "Berg, J. (2019). Trust. Games, 10(1), 1\u20139. https://doi.org/10.1000/good--a doi:10.1000/A--B\n")

    def test_the_number_of_an_nber_paper(self):
        self.assertIn("number={w1}", self.run_cli("cite", "10.3386/w1")[1])
        self.assertIn("IS  - w1", self.run_cli("cite", "10.3386/w1", "--style", "ris")[1])

    def test_papers_that_semantic_scholar_has_without_a_doi(self):
        row = papers.s2_row({"title": TITLE, "externalIds": {"MAG": "77", "CorpusId": 1}})
        self.assertEqual(papers.merge([("s2", [row])])[0]["id"], "W77")
        two = papers.merge([("openalex", [{"id": "W77", "title": "Bowling alone", "year": 1995}]), ("s2", [{**row, "title": "Bowling alone", "year": 2000}])])
        self.assertEqual([(one["id"], one["found_in"]) for one in two], [("W77", "openalex+s2")])
        self.assertNotIn("id", papers.s2_row({"title": TITLE, "externalIds": {"MAG": "77", "DOI": "10.1000/a"}}))

    def test_a_seed_under_another_doi(self):
        answers, match = Sources.on_s2, {"paperId": "s1", "title": TITLE.upper(), "authors": [{"name": "J. Berg"}]}

        def on_s2(handler, rest, params):
            if rest == "paper/search/match":
                return handler.reply({"data": [match]})
            if rest == "paper/batch" and handler.body["ids"] == ["DOI:10.1000/good"]:
                return handler.reply({"error": "none"}, 400)
            return answers(handler, rest, params)

        with mock.patch.object(Sources, "on_s2", on_s2):
            self.assertIn("10.1000/c1", [row["id"] for row in self.rows("similar", "10.1000/good")])
            self.assertIn(["s1"], self.server.batches)
            self.assertNotIn("not in Semantic Scholar", self.err)
            match["authors"] = [{"name": "Bo Li"}]
            self.rows("similar", "10.1000/good", "--fresh", code=1)

    def test_findings_are_no_error(self):
        self.rows("check", "10.1000/pulled", code=1)
        self.assertIn("LOOK: 1 of 1: ", self.err)
        self.assertNotIn("ERROR", self.err)

    def test_labels_of_the_map_stay_inside(self):
        rows = [{"id": f"W{n}", "title": "T", "year": 2000 + n, "cited_by_count": n, "doi": "", "is_retracted": False} for n in range(20)]
        page = papers.drawn(rows, ["Abellan-Perpinan-Martinez 2024"] * 20, [], collections.Counter(), collections.Counter(), list(range(20)))
        places = [int(x) for x in re.findall(r'<text x="(-?\d+)" y="\d+">Abellan', page)]
        self.assertTrue(places and all(0 <= x < 1160 - 6.5 * 30 for x in places), places)

    # third round of improvements

    def test_no_given_name_gets_lost(self):
        def left(one, two):
            bib = self.file("n.bib", "\n".join(f"@article{{{name}, author={{{author}}}, title={{{TITLE}}}, journal={{J}}, year={{1979}}}}"
                                               for name, author in (("a", one), ("b", two))))
            return self.run_cli("tidy", bib, "--dedupe", "--no-fix")[1]

        for one, two in (("Smith, John", "Smith, J. A."), ("Smith, J. Albert", "Smith, John")):
            self.assertEqual(left(one, two).count("@"), 2, one)
        self.assertEqual(left("Smith, J. A.", "Smith, John A.").count("@"), 1)

        # of two equally full spellings the one with the accent and the small letters stays
        for plain, better in (("Muller, J.", "M\u00fcller, J."), ("Muller, J.", 'M{\\"u}ller, J.'), ("SMITH, JOHN", "Smith, John")):
            for pair in ((plain, better), (better, plain)):
                text = left(*pair)
                self.assertEqual((text.count("@"), better in text), (1, True), pair)

    def test_a_book_in_other_styles(self):
        self.server.books = [{"title": "Nudge", "subtitle": "improving decisions about health", "author_name": ["Richard H. Thaler", "Cass R. Sunstein"], "first_publish_year": 2008},
                             {"title": "Development as Freedom", "author_name": ["Amartya Sen"], "first_publish_year": 1999},
                             {"title": "Econometric analysis of panel data", "author_name": ["Badi H. Baltagi"], "first_publish_year": 2001},
                             {"title": "The selfish gene", "author_name": ["Richard Dawkins"], "first_publish_year": 1976, "publish_year": [1989]}]
        self.server.lines = [crossref("10.1000/other", "Something else")]
        for line in ("Thaler RH, Sunstein CR. Nudge: improving decisions about health. New Haven: Yale University Press; 2008.",
                     "Sen, Amartya. Development as Freedom. Oxford University Press, 1999.",
                     "Sen A. Development as Freedom. Oxford: Oxford University Press; 1999.",
                     "Baltagi, B. H. (2001). Econometric analysis of panel data, 2nd ed. Wiley.",
                     "Dawkins, R. (1989). The selfish gene (New ed.). Oxford University Press."):
            with self.subTest(line):
                self.assertEqual(self.run_cli("check", line)[0], 0, self.err)

    def test_a_silent_open_library_is_named(self):
        self.server.lines = [crossref("10.1000/review", "Thinking, fast and slow", author=[{"family": "Adkisson"}], issued={"date-parts": [[2012]]})]
        self.server.broken = {"/openlibrary": 503}
        self.run_cli("check", "Kahneman, D. (2011). Thinking, fast and slow. Farrar, Straus and Giroux.")
        self.assertRegex(self.err, "WARNING: Open Library did not answer.*Thinking, fast and slow")

    def test_a_book_without_a_year(self):
        self.server.books = [{"title": "Development as Freedom", "author_name": ["Amartya Sen"]}]
        self.server.lines = [crossref("10.1000/other", "Something else")]
        self.run_cli("check", "Sen, A. (1234). Development as Freedom. Oxford University Press.")
        self.assertRegex(self.err, "WARNING: year not checked.*Development as Freedom")

    def test_an_encoded_slash(self):
        for address in ("https://www.scopus.com/inward/record.uri?eid=1&doi=10.1016%2fj.jebo.2020.01.001&partnerID=40&md5=abc",
                        "https://doi.org/10.1016%2Fj.jebo.2020.01.001?via=ihub"):
            self.assertEqual(papers.bare_doi(address), "10.1016/j.jebo.2020.01.001")

    def test_a_scan_known_to_semantic_scholar(self):
        with mock.patch.object(papers, "pdf_lines", lambda file: []):
            row, = self.rows("read", "10.1000/s", "--folder", self.folder / "out")
        self.assertIn("probably a scan", row["note"])

    def test_a_year_that_is_no_number(self):
        table = self.file("found.csv", "id,title,year,cited_by_count\nW1,One,n.d.,many\nW2,Two,2001.0,3\n")
        self.assertEqual([(row["year"], row["cited_by_count"]) for row in self.rows("rank", table, "--columns", "id,year,cited_by_count")],
                         [("", "0"), ("2001", "3")])

    def test_map_with_crossref_alone(self):
        found, out = self.file("found.csv", "id,doi,title,year\n10.1000/c3,10.1000/c3,One,2020\n10.1000/p9,10.1000/p9,Two,2010\n"), self.folder / "map.html"
        self.server.broken = {"/openalex": 400, "/s2": 403}
        self.assertEqual(self.run_cli("map", found, "--out", out)[0], 0, self.err)
        self.assertEqual(out.read_text(encoding="utf-8").count("<path "), 1)
        self.assertRegex(self.err, "WARNING: no reference lists from Semantic Scholar")

    def test_map_leaves_out_excluded_works(self):
        marks, out = self.file("marks.csv", "id,mark\nW1,include\nW2,include\n10.1000/w8,exclude\nW7,exclude\nW6,unsure\n"), self.folder / "map.html"
        found = self.file("found.csv", "id,doi,title,year\nW1,10.1000/1,One,2019\nW2,10.1000/2,Two,2019\n10.1000/w8,10.1000/w8,Eight,2000\n"
                          "W7,,Seven,2000\nW6,,Six,2000\nW5,,Five,2000\n")
        self.server.network = [cites(1, "1", 5, 6, 7, 8, 9), cites(2, "2", 5, 6, 7, 8, 9)]
        self.assertEqual(self.run_cli("map", found, "--marks", marks, "--out", out)[0], 0, self.err)
        self.assertNotRegex(self.err, "by 2: 10.1000/w[78]")
        self.assertRegex(self.err, r"by 2: 10.1000/w5 .*\(in your files, without a mark\)\n")
        self.assertRegex(self.err, r"by 2: 10.1000/w6 .*\(in your files, unsure\)\n")
        self.assertRegex(self.err, "by 2: 10.1000/w9 The work W9\n")

    def test_network_orders_people_by_papers(self):
        rows = [{"author_id": str(n), "author_name": f"N{n}", "num_papers": count, "total_page_rank": weight}
                for n, count, weight in ((1, 1, 0.9), (2, 7, 0.2), (3, 7, 0.3))]
        with mock.patch.object(papers, "inciteful", lambda *_, **__: {"rows": rows, "provenance": {}, "diagnostics": {}}):
            self.assertEqual([row["id"] for row in self.rows("network", "10.1000/seed", "--show", "authors", "--limit", "2")], ["A3", "A2"])

    def test_rank_leaves_out_the_twin(self):
        found = self.file("found.csv", "id,doi,title,authors,year\n" + "".join(
            f"10.1000/{name},10.1000/{name},{title},{who},2019\n" for name, title, who in (
                ("paper", TITLE, "Joyce Berg"), ("draft", TITLE, "Joyce Berg"), ("other", TITLE, "Bo Li"), ("more", "Another thing altogether", "Bo Li"))))
        marks = self.file("marks.csv", "id,mark\n10.1000/paper,include\n")
        self.assertCountEqual([row["id"] for row in self.rows("rank", found, "--marks", marks)], ["10.1000/other", "10.1000/more"])
        self.assertIn("1 left out, another version of an included paper: 10.1000/draft", self.err)
        self.assertIn("2 to screen", self.err)
        marks.write_text("id,mark,reason\n10.1000/draft,exclude,working paper\n")  # the article is still to judge
        self.assertIn("10.1000/paper", [row["id"] for row in self.rows("rank", found, "--marks", marks)])

    def test_two_versions_are_named_on_screen(self):
        self.assertIn("same_title_as", self.rows("search", "trust")[0])

    def test_an_unquoted_comma(self):
        (self.folder / "a.txt").write_text("We asked 40 people, and most agreed with us.\n")
        table = self.file("evidence.csv", "claim,quote,file\nAll, or most, agree,We asked 40 people,a.txt\n"
                          '"All, or most, agree","We asked 40 people, and most agreed",a.txt,,\n')
        rows = self.rows("quotes", table, code=1)
        self.assertEqual([row["verdict"] for row in rows], ["more cells than columns: put quotation marks around a text with a comma", "found"])

    def test_the_nearest_passage(self):
        (self.folder / "a.txt").write_text("# Title\n[page 3]\nNothing here.\nIn all, payment reduced the number of dona-\ntions by 12% among women, not men.\nThe end.\n")
        table = self.file("evidence.csv", 'quote,file\n"payment reduced the number of donations by 21% among women",a.txt\n'
                          '"a sentence that nobody wrote anywhere",a.txt\n"payment reduced the number of dona",a.txt\n')
        rows = self.rows("quotes", table, code=1)
        self.assertEqual([row["verdict"] for row in rows], ["missing", "missing", "found"])
        self.assertRegex(rows[0]["nearest"], r"^page 3, line 4: .*payment reduced the number of dona- tions by 12% among women")
        self.assertEqual([row["nearest"] for row in rows[1:]], ["", ""])

    def test_the_plan_of_a_long_question(self):
        self.rows("search", "--sources", "meaning", "--own", "meaning=" + "trust " * 400)
        self.assertEqual(len(next(params["search.semantic"] for params in self.asked("openalex") if "search.semantic" in params)), 1500)
        self.assertRegex(self.err, "WARNING: only the first 1,500 characters")

    def test_a_title_behind_a_list_of_names(self):
        cases = {"Stokey, Nancy L., Robert E. Lucas Jr., and Edward C. Prescott. 1989. Recursive Methods in Economic Dynamics. Cambridge, MA: Harvard University Press.": "Recursive Methods in Economic Dynamics",
                 "Kagel, John H., and Alvin E. Roth, eds. 1995. The Handbook of Experimental Economics. Princeton, NJ: Princeton University Press.": "The Handbook of Experimental Economics",
                 "Gary S. Becker and Kevin M. Murphy. Social Economics in a Market. Cambridge, MA: Harvard University Press, 2000.": "Social Economics in a Market",
                 "Smith J, Doe A. Trends in smoking among 15 to 24 year olds, 1990 to 2010. Lancet Public Health. 2020;5(5):e279-88.": "Trends in smoking among 15 to 24 year olds, 1990 to 2010",
                 "Lee A. Learning in primary, secondary special ed classrooms. Wiley; 2001.": "Learning in primary, secondary special ed classrooms"}
        for line, title in cases.items():
            self.assertIn(title, papers.title_parts({"raw": line}))

    def test_papers_without_authors_are_no_twins(self):
        found = self.file("found.csv", "id,title,authors,year\nW1,Introduction to the special issue,,2019\nW2,Introduction to the special issue,,2001\n")
        self.assertEqual([row["id"] for row in self.rows("rank", found, "--marks", self.file("marks.csv", "id,mark\nW1,include\n"))], ["W2"])

    def test_the_nearest_passage_in_a_long_line(self):
        cited = "(Smith et al., 2001, pp. 12-15; Doe & Roe, 1999, p. 3; Poe, 2003), F(1, 24) = 3.5, p < .05. " * 25
        (self.folder / "a.txt").write_text(f"{cited}Payment reduced the number of blood donations by 12% among women. {'The long end of this paragraph has words only. ' * 20}\n")
        row, = self.rows("quotes", self.file("e.csv", 'quote,file\nPayment reduced the number of blood donations by 21% among women,a.txt\n'), code=1)
        self.assertIn("Payment reduced the number of blood donations by 12% among women.", row["nearest"])

    def test_no_accent_gets_lost(self):
        for one, two, count in (("M\u00fcller, H.", "Muller, Hans", 2), ("M\u00fcller, Hans and Nunez, Jose", "Muller, Hans and N\u00fa\u00f1ez, Jos\u00e9", 2),
                                ("Muller, H.", "M\u00fcller, Hans", 1)):
            entries = "\n".join(f"@article{{{name}, author={{{author}}}, title={{{TITLE}}}, journal={{J}}, year={{1979}}}}" for name, author in (("a", one), ("b", two)))
            text = self.run_cli("tidy", self.file("n.bib", entries), "--dedupe", "--no-fix")[1]
            self.assertEqual((text.count("@"), "M\u00fcller" in text), (count, True), one)

    def test_a_map_without_a_gap_has_no_heading(self):
        found = self.file("found.csv", "id,doi,title,year\nW1,10.1000/1,One,2019\nW2,10.1000/2,Two,2019\n10.1000/w8,10.1000/w8,Eight,2000\n")
        self.server.network = [cites(1, "1", 8), cites(2, "2", 8)]
        marks = self.file("marks.csv", "id,mark\nW1,include\nW2,include\n10.1000/w8,exclude\n")
        self.assertEqual(self.run_cli("map", found, "--marks", marks, "--out", self.folder / "map.html")[0], 0, self.err)
        self.assertNotIn("not among them", self.err)

    # fourth round of improvements

    def by_words(self, *works):
        """Answers a search for titles like OpenAlex: each word must be there."""
        def answer(run, asked, size, page=1):
            found = [one for one in works if any(set(title.lower().split()) <= set(one["display_name"].lower().replace(":", "").replace("*", "").split()) for title in asked)]
            return {"meta": {"count": len(found)}, "results": found}
        return mock.patch.object(papers, "search_titles", answer)

    def test_a_title_alone(self):
        title = "Does working at home work? Evidence from a large experiment"
        works = [{**places(title, (f"10.1000/{name}", kind), by=(who,), year=year), "cited_by_count": count} for name, kind, who, year, count in (
            ("reprint", "journal", "Al Copy", 1984, 3), ("real", "journal", "Nick Bloom", 2015, 900), ("draft", "repository", "Nick Bloom", 2013, 40))]
        self.server.titled = [{**places("Does working at home work evidence from a large experiment in Peru", ("10.1000/peru", "journal")), "cited_by_count": 5000}, *works]
        with mock.patch.dict(REGISTRY, {"10.1000/real": crossref("10.1000/real", title, author=[{"family": "Bloom"}])}):
            row, = self.rows("check", title)
        self.assertEqual((row["verdict"], row["differs"], row["doi"]), ("ok", "", "10.1000/real"))

    def test_an_article_without_the_subtitle(self):
        by = ("Doruk Cengiz", "Arin Dube")
        article = places("The effect of minimum wages on jobs*", ("10.1000/art", "journal"), by=by, year=2019)
        draft = places("The effect of minimum wages on jobs: Evidence from the States", ("10.3386/w2", "repository"), by=by, year=2019)
        record = crossref("10.3386/w2", "The effect of minimum wages on jobs: Evidence from the States", type="report", author=[{"family": "Cengiz"}, {"family": "Dube"}])
        with mock.patch.dict(REGISTRY, {"10.3386/w2": record, "10.1000/art": crossref("10.1000/art", article["display_name"])}), self.by_words(article, draft):
            row, = self.rows("check", "10.3386/w2")
        self.assertEqual(row["published_version"], "10.1000/art")

    def test_cite_takes_the_year_of_the_volume(self):
        late = crossref("10.1000/late", "A *-algebra of trust\n*", volume="130", **{"published-print": {"date-parts": [[2020, 2]]}})
        early = crossref("10.1000/early", "Early", **{"published-print": {"date-parts": [[2018, 2]]}})
        with mock.patch.dict(REGISTRY, {"10.1000/late": late, "10.1000/early": early}):
            for style, wanted in (("apa", "Berg, J. (2020)."), ("ris", "PY  - 2020"), ("bibtex", "berg2020")):
                self.assertIn(wanted, self.run_cli("cite", "10.1000/late", "--style", style)[1])
            self.assertIn("TI  - A *-algebra of trust\n", self.run_cli("cite", "10.1000/late", "--style", "ris")[1])
            self.assertIn("PY  - 2019", self.run_cli("cite", "10.1000/early", "--style", "ris")[1])
        for title, kept in (("Low-Wage Jobs*", "Low-Wage Jobs"), ("Searching with A*", "Searching with A*"), ("A study \u2020", "A study"), ("Motion planning with RRT*", "Motion planning with RRT*")):
            self.assertEqual(papers.facts({"title": [title]})["title"], kept)

    def test_a_similar_title_by_others_is_no_match(self):
        title = "The economics of minimum wage legislation"
        self.server.titled = [places(title + " again", ("10.1000/later", "journal"), by=("Burkhauser",), year=1993)]
        self.server.lines = []
        with mock.patch.dict(REGISTRY, {"10.1000/later": crossref("10.1000/later", title + " again", author=[{"family": "Burkhauser"}], issued={"date-parts": [[1993]]})}):
            row, = self.rows("check", f"Stigler, G. J. (1946). {title}. American Economic Review, 36(3), 358-365.", code=1)
            self.assertEqual((row["verdict"], row["doi"]), ("not found", ""))
            self.assertFalse(papers.is_cited(f"Stigler, G. J. (1946). {title}. Review, 36(3), 358-365.", crossref("10.1000/part", "Minimum wage legislation", author=[])))
            self.assertTrue(papers.is_cited("Elgar. (2017). Minimum wage legislation. Elgar.", crossref("10.1000/part", "Minimum wage legislation", author=[])))
            row, = self.rows("check", f"Stigler, G. J. (1993). {title}. American Economic Review, 36(3), 358-365.", code=1)
            self.assertEqual(row["verdict"], "differs")

    def test_the_summary_counts_retracted_papers(self):
        self.rows("check", "10.1000/pulled", "10.1000/good", code=1)
        self.assertIn("# 2 ok; of these 1 retracted", self.err)

    def test_a_publisher_note_is_no_abstract(self):
        note = "Minimum Wages: Comment by David Neumark. Published in volume 90, issue 5, pages 1362-1396 of American Economic Review"
        index = {word: [at] for at, word in enumerate(dict.fromkeys(note.split()))}
        self.assertEqual(openalex.abstract(index), "")
        for text in ("We ask", "We ask. Published in volume 90, issue 5, it was wrong. This corrects that."):
            self.assertEqual(openalex.abstract({word: [n] for n, word in enumerate(text.split())}), text)

    def test_odd_forms_of_good_records(self):
        for service, body, good in (("crossref", None, False), ("datacite", None, False), ("s2", {"ids": []}, True)):
            with mock.patch.object(papers, "fetch", lambda *_, check, **more: [check(b"[]"), b"[]"][1]), self.subTest(service):
                if good:
                    self.assertEqual(papers.fetch_json(openalex.Run(), service, body=body), [])
                else:
                    with self.assertRaises(papers.Fail):
                        papers.fetch_json(openalex.Run(), service, body=body)
        self.assertEqual(papers.facts({"title": ["RETRACTED ARTICLE: Trust"], "subtitle": ["Evidence from Italy"]})["title"], "Trust: Evidence from Italy")
        self.assertTrue(papers.fuller(r"Skoda, {\v S}tefan Jan", "Skoda, Stefan"))
        self.assertFalse(papers.fuller("Muller, Jan", r'M{\"u}ller, Jan'))  # the accent still counts
        book = {"title": "Trust", "author_name": ["Bo Li", " "], "first_publish_year": 2019}
        with mock.patch.object(papers, "fetch_json", return_value={"docs": [book]}):
            self.assertEqual(papers.book(openalex.Run(), {"title": "Trust", "author": "Li, Bo", "year": "2019"})["author"], [{"family": "Li"}])
        with self.assertRaises(TypeError):
            papers.kept(self.folder / "a.pdf", "no bytes")
        self.assertEqual(list(self.folder.glob("a*")), [])

    def test_years_for_inspire(self):
        self.rows("search", "axion OR leptogenesis", "--sources", "inspire", "--since", "2024")
        self.assertEqual(self.asked("inspire")[0]["q"], "((title axion or abstract axion) or (title leptogenesis or abstract leptogenesis)) and date >= 2024")

    def test_superscripts_stay_apart(self):
        text = "We asked 45<xref><sup>12</sup></xref> people in 2019<sup>3,4</sup>, p &lt; 10<sup>\u22126</sup>, Ca<sup>2+</sup>"
        right = "We asked 45^12 people in 2019^3,4, p < 10^\u22126, Ca2+"
        self.assertEqual(papers.plain(papers.ET.fromstring(f"<p>{text}</p>")), right)
        self.assertEqual(papers.untagged(text), right)
        self.assertEqual(papers.untagged(text.replace("sup>", "jats:sup>")), right)
        self.assertEqual(papers.Page(f"<body><p>{text}</p></body>").lines, [right])
        self.assertIn(45, papers.figures(right))

    def test_a_word_with_an_ampersand(self):
        self.assertEqual(papers.translate("R&D AND growth"), '"R&D" AND growth')
        self.assertEqual(papers.translate("R&D*"), "R&D*")

    def test_an_error_with_code_200(self):
        for source in ("s2", "econbiz", "eric", "openaire", "crossref"):
            with self.subTest(source):
                with mock.patch.object(Sources, "on_" + source, lambda self, *_: self.reply({"error": "Internal, try later"})):
                    self.assertTrue(self.rows("search", "trust", "--sources", source + ",inspire"))
                    self.assertIn("NOT SEARCHED " + source, self.err)
                self.rows("search", "trust", "--sources", source + ",inspire")
                self.assertNotIn("NOT SEARCHED", self.err)
        with self.assertRaises(openalex.Fail):
            papers.parse_xml(b"<eFetchResult><ERROR>x</ERROR></eFetchResult>", "pubmed", "PubmedArticleSet")

    def test_addresses_and_tags_in_bibtex(self):
        text = papers.keyed(papers.written({"type": "article-journal", "title": "The <i> tag", "URL": "https://example.org/view?id=3&section=2&copy=1"}, "bibtex"), set())
        self.assertIn("url={https://example.org/view?id=3&section=2&copy=1}", text)
        self.assertIn("The <i> tag", text)

    def test_a_query_with_a_mistake(self):
        self.rows("search", "--sources", "pubmed", "--own", "pubmed=", code=1)
        self.assertIn("--own pubmed= is empty", self.err)
        self.rows("search", ") a (", code=1)
        self.assertIn("not closed", self.err)

    def test_typographic_quotation_marks(self):
        self.rows("search", "\u201ctrust game\u201d AND culture", "--sources", "pubmed", "--own", "econbiz=\u201cgift exchange\u201d")
        self.assertEqual(self.asked("pubmed")[0]["term"], '"trust game"[tiab] AND culture[tiab]')
        self.assertEqual(self.asked("econbiz")[0]["q"], '"gift exchange"')

    def test_crossref_without_excluded_words(self):
        for query, asked in (("trust NOT ((rat OR mouse) AND model)", "trust"), ('trust AND "to be NOT seen"', "trust to be NOT seen"),
                             ('(trust NOT "rat model") AND (culture OR norms)', "trust culture norms"), ("trust AND NOT rat", "trust")):
            self.server.seen.clear()
            self.rows("search", query, "--sources", "crossref", "--fresh")
            self.assertEqual(self.asked("crossref")[0]["query.bibliographic"], asked)

    def test_the_first_scan_stays(self):
        def files(source, rest, params):
            source.reply(b"%PDF " + rest.encode())
        paper, folder = {"links": [f"{self.base}/files/article", f"{self.base}/files/more"]}, self.folder / "p"
        folder.mkdir()
        with mock.patch.object(papers, "pdf_lines", lambda file: []), mock.patch.object(Sources, "on_files", files):
            papers.full_text(openalex.Run(), paper, folder, "x", [])
        self.assertEqual(Path(paper["scan"]).read_bytes(), b"%PDF article")

    def test_no_log_without_rows(self):
        log = self.folder / "l.md"
        self.rows("search", "trust", "--sources", "eric", "--log", log, "--columns", "id,titel", code=1)
        self.assertFalse(log.exists())

    def test_a_damaged_answer(self):
        self.rows("search", "trust", "--sources", "eric")
        for damage in (b"", papers.gzip.compress(b""), papers.gzip.compress(b"x" * 99)[:12] + b"\xff" * 9):
            for file in openalex.cache_folder().glob("?" * 64):
                file.write_bytes(damage)
            self.assertTrue(self.rows("search", "trust", "--sources", "eric"))

    def test_compressed_answers(self):
        def eric(source, rest, params):
            self.assertEqual(source.headers["Accept-Encoding"], "gzip")
            source.reply(papers.gzip.compress(b'{"response": {"docs": [{"title": "Packed"}], "numFound": 1}}'), Content_Encoding="gzip")
        with mock.patch.object(Sources, "on_eric", eric):
            self.assertEqual([row["title"] for row in self.rows("search", "trust", "--sources", "eric")], ["Packed"])

    def test_pages_side_by_side(self):
        real, both = papers.fetch_json, threading.Barrier(2)

        def slow(run, service, path="", params=None, **more):
            if service == "openaire" and params["page"] > 1:
                both.wait(3)  # breaks when the pages come one after the other
            return real(run, service, path, params, **more)
        with mock.patch.object(papers, "fetch_json", slow):
            _, total, rows = papers.from_openaire(openalex.Run(), "a", None, None, None, 300)
        self.assertEqual((total, len(rows)), (230, 230))

    def test_no_second_question(self):
        rows = [{"id": "x", "pmid": "5", "doi": "", "abstract": "", "found_in": source} for source in ("europepmc", "eric")]
        papers.details(openalex.Run(), rows[:1])
        self.assertEqual(self.asked("europepmc"), [])
        papers.details(openalex.Run(), rows)
        self.assertEqual(len(self.asked("europepmc")), 1)

    def test_a_title_alone_is_not_its_comment(self):
        self.server.titled = [{**places(TITLE + ": a comment", ("10.1000/comment", "journal"), by=("Ernst Fehr",), year=2005), "cited_by_count": 100},
                              {**places(TITLE, ("10.1000/good", "journal")), "cited_by_count": 10}]
        self.assertEqual(self.rows("check", TITLE, code=0)[0]["doi"], "10.1000/good")

    def test_titles_that_are_escaped_twice(self):
        record = crossref("10.1000/twice", "Growth of &lt;i&gt;Homo&lt;/i&gt; in Trade &amp;amp; Labour to 10<sup>5</sup>, CD4<sup>+</sup>, the 21<sup>st</sup>", publisher="Wiley &amp; Sons")
        with mock.patch.dict(REGISTRY, {"10.1000/twice": record}):
            text = self.run_cli("cite", "10.1000/twice")[1]
            self.assertIn("in Trade \\& Labour to 10$^{5}$, {CD4}+, the 21st}", text)
            self.assertIn("publisher={Wiley \\& Sons}", text)
            self.assertNotIn("<", text)
        self.assertEqual(papers.escaped("$10^5$ and 10^\u22123"), "{$10^5$} and 10$^{\u22123}$")
        self.assertEqual(papers.untagged("<i>10</i><sup>3</sup>"), "10^3")

    def test_a_named_style_without_crossref(self):
        self.server.broken = {"/crossref": 500}
        self.assertIn("Berg, J. (2019).", self.run_cli("cite", "10.1000/good", "--style", "ieee")[1])
        self.server.broken = {}
        late = crossref("10.1000/late", "Late", volume="3", **{"published-print": {"date-parts": [[2020]]}})
        with mock.patch.dict(REGISTRY, {"10.1000/late": late}):
            self.assertIn("(2019)", self.run_cli("cite", "10.1000/late", "--style", "ieee")[1])  # a year in brackets can be in the title

    def test_a_title_without_a_sign_before_it(self):
        record = crossref("10.1000/plain", TITLE, author=[])
        for start, cited in (("World Bank 2019 ", True), ("1 ", True), ("The economics of ", False)):
            self.assertEqual(papers.is_cited(f"{start}{TITLE}. J Econ 3, 1-20.", record), cited, start)

    def test_a_used_up_budget_costs_one_search(self):
        title = "The effect of minimum wages on jobs: Evidence from the States"
        self.server.broken = {"/openalex": 403}
        papers.namesake(openalex.Run(), crossref("10.3386/w2", title), papers.is_working_paper)
        self.assertEqual(len(self.asked("crossref")), 1)

    def test_the_names_in_openaire(self):
        record = {"mainTitle": TITLE, "authors": [{"fullName": "Carter S", "name": "S", "surname": "Carter"}, {"fullName": "null Mohamad Arif", "name": None, "surname": "Mohamad Arif"},
                                                  {"fullName": "Clifton, Peter"}]}
        self.assertEqual(papers.openaire_row(record)["authors"], "S Carter; Mohamad Arif; Peter Clifton")
        record["authors"] = [{"fullName": "van der Linden, Sander", "name": "Sander", "surname": "Linden"}, {"fullName": "Magnus, Johannesson", "name": "Magnus", "surname": "Johannesson"},
                             {"fullName": "Espinosa, J. R.", "name": "Espinosa", "surname": "J. R."}]
        self.assertEqual(papers.openaire_row(record)["authors"], "Sander van der Linden; Magnus Johannesson; J. R. Espinosa")

    def test_an_unknown_count_is_no_zero(self):
        for impact in ({}, {"citationImpact": {"citationCount": 0}}):  # OpenAIRE gives 0 also for much cited papers
            self.assertIsNone(papers.openaire_row({"mainTitle": TITLE, "indicators": impact})["cited_by_count"])
        row = {"title": TITLE, "doi": "10.1000/x"}
        self.assertEqual(papers.merge([("a", [row])])[0]["cited_by_count"], "")
        self.assertEqual(papers.merge([("a", [row]), ("b", [{**row, "cited_by_count": 0}])])[0]["cited_by_count"], 0)
        found = self.folder / "found.csv"
        found.write_text(f"id,title,doi,cited_by_count\n10.1000/good,{TITLE},10.1000/good,\n10.1000/pulled,Another paper about trust,10.1000/pulled,3\n")
        code, _ = self.run_cli("map", found, "--out", self.folder / "map.html")
        self.assertEqual(code, 0, self.err)

    def test_the_warning_names_the_missing_details(self):
        self.server.broken = {"/openalex": 400}
        self.rows("search", "trust", "--sources", "pubmed")
        self.assertIn("some rows lack OpenAlex ID, citations or abstract: ", self.err)

    def test_review_reports_are_left_out(self):
        titles = ['Review for "Trust in small societies"', "Decision letter for \u201cTrust in small societies\u201d", 'Author response for "Trust in small societies"',
                  "Peer Review #1 of \"Trust in small societies (v0.1)\"", "Decision letter: Trust in small societies", "Review for the working clinician of trust", "Trust"]
        docs = {"response": {"numFound": len(titles), "docs": [{"title": title, "id": f"EJ{n}"} for n, title in enumerate(titles)]}}
        with mock.patch.object(Sources, "on_eric", lambda source, *_: source.reply(docs)):
            self.assertEqual({row["title"] for row in self.rows("search", "trust", "--sources", "eric")}, set(titles[-2:]))
        self.assertIn("# 5 review reports and letters left out", self.err)
        args = papers.arguments(["search", "trust", "--columns", "id,title"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            papers.deliver(openalex.Run(), args, [], [("crossref", [papers.crossref_row(crossref("10.1000/r", "Review report", type="peer-review")),
                                                                    {"doi": "10.1000/untitled"}])])  # a work that no index knows has no title
        self.assertEqual(out.getvalue().split(), ["id,title", "10.1000/untitled,"])

    def test_a_minus_sign_with_a_space(self):
        text = "HbA1c fell (\u2212 0.11%, 95%CI: \u2212 0.50% to 0.28%) vs. \u2212 3 and then 9 \u2212 7 points; \u2212 .12, \u2212 8,5 and \u2212 191 000"
        (self.folder / "a.txt").write_text(text, encoding="utf-8")
        for claim, verdict in (("-0.11 (-0.50 to 0.28), -3, 9 and 7", "found"), ("0.11", "found"), ("-.12", "found"), ("-8.5", "found"), ("-191000", "found"), ("-7", "number not in quote: -7"), ("-0.28", "number not in quote: -0.28")):
            (self.folder / "e.csv").write_text(f'file,quote,claim\na.txt,"{text}","{claim}"\n', encoding="utf-8")
            self.assertEqual(self.rows("quotes", self.folder / "e.csv", code=verdict != "found")[0]["verdict"], verdict)

    def test_more_behind_a_title_alone(self):
        known = papers.facts(crossref("10.1000/good"))
        for more in (". 2019", " (2019).", ", 2019", ". https://doi.org/10.1000/good", ". 2019. doi:10.1000/good", ". doi.org/10.1000/good", ". DOI 10.1000/good"):
            self.assertEqual(papers.compare({"raw": TITLE + more, "doi": "10.1000/good" if "good" in more else ""}, known), [], more)
        self.assertEqual(papers.compare({"raw": TITLE + ". 1990"}, known), ["year"])
        self.assertEqual(papers.compare({"raw": f"Smith, A. {TITLE}. 2019"}, known), ["first author"])
        census = papers.facts(crossref("10.1000/good", "Trust in the villages of the north in 2019"))
        self.assertEqual(papers.compare({"raw": "Trust in the villages of the north in 2019"}, census), [])

    def test_marks_of_files_that_are_not_given(self):
        found, marks = self.folder / "found.csv", self.folder / "marks.csv"
        found.write_text("id,title\nW99,New\n")
        marks.write_text("id,mark\n" + "".join(f"W{n},include\n" for n in range(10, 30)))
        self.rows("rank", found, "--marks", marks)
        self.assertIn("not in the files and so without effect: 20; give all files: w10 w11 w12 w13 w14 \u2026", self.err)

    def test_open_copies_for_more_than_one_request(self):
        found = [{"lines": [], "paper": {"doi": f"10.1000/{n}"}, "name": str(n), "troubles": []} for n in range(501)]
        asked = []

        def s2(run, service, path="", params=None, body=None, **more):
            asked.append(len(body["ids"]))
            if len(asked) == 1:
                raise openalex.Fail("none", 400)
            return [{"openAccessPdf": {"url": "https://example.org/a.pdf"}}] * len(body["ids"])
        with mock.patch.object(papers, "fetch_json", s2), mock.patch.object(papers, "full_text", lambda *_: ("PDF", ["Text"])):
            papers.add_s2_texts(openalex.Run(), found, self.folder)
        self.assertEqual((asked, sum(bool(one["lines"]) for one in found)), ([500, 1], 1))

    def test_a_bracket_in_a_phrase(self):
        self.assertEqual(papers.translate('"f(x" AND growth'), '"f(x" AND growth')
        self.assertEqual(papers.divide('("f(x" OR a) AND (b OR c) AND (d OR e)'), ['"f(x" AND (b OR c) AND (d OR e)', 'a AND (b OR c) AND (d OR e)'])
        for query in ("(a AND b", 'a AND "b', '"f(x" AND (growth'):
            with self.assertRaisesRegex(openalex.Fail, "not closed"):
                papers.translate(query)

    def test_the_text_of_another_document(self):
        paper = {"title": "Financial Literacy, Financial Education, and Downstream Financial Behaviors", "authors": "Daniel Fernandes; John G. Lynch; +1"}
        strange = ["Design of an educational strategy for Pereira", "Paula Grajales", "We asked people about their financial education."] * 40
        self.assertTrue(papers.other_document(paper, strange))
        for line in ("FINANCIAL LITERACY, FINANCIAL EDUCATION,", "J. G. Lynch and others"):  # a working paper can have another title
            more = ["AND DOWNSTREAM FINANCIAL BEHAVIORS"] if line.isupper() else []
            self.assertFalse(papers.other_document(paper, ["A cover page", line, *more, *strange]), line)
        for unknown in ({}, {"title": "Trust", "authors": "Bo Li"}, {"title": paper["title"], "authors": ""}):
            self.assertFalse(papers.other_document(unknown, strange))

    def test_details_from_semantic_scholar(self):
        known = {"title": TITLE, "year": 2019, "authors": [{"name": "Joyce Berg"}], "abstract": "We ask why people trust.", "openAccessPdf": {"url": ""}}
        self.server.broken = {"/openalex": 404}
        real = Sources.on_s2
        with mock.patch.object(Sources, "on_s2", lambda handler, rest, params: handler.reply([known]) if rest == "paper/batch" else real(handler, rest, params)):
            row = self.rows("read", "10.1000/closed", "--folder", self.folder)[0]
        self.assertEqual(row["status"], "abstract only")
        text = Path(row["file"]).read_text()
        self.assertIn(f"# {TITLE}\n", text)
        self.assertIn("We ask why people trust.", text)

    def test_a_working_paper_by_its_series(self):
        for kind, series in (("monograph", "Policy Research Working Papers"), ("journal-article", "IMF Working Papers"), ("report", ""),
                             ("journal-article", "International Finance Discussion Paper"), ("journal-article", "Finance and Economics Discussion Series")):
            self.assertTrue(papers.is_working_paper(crossref("10.1000/w", type=kind, **{"container-title": [series]})), series)
        for series in ("Brookings Papers on Economic Activity", "Journal of Public Economics"):
            self.assertFalse(papers.is_working_paper(crossref("10.1000/w", **{"container-title": [series]})), series)

    def test_a_revised_working_paper_is_no_article(self):
        fed = {"type": "journal-article", "container-title": ["Finance and Economics Discussion Series"]}
        draft, revised = crossref("10.1000/feds.1", **fed), crossref("10.1000/feds.1r1", **fed)
        self.server.namesakes = [revised, crossref("10.1000/article")]
        self.server.broken = {"/openalex": 429}
        self.assertEqual(papers.article_of(openalex.Run(), draft), "10.1000/article")
        works = places(TITLE, ("10.1000/feds.1r1", "journal"), ("10.1000/article", "journal"))
        works["locations"][0]["source"]["display_name"] = "Finance and Economics Discussion Series"
        with mock.patch.object(papers, "search_titles", lambda *_: {"results": [works]}):
            self.assertEqual(papers.article_of(openalex.Run(), draft), "10.1000/article")

    def test_a_reference_to_the_working_paper_itself(self):
        self.server.lines = [crossref("10.1000/feds.1", type="journal-article", **{"container-title": ["Finance and Economics Discussion Series"]})]
        self.server.broken = {"/openalex": 429, "/s2": 404}
        for journal, told in (("Finance and Economics Discussion Series", False), ("Journal of Trust", True)):
            bib = self.file("a.bib", f"@article{{a, title={{{TITLE}}}, author={{Berg, Joyce}}, journal={{{journal}}}, year={{1990}}, volume={{7}}}}")
            row, = self.rows("check", bib, "--fresh", code=1)
            self.assertEqual("the match is a working paper" in row["notices"], told, row)

    def test_a_text_in_another_script(self):
        paper = {"title": "Financial Literacy of the Population of Russia", "authors": "Olga Kuzina"}
        self.assertFalse(papers.other_document(paper, ["\u041a\u0443\u0437\u0438\u043d\u0430 \u041e.\u0415.", "\u0424\u0438\u043d\u0430\u043d\u0441\u043e\u0432\u0430\u044f \u0433\u0440\u0430\u043c\u043e\u0442\u043d\u043e\u0441\u0442\u044c (HSE)"] * 50))

    def test_semantic_scholar_stands_in_for_openalex(self):
        """Without OpenAlex, Crossref alone has a later copy of the paper, or nothing."""
        self.server.broken = {"/openalex": 429, "/openlibrary": 404}
        self.server.lines = [crossref("10.65215/copy", issued={"date-parts": [[2025]]}, type="posted-content")]
        match = {"data": [{"paperId": "p", "title": TITLE, "year": 2019, "authors": [{"name": "Joyce Berg"}], "externalIds": {"DOI": "10.1000/GOOD"}}]}
        real = Sources.on_s2

        def check(answer, code, line):
            with mock.patch.object(Sources, "on_s2", lambda handler, rest, params: handler.reply(answer, code) if rest == "paper/search/match" else real(handler, rest, params)):
                _, out = self.run_cli("check", line, "--fresh")
            row, = csv.DictReader(io.StringIO(out))
            return row["verdict"], row["doi"]

        line = f"Berg, J. (2019). {TITLE}. Journal of Trust, 3(1), 5-9."
        self.assertEqual(check(match, 200, line), ("ok", "10.1000/good"))
        self.assertEqual(check({"error": "none"}, 404, line), ("differs", "10.65215/copy"))
        invented = "Berg, J. (2019). Citation chasing doubles the yield of teams that review. Journal of Trust, 3(1), 5-9."
        self.assertEqual(check({"error": "none"}, 404, invented), ("not found", ""))
        self.assertIn("again later", self.err)
        self.assertEqual(check({"error": "busy"}, 429, invented), ("unknown", ""))
        self.assertIn("did not answer either", self.err)
        self.assertEqual(check(match, 200, invented), ("unknown", ""))  # one near title does not show that there is none

    def test_another_document_is_passed_over(self):
        strange, right = ["A strategy for the city of Pereira", "Paula Grajales"] * 200, [TITLE, "Joyce Berg"] * 200
        self.server.works["10.1000/s"] = {**work(9, TITLE, "10.1000/s"), "locations": [
            {"is_oa": True, "pdf_url": f"{self.base}/files/paper.pdf?{n}"} for n in (1, 2)]}
        for texts, status in (([strange, right], "full text"), ([strange, strange, strange], "nothing")):
            left = list(texts)
            with mock.patch.object(papers, "pdf_lines", lambda _: left.pop(0)):
                row, = self.rows("read", "10.1000/s", "--folder", self.folder / status, "--fresh")
            self.assertEqual(row["status"], status)
            self.assertEqual("left out" in row["note"], status == "nothing", row["note"])
        self.assertEqual(list((self.folder / "nothing").glob("*.pdf")), [])

    def test_line_numbers_of_a_manuscript(self):
        whole = "".join(f"word{n} and\n{n}\n" for n in range(1, 80)) + "a reference without a number\n" * 70
        self.assertIn("word5 and\nword6 and", "\n".join(papers.text_lines(whole)))
        pages = "\f".join("".join(f"word{page}x{n} and\n{n}\n" for n in range(1, 26)) for page in range(4))
        self.assertIn("word2x5 and\nword2x6 and", "\n".join(papers.text_lines(pages)))
        table = "Results\n" + "".join(f"case {n}\n{n}\n" for n in range(1, 20)) + "1204\n"
        self.assertIn("case 5\n5\ncase 6", "\n".join(papers.text_lines(table)))
        ranks = "".join(f"a line {n * 7} of text\n" for n in range(100)) + "".join(f"{n}\nland {n}\n" for n in range(1, 80))
        self.assertIn("land 5\n6\nland 6", "\n".join(papers.text_lines(ranks)))

    def test_a_number_in_words(self):
        text = "Thirty-six percent of 11, 600 replications and eighteen of ninety seven studies had significant results"
        (self.folder / "a.txt").write_text(text)
        for claim, verdict in (("36% of 11,600 and 18 of 97", "found"), ("46%", "number not in quote: 46")):
            (self.folder / "e.csv").write_text(f'file,quote,claim\na.txt,"{text}","{claim}"\n')
            self.assertEqual(self.rows("quotes", self.folder / "e.csv", code=verdict != "found")[0]["verdict"], verdict)
        self.assertEqual(papers.in_words("Five hundred people in the twenty-first century, no one, one hundred and twenty, twenty-five thousand"), set())
        self.assertEqual(papers.in_words("two five-point scales, twenty-one and fifty"), {2, 5, 21, 50})

    def test_a_title_as_query(self):
        self.assertEqual(papers.translate("Lloyd England and the German Hanse"), papers.translate("Lloyd England the German Hanse"))
        self.assertEqual(papers.translate("trust and (a OR b)"), "trust AND (a OR b)")
        with self.assertRaisesRegex(openalex.Fail, "capital"):
            papers.translate("trust or reciprocity")

    def test_a_name_in_capitals(self):
        row = papers.lean(crossref("10.1000/good", author=[{"family": "SPRUYT", "given": "HENDRIK"}, {"family": "O'BRIEN-SMITH", "given": "J. R."}, {"family": "LI", "given": "Bo"}, {"family": "Passos", "given": "LCSP"}, {"name": "UNICEF"}, {"family": "OECD"}, {"family": "MCDONALD", "given": "J."}]))
        self.assertEqual(row["author"], [{"family": "Spruyt", "given": "Hendrik"}, {"family": "O'Brien-Smith", "given": "J. R."}, {"family": "LI", "given": "Bo"}, {"family": "Passos", "given": "LCSP"}, {"literal": "UNICEF"}, {"family": "OECD"}, {"family": "MCDONALD", "given": "J."}])

    # similar

    def test_papers_that_are_cited_together(self):
        self.server.works["W5"] = {"id": "https://openalex.org/W5", "doi": "https://doi.org/10.1000/seed"}
        log = self.folder / "log.md"
        rows = self.rows("similar", "W5", "pmid:7", "arXiv:1706.03762", "--log", log)
        self.assertEqual(self.server.batches[0], ["DOI:10.1000/seed", "PMID:7", "ARXIV:1706.03762"])
        self.assertEqual([len(batch) for batch in self.server.batches[1:3]], [50, 10])  # longer requests lose references
        self.assertEqual([row["id"] for row in rows], ["10.1000/c7", "10.1000/p1", "10.1000/p3", "10.1000/p2",
                                                   "10.1000/c1", "10.1000/c2", "10.1000/c3", "10.1000/p9"])
        self.assertEqual(rows[-2]["title"], "A paper that only the registry knows")
        self.assertIn("not in Semantic Scholar: arXiv:1706.03762", self.err)
        self.assertIn("56 of 60 citing works", self.err)
        self.assertEqual([len(params["filter"].split(",")) for params in self.asked("crossref")], [50, 7, 1])
        self.assertIn("| s2 citations |", log.read_text())
        out = self.folder / "first.csv"
        self.run_cli("similar", "10.1000/seed", "pmid:7", "--limit", "1", "--out", out)
        self.assertEqual([row["id"] for row in self.rows("similar", "10.1000/seed", "pmid:7", "--exclude", out, "--limit", "1")], ["10.1000/p1"])
        self.rows("similar", "nonsense", code=1)

    def test_seeds_that_are_cited_very_often(self):
        with mock.patch.object(papers, "CITATIONS", 61, create=True):  # an answer of this size is cut
            self.rows("similar", "10.1000/seed", "pmid:7")
        self.assertEqual(self.server.batches[:3], [["DOI:10.1000/seed", "PMID:7"], ["DOI:10.1000/seed"], ["PMID:7"]])

    def test_identifiers_join_records_through_a_third_one(self):
        lists = [("openalex", [{"doi": "10.1000/a", "title": "First name of the work"}]), ("pubmed", [{"pmid": "5", "title": "Other name"}]),
                 ("europepmc", [{"doi": "10.1000/A", "pmid": "5", "title": "First name of the work"}])]
        self.assertEqual([row["found_in"] for row in papers.merge(lists)], ["openalex+pubmed+europepmc"])

    def test_the_same_title_joins_only_without_conflict(self):
        paper = {"title": TITLE, "authors": "Joyce Berg", "year": 2019}
        self.assertEqual(len(papers.merge([("openalex", [{**paper, "doi": "10.1000/a"}]), ("econbiz", [{**paper, "year": 2020}])])), 1)
        two = papers.merge([("openalex", [{**paper, "doi": "10.1000/a", "id": "W1"}]), ("arxiv", [{**paper, "doi": "10.48550/x"}])])
        self.assertEqual([(row["id"], row["same_title_as"]) for row in two], [("W1", "10.48550/x"), ("10.48550/x", "W1")])
        for other in ({**paper, "authors": "Bo Li"}, {**paper, "year": 2015}, {**paper, "authors": ""}, {**paper, "year": None}):
            self.assertEqual(len(papers.merge([("openalex", [paper]), ("econbiz", [other])])), 2)
        short = {"title": "Editorial", "authors": "Joyce Berg", "year": 2019}
        self.assertEqual(len(papers.merge([("openalex", [short]), ("econbiz", [short])])), 2)

    def test_a_failed_source_is_named_and_the_rest_is_kept(self):
        self.server.broken = {"/pubmed": 500}
        log = self.folder / "log.md"
        self.assertEqual(len(self.rows("search", "trust", "--log", log)), 1)
        self.assertIn("WARNING: NOT SEARCHED pubmed", self.err)
        self.assertIn("| pubmed | `trust` | all | failed | 0 |", log.read_text())
        self.server.broken = {"/pubmed": 500, "/openalex": 400, "/s2": 400, "/openaire": 400}
        self.rows("search", "trust", "--fresh", code=1)

    def test_a_page_for_people_is_a_failure(self):
        with mock.patch.object(Sources, "on_eric", lambda self, *_: self.reply("<html>Are you human?</html>")):
            self.rows("search", "trust", "--sources", "eric,openalex")
        self.assertIn("NOT SEARCHED eric: eric: the answer is not JSON", self.err)

    def test_log_excluded_and_known_papers(self):
        out, log = self.folder / "one.csv", self.folder / "log.md"
        self.run_cli("search", "trust", "--out", out, "--log", log, "--known", "10.1000/A", "pmid:99")
        self.assertIn("known papers found: 1 of 2", self.err)
        self.assertIn("known papers not found: pmid:99", self.err)
        self.assertEqual(self.rows("search", "trust", "--exclude", out, "--log", log), [])
        text = log.read_text()
        self.assertEqual(text.count("| UTC |"), 1)
        self.assertEqual(text.count("| pubmed | `trust[tiab]` | all | 812 | 2 |"), 2)

    def test_own_query_goes_out_unchanged(self):
        self.rows("search", "--sources", "pubmed", "--own", "pubmed=trust[mh] AND x")
        self.assertEqual(self.asked("pubmed")[0]["term"], "trust[mh] AND x")

    def test_a_second_run_asks_nothing(self):
        self.rows("search", "trust")
        self.server.seen.clear()
        self.rows("search", "trust")
        self.assertEqual(self.server.seen, [])

    # read

    def test_newest_article_xml_becomes_text(self):
        self.server.epmc = [{"doi": "10.1000/a", "pmcid": "PMC5", "title": TITLE}]
        row, = self.rows("read", "10.1000/a", "--folder", self.folder)
        self.assertEqual((row["status"], row["route"]), ("full text", "PMC"))
        self.assertEqual(row["sections"], "3 Abstract; 5 Methods")
        text = Path(row["file"]).read_text()
        self.assertIn("## Methods\nWe asked 28.5% of the people x.\n### Sample\nForty.\nTable 1\na | b\n", text)
        self.assertNotIn("A reference", text)

    def test_arxiv_page_becomes_text(self):
        row, = self.rows("read", "https://arxiv.org/abs/1901.00001v2", "--folder", self.folder)
        lines = Path(row["file"]).read_text().splitlines()[2:]
        self.assertEqual(lines, ["## Abstract", "We x^2 it.", "## 1 Methods", "Done.", "After."])

    def test_landing_page_is_no_pdf_and_a_pdf_is_kept(self):
        place = {"is_oa": True, "pdf_url": self.base + "/files/landing", "landing_page_url": self.base + "/files/x.html"}
        self.server.works["10.1000/a"] = work(1, TITLE, "10.1000/a", locations=[place, {"is_oa": True, "pdf_url": self.base + "/files/paper.pdf"}])
        with mock.patch.object(papers.shutil, "which", return_value=None):
            row, = self.rows("read", "10.1000/a", "--folder", self.folder)
        self.assertEqual(row["status"], "PDF file")
        self.assertTrue(Path(row["file"]).read_bytes().startswith(b"%PDF"))

    def test_files_of_the_same_name_stay_apart(self):
        for name in ("a", "b"):
            (self.folder / name).mkdir()
            (self.folder / name / "paper.pdf").write_bytes(b"%PDF")
        with mock.patch.object(papers, "pdf_lines", lambda file: [f"text of {file.parent.name}"]):
            rows = self.rows("read", self.folder / "a/paper.pdf", self.folder / "b/paper.pdf", "--folder", self.folder)
        self.assertEqual([Path(row["file"]).read_text().splitlines()[-1] for row in rows], ["text of a", "text of b"])

    def test_a_pdf_that_takes_too_long(self):
        (self.folder / "own.pdf").write_bytes(b"%PDF")
        with mock.patch.object(papers.shutil, "which", return_value="x"), \
                mock.patch.object(papers.subprocess, "run", side_effect=papers.subprocess.TimeoutExpired("x", 1)):
            row, = self.rows("read", self.folder / "own.pdf", "--folder", self.folder)
        self.assertEqual(row["status"], "unknown")

    def test_no_full_text_is_told_apart(self):
        self.server.works["10.1000/a"] = work(1, TITLE, "10.1000/a", abstract_inverted_index={"Known": [0]},
                                           locations=[{"is_oa": True, "pdf_url": self.base + "/files/paper.pdf"}])
        cases = ((404, "abstract only", ""), (403, "abstract only", "open it by hand"), (429, "unknown", "try again later"))
        for code, status, note in cases:
            with self.subTest(code):
                self.server.broken = {"/files": code}
                row, = self.rows("read", "10.1000/a", "--folder", self.folder, "--fresh")
                self.assertEqual(row["status"], status)
                self.assertIn(note, row["note"])
                self.assertIn("Known", Path(row["file"]).read_text())
        self.assertIn("no full text for 1 of 1", self.err)

    def test_text_of_another_version_is_named(self):
        self.server.works["10.1000/draft"] = work(1, TITLE, "10.1000/pulled", ids={"pmcid": "https://pmc/PMC5"})
        row, = self.rows("read", "10.1000/draft", "--folder", self.folder)
        self.assertIn("text of 10.1000/pulled", row["note"])

    def test_library_link_and_email_only_when_set(self):
        self.rows("read", "10.1000/a", "--folder", self.folder)
        self.assertEqual(self.asked("unpaywall"), [])
        with mock.patch.dict(os.environ, {"LIBRARY_LINK": "https://proxy.example/login?url=https://doi.org/{doi}"}):
            row, = self.rows("read", "10.1000/a", "--folder", self.folder)
        self.assertEqual(row["link"], "https://proxy.example/login?url=https://doi.org/10.1000/a")

    # Semantic Scholar, CORE, and papers without a DOI

    def keys(self, **keys):
        file = self.folder / "environment.d" / "academic-research.conf"
        file.parent.mkdir()
        file.write_text("".join(f"{name}={value}\n" for name, value in keys.items()))

    def sent(self, start):
        return [headers for path, _, headers in self.server.seen if path.startswith(start)]

    def test_semantic_scholar_and_core_search(self):
        self.keys(S2_API_KEY="secret-s", CORE_API_KEY="'secret-c'")
        rows = self.rows("search", '("trust game" OR AND-gate) AND culture NOT monkeys', "--sources", "s2,core", "--since", "2010",
                         "--until", "2020", "--limit", "102", "--columns", "id,pmid,pmcid,oa_url,found_in,cited_by_count,type")
        self.assertEqual(self.asked("s2")[0]["query"], '("trust game" | "AND-gate") + culture -monkeys')
        self.assertEqual((self.asked("s2")[0]["year"], self.asked("s2")[0]["sort"]), ("2010-2020", "citationCount:desc"))
        self.assertEqual(self.asked("core")[0]["q"],
                         '(("trust game" OR "AND-gate") AND culture NOT monkeys) AND yearPublished>=2010 AND yearPublished<=2020')
        self.assertEqual([(p.get("offset"), p["limit"]) for p in self.asked("core")], [("0", "100"), ("100", "2")])
        self.assertEqual(len(rows), 103)
        self.assertIn({"id": "10.1000/a", "pmid": "11", "pmcid": "PMC5", "oa_url": "", "found_in": "s2", "cited_by_count": "9",
                       "type": "journal article"}, rows)
        self.assertIn("https://core.ac.uk/download/101.pdf", [row["id"] for row in rows])
        self.assertEqual({h.get("Authorization") for h in self.sent("/core")}, {"Bearer secret-c"})
        self.assertEqual({h.get("X-Api-Key") for h in self.sent("/s2")}, {"secret-s"})
        self.assertFalse([h for h in self.sent("/openalex") + self.sent("/europepmc") if "secret" in str(h)])

    def test_a_refusal_names_the_missing_key(self):
        self.server.broken = {"/s2": 429, "/core": 401}
        self.rows("search", "trust", "--sources", "s2,core,eric")
        self.assertIn("NOT SEARCHED s2: 127.0.0.1", self.err)
        self.assertIn("set S2_API_KEY", self.err)
        self.assertIn("set CORE_API_KEY", self.err)
        self.assertEqual(self.sent("/core")[0].get("Authorization"), None)

    def test_semantic_scholar_gets_more_tries(self):
        self.server.broken = {"/s2": [429] * 6, "/eric": [503] * 6}
        self.assertEqual(len(self.rows("search", "trust", "--sources", "s2,eric")), 1)
        self.assertIn("NOT SEARCHED eric", self.err)
        self.assertNotIn("NOT SEARCHED s2", self.err)

    def test_core_texts_come_in_one_request(self):
        self.keys(CORE_API_KEY="secret-c")
        rows = self.rows("read", "10.1000/a", "10.1000/b", "10.1000/c", "10.1000/d", "--folder", self.folder)
        self.assertEqual([(row["status"], row["route"]) for row in rows],
                         [("full text", "CORE"), ("nothing", ""), ("nothing", ""), ("full text", "CORE")])
        self.assertIn("open it by hand: https://core.ac.uk/download/77.pdf", rows[1]["note"])
        self.assertEqual(Path(rows[0]["file"]).read_text().splitlines()[2:], ["## Methods", "We asked."])
        self.assertEqual([params["q"] for params in self.asked("core") if params],
                         ['doi:"10.1000/a" OR doi:"10.1000/b" OR doi:"10.1000/c" OR doi:"10.1000/d"'])
        saved = "".join(gzip.decompress(f.read_bytes()).decode() for f in openalex.cache_folder().iterdir()
                        if f.name != "turns.sqlite")
        self.assertNotIn("secret", saved + self.err + str(rows))

    def test_a_core_that_hangs_is_asked_twice_only(self):
        self.server.broken = {"/core": 500}
        self.rows("search", "trust", "--sources", "core", code=1)
        self.assertEqual(len(self.sent("/core")), 2)

    def test_a_redirect_goes_without_the_key(self):
        self.keys(CORE_API_KEY="secret-c")
        papers.fetch(openalex.Run(True), "core", "/moved")
        self.assertEqual([h.get("Authorization") for h in self.sent("/core") + self.sent("/files")], ["Bearer secret-c", None])

    def test_core_files_only_through_its_interface(self):
        self.server.works["10.1000/a"] = work(1, TITLE, "10.1000/a", locations=[{"is_oa": True, "pdf_url": self.base + "/files/to-core"}])
        for raw in ("https://core.ac.uk/download/pdf/7.pdf", "10.1000/a"):
            row, = self.rows("read", raw, "--folder", self.folder)
            self.assertIn("open it by hand", row["note"])
        self.assertEqual(self.sent("/core"), [])
        self.keys(CORE_API_KEY="secret-c")
        row, = self.rows("read", "https://core.ac.uk/download/pdf/7.pdf", "--folder", self.folder)
        self.assertEqual((row["status"], Path(row["file"]).read_text().splitlines()[-1]), ("full text", "We asked."))
        row, = self.rows("read", "https://core.ac.uk/download/8.pdf", "--folder", self.folder)
        self.assertIn("open it by hand", row["note"])

    def test_new_papers_from_nep_reports(self):
        rows = self.rows("search", "--sources", "nep", "--own", "nep=exp,lab", "--since", "2020", "--columns", "id,year,abstract,found_in")
        self.assertEqual(rows, [{"id": "https://d.repec.org/n?u=RePEc:x:y:1", "year": "2026", "abstract": "Text", "found_in": "nep"}])
        self.assertIn("exp of 2026-12-21, lab of 2026-12-21", self.err)
        self.rows("search", "trust", "--sources", "nep,eric")
        self.assertIn("NOT SEARCHED nep: it has no search", self.err)
        self.rows("search", "--sources", "nep", "--own", "nep=exp,typo", code=1)
        self.assertIn("nep: no report typo", self.err)

    def test_search_by_meaning_is_one_more_source(self):
        rows = self.rows("search", "donors", "--sources", "openalex", "--own", "meaning=does payment, or praise, keep donors away?",
                         "--since", "2010", "--columns", "title,found_in")
        self.assertEqual(rows, [{"title": TITLE, "found_in": "openalex"}, {"title": "Paid donors stay away", "found_in": "meaning"}])
        sent, = [params for params in self.asked("openalex") if "search.semantic" in params]
        self.assertEqual((sent["search.semantic"], sent["filter"]),
                         ("does payment, or praise, keep donors away?", "type:!peer-review,publication_year:2010-"))
        self.rows("search", "trust", "--sources", "meaning,eric")
        self.assertIn("NOT SEARCHED meaning: it needs a sentence", self.err)

    def test_semantic_scholar_links_come_in_one_request_also_without_a_key(self):
        with mock.patch.object(papers, "pdf_lines", lambda file: ["text"]):
            rows = self.rows("read", "10.1000/r", "10.1000/s", "10.1000/t", "--folder", self.folder)
            self.assertEqual([row["status"] for row in rows], ["nothing", "full text", "nothing"])
            self.assertEqual(self.server.batches, [["DOI:10.1000/r", "DOI:10.1000/s", "DOI:10.1000/t"]])
            self.server.broken = {"/files": 403}
            row, = self.rows("read", "10.1000/s", "--folder", self.folder, "--fresh")
            self.assertIn("open it by hand: http", row["note"])
            self.server.broken = {"/s2": 429}
            row, = self.rows("read", "10.1000/s", "--folder", self.folder, "--fresh")
        self.assertEqual(row["status"], "nothing")
        self.assertIn("WARNING: Semantic Scholar was not asked for open copies", self.err)
        self.assertIn("set S2_API_KEY", self.err)

    def test_a_paper_without_a_doi_is_read_by_its_address(self):
        address = self.base + "/files/paper.pdf"
        hit = {"title": TITLE, "identifier_url": ["https://example.org/page", address]}
        with mock.patch.object(Sources, "on_econbiz", lambda self, *_: self.reply({"hits": {"total": 1, "hits": [hit]}})):
            row, = self.rows("search", "trust", "--sources", "econbiz", "--columns", "id,oa_url")
        self.assertEqual(row, {"id": address, "oa_url": address})
        with mock.patch.object(papers, "pdf_lines", lambda file: ["## Results", "# Observations", "text"]):  # the second is a line of a table
            for raw in (row["id"], self.base + "/files/10.1000/zz/paper.pdf"):
                read, = self.rows("read", raw, "--folder", self.folder)
                self.assertEqual((read["status"], read["sections"]), ("full text", "3 Results"))
        self.assertEqual(self.rows("read", "no paper", "--folder", self.folder)[0]["status"], "not an identifier")

    def test_headings_of_a_pdf(self):
        body = "\n".join(["Some words of the text that fill the line to its end and go on in the next"] * 9)
        text = "\n\n".join([
            "1 University of X, Berlin, Germany\n2 Department of Y, Paris, France\n3 Institute of Z, Rome, Italy", "Abstract", body, "1\n\nIntroduction", body,
            "2. A Simple Model", body, "2.1 Players and payoffs", body, "1. First point of a list\n2. Second point of a list\n3. Third point of a list\n4. Fourth", body,
            "3. Results and Discussion", body, "Model", body, "ACKNOWLEDGMENTS", body, "References", body, "4. Smith, J. A paper", body])
        marked = [line for line in papers.text_lines(text) if line[0] == "#"]
        self.assertEqual(marked, ["## Abstract", "## Introduction", "## 2. A Simple Model", "### 2.1 Players and payoffs",
                                  "## 3. Results and Discussion", "## ACKNOWLEDGMENTS", "## References"])
        self.assertEqual(essence_of(papers.text_lines(text)), essence_of(text.splitlines()))  # only marks are added
        roman = "\n\n".join(f"{number}. {title}\n\n{body}" for number, title in (("I", "Theory of Trust"), ("II", "Our Test"), ("III", "What We Learn")))
        self.assertEqual(sum(line.startswith("## ") for line in papers.text_lines(roman)), 3)
        self.assertEqual([line for line in papers.text_lines("1. One thing\n\n2. Another thing") if line[0] == "#"], [])
        dense = ["A letter", body, "Methods", body, "References", body]  # as CORE gives some papers
        for text in ("\n".join(dense), "\n" + "\n".join(dense[:4]) + "\n\f" + "\n".join(dense[4:]) + "\n\f"):
            self.assertEqual([line for line in papers.text_lines(text) if line[0] == "#"], ["## Methods", "## References"])

    # quotes

    def test_a_quote_over_a_page_turn(self):
        pages = [f"Berg, Li and Chan\n\n{start}\n\nTable {n}\n\n{n * 7}\n\nwe saw that {who} trust\n\n{n + 40}\n"
                 for n, who, start in ((1, "old people", "First words"), (2, "men", "their neighbours in most villages"), (3, "poor women", "nobody"))]
        lines = papers.text_lines("\f".join(pages))
        self.assertEqual(lines[:6], ["[page 1]", "First words", "Table 1", "7", "we saw that old people trust", "[page 2]"])
        tables = "\f".join(f"Table {n}\n{n * 9}.5\nWords\n{n}" for n in (1, 2, 3, 4))
        self.assertEqual(papers.text_lines(tables)[:5], ["[page 1]", "Table 1", "9.5", "Words", "[page 2]"])
        (self.folder / "a.txt").write_text("# Title\n" + "\n".join(lines))
        table = self.folder / "evidence.csv"
        table.write_text("file,quote\na.txt,old people trust their neighbours in most villages\n"
                         "a.txt,old people trust their neighbours in all villages\na.txt,we saw that poor women\n")
        rows = self.rows("quotes", table, code=1)
        self.assertEqual([(row["verdict"], row["page"], row["line"]) for row in rows], [("found", "1", "6"), ("missing", "", ""), ("found", "3", "16")])
        (self.folder / "a.txt").write_text("# Title\n## Methods\nWe asked old people here\n### 2.1 Sample\nold people trust their neighbours in all villages\n")
        self.assertEqual([row["section"] for row in self.rows("quotes", table, code=1)], ["", "2.1 Sample", ""])

    def test_quotes(self):
        (self.folder / "a.txt").write_text("Title\nWe find that 28.5% of the peo-\nple trust others (p < 0.05), but\nthe effect was −0.3.\nA range of 5–2 points.\n\u6587\u5316\u5bf9\u4fe1\u4efb\u3002\n")
        cases = {"we find that 28.5% of the people trust": "found", "find that 285% of the people": "missing",
                 "find that 28.6% of the people": "missing", "but the effect was -0.3": "found",
                 "but the effect was 0.3": "missing", "we find that [...] the effect was": "found",
                 "the effect was [...] we find that": "missing", "28.5% of": "too short", "a range of 5-2 points": "found",
                 "a range of 52 points": "missing",
                 "we find that . . . the effect was": "found", "\u6587\u5316\u5bf9\u4fe1\u4efb": "found", "\u6587\u5316": "too short"}
        table = self.folder / "evidence.csv"
        with table.open("w", newline="") as stream:
            csv.writer(stream).writerows([("file", "quote"), *(("a.txt", quote) for quote in cases), ("b.txt", "one two three four")])
        rows = self.rows("quotes", table, code=1)
        self.assertEqual([row["verdict"] for row in rows], [*cases.values(), "no such file"])
        self.assertEqual([row["line"] for row in rows][:4], ["2", "", "", "3"])
        self.assertIn("8 of 14 quotes", self.err)

    def test_numbers_of_a_claim(self):
        cases = {("28.5% of 1,200 people", "we asked 1200 people and 28.50% agreed"): "found",
                 ("28 people", "we asked 128 people in all"): "number not in quote: 28",
                 ("a fall of 0.3 in 2019", "a change of \u22120.3 in the year"): "number not in quote: 0.3 2019",
                 ("p < 0.05 for COVID-19", "it was significant (p < .05) again"): "found",
                 ("2 to 5 points", "a range of 2\u20135 points overall"): "found", ("no digits", "we asked 128 people in all"): "found",
                 ("p = 1e-5", "the value of p was 1e-9"): "number not in quote: 1e-5", ("1.2E3 stars", "we saw 1,200 stars there"): "found",
                 ("no number", "PLoS Med 2005; 2(8): e124 is it"): "found",
                 ("8.5% of 191,000", "in 2009, 8,5% of 191\u202f000 articles"): "found",
                 ("8,5 % von 191 000", "it was 8.5% of 191,000 articles"): "found",
                 ("1234567.8 and p < 0.012", "a sum of 1 234 567,8 (p < ,012)"): "found",
                 ("-0.3 to 1,200", "from \u22120,3 to 1\u2019200 at most"): "found",
                 ("85% or 8.6%", "a share of 8,5% of them"): "number not in quote: 85 8.6",
                 ("8,6 %", "a share of 8.5% of them"): "number not in quote: 8.6",
                 ("19,100 or 191.5", "we counted 191 000 articles there"): "number not in quote: 19,100 191.5",
                 ("12.345 or 1234", "we saw 12,345 and 1.234 there"): "number not in quote: 12.345 1234",
                 ("8, 5 and 3 but not 8.5 or 5.3", "see the items 8,5,3 of it"): "number not in quote: 8.5 5.3",
                 ("3 and 500 in 2019", "table 3 500 people in 2019 300"): "found",
                 ("table 3 500 people", "we see 500 in table 3 there"): "found",
                 ("201,930 or 2,019,300", "we asked in 2019 300 people"): "number not in quote: 201,930 2,019,300",
                 ("3.5, 1.24, 1,176 or 140,190", "samples [3,5] F(1,24) F1 (1,176) [140 190]"): "number not in quote: 3.5 1.24 1,176 140,190",
                 ("F(1, 176) = 2.9", "there was F(1,176) = 2.9 in it"): "found",
                 ("8.5% and 1.31 to 2.68", "it was (8,5 %) and [1,31-2,68] there"): "found",
                 ("100,200 participants", "we saw 100, 200 and 300 participants"): "number not in quote: 100,200",
                 ("100,200,300 or 200,300", "doses of 100, 200, 300, or 400 mg"): "number not in quote: 100,200,300 200,300",
                 ("11,600 and 12,300", "we asked 11, 600 and 12, 300 people"): "found",
                 ("49% in 401(k) plans", "a rate of 49% in such plans"): "found",
                 ("Article 6.1(f) and 12.5(a)", "see Article 6.1(f) and 12.5(a) of it"): "found"}
        (self.folder / "a.txt").write_text("\n".join(quote for _, quote in cases))
        table = self.folder / "evidence.csv"
        with table.open("w", newline="") as stream:
            csv.writer(stream).writerows([("file", "claim", "quote"), *(("a.txt", *case) for case in cases)])
        self.assertEqual([row["verdict"] for row in self.rows("quotes", table, code=1)], list(cases.values()))
        self.assertIn("12 of 29 quotes", self.err)

    def test_studies_with_other_numbers_pass(self):
        """A balance tests one sentence. `quotes` compares `claim`, so the sentence has its own column."""
        columns = re.search(r"`(id,[\w,]*\bquote,file[\w,]*)`", (SKILL / "SKILL.md").read_text(encoding="utf-8"))[1].split(",")
        (self.folder / "a.txt").write_text("Payment cut donations by 10% here.\nPayment cut donations by 3% overall.\n")
        table = self.folder / "evidence.csv"
        with table.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, columns)
            writer.writeheader()
            for quote in ("Payment cut donations by 10% here", "Payment cut donations by 3% overall"):
                writer.writerow({"tested": "Payment cuts donations by 10%", "claim": quote, "quote": quote, "file": "a.txt"})
        self.assertEqual([row["verdict"] for row in self.rows("quotes", table)], ["found", "found"])

    def test_a_scan_of_the_user(self):
        (self.folder / "scan.pdf").write_bytes(b"%PDF")
        with mock.patch.object(papers, "pdf_lines", lambda file: []):
            row, = self.rows("read", self.folder / "scan.pdf", "--folder", self.folder / "p")
        self.assertIn("probably a scan", row["note"])

    # check

    def written(self, record, style="bibtex"):
        return papers.written(papers.lean(record), style)

    def test_a_chapter_names_its_book_and_not_the_series(self):
        record = crossref("10.1000/c", type="book-chapter", **{"container-title": ["Lecture Notes in Computer Science", "Computer Vision"]})
        self.assertIn("booktitle={Computer Vision}", self.written(record))

    def test_a_preprint_names_its_archive(self):
        text = self.written(crossref("10.48550/arxiv.1", type="article", publisher="arXiv"))
        self.assertTrue(text.startswith("@misc") and "howpublished={arXiv}" in text, text)
        text = self.written(crossref("10.1000/d", type="dataset", publisher="Zenodo", **{"container-title": ["Trust data"]}))
        self.assertTrue("howpublished={Trust data}" in text and "publisher={Zenodo}" in text, text)

    def test_a_group_as_author(self):
        for name in ({"family": "ESHRE Steering Committee"}, {"name": "ESHRE Steering Committee"}, {"literal": "ESHRE Steering Committee", "suffix": "Jr."}):
            self.assertIn("author={{ESHRE Steering Committee}}", self.written(crossref("10.1000/g", author=[name])))

    def test_names_that_datacite_does_not_split(self):
        for name, cited in (("Lofaro, Nicole", "Lofaro, Nicole"), ("Nicole Lofaro", "Lofaro, Nicole"), ("Nicole Lofaro", "N. Lofaro")):
            record = crossref("10.5000/osf", author=[{"literal": name}])
            with mock.patch.dict(DATACITE, {"10.5000/osf": record}):
                found = papers.registered(openalex.Run(True), "10.5000/osf")
            self.assertEqual(papers.compare({"title": TITLE, "author": cited, "year": "2019"}, papers.facts(found)), [])
            self.assertEqual(papers.compare({"title": TITLE, "author": "Berg, Joyce", "year": "2019"}, papers.facts(found)), ["first author"])
        for name, family in (("van der Berg, Jan", "van der Berg"), ("Ministry of Health, Labour and Welfare", None), ("University of California, Berkeley", None)):
            with mock.patch.dict(DATACITE, {"10.5000/osf": crossref("10.5000/osf", author=[{"literal": name}])}):
                self.assertEqual(papers.registered(openalex.Run(True), "10.5000/osf")["author"][0].get("family"), family)
        self.assertIn("author={Lofaro, Nicole}", self.written({**record, "author": [{"family": "Lofaro", "given": "Nicole"}]}))

    def test_r_itself_is_cited_with_the_year_of_its_version(self):
        known = papers.facts(crossref("10.32614/r.manuals", "R", type="database", published={"date-parts": [[2026]]}, issued={"date-parts": [[2000]]}))
        self.assertEqual([papers.wrong_year({year}, known) for year in (1999, 2000, 2024, 2026)], [True, False, False, False])

    def verdicts(self, *argv, code=1):
        return {row["input"]: row for row in self.rows("check", *argv, code=code)}

    def test_references(self):
        bib = self.folder / "refs.bib"
        bib.write_text("""@comment{x, y}
@article{good, title = {Trust and {Reciprocity} in Small Societies}, author = "B{\\"e}rg, Joyce and Li, Bo", year = 2019, doi = {https://doi.org/10.1000/GOOD}}
@article{wrong, title={Fish}, author={Smith, J}, year={2001}, doi={10.1000/good}}
@article{pulled, title={Trust and reciprocity in small societies}, doi={10.1000/pulled}}
@article{data, title={A data set about trust in 40 countries}, doi={10.5000/data}}
@article{draft, title={Trust and reciprocity in small societies}, doi={10.1000/draft}}
@article{fake, title={Penguins and quantum trust in the middle ages}, doi={10.9000/none}}
@article{found, title={Trust and reciprocity in small societies}, year={2019}}
""")
        rows = self.verdicts(bib)
        self.assertEqual({name: row["verdict"] for name, row in rows.items()}, {
            "good": "ok", "wrong": "differs", "pulled": "ok", "data": "ok", "draft": "ok", "fake": "not found", "found": "ok"})
        self.assertEqual(rows["wrong"]["differs"], "title, year, first author")
        self.assertEqual(rows["pulled"]["notices"], "retraction 2020-02-06 10.1000/notice; same paper as draft")
        self.assertEqual(rows["draft"]["published_version"], "10.1000/pulled")
        self.assertIn("published version: retraction", rows["draft"]["notices"])
        self.assertEqual(rows["found"]["doi"], "10.1000/good")
        self.assertIn("LOOK: 6 of 7: good | wrong | pulled | draft | fake | found", self.err)

    def test_a_title_is_looked_up_without_a_question_to_crossref(self):
        self.server.lines = [crossref("10.1000/x", "Another paper about the money of the world")]
        line = f"Berg J, Li B. {TITLE}. Journal. 2019;5:1-2."
        self.server.titled = [places(TITLE, ("10.1000/pulled", "journal"))]
        row, = self.rows("check", line, code=1)
        self.assertEqual((row["verdict"], row["notices"]), ("ok", "retraction 2020-02-06 10.1000/notice"))  # the registry was read
        self.assertFalse([one for one in self.asked("crossref") if "query.bibliographic" in one])
        for doubtful, year, code, searches in ((places(TITLE, ("10.1000/good", "journal"), year=2001), 2019, 0, 0),  # the registry has the year of the line
                                               (places(TITLE, ("10.1000/good", "journal")), 2001, 1, 1), (places(TITLE, ("10.1000/good", "journal"), by=()), 2019, 1, 1)):
            self.server.titled, self.server.seen = [doubtful], []
            self.rows("check", line.replace("2019", str(year)), "--fresh", code=code)
            self.assertEqual(len([one for one in self.asked("crossref") if "query.bibliographic" in one]), searches)

    def test_one_search_for_many_titles(self):
        titles = [TITLE, "Another paper about the money of the world", "Villages that share their harvest in bad years", "The price of a promise among strangers"]
        self.server.titled = [places(title, (f"10.1000/t{n}", "journal")) for n, title in enumerate(titles)]
        lines = [f"Berg J. {title}. Journal. 2019;5:1-2." for title in titles]

        def searches():
            return [params["filter"].count("|") + 1 for path, params, _ in self.server.seen if "display_name.search" in params.get("filter", "")]

        with mock.patch.dict(REGISTRY, {f"10.1000/t{n}": crossref(f"10.1000/t{n}", title) for n, title in enumerate(titles)}):
            rows = self.rows("check", *lines)
            self.assertEqual([(row["verdict"], row["doi"]) for row in rows], [("ok", f"10.1000/t{n}") for n in range(4)])
            self.assertEqual(searches(), [4])
            self.server.seen = []
            self.server.common = titles[3]  # it must not push out the others
            self.assertEqual(self.rows("check", *lines, "--fresh"), rows)
            self.assertEqual(searches(), [4, 3, 1])
            self.server.seen = []
            with mock.patch.object(papers, "SINGLE", 2):  # one list for the papers that the titles found; the fourth is asked alone
                self.assertEqual(self.rows("check", *lines, "--fresh"), rows)
            self.assertEqual([path for path, *_ in self.server.seen if path.startswith("/crossref")], ["/crossref", "/crossref/10.1000/t3"])
            self.server.seen, self.server.common = [], ""
            self.rows("check", *lines, lines[2].upper(), "--fresh", code=1)  # the same title in another form
            self.assertEqual(searches(), [4])

    def test_accents_of_a_text_from_a_pdf(self):
        titles = ["\u00c9lasticit\u00e9 \u00e9conomique fran\u00e7aise r\u00e9gionale", "Another paper about the money of the world"]
        self.server.titled = [places("Elasticite economique francaise regionale", ("10.1000/t0", "journal")), places(titles[1], ("10.1000/t1", "journal"))]
        lines = [unicodedata.normalize("NFD", f"Berg J. {title}. Journal. 2019;5:1-2.") for title in titles]
        with mock.patch.dict(REGISTRY, {f"10.1000/t{n}": crossref(f"10.1000/t{n}", title) for n, title in enumerate(titles)}):
            self.assertEqual([row["doi"] for row in self.rows("check", *lines)], ["10.1000/t0", "10.1000/t1"])
        self.assertEqual([one["filter"] for one in self.asked("openalex/works") if "display_name.search" in one.get("filter", "")],
                         [f"display_name.search:{titles[1]}|{titles[0]}"])

    def test_one_search_for_the_articles_of_a_short_list(self):
        names = ["Trust between strangers in a large city", "The money that villages lend in bad years", "A promise and its price among friends"]
        papers_in = {f"10.3386/w{n}": crossref(f"10.3386/w{n}", title, type="report") for n, title in enumerate(names, 70)}
        self.server.titled = [places(title, (f"10.1000/t{n}", "journal")) for n, title in enumerate(names, 70)]
        with mock.patch.dict(REGISTRY, {**papers_in, **{f"10.1000/t{n}": crossref(f"10.1000/t{n}", title) for n, title in enumerate(names, 70)}}):
            rows = self.rows("check", *papers_in)
        self.assertEqual([row["published_version"] for row in rows], ["10.1000/t70", "10.1000/t71", "10.1000/t72"])
        self.assertEqual(len([one for one in self.asked("openalex/works") if "display_name.search" in one.get("filter", "")]), 1)
        self.assertEqual(len([path for path, *_ in self.server.seen if path.startswith("/crossref/10.3386")]), 3)  # each record once

    def test_arxiv_papers_take_one_request_for_their_articles(self):
        self.server.articles = {"1901.00001": "10.1000/good", "1901.00002": "", "1901.00003": ""}
        self.server.titled = [places("The money that villages lend in bad years", ("10.1000/two", "journal"))]
        rows = self.rows("check", *(f"arXiv:{number}" for number in self.server.articles))
        self.assertEqual([(row["verdict"], row["published_version"]) for row in rows], [("ok", "10.1000/good"), ("ok", "10.1000/two"), ("ok", "")])
        self.assertEqual([one["id_list"] for one in self.asked("arxiv")], ["1901.00001,1901.00002,1901.00003"])
        self.assertEqual([path for path, *_ in self.server.seen if path.startswith(("/crossref/10.48550", "/doi/10.48550"))], [])
        searches = [one["filter"] for one in self.asked("openalex/works") if "display_name.search" in one.get("filter", "")]
        self.assertEqual(searches, ["display_name.search:A promise and its price among friends|The money that villages lend in bad years"])
        with mock.patch.object(papers, "arxiv_articles", side_effect=[papers.Fail("busy"), {"10.48550/arxiv.1901.00001": "10.1000/good"}]):  # then each paper alone
            self.assertEqual(self.rows("check", "arXiv:1901.00001", "--fresh")[0]["published_version"], "10.1000/good")

    def test_a_silent_datacite_is_not_the_last_word(self):
        self.server.broken = {"/datacite": 503}
        self.assertEqual(self.rows("check", "10.5000/data")[0]["verdict"], "ok")

    def test_what_is_searched_as_a_title(self):
        names = "Berg, J. K., Li, B. A., & Miller, L. M. (2019). "
        for line, parts in {
                f"{names}Giving in small games. Altruism or artefact? Experimental Economics, 11, 122\u2013133.": ["Giving in small games Altruism or artefact", "Giving in small games"],
                f"{names}Institutions affect fairness. Journal of Institutional and Theoretical Economics, 151, 286\u2013303.": ["Institutions affect fairness"],
                f"{names}Governing the commons. Cambridge University Press.": ["Governing the commons Cambridge University Press", "Governing the commons"],
                f"{names}Burden of 369 diseases and 87 risks in 204 countries: a study. Lancet, 396, 1204\u20131222.": [
                    "Burden of 369 diseases and 87 risks in 204 countries: a study"],
                f"Berg J, Li B. {TITLE}. Journal. 2019;5:1-2.": [TITLE],
                f"Berg J, Li B. {TITLE}. Journal of Trust (2019) 5, 1-2.": [TITLE]}.items():
            with self.subTest(line):
                self.assertEqual(papers.title_parts({"raw": line}), parts)

    def test_an_identifier_with_a_label_is_no_reference_text(self):
        self.server.network = [{**cites(2, "good"), "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/22"}}]
        for line in ("doi: 10.1000/good", "DOI 10.1000/good", "PMID: 22", "pmid 22", "arXiv: 1901.00001", f"Berg J. {TITLE}. Journal. 2019;5:1-2. PMID: 22"):
            with self.subTest(line):
                row, = self.rows("check", line, "--fresh")
                self.assertEqual(row["differs"], "")
        self.assertFalse([one for one in self.asked("openalex/works") if TITLE in one.get("filter", "")])  # the PMID was enough
        row, = self.rows("check", "Smith J. Penguins and quantum trust. Journal. 2019;5:1-2. PMID: 22", code=1)
        self.assertEqual(row["differs"], "title, first author")

    def test_the_number_of_an_arxiv_paper_is_no_year(self):
        with mock.patch.dict(REGISTRY, {"10.1000/good": crossref("10.1000/good", issued={"date-parts": [[2017]]})}):
            for line, differs in ((f"Berg J. {TITLE}. arXiv:1706.03762", ""), (f"Berg J. {TITLE}. CoRR abs/1706.03762", ""), (f"Berg J. {TITLE}. arXiv preprint arXiv: 1706.03762, 2016", "year")):
                row, = self.rows("check", line, "--fresh", code=int(bool(differs)))
                self.assertEqual(row["differs"], differs)

    def test_names_in_other_spellings(self):
        for name, spellings in {"J\u00f8rgensen": ("Jorgensen", "Joergensen", r"J{\o}rgensen", r"J\o rgensen"), "M\u00fcller": ("Muller", "Mueller", r"M{\"u}ller"), "Mueller": ("M\u00fcller",),
                                "Strau\u00df": ("Strauss", r"Strau{\ss}"), "\u0141ukasik": ("Lukasik", r"{\L}ukasik"), "\u00c5berg": ("Aberg", "Aaberg", r"{\AA}berg")}.items():
            with mock.patch.dict(REGISTRY, {"10.1000/name": crossref("10.1000/name", author=[{"family": name}])}):
                for spelling in (*spellings, "Smith"):
                    for text in (f"@article{{x, title={{{TITLE}}}, author={{{spelling}, A. and Li, B.}}, doi={{10.1000/name}}}}", f"{spelling}, A. {TITLE}. Journal. 2019. doi:10.1000/name"):
                        if "\\" in spelling and text[0] != "@":
                            continue
                        with self.subTest(text):
                            (self.folder / "one.bib").write_text(text)
                            row, = self.rows("check", self.folder / "one.bib", "--fresh", code=int(spelling == "Smith"))
                            self.assertEqual(row["differs"], "first author" if spelling == "Smith" else "")

    def test_an_institution_as_author(self):
        name = "United Nations Office on Drugs and Crime"
        with mock.patch.dict(REGISTRY, {"10.1000/un": crossref("10.1000/un", author=[{"name": name}, {"family": "Li", "given": "Bo"}])}):
            code, out = self.run_cli("cite", "10.1000/un")
            self.assertIn(f"author={{{{{name}}} and Li, Bo}}", out)
            (self.folder / "un.bib").write_text(out)  # what `cite` writes must pass `check`
            self.assertEqual(self.rows("check", self.folder / "un.bib")[0]["differs"], "")

        several = papers.bibtex(r'@article{x, author = {M{\"u}ller, A. and {Universit{\"a}t Bonn and Partners} and Li, B.}}')[0]["author"]
        self.assertEqual(several, "Muller, A. and Universitat Bonn & Partners and Li, B.")

    def test_a_short_name_is_a_whole_word(self):
        with mock.patch.dict(REGISTRY, {"10.1000/li": crossref("10.1000/li", author=[{"family": "Li,"}]), "10.1000/wu": crossref("10.1000/wu", author=[{"family": "W\u00fc"}]),
                                        "10.1000/rw": crossref("10.1000/rw", author=[{"family": "R. W."}]), "10.1000/rp": crossref("10.1000/rp", author=[{"family": "R.P."}]), "10.1000/dea": crossref("10.1000/dea", author=[{"family": "O'Dea"}]), "10.1000/han": crossref("10.1000/han", author=[{"family": "\u674e"}])}):
            for start, doi, differs in (("Li B", "li", ""), ("B.Li", "li", ""), ("LI, B.", "li", ""), ("Xu&Li", "li", ""), ("Li2019", "li", ""), ("Smith J, reliability group", "li", "first author"), ("W\u00fc A", "wu", ""), ("Wu A", "wu", ""),
                                        ("Wue A", "wu", ""), ("Wurm A", "wu", "first author"), ("O\u2019Dea A", "dea", ""), ("Odea A", "dea", ""), ("R.P., X", "rp", ""), ("R. W., X", "rw", ""), ("Smith, R. Wood", "rw", "first author"), ("Smith, L. I., X", "li", "first author"), ("Smith L.I", "li", "first author"), ("\u674e\u660e", "han", "")):
                with self.subTest(start):
                    row, = self.rows("check", f"{start}. {TITLE}. Journal. 2019;5:1-2. doi:10.1000/{doi}", "--fresh", code=int(bool(differs)))
                    self.assertEqual(row["differs"], differs)

    def test_a_short_title_without_a_doi(self):
        self.server.lines = [crossref("10.1000/bowl", "Bowling alone")]
        with mock.patch.dict(REGISTRY, {"10.1000/bowl": self.server.lines[0]}):
            for line, verdict in (("Berg, J. (2019). Bowling alone. Simon and Schuster.", "ok"), ("Berg J. Bowling alone. Simon and Schuster; 2019.", "ok"),
                                  ("Berg J, Li B. Invented effects of sleep on memory. Bowling alone. 2019;349:12.", "not found"), ("Berg, J. (2019). Sleep. Bowling alone. 349, 12.", "not found"),
                                  ("Smith: Bowling alone.", "not found"), ("Berg, J. (2001). Bowling alone. Simon and Schuster.", "not found"), ("Smith, J. (2019). Bowling alone. Simon and Schuster.", "not found"),
                                  ("Berg, J. (2019). Bowling alone with penguins in the middle ages. Simon and Schuster.", "not found")):
                with self.subTest(line):
                    self.assertEqual(self.rows("check", line, "--fresh", code=int(verdict != "ok"))[0]["verdict"], verdict)

    def test_the_title_of_a_retracted_paper(self):
        for mark in ("RETRACTED ARTICLE: ", "Retracted: ", "[Retracted] ", "WITHDRAWN: ", "Notice of Retraction: ", " (Retracted article. See vol 375, pg 445, 2010)"):
            title = "Trust and growth in regions" + mark if mark[0] == " " else mark + "Trust and growth in regions"
            self.server.titled = [places(title, ("10.1000/gone", "journal"))]
            with self.subTest(mark), mock.patch.dict(REGISTRY, {"10.1000/gone": crossref("10.1000/gone", title)}):
                row, = self.rows("check", "Berg J. Trust and growth in regions. Journal. 2019;5:1-2.", "--fresh", code=1)
                self.assertEqual((row["verdict"], row["doi"], row["notices"]), ("ok", "10.1000/gone", f"the registry has the title as {mark.strip()}"))
                (self.folder / "one.bib").write_text(f"@article{{x, title={{{title}}}, doi={{10.1000/gone}}}}")
                self.assertEqual(self.rows("check", self.folder / "one.bib", "--fresh", code=1)[0]["differs"], "")
                self.assertIn(f"TI  - {title}\n", self.run_cli("cite", "10.1000/gone", "--style", "ris", "--fresh")[1])

    def test_a_retracted_paper_that_openalex_has_without_a_doi(self):
        line = "Berg J. Trust and growth in regions. Journal. 2019;5:1-2."
        self.server.titled = [{**places("Trust and growth in regions"), "is_retracted": True, "locations": []}]
        row, = self.rows("check", line, code=1)
        self.assertEqual((row["verdict"], row["doi"], row["notices"]), ("ok", "", "marked as retracted"))
        self.server.lines = [crossref("10.1000/letter", "Trust and growth in regions", author=[{"family": "Smith"}]),
                             {**REGISTRY["10.1000/pulled"], "title": ["Trust and growth in regions"]}]  # the registry has its DOI
        row, = self.rows("check", line, "--fresh", code=1)
        self.assertEqual((row["verdict"], row["doi"], row["notices"]), ("ok", "10.1000/pulled", "retraction 2020-02-06 10.1000/notice"))
        self.server.broken = {"/crossref": 503}
        self.assertEqual(self.rows("check", line, "--fresh", code=1)[0]["verdict"], "ok")

    def test_numbers_of_openalex_and_pubmed_become_dois_in_one_request(self):
        self.server.network = [cites(1, "good"), {**cites(2, "pulled"), "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/22"}}]
        rows = self.rows("check", "W1", "pmid:22", code=1)
        self.assertEqual([(row["verdict"], row["doi"]) for row in rows], [("ok", "10.1000/good"), ("ok", "10.1000/pulled")])
        self.assertEqual(self.asked("europepmc"), [])
        self.assertFalse([path for path, *_ in self.server.seen if path in ("/openalex/works/W1", "/openalex/works/pmid:22")])

    def test_a_notice_is_not_a_retracted_paper(self):
        self.assertEqual(self.verdicts("10.1000/notice")["10.1000/notice"]["notices"], "IS A NOTICE: retraction of 10.1000/pulled")

    def test_second_retraction_mark(self):
        self.server.works["10.1000/good"] = work(1, TITLE, "10.1000/good", is_retracted=True)
        self.assertIn("OpenAlex", self.verdicts("10.1000/good")["10.1000/good"]["notices"])

    def test_one_question_to_openalex_for_all_papers(self):
        dois = ["10.1000/good", "10.1000/pulled", "10.1000/notice"]
        self.server.works.update({doi: work(n, TITLE, doi, is_retracted=doi == "10.1000/good") for n, doi in enumerate(dois, 1)})
        rows = self.verdicts(*dois)
        self.assertEqual(len([path for path, *_ in self.server.seen if path.startswith("/openalex")]), 1)
        self.assertEqual(["in OpenAlex" in rows[doi]["notices"] for doi in dois], [True, False, False])
        self.server.broken = {"/openalex": 503}
        self.assertEqual(self.verdicts(*dois, "--fresh")["10.1000/good"]["verdict"], "ok")
        self.assertEqual(self.err.count("retraction marks not checked"), 1)
        self.server.broken = {"/openalex": [403]}  # no budget for the list; a single paper is free
        self.assertIn("in OpenAlex", self.verdicts(*dois, "--fresh")["10.1000/good"]["notices"])
        self.assertNotIn("not checked", self.err)
        del self.server.works["10.1000/pulled"]
        self.server.broken = {"/openalex/works/doi:10.1000/pulled": 503}  # one failure, and the other marks stay
        self.assertIn("in OpenAlex", self.verdicts(*dois, "--fresh")["10.1000/good"]["notices"])
        self.assertEqual(self.err.count("retraction marks not checked"), 1)

    def test_a_paper_without_a_doi_is_found_by_its_pmid(self):
        self.server.epmc = [{"pmid": "7", "title": TITLE, "pubYear": "1990", "pubTypeList": {"pubType": ["Retracted Publication"]}}]
        row = self.verdicts("pmid:7")["pmid:7"]
        self.assertEqual((row["verdict"], row["title"], row["year"]), ("ok", TITLE, "1990"))
        self.assertIn("retracted", row["notices"])

    def test_titles_compare_without_spelling_variants(self):
        self.assertTrue(papers.key("Trust &amp; <i>Réciprocité</i>") == papers.key("trust and reciprocite"))

    def test_plain_reference_lines(self):
        text = self.folder / "list.txt"
        text.write_text(f"Berg J, Li B. {TITLE}. Journal. 2019;5:1-2.\n\nBerg J. {TITLE}. Journal 2011.\n"
                        f"Berg J. 2019a. {TITLE}. Journal.\nBerg J. 2011b. {TITLE}. Journal.\n")
        rows = self.rows("check", text, code=1)
        self.assertEqual([(row["verdict"], row["differs"]) for row in rows], [("ok", ""), ("differs", "year")] * 2)

    def test_a_forged_part_of_the_title(self):
        full = "Trust in small groups: evidence from forty villages"
        for line, verdict in {full: "ok", "Trust in small groups": "ok", "Trust in small group: evidence from forty village": "ok",
                              "Trust in small groups: a theory of penguins": "differs", "Trust in Small Groups \u2013 a theory of penguins": "differs",
                              "Penguins and quantum trust": "differs"}.items():
            with self.subTest(line), mock.patch.dict(REGISTRY, {"10.1000/sub": crossref("10.1000/sub", full)}):
                row, = self.rows("check", f"Berg J. {line}. Journal of Trust. 2019;5:1-2. doi:10.1000/sub", code=int(verdict != "ok"))
                self.assertEqual((row["verdict"], row["differs"]), (verdict, "title" if verdict != "ok" else ""))

    def test_the_volume_is_not_the_paper(self):
        volume, fake = "Proceedings of the Forty Villages Conference", "Berg J. Penguins and quantum trust in the middle ages."
        book = crossref("10.1000/book", "A Handbook of Trust in Small Groups", type="edited-book", author=[])
        proceedings = crossref("10.1000/volume", volume, type="proceedings", author=[])
        short = crossref("10.1000/short", "We trust: evidence from forty villages")
        for line, record, verdict in ((f"{fake} {volume}. 2019.", proceedings, "not found"),
                                      (f"{fake} In: Li B, editor. A Handbook of Trust in Small Groups. 2019.", book, "not found"),
                                      ("Li B, editor. A Handbook of Trust in Small Groups. 2019.", book, "ok"),
                                      ("Berg J. We trust: evidence from forty villages. 2019.", short, "ok"),
                                      ("Berg J. In God we trust. Penguins in the middle ages. 2019.", short, "not found")):
            with self.subTest(line):
                self.server.lines = [record]
                row, = self.rows("check", line, "--fresh", code=int(verdict != "ok"))
                self.assertEqual(row["verdict"], verdict)
        self.server.lines = [proceedings]
        self.server.broken = {"/openalex/works": 503}
        row, = self.rows("check", f"{fake} {volume}. 2019.", "--fresh", code=1)
        self.assertEqual(row["verdict"], "unknown")
        self.assertIn("Crossref does not have it", row["notices"])

    def test_volume_and_first_page(self):
        one = crossref("10.1000/s0140-6736(97)11", volume="5", page="S67-81", **{"article-number": "e1234"})
        by_year = crossref("10.1000/jhep", volume="2019", issue="5", page="032")
        entry = "@article{x, title={%s}, doi={%s}, volume={%s}, pages={%s}}"
        line = f"Berg J. {TITLE}. Journal. 2019;%s. doi:10.1000/S0140-6736(97)11"
        cases = [(entry % (TITLE, doi, volume, pages), differs) for doi, volume, pages, differs in (
            (one["DOI"], "5", "S67--S81", ""), (one["DOI"], "05", "67", ""), (one["DOI"], "5", "1--12", ""), (one["DOI"], "5(2)", "e1234", ""),
            (one["DOI"], "", "", ""), (one["DOI"], "6", "67", "volume: registry has 5"), (one["DOI"], "5", "76--81", "page: registry has S67-81 or e1234"), (by_year["DOI"], "05", "32", ""))]
        cases += [(line % place, differs) for place, differs in (
            ("5:67-81", ""), ("5:76-81", "page: registry has S67-81 or e1234"), ("5", ""), ("5:1-15", ""), ("5, pp. 76\u201381", "page: registry has S67-81 or e1234"), ("5. Covers 2005\u20132015", ""),
            ("5. Children aged 5-11", ""), ("Boston, June 22-25", ""), ("Boston, 22-25 June", ""), ("Bonn, 22-25 Juni", ""),
            ("5:67. Reprinted in: Handbook, pp. 200-214", ""), ("5, 3-4, 67", ""), ("5:76-81 Nova Science", "page: registry has S67-81 or e1234"),
            ("5(2): 1700-1720", "page: registry has S67-81 or e1234"), ("5(2), 1700-1720", "page: registry has S67-81 or e1234"), ("5, pp. 1700-1720", "page: registry has S67-81 or e1234"), ("5. Accessed: 2021-03-15", ""), ("5. Accessed: 15-03-2021", ""),
            ("5. Accessed: 2021-03", ""), ("5. Season, 2019-20", ""), ("5. Survey (SOEP): 1984-2015", ""),
            ("5. ISSN: 0899-8256", ""), ("5. ISBN 13: 978-0123456789", ""), ("5. ISBN-13: 978-0123456789", ""))]
        in_title = [crossref(f"10.1000/range{n}", title, volume="5", page="100") for n, title in enumerate(
            ("Reading skills of children: 6-12 years old", "Wages in Germany, 1990-95", "1990-95 in Germany"))]
        cases += [(f"Berg J. {record['title'][0]}. Journal. 2019;{place}. doi:{record['DOI']}", differs)
                  for record in in_title for place, differs in (("5:100", ""), ("5", ""), ("5:76-81", "page: registry has 100"))]
        late = crossref("10.1000/j.x.2019.02")  # the year in a DOI, in capitals or not, must not hide a wrong year of the line
        cases += [(f"Berg J. {TITLE}. Journal. {year};5. {doi}", differs) for doi in ("doi:10.1000/J.X.2019.02", "https://doi.org/10.1000/j.x.2019.01")
                  for year, differs in (("2019", ""), ("2001", "year"))]
        cases += [(f"Smith J. {TITLE}. Journal. 2019;5. doi:10.1000/j.x.2019.02 https://berg.org/1", "first author")]
        with mock.patch.dict(REGISTRY, {record["DOI"]: record for record in (one, by_year, *in_title, late, crossref("10.1000/j.x.2019.01"))}):
            for text, differs in cases:
                with self.subTest(text):
                    (self.folder / "one.bib").write_text(text + "\n")
                    row, = self.rows("check", self.folder / "one.bib", code=int(bool(differs)))
                    self.assertEqual(row["differs"], differs)

    def test_a_paper_listed_twice(self):
        bib = self.folder / "twice.bib"
        bib.write_text("".join(f"@article{{{name}, title={{{TITLE}}}, doi={{{doi}}}}}\n" for name, doi in (
            ("a", "10.1000/good"), ("b", "https://doi.org/10.1000/GOOD"), ("draft", "10.1000/draft"), ("article", "10.1000/pulled"), ("alone", "10.3386/w1")))
                       + f"@article{{typo, title={{{TITLE}}}, year={{1990}}, doi={{10.1000/good}}}}\n"
                       + f"@book{{part, title={{{TITLE}}}, year={{1990}}}}\n")  # found by its title only, and not the same
        notices = {name: row["notices"] for name, row in self.verdicts(bib).items()}
        self.assertEqual((notices["a"], notices["b"], notices["alone"], notices["part"]), ("same paper as b, typo", "same paper as a, typo", "", ""))
        self.assertIn("same paper as article", notices["draft"])
        self.assertIn("same paper as draft", notices["article"])
        self.assertIn("LOOK: 6 of 7", self.err)
        for row in self.verdicts("nonsense words", "other words").values():  # two without a DOI are not one paper
            self.assertNotIn("same paper", row["notices"])

    def test_one_request_for_all_dois(self):
        dois = ["10.1000/good", "10.1000/pulled", "10.1000/notice", "10.5000/data"]
        with mock.patch.object(papers, "SINGLE", 3):
            rows = self.rows("check", *dois, code=1)
        paths = [path for path, params, _ in self.server.seen if path.startswith("/crossref") and "query.title" not in params]
        self.assertEqual(paths, ["/crossref", "/crossref/10.5000/data"])
        self.server.broken = {"/crossref": [503] * 9}
        with mock.patch.object(papers, "SINGLE", 3), mock.patch.object(papers, "registered", side_effect=papers.registered) as alone:
            again = self.rows("check", *dois, "--fresh", code=1)
        self.assertEqual(again, rows)
        self.assertGreaterEqual(alone.call_count, 4)

    def test_a_silent_index_never_means_not_found(self):
        for broken in ("/crossref", "/openalex/works"):
            with self.subTest(broken):
                self.server.broken = {broken: 503}
                row, = self.rows("check", "Nobody A. Penguins and quantum trust in the middle ages. 2021.", "--fresh", code=1)
                self.assertEqual(row["verdict"], "unknown")

    # cite

    def test_citations(self):
        code, out = self.run_cli("cite", "10.1000/good", "10.1000/pulled")
        self.assertEqual(code, 0, self.err)
        self.assertEqual(re.findall(r"@article\{(\w+),", out), ["berg2019trust", "berg2019trustb"])
        self.assertIn("  author={Berg, Joyce},\n  title={Trust and reciprocity in small societies},\n", out)
        record, = json.loads(self.run_cli("cite", "10.1000/good", "--style", "csl")[1])
        self.assertEqual((record["id"], "reference" in record), ("10.1000/good", False))
        self.assertEqual(self.run_cli("cite", "10.1000/good", "--style", "ieee")[1],
                         "Berg, J. (2019). Trust & more. PeerJ, 6. https://doi.org/10.1000/good\n")
        self.assertEqual(self.run_cli("cite", "10.9000/none", "10.1000/good")[0], 1)
        self.assertIn("no citation for: 10.9000/none", self.err)

    def test_every_entry_of_a_bibliography_is_read(self):
        text = ('@comment{x}\n@string{rt = "Trust and "}\n@article(round, title = rt # {reciprocity in small societies}, year = 2001)\n'
                '@article{, title={Trust and reciprocity in small societies}, year=2001}\n@article{smith 2020, title={Trust and reciprocity in small societies}, year=2001}\n'
                '@article{ads, title={Trust and reciprocity in small societies}, month = "1~" # jan, year=2001, doi={10.1000/good}}\n'
                '@article{nocomma\n title={Trust and reciprocity in small societies}, year=2001}\n')
        (self.folder / "all.bib").write_text(text, encoding="utf-8")
        rows = self.rows("check", self.folder / "all.bib", code=1)
        self.assertEqual([(row["input"], row["differs"]) for row in rows], [(name, "year") for name in ("round", "Trust and reciprocity in small societies", "smith 2020", "ads", "nocomma")])
        (self.folder / "list.txt").write_text(f"@NASA (2019, May 3). We land [Tweet].\nBerg J. {TITLE}. Journal. 2019;5.\n", encoding="utf-8")
        self.assertEqual(len(self.rows("check", self.folder / "list.txt", code=1)), 2)

    def file(self, name, text):
        (self.folder / name).write_text(text, encoding="utf-8")
        return self.folder / name

    def tidied(self, text, *argv, code=0):
        got, out = self.run_cli("tidy", self.file("own.bib", text), *argv)
        self.assertEqual(got, code, self.err)
        self.assertEqual((self.folder / "own.bib").read_text(encoding="utf-8"), text)
        return out

    def test_an_unclosed_entry_takes_nothing_from_the_next(self):
        text = "@article{a, title={A}, year=2019\n\n@article{b, title={B}, year=2020}\n"
        self.assertEqual([(entry["key"], entry["title"]) for entry in papers.bibtex(text)], [("a", "A"), ("b", "B")])
        self.assertEqual(self.tidied("% mine\n" + text, code=1), "")
        self.assertIn("line 2", self.err)
        self.tidied("@article{a, title={A, year=2019}\n@article{b, title={B}}\n", code=1)
        for value in ("{a \\{ b}", '"a \\{ b"', "{a [0,1\\}}"):
            text = "@misc{a, abstract=" + value + ", doi={10.1000/a}}\n@misc{b, title={B \\{1\\}}, year={2020}}\n"
            self.assertEqual([(entry["key"], entry.get("doi")) for entry in papers.bibtex(text)], [("a", "10.1000/a"), ("b", None)])
            self.tidied(text, code=1)
            self.assertIn("line 1", self.err)

    def test_tidy_repairs_values_and_keeps_the_rest(self):
        text = ('% Encoding: UTF-8\n@string{aer = "American Economic Review"}\n\n@Article{a,\n  author = "Smith, J.; M{\\"u}ller, K. & Lee, A;",\n  title={{DNA} \\& {Trust; a & b}},\n'
                '  journal = aer # { B},\n  % old = {x},\n  my.note={keep, me}, year=2019, volume={1},\n  pages = {pp. 1123-30}, doi={https://doi.org/10.1000/A_b}\n}\n@comment{@article{no, pages={1-2}}}\n'
                '% @article{old, pages={1-2}}\n@misc(b, title={B}, year={2020}, author={AT&T Labs and M&uuml;ller \\& Co})\n')
        want = (text.replace("Smith, J.; ", "Smith, J. and ").replace("K. & Lee, A;", "K. and Lee, A").replace("pp. 1123-30", "1123--1130").replace("https://doi.org/", ""))
        self.assertEqual(self.tidied(text), want)
        self.assertEqual(self.tidied(want), want)
        self.assertEqual(self.tidied(text, "--no-fix"), text)
        self.assertEqual(self.server.seen, [])
        for raw, good in {"1-5": "1--5", "583--589": "583--589", "12\u201315": "12--15", "12\u221215": "12--15", "045101-1": "045101-1", "115403-4": "115403-4", "e0123": "e0123", "S12-S18": "S12--S18",
                          "1,123-9,130": "1,123-9,130", "10500-1": "10500-1", "10-1": "10-1", "583-9": "583--589", "11023-38": "11023--11038", "p. 7": "7", "xii-xv": "xii-xv"}.items():
            with self.subTest(raw):
                line = "@misc{a, title={T}, year={2019}, pages={%s}}\n"
                self.assertEqual(self.tidied(line % raw), line % good)

    def test_tidy_names_what_an_entry_lacks(self):
        self.tidied("@article{a, title={T}, date={2019-05-01}, journaltitle={J}}\n@book{b, editor={E}, title={T2}, publisher={P}, year={19}, doi={x}}\n"
                    "@inbook{c, title={T3}, crossref={b}}\n@misc{d, title={T4}, year={2001}, author={Smith, J., Lee, K., Park, L.}}\n", code=1)
        self.assertIn("a: no author\n", self.err)
        self.assertIn("# could add pages: a\n", self.err)
        self.tidied("".join(f"@book{{b{n}, title={{T{n}}}, editor={{E}}, year={{2001}}, publisher={{P}}}}\n" for n in range(12)))
        self.assertIn("could add isbn: b0, b1, b2, b3, b4, b5, b6, b7, b8, b9 and 2 more\n", self.err)
        self.tidied("@article{a, title={T}, date={2019-05-01}, journaltitle={J}}\n@book{b, editor={E}, title={T2}, publisher={P}, year={19}, doi={x}}\n"
                    "@inbook{c, title={T3}, crossref={b}}\n@misc{d, title={T4}, year={2001}, author={Smith, J., Lee, K., Park, L.}}\n", code=1)
        self.assertIn("b: year is 19; doi is x", self.err)
        self.assertIn("d: a name has too many commas", self.err)
        self.assertNotIn("c: ", self.err)

    def test_tidy_removes_only_the_same_paper(self):
        one = "@article{%s, title={Editorial}, author={Li, A}, journal={J}, year={2019}%s}\n"
        for first, second, differs in ((", pages={1-2}", ", pages={90-95}", "pages"), (", volume={1}", ", volume={2}", "volume"), (", note={mine}", ", note={yours}", "note"),
                                       (", date={2019-05}", ", date={2019-06}", "date"), (", doi={10.1000/a}", ", doi={10.1000/b}", "doi")):
            with self.subTest(second):
                text = one % ("k", first) + one % ("k", second)
                self.assertEqual(self.tidied(text, "--dedupe", "--no-fix", code=1), text)
                self.assertIn(f"k: same key as k, but another {differs}", self.err)
        text = ("@misc{a, title={{G}rowth}, author={Li, A}, year={2019}, doi={}}\n% remark\n@misc{a, title={Growth}, date={2019-05}, doi={https://doi.org/10.1000/A}, pages={1-5}}\n"
                "@misc{c, title={Growth}, year={2019}, doi={10.1000/a}, pages={1--5}}\n@misc{z, title={Part}, year={2019}, crossref={c}}\n")
        out = self.tidied(text, "--dedupe", "--no-fix")
        self.assertEqual(out, "@misc{a, title={{G}rowth}, author={Li, A}, year={2019}, doi={https://doi.org/10.1000/A},\n  date = {2019-05},\n  pages = {1-5}}\n% remark\n"
                              "@misc{z, title={Part}, year={2019}, crossref={a}}\n")
        self.assertIn("c -> a\n", self.err)
        out = self.tidied(text, "--dedupe", "--rekey")
        self.assertIn("crossref={li2019growth}", out)
        for line in ("a -> li2019growth\n", "c -> li2019growth\n"):
            self.assertEqual(self.err.count(line), 1, self.err)
        text = ("@misc{a, title={First}, year={2001}, doi={10.1000/x}}\n@string{jf = {Journal}}\n@misc{b, title={Second}, year={2002}}\n"
                "@misc{b, title={First}, year={2001}, doi={10.1000/x}, journal=jf, month=jan}\n@misc{c, title={Part}, year={2001}, xref={b}}\n")
        out = self.tidied(text, "--dedupe")
        self.assertIn("xref={b}", out)
        self.assertNotIn("b -> a", self.err)
        self.assertIn("  journal = {Journal},\n  month = jan}", out)
        text = "@misc{k, title={T}, year={2019}, journal={One}}\n@misc{k, title={T}, date={2019}, journaltitle={Other}}\n"
        self.assertEqual(self.tidied(text, "--dedupe", code=1), text)
        self.assertIn("another journal\n", self.err)
        text = "@misc{a, title={T}, year={2001}}\n@misc{a, title={T},\n % seen\n year={2001}}\n"
        self.assertEqual(self.tidied(text, "--dedupe", code=1), text)
        for title, told in (("Fourteen chars", False), ("Fifteen letters!!", False), ("Fifteen letter s2", True)):
            self.tidied(f"@misc{{a, title={{{title}}}, year={{2019}}}}\n@misc{{b, title={{{title}}}, year={{2018}}}}\n")
            self.assertEqual("b: same title as a" in self.err, told, title)

    def test_tidy_finds_copies_without_a_common_doi_or_key(self):
        one = "@%s{%s, title={Growth of firms in towns}, author={Li, A}, journal={J}, year={%s}%s}\n"
        for first, second in ((", pages={1--5}, volume={2}", ", pages={1--5}, doi={10.1000/a}"), ("", ", url={https://example.org/a}")):
            with self.subTest(second):
                text = one % ("article", "a", "2019", first) + one % ("article", "b", "2019", second)
                self.tidied(text)
                self.assertIn("b: same title, author and year as a; --dedupe removes it\n", self.err)
                entry, = papers.bibtex(self.tidied(text, "--dedupe"))
                self.assertIn(second.split("={")[-1].strip("}"), entry.values())
        for kind, year, first, second in (("article", "2019", ", volume={1}", ", volume={2}"), ("article", "2020", "", ""), ("article", "", "", ""), ("book", "2019", "", ""),
                                          ("article", "2019", ", chapter={2}", ", pages={300--320}"), ("article", "2019", ", howpublished={x.org/a}", ", url={x.org/b}")):
            with self.subTest(kind + year + second):
                text = one % ("article", "a", "2019", first) + one % (kind, "b", year, second)
                code, out = self.run_cli("tidy", self.file("t.bib", text), "--dedupe")
                self.assertEqual(out, text)
                self.assertIn("b: same title as a\n", self.err)
        text = "@book{s, title={Another}, editor={E}, publisher={P}, year={2001}}\n" + one % ("misc", "b", "2019", "") + one % ("misc", "s", "2019", "")
        self.assertEqual(self.tidied(text, "--dedupe", code=1), text)
        self.assertIn("s: same key as s, but another", self.err)

    def test_tidy_says_what_it_did(self):
        file, out = self.file("t.bib", "@misc{a, title={T}, year={2001}, pages={1-2}, author={A & B}}\n@misc{b, title={T}, year={2001}, pages={3-4}}\n@misc{b, title={T}, year={2001}, pages={3-4}}\n"), self.folder / "o.bib"
        self.assertEqual(self.run_cli("tidy", file, "--dedupe", "--out", out)[0], 0)
        self.assertTrue(self.err.endswith(f"# 3 entries, 1 removed | repaired: pages 3, author 1 | written to {out}\n"), self.err)
        self.assertEqual(self.run_cli("tidy", self.folder / "no.bib")[0], 1)
        self.assertEqual(self.err, f"ERROR: {self.folder / 'no.bib'}: No such file or directory\n")
        self.assertEqual(self.run_cli("tidy", file, "--out", self.folder / "no" / "o.bib")[0], 1)
        self.assertIn(f"ERROR: {self.folder / 'no' / 'o.bib'}: No such file or directory\n", self.err)

    def test_tidy_gives_keys_that_stay(self):
        entry = "@article{%s, author={Smith, J.}, title={Growth of %s}, journal={J}, date={2020-01}}\n"
        text = (entry % ("a", "z") + entry % ("b", "a") + "@misc{rus, author={\u0418\u0432\u0430\u043d}, title={\u041c\u0438\u0440}, year={2019}}\n@misc{\n title={Part}, year={2001}, crossref={b}}\n")
        once = self.tidied(text, "--rekey", "--sort", "title")
        self.assertIn("a -> smith2020growth\n", self.err)
        keys = {entry["title"]: entry["key"] for entry in papers.bibtex(once)}
        self.assertEqual(keys, {"Growth of z": "smith2020growth", "Growth of a": "smith2020growthb", "\u041c\u0438\u0440": "rus", "Part": "anon2001part"})
        self.assertIn("crossref={smith2020growthb}", once)
        self.assertEqual(self.tidied(once, "--rekey", "--sort", "title"), once)
        self.assertIn("@misc{schulz2006aging,", self.tidied("@misc{s, author={James H Schulz; Robert H Binstock}, title={Aging nation}, year={2006}}\n", "--rekey"))
        used = set()
        self.assertEqual(len({papers.fresh_key({"author": "Li", "year": "2019", "title": "T"}, used) for _ in range(40)}), 40)

    def test_tidy_sorts_and_keeps_parents_last(self):
        text = ("% mine\n@misc{b, title={B}, year={2001}, crossref={a}}\n\n% about c\n@misc{c, title={C}, year={1999}}\n@misc{a, title={A}, year={1990}}\n"
                "@string{s = {S}}\n@misc{d, title={D}}\n@comment{jabref-meta: x}\n")
        want = ("% mine\n\n@string{s = {S}}\n\n% about c\n@misc{c, title={C}, year={1999}}\n\n@misc{b, title={B}, year={2001}, crossref={a}}\n\n@misc{d, title={D}}\n\n"
                "@misc{a, title={A}, year={1990}}\n\n@comment{jabref-meta: x}\n")
        self.assertEqual(self.tidied(text, "--sort", "year", code=1), want)
        self.assertEqual(self.tidied(want, "--sort", "year", code=1), want)
        out = self.tidied(text, "--sort", "year", "--descending", code=1)
        self.assertEqual([entry["key"] for entry in papers.bibtex(out)], ["b", "c", "d", "a"])

    def test_tidy_lays_entries_out(self):
        text = '@Misc{a, note={n}, year = 2001 , title="T"}\n@misc{b, title={B},\n % why\n year={2001}}\n'
        self.assertEqual(self.tidied(text, "--layout"), '@misc{a,\n  title = "T",\n  year  = 2001,\n  note  = {n}\n}\n@misc{b, title={B},\n % why\n year={2001}}\n')

    def test_tidy_writes_the_file_it_read(self):
        file = self.folder / "own.bib"
        file.write_bytes(b"@misc{a, title={T}, year={2001}, pages={1-2}}\r\n% end\r\n")
        self.assertEqual(self.run_cli("tidy", file, "--out", file), (0, ""))
        self.assertEqual(file.read_bytes(), b"@misc{a, title={T}, year={2001}, pages={1--2}}\r\n% end\r\n")
        for raw in (b"@misc{a, title={T}, year={2001}, pages={1-2}}\r\n% mixed\n\n\n", b"@misc{a, title={T}, year={2001}, pages={1-2}}", b"@misc{a, title={Fa\x8dade \xfc}, year={2001}, pages={1-2}}\n% M\xc3\xbcller \xfc\n", b"\xef\xbb\xbf@misc{a, title={T}, year={2001}, pages={1-2}}\n"):
            file.write_bytes(raw)
            file.chmod(0o640)
            link = self.folder / "link.bib"
            link.unlink(missing_ok=True)
            link.symlink_to(file)
            self.assertEqual(self.run_cli("tidy", link, "--out", link), (0, ""))
            self.assertEqual(file.read_bytes(), raw.replace(b"1-2", b"1--2"))
            self.assertEqual((file.stat().st_mode & 0o777, link.is_symlink(), sorted(part.name for part in self.folder.glob("*"))), (0o640, True, ["link.bib", "own.bib"]))
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                self.assertEqual(self.run_cli("tidy", file, "--sort", "key", "--out", file)[0], 1)
            self.assertEqual(len(list(self.folder.glob("*"))), 2)
            self.assertEqual(file.read_bytes(), raw.replace(b"1-2", b"1--2"))
        file.write_bytes(b"@misc{a, title={T}, year={2001}, pages={11\x9612}}\n")
        self.assertIn("pages={11--12}", self.run_cli("tidy", file)[1])
        file.write_bytes(b"@misc{x, title={T}, author={M\xfcller, A}, year={2001}}\n")
        self.assertEqual(self.run_cli("tidy", file, "--rekey", "--out", file)[0], 0)
        self.assertEqual(file.read_bytes(), b"@misc{muller2001t, title={T}, author={M\xfcller, A}, year={2001}}\n")
        file.write_text("no entry\n", encoding="utf-8")
        self.assertEqual(self.run_cli("tidy", file)[0], 1)
        self.assertIn("no BibTeX entry", self.err)

    def test_files_of_other_programs_are_read(self):
        bib = "@article{x, author={M\u00fcller, Hans}, title={Trust and reciprocity in small societies}, doi={10.1000/trust}, volume={99}}"
        ris = "TY  - JOUR\nAU  - M\u00fcller, Hans\nTI  - Trust and reciprocity in small societies\nDO  - 10.1000/trust\nVL  - 99\nSP  - 5\nER  - \n"
        with mock.patch.dict(REGISTRY, {"10.1000/trust": crossref("10.1000/trust", volume="5", page="5-9", author=[{"family": "M\u00fcller"}])}):
            for name, text, coding in (("a.bib", bib, "latin-1"), ("b.bib", bib, "utf-8-sig"), ("c.ris", ris, "utf-8"), ("d.ris", ris, "latin-1")):
                with self.subTest(name):
                    (self.folder / name).write_bytes(text.encode(coding))
                    self.assertEqual([row["differs"] for row in self.rows("check", self.folder / name, code=1)], ["volume: registry has 5"])
                    with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(text.encode(coding)))):
                        self.assertEqual([row["differs"] for row in self.rows("check", "-", code=1)], ["volume: registry has 5"])
        (self.folder / "jabref.bib").write_text("% Encoding: UTF-8\n" + bib, encoding="utf-8")
        self.assertEqual([row["title"] for row in self.rows("search", "--add", self.folder / "jabref.bib")], [TITLE])
        (self.folder / "found.csv").write_text("id,title,year\nW1,Trust games,2001\nW2,Other trust,2002\n", encoding="utf-8")
        for sign in ";\t":  # Excel in many countries
            (self.folder / "marks.csv").write_bytes(sign.join(("id", "mark", "reason")).encode() + b"\n" + sign.join(("W1", "include", "f\u00fcr")).encode("latin-1") + b"\n")
            self.assertEqual([row["id"] for row in self.rows("rank", self.folder / "found.csv", "--marks", self.folder / "marks.csv")], ["W2"])

    def test_what_is_no_reference_is_refused_before_any_request(self):
        (self.folder / "paper.pdf").write_bytes(b"%PDF-1.5\n\xff\x00")
        for item, told in (("nofile.bib", "nofile.bib"), ("my old list.bib", "my old list.bib"), ("hello", "hello"), (self.folder, "folder"), (self.folder / "paper.pdf", "paper.pdf")):
            with self.subTest(item):
                self.server.seen = []
                self.assertEqual(self.run_cli("check", item), (1, ""))
                self.assertIn(told, self.err)
                self.assertEqual(self.server.seen, [])

    def test_a_package_is_cited_with_the_year_of_its_version(self):
        package = crossref("10.32614/cran.package.trustr", "trustr: Games of Trust", type="dataset", issued={"date-parts": [[2008, 11, 6]]})
        entry = "@Manual{x, title={trustr: Games of Trust}, author={Joyce Berg}, year={%s}, url={https://CRAN.R-project.org/package=%s}}"
        line = "Berg J (%s). _trustr: Games of Trust_. R package version 1.0, <https://CRAN.R-project.org/package=%s>."
        with mock.patch.dict(REGISTRY, {package["DOI"]: package}):
            for form in (entry, line):
                for year, name, got in ((2023, "trustr", ("ok", "")), (2001, "trustr", ("differs", "year")), (2023, "archived", ("not found", ""))):
                    with self.subTest(form=form, year=year, name=name):
                        (self.folder / "r.bib").write_text(form % (year, name) + "\n", encoding="utf-8")
                        row, = self.rows("check", self.folder / "r.bib", code=int(got[0] != "ok"))
                        self.assertEqual((row["verdict"], row["differs"]), got)

    def test_tex_commands_are_not_words(self):
        for title, plain in ((r"{\em Trust} and \emph{reciprocity} in \textit{\textbf{small}} societies", TITLE), (r"Trust and {\textless}i{\textgreater}reciprocity{\textless}/i{\textgreater} in small societies", TITLE),
                             (r"Trust\textemdash{}the $\Lambda$CDM of C\v{z}ech~\& \"{o}ld \url{x.org} life", "Trust\u2014the $\\Lambda$CDM of Czech~& old x.org life")):
            self.assertEqual(papers.untagged(papers.bibtex(f"@article{{x, title={{{title}}}}}")[0]["title"]), plain)
        self.assertEqual(papers.bibtex(r"@article{x, author={{\sc M\"uller}, Hans and {\v S}imi\'{c}, A}}")[0]["author"], "Muller, Hans and Simic, A")
        (self.folder / "tex.bib").write_text(r"@article{x, title={\emph{Trust} and {\textless}b{\textgreater}reciprocity{\textless}/b{\textgreater} in small societies}, author={{\sc Berg}, J}}", encoding="utf-8")
        self.assertEqual(self.rows("check", self.folder / "tex.bib")[0]["verdict"], "ok")
        self.assertIn(TITLE, [one.get("filter", "").partition("display_name.search:")[2] for one in self.asked("openalex/works")])

        maths = r"$\mathcal{N}=4$ SYM"
        self.assertEqual(papers.key(papers.bibtex(f"@article{{x, title={{{maths}}}}}")[0]["title"]), papers.key(maths))
        self.assertFalse(papers.close("The C++ Programming Language", "The C Programming Language"))
        self.assertFalse(papers.holds("Stroustrup B. The C++ Programming Language. 1997.", "The C Programming Language"))

    def test_a_table_of_the_skill_is_checked_by_its_ids(self):
        (self.folder / "found.csv").write_text(f"id,title,year,authors,DOI\n10.1000/good,Invented words,2001,,10.1000/good\nA1,\"{TITLE}\",2019,Joyce Berg; +3,\n,\"{TITLE}\",2019,Joyce Berg,\n", encoding="utf-8")
        rows = self.rows("check", self.folder / "found.csv", code=1)
        self.assertEqual([(row["input"], row["differs"]) for row in rows], [("10.1000/good", "title, year"), ("A1", ""), (TITLE, "")])
        self.assertEqual({row["doi"] for row in rows}, {"10.1000/good"})

    def test_a_long_run_says_so(self):
        (self.folder / "many.txt").write_text("".join(f"Unknown {word}. Words about nothing that anyone wrote in {n}. 2019.\n" for n, word in enumerate("abcdefghijklmnopqrstu")), encoding="utf-8")
        self.rows("check", self.folder / "many.txt", code=1)
        self.assertRegex(self.err, "21 references .* saved")

    def test_a_repeated_identifier_gives_one_entry(self):
        self.assertEqual(self.run_cli("cite", "10.1000/good", "10.1000/good")[1].count("@article"), 1)
        self.server.works["W5"] = {**work(5, "The limits of trust", "x", type="report"), "doi": None}
        for style, count in (("bibtex", "@"), ("csl", '"title"')):
            with self.subTest(style):
                code, out = self.run_cli("cite", "W5", "https://openalex.org/W5", "10.1000/good", "https://doi.org/10.1000/GOOD", "--style", style)
                self.assertEqual((code, out.count(count)), (0, 2), out)
                self.assertIn("https://doi.org/10.1000/GOOD: same paper as 10.1000/good", self.err)

    def test_latex_accepts_every_field(self):
        record = crossref("10.1000/asco", volume="38", issue="15_suppl", page="e24_1-e24_9", author=[{"family": "Shepherd,", "given": " Massey H.", "suffix": ", Jr."}])
        with mock.patch.dict(REGISTRY, {"10.1000/asco": record}):
            text = self.run_cli("cite", "10.1000/asco")[1]
            for part in ("author={Shepherd, Jr., Massey H.}", r"number={15\_suppl}", r"pages={e24\_1--e24\_9}"):
                self.assertIn(part, text)
            self.assertIn("AU  - Shepherd, Massey H., Jr.\n", self.run_cli("cite", "10.1000/asco", "--style", "ris")[1])
            self.assertIn("IS  - 15_suppl\n", self.run_cli("cite", "10.1000/asco", "--style", "ris")[1])

    def test_a_citation_is_written_from_the_registry_record(self):
        full = crossref("10.1000/full", "Trust &amp; <i>R&amp;D</i>", subtitle=["100% more"], volume="5", issue="2", page="1-12", publisher="A & B", URL="https://doi.org/10.1000/full",
                        ISSN=["1234-5678", "8"], **{"container-title": ["Journal"]})
        full["author"] += [{"name": "The World Bank"}, {"family": "King", "given": "Al", "suffix": "Jr."}]
        with mock.patch.dict(REGISTRY, {"10.1000/full": full}):
            text = self.run_cli("cite", "10.1000/full")[1]
            for part in ("@article{berg2019trust,", "author={Berg, Joyce and {The World Bank} and King, Jr., Al}", r"title={Trust \& {R}\&{D}: 100\% more}", "journal={Journal}",
                         "volume={5}", "number={2}", "pages={1--12}", "year={2019}", r"publisher={A \& B}", "doi={10.1000/full}"):
                self.assertIn(part, text)
            text = self.run_cli("cite", "10.1000/full", "--style", "ris")[1]
            for part in ("TY  - JOUR\nAU  - Berg, Joyce\nAU  - The World Bank\nAU  - King, Al, Jr.\nTI  - Trust & R&D: 100% more\nT2  - Journal\n", "SP  - 1\nEP  - 12\n", "ER  - "):
                self.assertIn(part, text)
            record, = json.loads(self.run_cli("cite", "10.1000/full", "--style", "csl")[1])
        self.assertEqual((record["type"], record["title"], record["ISSN"]), ("article-journal", "Trust & R&D: 100% more", "1234-5678"))
        self.assertEqual(self.asked("doi"), [])

    def test_a_range_of_pages_in_every_style(self):
        for page in ("e1-e12", "e1\u2013e12", "e1 \u2014 e12", "e1--e12", "e1\u2212e12"):
            with self.subTest(page):
                self.assertEqual(papers.lean(crossref("10.1000/range", **{"article-number": page}))["article-number"], "e1-e12")
            with mock.patch.dict(REGISTRY, {"10.1000/range": crossref("10.1000/range", page=page, **{"container-title": ["J"]})}):
                for style, wanted in (("ris", "SP  - e1\nEP  - e12\n"), ("bibtex", "pages={e1--e12}"), ("apa", "J, e1\u2013e12."), ("csl", '"page": "e1-e12"')):
                    with self.subTest(page, style=style):
                        self.assertIn(wanted, self.run_cli("cite", "10.1000/range", "--style", style, "--fresh")[1])

    def test_capitals_survive_a_bibtex_style(self):
        for title, wanted in {
                "Protein structure prediction with AlphaFold": "Protein structure prediction with {AlphaFold}",
                "A Programmable Dual-RNA\u2013Guided DNA Endonuclease": "A Programmable Dual-{RNA}\u2013Guided {DNA} Endonuclease",
                "Who pays? Germany in the covid-19 crisis: Evidence from Alzheimer\u2019s patients":
                    "Who pays? {Germany} in the covid-19 crisis: Evidence from {Alzheimer\u2019s} patients",
                "The COVID-19 Pandemic and T-Cell Response": "The {COVID}-19 Pandemic and {T}-Cell Response",
                "Trust in R&D and #MeToo": r"Trust in {R}\&{D} and \#{MeToo}",
                r"$$\Lambda $$CDM and the $t$-Ratio of $ \eta$": r"{$\Lambda$}{CDM} and the {$t$}-Ratio of {$\eta$}",
                r"The \(B^0_s\) decay in \LaTeX": r"The {$B^0_s$} decay in {{\LaTeX}}",
                r"Decay of \textsuperscript{60}Cu at low energy": r"Decay of {{\textsuperscript{60}}}{Cu} at low energy",
                r"Search at $\sqrt{s}=$13 TeV for \textit{R&D}": r"Search at {$\sqrt{s}=$}13 {TeV} for {{\textit{R\&D}}}",
                r"Role of \textsuperscript{\textit{a}}Cu in vivo": r"Role of {{\textsuperscript{\textit{a}}}}{Cu} in vivo",
                r"THE $\beta$ FUNCTION": r"THE {$\beta$} FUNCTION", "The A$/US$ exchange rate": r"The {A}\$/{US}\$ exchange rate",
                "Dollars $$ Sense for $5 and $10": r"Dollars \$\$ Sense for \$5 and \$10",
                "Cooperation and Punishment: A Study": "Cooperation and Punishment: A Study", "ON THE DNA OF TRUST": "ON THE DNA OF TRUST"}.items():
            with self.subTest(title), mock.patch.dict(REGISTRY, {"10.1000/case": crossref("10.1000/case", title)}):
                self.assertIn(f"title={{{wanted}}}", self.run_cli("cite", "10.1000/case", "--fresh")[1])
                self.assertIn(f"TI  - {title}\n", self.run_cli("cite", "10.1000/case", "--style", "ris")[1])

    def test_a_citation_in_apa_7(self):
        def person(given, family, **more):
            return {"given": given, "family": family, **more}

        group, many = {"name": "Open Science Collaboration"}, [person(f"A{'-b' * (n == 1)}", f"Name{n}") for n in range(1, 22)]
        journal = {"container-title": ["Science"], "volume": "349", "issue": "6251"}
        for record, wanted in (
                ({"author": [group], "article-number": "aac4716", **journal}, "Open Science Collaboration. (2019). Trust? Science, 349(6251), Article aac4716."),
                ({"author": [person("Teck-Hua JM", "Ho"), person("Ludwig van", "Beethoven", suffix="Jr.")], "page": "1-12", **journal},
                 "Ho, T.-H. J. M., & Beethoven, L. van, Jr. (2019). Trust? Science, 349(6251), 1\u201312."),
                ({"author": many, "page": "e7", **journal}, ", ".join(["Name1, A.-B."] + [f"Name{n}, A." for n in range(2, 20)]) + ", \u2026 Name21, A. (2019). Trust? Science, 349(6251), Article e7."),
                ({"author": [], "editor": [person("Edward", "Harcourt")], "type": "book", "container-title": ["A series"], "publisher": "OUP"}, "Harcourt, E. (Ed.). (2019). Trust? OUP."),
                ({"author": [], "editor": [{"name": ""}], "type": "book", "publisher": "OUP"}, "Trust? (2019). OUP."),
                ({"editor": [person("Edward", "Harcourt"), person("Bo", "Li")], "type": "book-chapter", "container-title": ["A book"], "publisher": "OUP", "page": "3-20"},
                 "Berg, J. (2019). Trust? In E. Harcourt & B. Li (Eds.), A book (pp. 3\u201320). OUP."),
                ({"type": "book-chapter", "container-title": ["A book"], "page": "7-7"}, "Berg, J. (2019). Trust? In A book (p. 7)."),
                ({"author": [], "issued": {"date-parts": [[None]]}, **journal}, "Trust? (n.d.). Science, 349(6251)."),
                ({"author": [person("J.-P.", "Petit"), person("jie", "zhou"), {"name": ""}]}, "Petit, J.-P., & zhou, J. (2019). Trust?"),
                ({"type": "posted-content", "publisher": "OSF", "version": {"version": "v1"}}, "Berg, J. (2019). Trust? (Version 1). OSF."),
                ({"type": "dissertation", "publisher": "UNICAMP", "degree": ["Mestra em F\u00edsica"], "issued": {"date-parts": [[None]]}, "approved": {"date-parts": [[2016]]}},
                 "Berg, J. (2016). Trust? [Master's thesis]. UNICAMP."),
                ({"type": "dissertation", "degree": ["Doctorat \u00e8s Histoire", "PhD"]}, "Berg, J. (2019). Trust? [Doctoral dissertation]."),
                ({"type": "dissertation"}, "Berg, J. (2019). Trust? [Thesis]."),
                ({"type": "dataset", "publisher": "Zenodo", "version": "v1.2"}, "Berg, J. (2019). Trust? (Version 1.2) [Data set]. Zenodo.")):
            with self.subTest(wanted), mock.patch.dict(REGISTRY, {"10.1000/apa": {**crossref("10.1000/apa", "Trust?"), **record}}):
                self.assertEqual(self.run_cli("cite", "10.1000/apa", "--style", "apa", "--fresh")[1], wanted + " https://doi.org/10.1000/apa\n")
        self.assertEqual(self.asked("doi"), [])

    def test_the_last_page_of_a_record_from_jstor(self):
        real = Sources.on_s2
        for pages, got, told in (("488 - 500", "488--500", False), ("88-90", "488", True), (None, "488", True)):
            with mock.patch.dict(REGISTRY, {"10.2307/1": crossref("10.2307/1", page="488")}), mock.patch.object(
                    Sources, "on_s2", lambda handler, *_: handler.reply([{"journal": {"pages": pages}}]) if handler.body["ids"] == ["DOI:10.2307/1"] else real(handler, *_)):
                self.assertIn(f"pages={{{got}}}", self.run_cli("cite", "10.2307/1", "--fresh")[1])
            self.assertEqual("only the first page" in self.err, told, pages)
        with mock.patch.object(papers, "s2_batch", return_value=[{"journal": {"pages": "488-500"}}]):
            twice = [{"type": "article-journal", "DOI": "10.2307/1", "page": "488"} for _ in range(2)]
            papers.add_last_pages(openalex.Run(), twice)
        self.assertEqual([row["page"] for row in twice], ["488-500"] * 2)
        self.assertNotIn("first page", self.run_cli("cite", "10.1000/good")[1] + self.err)

    def test_a_note_in_place_of_a_reference(self):
        """`not found` names the nearest record, and nothing for an invented reference."""
        prospect = crossref("10.1000/prospect", "Prospect theory: an analysis of decisions", author=[{"family": "Kahneman"}, {"family": "Tversky"}], **{"is-referenced-by-count": 900})
        copy = {**prospect, "DOI": "10.1000/copy", "is-referenced-by-count": 1}
        self.server.lines = [copy, prospect, *[crossref(f"10.1000/{n}", "Something else") for n in range(4)], crossref("10.1000/sixth", "Research Synthesis, with more", author=[{"family": "Lindqvist"}])]
        row, = self.rows("check", self.file("n.txt", "Kahneman & Tversky, prospect theory\n"), code=1)
        self.assertEqual((row["verdict"], row["doi"], row["notices"]),
                         ("not found", "", "nearest, perhaps another work: Prospect theory: an analysis of decisions (Kahneman, 2019) 10.1000/prospect"))
        for line in ("Lindqvist (2019). Citation chasing doubles the yield of reviews. Research Synthesis, with more.", "Lindqvist & Tversky, prospect theory", "Kahneman, A. (2001). Citation chasing doubles the yield of reviews. Research Synthesis, 10(3), 1-19."):
            row, = self.rows("check", self.file("n.txt", line + "\n"), code=1)
            self.assertEqual((row["verdict"], row["notices"]), ("not found", ""))
        row, = self.rows("check", self.file("n.txt", "Kahneman, Prospect theory: an analysis of decisions\n"))
        self.assertEqual((row["verdict"], row["doi"]), ("ok", "10.1000/prospect"))  # of equal ones the most cited

    def test_a_silent_host_is_asked_once(self):
        """The same file under http and https, and other files there, would each wait as long again."""
        self.server.works["10.1000/a"] = work(1, TITLE, "10.1000/a", locations=[{"is_oa": True, "pdf_url": f"{scheme}://silent.example/{n}.pdf"} for scheme in ("https", "http") for n in (1, 2)]
                                              + [{"is_oa": True, "pdf_url": self.base + "/files/paper.pdf"}])
        real, asked = papers.opener.open, []

        def opened(request, timeout):
            if "silent" not in request.full_url:
                return real(request, timeout=timeout)
            asked.append(request.full_url)
            raise urllib.error.URLError(socket.timeout("timed out"))

        with mock.patch.object(papers.opener, "open", opened), mock.patch.object(papers, "pdf_lines", return_value=[TITLE, "Berg"]):
            row, = self.rows("read", "10.1000/a", "--folder", self.folder)
        self.assertEqual((row["status"], len(asked)), ("full text", 1))
        run = openalex.Run()
        run.silent.add(self.base.removeprefix("http://"))  # a slow file of arXiv does not stop its service
        self.assertTrue(papers.fetch(run, "arxiv_papers", "/html/1"))

    def test_old_dois_with_angle_brackets(self):
        for doi in ("10.1002/(sici)1096-987x(199803)19:4<377::aid-jcc1>3.0.co;2-p", "10.1002/x(199601)63:25+<s26::aid-jcb5>3.0.co;2-y",
                    "10.1175/1520-0493(1998)126<1234:abc>2.0.co;2", "10.1002/(sici)1099-1220(199905/06)5:3<>1.0.co;2-2",
                    "10.1002/(sici)1096-911x(199909)33:3<iii::aid-mpo1>3.3.co;2-l", "10.1130/0091-7613(1987)15<375b:caroco>2.0.co;2"):
            for raw in (doi, "https://doi.org/" + doi.replace("<", "%3C").replace(">", "%3E"), doi.upper() + "."):
                self.assertEqual(papers.identify(raw), {"doi": doi}, raw)
            with self.subTest(doi), mock.patch.dict(REGISTRY, {doi: crossref(doi)}):
                self.assertIn(f"doi={{{doi}}}", self.run_cli("cite", doi)[1])
                self.assertEqual(self.rows("check", doi)[0]["verdict"], "ok")
        for raw in ("<https://doi.org/10.1000/x>", "10.1000/x</a>", "<b>10.1000/x</b>: 5"):
            self.assertEqual(papers.identify(raw), {"doi": "10.1000/x"}, raw)

    def test_a_paper_without_a_doi_is_cited_from_openalex(self):
        self.server.works["W5"] = {**work(5, "The limits of trust", "x", type="report"), "doi": None, "biblio": {"first_page": "3", "last_page": "9"},
                                   "primary_location": {"landing_page_url": "https://example.org/p", "source": {"display_name": "A series"}}}
        code, out = self.run_cli("cite", "W5")
        self.assertEqual(code, 0, self.err)
        for part in ("@techreport{berg2019limits,", "author={Berg, Joyce}", "title={The limits of trust}", "howpublished={A series}", "url={https://example.org/p}", "pages={3--9}"):
            self.assertIn(part, out)
        self.assertIn("WARNING: W5 has no DOI", self.err)
        self.assertEqual(self.run_cli("cite", "W5", "--style", "apa")[1], "Berg, J. (2019). The limits of trust. A series. https://example.org/p\n")
        self.assertEqual(self.run_cli("cite", "W5", "--style", "ieee")[0], 1)
        self.assertIn("no citation for: W5", self.err)

    def test_identifiers(self):
        cases = {"https://doi.org/10.1016/S0140-6736(97)11096-0.": {"doi": "10.1016/s0140-6736(97)11096-0"},
                 "(doi:10.1234/abc)": {"doi": "10.1234/abc"}, "PMID: 123": {"pmid": "123"},
                 "https://pubmed.ncbi.nlm.nih.gov/123/": {"pmid": "123"}, "https://pubmed.ncbi.nlm.nih.gov/123/?from=x": {"pmid": "123"},
                 "https://www.ncbi.nlm.nih.gov/pubmed/123": {"pmid": "123"},
                 "https://arxiv.org/abs/1706.03762?context=cs": {"arxiv": "1706.03762", "doi": "10.48550/arxiv.1706.03762"},
                 "https://pmc.ncbi.nlm.nih.gov/articles/PMC55/": {"pmcid": "PMC55"},
                 "arXiv:1706.03762v5": {"arxiv": "1706.03762", "doi": "10.48550/arxiv.1706.03762"},
                 "10.48550/arXiv.1706.03762": {"arxiv": "1706.03762", "doi": "10.48550/arxiv.1706.03762"},
                 "https://www.biorxiv.org/content/10.1101/339747v2.full.pdf": {"doi": "10.1101/339747"},
                 "https://doi.org/10.1000/abc?utm_source=ref": {"doi": "10.1000/abc"},
                 "https://journal.example/view?doi=10.1000/abc&page=2": {"doi": "10.1000/abc"},
                 "w12": {"openalex": "W12"}, "2019": {}, "nonsense": {}}
        for raw, wanted in cases.items():
            with self.subTest(raw):
                self.assertEqual(papers.identify(raw), wanted)

    def test_waits_only_for_the_hosts_that_ask(self):
        run = openalex.Run(True)
        with mock.patch.object(papers.time, "sleep") as sleep, mock.patch.object(papers, "next_turn", {}):
            for service in ("arxiv", "arxiv"):
                papers.fetch(run, service)
            self.assertGreater(max(call.args[0] for call in sleep.call_args_list), 2)
            sleep.reset_mock()
            with mock.patch.dict(papers.GAPS, {self.base.partition("//")[2]: 9}):  # a gap can belong to the host of a link
                for _ in range(2):
                    papers.fetch(run, self.base + "/files/paper.pdf")
            self.assertGreater(max(call.args[0] for call in sleep.call_args_list), 8)

    def test_commands_that_run_together_share_the_limit(self):
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import openalex, papers\n"
                "papers.GAPS['s2'] = 0.3; papers.URLS['s2'] = sys.argv[2]\n"
                "for _ in range(2): papers.fetch(openalex.Run(True), 's2')")
        runs = [subprocess.Popen([sys.executable, "-c", code, str(SKILL / "scripts"), self.base + "/s2"]) for _ in range(3)]
        self.assertEqual([run.wait(30) for run in runs], [0, 0, 0])
        times = self.server.times
        self.assertEqual(len(times), 6)
        self.assertGreater(times[-1] - times[0], 1.2)  # five gaps of 0.3, less the time on the way

    def test_a_clock_set_back_does_not_stop_the_script(self):
        papers.turn("host", 5)
        with mock.patch.object(papers.time, "time", return_value=papers.time.time() - 3600):
            self.assertEqual(papers.turn("host", 5), 0)
            self.assertAlmostEqual(papers.turn("host", 5), 5)

    def test_keeps_the_limit_in_one_run_without_a_cache_folder(self):
        (self.folder / "academic-research").write_text("a file, not a folder")
        with mock.patch.object(papers, "next_turn", {}):
            self.assertEqual(papers.turn("host", 5), 0)
            self.assertGreater(papers.turn("host", 5), 4)

    def test_crossref_gets_one_request_at_a_time(self):
        most, now, lock = {}, [0], threading.Lock()

        def slow(request, timeout):
            with lock:
                now[0] += 1
                most[service] = max(most.get(service, 0), now[0])
            threading.Event().wait(0.03)
            with lock:
                now[0] -= 1
            answer = io.BytesIO(b"{}")
            answer.headers = {}
            return answer

        with mock.patch.object(papers.opener, "open", slow):
            for service in ("crossref", "openaire"):
                threads = [threading.Thread(target=papers.fetch, args=(openalex.Run(True), "doi" if service == "crossref" and n % 2 else service, f"/{n}"))
                           for n in range(4)]  # doi.org passes the question to Crossref
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
        self.assertEqual(most["crossref"], 1)
        self.assertGreater(most["openaire"], 1)

    # what became of a paper: its article, its replications, its data

    def check(self, *ids, code=0):
        return self.rows("check", *ids, code=code)

    def test_article_of_a_working_paper(self):
        article = crossref("10.1000/article")
        wrong = [crossref("10.2139/ssrn.1"), crossref("10.1000/old", issued={"date-parts": [[2016]]}), crossref("10.1000/x", type="report"),
                 crossref("10.1000/other", author=[{"family": "Li"}]), crossref("10.1000/long", TITLE + " of apes"),
                 crossref("10.1000/more", TITLE + ": evidence", author=[{"family": "Berg"}, {"family": "Li"}])]
        self.server.broken = {"/openalex/works": 400}  # then Crossref is asked
        self.server.namesakes = wrong
        self.assertEqual(self.check("10.3386/w1")[0]["published_version"], "")
        for one in (article, crossref("10.1000/article", TITLE + ": evidence from apes")):
            self.server.namesakes = [*wrong, one]
            row, = self.check("10.3386/w1", "--fresh")
            self.assertEqual(row["published_version"], "10.1000/article")
        self.assertIn("1 with an article", self.err)

    def test_article_and_working_paper_from_openalex(self):
        twin = places(TITLE, ("10.2139/ssrn.1", "repository"), ("10.1000/pulled", "journal"), ("10.1000/pulled", "repository"))
        self.server.titled = [places(TITLE, ("10.1000/data", "repository"), kind="dataset"), places(TITLE, ("10.1000/old", "journal"), year=2016),
                              places(TITLE, ("10.1000/other", "journal"), by=("Bo Li",)), places(TITLE, ("10.3386/w1", "repository")), twin]
        row, = self.check("10.3386/w1", code=1)
        self.assertEqual(row["published_version"], "10.1000/pulled")
        self.assertIn("published version: retraction", row["notices"])
        self.server.works["10.1000/good"] = work(1, TITLE, "10.1000/good")
        self.server.titled = self.server.titled[3:]
        row, = self.rows("read", "10.1000/good", "--folder", self.folder / "p")
        self.assertEqual(row["note"], "an earlier version: papers read 10.3386/w1")
        self.assertFalse([one for one in self.asked("crossref") if "query.title" in one])

    def test_an_article_has_no_article(self):
        self.check("10.1000/good")
        self.assertFalse([one for one in self.asked("crossref") if "query.title" in one])

    def test_replications(self):
        with mock.patch.object(papers, "PREFIXES", 1):
            row, other = self.check("10.1000/good", "10.3386/w1")
        self.assertEqual(row["replications"], "replication 2015 of a study in it: failed, 10.1000/again; reproduction of a study in it: robust, https://osf.io/x")
        self.assertEqual((row["verdict"], other["replications"]), ("ok", ""))
        self.assertEqual([len(one) for one in self.server.prefixes], [1, 1])
        self.assertTrue(all(re.fullmatch("[0-9a-f]{3}", one[0]) for one in self.server.prefixes))
        self.assertIn("1 replicated", self.err)

    def test_data_of_a_paper(self):
        people = [{"surname": "Berg"}]
        package = {"mainTitle": f"Replication Data for: {TITLE}", "authors": people, "pids": [{"scheme": "doi", "value": "10.7910/DVN/X"}]}
        self.server.packages = [{**package, "authors": [{"surname": "Li"}]}, {**package, "authors": None}, {**package, "mainTitle": "Trust and apes"}]
        self.assertEqual(self.check("10.1000/good")[0]["data"], "")
        self.server.packages += [{**package, "pids": [{"scheme": "doi", "value": "10.7910/DVN/X/FILE"}]}, package]
        self.assertEqual(self.check("10.1000/good", "--fresh")[0]["data"], "10.7910/dvn/x")
        self.server.packages[-2:] = [{**package, "pids": None, "instances": [{"urls": ["https://osf.io/y"]}]}]
        self.assertEqual(self.check("10.1000/good", "--fresh")[0]["data"], "https://osf.io/y")
        self.assertIn("1 with data or code", self.err)
        self.server.packages = [{**package, "pids": [{"scheme": "doi", "value": "10.1000/GOOD"}]}]
        self.assertEqual(self.check("10.1000/good", "--fresh")[0]["data"], "")  # a cited data set is not its own data

    def test_one_question_about_the_data_of_five_papers(self):
        titles = [f"{word} between strangers in a large city" for word in ("Trust", "Envy", "Promises", "Markets", "Harvests", "Gossip")]
        papers_in = {f"10.1000/d{n}": crossref(f"10.1000/d{n}", title) for n, title in enumerate(titles)}
        self.server.packages = [{"mainTitle": f"Data for: {title}", "authors": [{"surname": "Berg"}], "pids": [{"scheme": "doi", "value": f"10.7910/dvn/{n}"}]} for n, title in enumerate(titles)]
        with mock.patch.dict(REGISTRY, papers_in):
            wanted = [f"10.7910/dvn/{n}" for n in range(6)]
            self.assertEqual([row["data"] for row in self.rows("check", *papers_in)], wanted)
            self.assertEqual(sorted(one["mainTitle"].count(" OR ") for one in self.asked("openaire")), [0, 4])
            self.server.seen, self.server.many = [], 51  # more than one page: each title alone
            self.assertEqual([row["data"] for row in self.rows("check", *papers_in, "--fresh")], wanted)
            self.assertEqual(sorted(one["mainTitle"].count(" OR ") for one in self.asked("openaire")), [0] * 6 + [4])
            self.server.many, self.server.broken = 0, {"/openaire": [400]}  # one title breaks the query of its group
            self.assertEqual([row["data"] for row in self.rows("check", *list(papers_in)[:5], "--fresh")], wanted[:5])
            self.server.broken = {"/openaire": [403]}  # one group fails, the other keeps its answer
            self.assertIn(sum(bool(row["data"]) for row in self.rows("check", *papers_in, "--fresh")), (1, 5))
            self.assertIn("data and code not checked", self.err)

    def test_no_answer_about_replications_and_data_is_a_warning(self):
        self.server.broken = {"/flora": 400, "/openaire": 400}
        row, = self.check("10.1000/good")
        self.assertEqual((row["verdict"], row["replications"], row["data"]), ("ok", "", ""))
        self.assertIn("replications not checked", self.err)
        self.assertIn("data and code not checked", self.err)

    def test_a_changed_answer_about_replications_is_a_warning(self):
        with mock.patch.object(Sources, "on_flora", lambda self, rest, params: self.reply({"message": "moved"})):
            self.check("10.1000/good")
        self.assertIn("replications not checked", self.err)

    def test_working_paper_of_an_article_without_text(self):
        self.server.works["10.1000/good"] = work(1, TITLE, "10.1000/good")
        self.server.namesakes = [crossref("10.1000/twin"), crossref("10.2139/ssrn.1", issued={"date-parts": [[2021]]})]
        with mock.patch.object(papers, "titled", side_effect=papers.Fail("no budget")):  # then Crossref is asked
            row, = self.rows("read", "10.1000/good", "--folder", self.folder / "p")
        self.assertEqual((row["status"], row["note"]), ("nothing", "an earlier version, often free: https://doi.org/10.2139/ssrn.1"))
        self.assertFalse([path for path, *_ in self.server.seen if "ssrn" in path])

    def test_earlier_version_beside_a_copy_that_refuses_programs(self):
        self.server.works["10.1000/good"] = work(1, TITLE, "10.1000/good")
        self.server.titled = [places(TITLE, ("10.2139/ssrn.1", "repository")), places(TITLE, ("10.3386/w1", "repository"))]
        with mock.patch.object(papers, "full_text", lambda run, paper, *_: paper.update(by_hand="https://x.org/a.pdf") or (None, [])):
            row, = self.rows("read", "10.1000/good", "--folder", self.folder / "p")
        self.assertEqual(row["note"], "no program can read an open copy, open it by hand: https://x.org/a.pdf; an earlier version: papers read 10.3386/w1")

    def test_no_question_about_a_paper_with_text(self):
        self.server.works["10.1000/good"] = work(1, TITLE, "10.1000/good", ids={"pmcid": "PMC5"})
        self.rows("read", "10.1000/good", "--folder", self.folder / "p")
        self.assertFalse([one for one in self.asked("crossref") if "query.title" in one])


class SkillTest(unittest.TestCase):
    """The texts of the skill, which strangers install."""

    texts = {file.relative_to(SKILL): file.read_text(encoding="utf-8") for file in SKILL.rglob("*")
             if file.suffix in (".md", ".py") or file.name == "LICENSE"}

    def commands(self):
        for name, text in self.texts.items():
            for block in re.findall(r"```bash\n(.*?)```", text, re.S):
                for line in block.replace("\\\n", " ").splitlines():
                    if line.startswith("papers "):
                        yield name, shlex.split(line.partition(" < ")[0], comments=True)[1:]

    def test_licence_is_recognised(self):
        """GitHub skips lines that start with "Copyright"; any other added line makes the licence "Other"."""
        head = self.texts[Path("LICENSE")].partition("Permission is hereby granted")[0].split("\n")
        self.assertEqual(head[0], "MIT License")
        self.assertEqual([line for line in head[1:] if line and not line.startswith("Copyright (c) ")], [])
        self.assertIn("K-Dense Inc.", "".join(head))

    def test_documented_commands_parse(self):
        commands = list(self.commands())
        self.assertGreater(len(commands), 8)
        for name, argv in commands:
            with self.subTest(argv, file=name):
                papers.arguments(argv)

    def test_links_resolve(self):
        for name, text in self.texts.items():
            for link in re.findall(r"\]\((?!https?://)([^)#]+)\)", text) if name.suffix == ".md" else ():
                if not re.fullmatch(r"(?:[IWASTFP]\d+|ID)", link):  # OQL writes entities as links
                    self.assertTrue((SKILL / name.parent / link).exists(), f"{name}: {link}")

    def test_nothing_personal(self):
        for name, text in self.texts.items():
            self.assertIsNone(re.search(r"/(?:home|Users)/\w+|sci-?hub\.", text), name)

    def test_both_manifests_agree(self):
        files = [SKILL.parents[1] / folder / "plugin.json" for folder in ("", ".claude-plugin")]
        if not all(file.is_file() for file in files):
            self.skipTest("the skill is installed without its plugin")
        one, two = (json.loads(file.read_text(encoding="utf-8")) for file in files)
        self.assertEqual((one["name"], one["version"]), (two["name"], two["version"]))

    def test_size(self):
        self.assertLess(len(self.texts[Path("SKILL.md")].encode()), 9_500)


@unittest.skipUnless(os.environ.get("PAPERS_LIVE"), "set PAPERS_LIVE=1")
class LiveTest(unittest.TestCase):
    def test_every_source_answers(self):
        with tempfile.TemporaryDirectory() as folder:
            for argv in ([["search", '"social skills" AND school', "--limit", "2", "--sources", name] for name in papers.SOURCES
                          if name not in ("openalex", "nep", "meaning") and (name not in papers.KEYS or papers.secret(name))]
                         + [["search", "--sources", own.partition("=")[0], "--own", own, "--limit", "2"] for own in ("nep=exp", "meaning=does paying donors reduce blood donation?")]
                         + [["read", "PMC5815332", "arXiv:1706.03762", "10.1101/339747", "--folder", folder],
                            ["network", "10.7717/peerj.4375", "10.1371/journal.pone.0011273", "--show", "citing", "--since", "2024", "--limit", "5"],
                            ["path", "10.7717/peerj.4375", "10.1371/journal.pone.0011273"],
                            ["cite", "10.7717/peerj.4375"], ["check", "10.7717/peerj.4375"]]):
                out, err = io.StringIO(), io.StringIO()
                with self.subTest(argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(papers.main([*argv, "--fresh"]), 0, err.getvalue())
                    self.assertGreater(len(out.getvalue()), 100)
                    self.assertNotIn("NOT SEARCHED", err.getvalue())


if __name__ == "__main__":
    unittest.main()
