#!/usr/bin/env python3
"""Query OpenAlex: compact rows on stdout, count, cost, query and warnings on stderr.

  openalex.py list authors --search "Jennifer Doudna" --limit 5
  openalex.py list works --search '"trust game"' --filter publication_year:2020-2024 --limit 500 --out t.csv
  openalex.py get 10.7717/peerj.4375 pmid:29456894
  openalex.py snowball W2741809807 10.7717/peerj.4375 --about "effects of open access on citations"
  openalex.py oql "get the count and mean FWCI of works about kelp by year since 2015"

OPENALEX_API_KEY gives $1 of free usage a day; without it the network shares $0.10. It is read from the
environment, else from ~/.config/environment.d/openalex.conf.
"""

import argparse
import collections
import csv
import datetime
import difflib
import errno
import gzip
import hashlib
import http.client
import io
import itertools
import json
import math
import os
import random
import re
import shlex
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path

API = "https://api.openalex.org"
PAGE = 100  # the documented maximum for lists
ALONE = 300  # works that are asked one by one, for free, when the budget of the day is used up
GROUPS = 200  # the maximum for one page of groups
DEEP = 10_000  # page= and sample= both stop here
TRIES = 6
MAX_WAIT = 60
KEEP = 24 * 3600  # seconds a saved answer stays valid
ABSTRACT = 6_000  # characters printed; a few sources file a whole chapter as the abstract
LONGEST = 100_000  # characters in a file: many programs refuse a CSV field above 131,072
CITERS = 100  # citing works read per snowball seed
CANDIDATES = 2_000  # ranked snowball candidates looked up at most
SENTENCE = 1500  # characters that a search by meaning takes

WORK_FIELDS = (
    "id,doi,display_name,publication_year,type,cited_by_count,fwci,is_retracted,"
    "open_access,primary_location,primary_topic,authorships"
)
TEXT_FIELDS = "id,display_name,abstract_inverted_index"
PREFIXES = {"doi": "works", "pmid": "works", "pmcid": "works", "arxiv": "works", "mag": "works",
            "orcid": "authors", "ror": "institutions", "issn": "sources"}
LETTERS = {"W": "works", "A": "authors", "I": "institutions", "S": "sources", "T": "topics",
           "P": "publishers", "F": "funders", "G": "awards"}
SICI = r"\d\.\d\.[A-Za-z]{2};"  # follows the brackets in a DOI from before about 2002: <377::AID-JCC1>3.0.CO;2-P
DOI = rf"10\.\d{{4,9}}/[^\s\"<>{{}}]+(?:<[^\s\"<>{{}}]*>{SICI}[^\s\"<>{{}}]+)?"
BIORXIV = ("10.1101/", "10.64898/")  # the DOIs of bioRxiv and medRxiv
ARXIV = r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})"
CRAN = "10.32614/cran.package."  # packages that CRAN has archived have no DOI


class Fail(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code

    def spent(self):
        """Is the budget of the day used up? Lookups of single works stay free."""
        return self.code == 429 and "OpenAlex budget" in str(self)


class Run:
    """What the summary on stderr reports."""

    def __init__(self, fresh=False):
        self.fresh, self.reused = fresh, 0
        self.costs, self.left, self.total, self.oql, self.rows, self.grouped = [], None, None, None, 0, False
        self.unknown = set()  # identifiers that OpenAlex does not have: such an answer is not saved
        self.titles = {}  # answers that papers.py asked for ahead
        self.silent = set()  # hosts of links that let a request time out
        self.warnings = {}  # a dict keeps the order and drops repeats

    def warn(self, text):
        self.warnings[text] = True

    def note(self, page):
        meta = page.get("meta") or {}
        if self.total is None:
            self.total = meta.get("count")
            self.oql = self.oql or (meta.get("x_query") or {}).get("oql")

    def report(self):
        of = "" if self.total is None else f" from {self.total:,} records" if self.grouped else f" of {self.total:,}"
        left = "" if self.left is None else f", ${self.left:.4f} left today"
        saved = f", {self.reused:,} saved answers used" if self.reused else ""
        if self.rows is not None:
            print(f"# {self.rows:,} rows{of} | cost ${math.fsum(self.costs):.4f}{left}{saved}", file=sys.stderr)
        if self.oql:
            print(f"# query: {' '.join(self.oql.split())}", file=sys.stderr)
        for text in self.warnings:
            print(f"# WARNING: {text}", file=sys.stderr)


def api_key(name="OPENALEX_API_KEY", file="openalex.conf"):
    """From the environment, else from the file that sets it at the next login."""
    if key := os.environ.get(name, "").strip():
        return key
    folder = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    with suppress(OSError):
        text = (folder / "environment.d" / file).read_text(encoding="utf-8")
        if line := re.search(rf"^{name}=(.*)$", text, re.M):
            return line[1].strip().strip("\"'")
    return ""


def chunks(values, size):
    return [values[start:start + size] for start in range(0, len(values), size)]


def pool():
    return ThreadPoolExecutor(8 if api_key() else 4)  # without a key, 8 run into the per-second limit


def explain(raw):
    """Read the server's error body: (message, reason)."""
    try:
        body = json.loads(raw)
        errors = (body.get("validation") or {}).get("errors") or []
        message = "; ".join(filter(None, (e.get("message") for e in errors))) or str(body.get("message") or body)
    except (ValueError, AttributeError, TypeError):  # no JSON, or not in the usual form
        return raw.decode("utf-8", "replace")[:300], ""
    known = re.match(r"(\S+) is not a valid field\. Valid fields are [^:]*: (.*)", message, re.S)
    if known:  # the server lists over 200 names
        fields = re.split(r",\s*", known[2].rstrip(". \n"))
        near = difflib.get_close_matches(known[1], fields, 8, 0.4)
        message = f"{known[1]} is not a valid field. Closest: {', '.join(near) or 'none'}"
    return message[:1500], body.get("reason") or body.get("error") or ""


def cache_folder():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "academic-research"


def saved_answer(file):
    with suppress(OSError, EOFError, zlib.error):  # a damaged file counts as none
        if time.time() - file.stat().st_mtime < KEEP:
            return gzip.decompress(file.read_bytes())
    return None


@contextmanager
def whole_file(file, binary=False):
    """A stream that takes the place of the file at the end: a failure, Ctrl-C, another run or a full disk never leaves half a file."""
    how = {} if binary else {"encoding": "utf-8", "errors": "replace", "newline": ""}  # an answer can hold half of a character
    file, mode = Path(file), "wb" if binary else "w"
    if file.exists() and not file.is_file():  # a device or a pipe
        with open(file, mode, **how) as stream:
            yield stream
        return
    if file.exists() and not os.access(file.resolve().parent, os.W_OK):  # no second file there: the old text stays until the new one is complete
        with open(file, mode.replace("w", "a"), **how) as stream:
            yield (text := io.BytesIO() if binary else io.StringIO(newline=""))
            stream.truncate(0)
            stream.write(text.getvalue())
        return
    file = file.resolve()  # a link stays a link
    part = file.with_name(f"{file.name}.{random.getrandbits(48):x}.part")
    try:
        with open(part, mode, **how) as stream:
            yield stream
        if file.exists():
            shutil.copymode(file, part)
        os.replace(part, file)
    finally:
        part.unlink(missing_ok=True)


@contextmanager
def guarded():
    """An answer in a form that nobody foresaw is a Fail: it costs one item, not the command."""
    try:
        yield
    except (Fail, OSError):
        raise
    except Exception as error:
        raise Fail(f"unexpected answer, {type(error).__name__}: {error}") from error


def check_targets(args):
    """A wrong file name is told before the requests, not after them."""
    for file in filter(None, (args.out, getattr(args, "log", None))):
        place = Path(file)
        problem = errno.EISDIR if place.is_dir() else errno.ENOENT if not place.parent.is_dir() else errno.EACCES
        added = file != args.out and place.exists()  # to a log; else a new file takes the place of the old one
        if problem != errno.EACCES or not (os.access(place, os.W_OK) or not added and os.access(place.resolve().parent, os.W_OK)):
            raise OSError(problem, os.strerror(problem), file)


def save_answer(file, raw):
    """Best effort: a folder that cannot be written costs only the saving."""
    with suppress(OSError):
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with whole_file(file, binary=True) as stream:
            stream.write(gzip.compress(raw, 1))


def drop_old_answers():
    with suppress(OSError):
        for file in cache_folder().iterdir():
            if time.time() - file.stat().st_mtime >= KEEP:
                file.unlink()


def call(run, path, params=None, body=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    file = cache_folder() / hashlib.sha256(json.dumps([url, body]).encode()).hexdigest()
    if not run.fresh and (raw := saved_answer(file)):
        run.reused += 1
        return json.loads(raw)
    headers = {"Accept-Encoding": "gzip", "User-Agent": "academic-research-skill"}
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    for attempt in range(TRIES):
        wait = 2**attempt * random.uniform(0.5, 1)
        try:
            request = urllib.request.Request(url, data=data, headers=headers)
            if key := api_key():
                request.add_unredirected_header("Authorization", "Bearer " + key)  # a redirect to another host must not carry it
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                answer = json.loads(raw)
                cost = float(response.headers.get("X-RateLimit-Cost-USD") or 0)
                left = float(response.headers.get("X-RateLimit-Remaining-USD") or math.inf)
                run.costs.append(cost)
                if left < math.inf:
                    run.left = min(left, math.inf if run.left is None else run.left)
                if (answer.get("meta") or {}).get("timed_out"):
                    run.warn("the search ran out of time: count and rows are incomplete; narrow the query")
                else:
                    save_answer(file, raw)
                if "meta" in answer:  # for afford(); a saved answer has no current budget
                    answer["meta"]["budget"] = cost, left, float(response.headers.get("X-RateLimit-Reset") or 0)
                return answer
        except urllib.error.HTTPError as error:
            raw = error.read()
            if error.headers.get("Content-Encoding") == "gzip":
                with suppress(OSError, EOFError, zlib.error):
                    raw = gzip.decompress(raw)
            message, reason = explain(raw)
            spent = reason in ("daily_budget", "insufficient_credits", "not_enough_credits")
            if spent:  # the message of the server names prices and a shop
                resets = re.search(r"Resets at [^.]*", message)
                message = f"too little of the OpenAlex budget of the day is left. {resets[0] if resets else message}"
            retry = error.code == 429 and not spent or error.code >= 500 and reason != "query_timeout"
            problem = Fail(f"HTTP {error.code}: {message}", error.code)
            after = error.headers.get("Retry-After") or ""  # seconds, or a date
            asked = int(after) if after.isdigit() else 0
            if not retry or asked > MAX_WAIT:
                raise problem from None
            wait = max(wait, asked)
        except (OSError, EOFError, zlib.error, http.client.HTTPException, ValueError) as error:
            problem = Fail(f"no usable answer from OpenAlex: {error}")
        if attempt < TRIES - 1:
            time.sleep(wait)
    raise problem


def by_cursor(fetch, size):
    cursor = "*"
    while cursor:
        page = fetch(per_page=size, cursor=cursor)
        if not (page.get("results") or page.get("group_by")):
            return
        yield page
        cursor = page["meta"].get("next_cursor")


def afford(first, pages):
    """Stop before a list that today's budget cannot finish."""
    cost, left, reset = first["meta"].get("budget", (0, math.inf, 0))
    if first["meta"].get("reranked"):
        cost /= 2  # only the first page pays for the new order
    if pages * cost > left:
        raise Fail(f"the list needs about ${pages * cost:.4f} more, ${left:.4f} is left; it refills in "
                   f"{reset / 3600:.1f} h. Use a smaller --limit, a filter in place of a search, or a free API key")


def by_part(workers, parts, size):
    """Numbered pages of each (fetch, count) part, side by side; parts too large for them by cursor."""
    jobs = ((fetch, n) for fetch, count in parts if count <= DEEP for n in range(1, math.ceil(count / size) + 1))
    while batch := list(itertools.islice(jobs, 50)):  # bounds the pages held in memory
        yield from workers.map(lambda job: job[0](per_page=size, page=job[1]), batch)
    for fetch, count in parts:
        if count > DEEP:
            yield from by_cursor(fetch, size)


def walk(run, fetch, limit, size=PAGE, split=None):
    """Yield up to `limit` records, each id once. `split` gives the parts of a whole set, in any order."""
    size = min(size, limit)
    first = fetch(per_page=size, page=1)
    run.note(first)
    want = min(limit, first["meta"]["count"])
    if want > DEEP and not api_key():
        run.warn(f"stopped at {DEEP:,} of {want:,}: going deeper needs OPENALEX_API_KEY")
        want = DEEP
    afford(first, math.ceil(want / size) - (want <= DEEP))  # the cursor starts again at page 1
    with pool() as workers:
        parts = split(want) if split and DEEP < want == first["meta"]["count"] else []
        if parts:
            pages = by_part(workers, parts, size)
        elif want > DEEP:
            pages = by_cursor(fetch, size)
        else:
            rest = range(2, math.ceil(want / size) + 1)
            pages = itertools.chain([first], workers.map(lambda n: fetch(per_page=size, page=n), rest))
        seen = set()
        for page in pages:
            for record in page["results"]:
                if len(seen) < want and record["id"] not in seen:
                    seen.add(record["id"])
                    yield record
            if len(seen) >= want:
                return
    run.warn(f"{want - len(seen):,} of {want:,} records missing: results moved between pages; "
             "sort on a stored field such as publication_date:desc")


def draw(run, fetch, size, seed):
    """Random sample; above the API's cap, further seeds fill it up."""
    seen = set()
    while len(seen) < size:
        before, ask = len(seen), min(size - len(seen), DEEP)
        part = Run()
        for record in walk(part, lambda **p: fetch(sample=ask, seed=seed, **p), ask):
            if record["id"] not in seen:
                seen.add(record["id"])
                yield record
        run.oql = run.oql or part.oql
        run.warnings.update(part.warnings)
        if part.total < ask or len(seen) == before:
            why = "no more records match" if part.total < ask else "a further draw gave only repeats"
            run.warn(f"sample has {len(seen):,} of the {size:,} records asked for: {why}")
            return
        seed += 1


def flatten(groups, outer=()):
    for group in groups:
        path = (*outer, (group.get("key_display_name") or group.get("key"), short(group.get("key"))))
        if group.get("groups"):
            yield from flatten(group["groups"], path)
            continue
        row = {}
        for level, (label, key) in enumerate(path, 1):
            suffix = level if len(path) > 1 else ""
            row[f"group{suffix}"] = label
            if key != str(label):
                row[f"id{suffix}"] = key
        yield {**row, **{k: v for k, v in group.items() if k not in ("key", "key_display_name", "groups")}}


def table(run, page, size):
    run.note(page)
    run.grouped = True
    groups = page.get("group_by") or []
    full = len(groups) >= size or any(len(g.get("groups") or ()) >= size for g in groups)
    if page["meta"].get("more_groups") or full:
        run.warn(f"groups are cut at {size}: the rest is missing; narrow the query")
    if not groups and (page.get("summary") or {}).get("all"):
        groups = [page["summary"]["all"]]
    return list(flatten(groups))


def short(value):
    return re.sub(r"^https://(openalex\.org/(?:[a-z-]+/)?|doi\.org/)", "", str(value or ""))


def name(record, *path):
    for key in path:
        record = (record or {}).get(key)
    return (record or {}).get("display_name")


def abstract(index):
    words = sorted((at, word) for word, places in (index or {}).items() for at in places)
    text = " ".join(word for _, word in words)
    return "" if re.search(r"Published in volume \d+, issue \d[^.]*\.?$", text) else text  # a note of the AEA journals


def compact_work(work, with_abstract=False):
    people = [name(a, "author") or a.get("raw_author_name") or "?" for a in work.get("authorships") or []]
    access = work.get("open_access") or {}
    row = {
        "id": short(work["id"]),
        "title": work.get("display_name"),
        "year": work.get("publication_year"),
        "authors": "; ".join(people[:5]) + (f"; +{len(people) - 5}" if len(people) > 5 else ""),
        "source": name(work, "primary_location", "source"),
        "type": work.get("type"),
        "cited_by_count": work.get("cited_by_count"),
        "fwci": work.get("fwci"),
        "topic": name(work, "primary_topic"),
        "doi": short(work.get("doi")),
        "oa_status": access.get("oa_status"),
        "oa_url": access.get("oa_url"),
        "is_retracted": work.get("is_retracted"),
    }
    if with_abstract:
        row["abstract"] = abstract(work.get("abstract_inverted_index"))
    return row


def compact_entity(record):
    places = [i.get("display_name") for i in record.get("last_known_institutions") or []]
    topics = [t.get("display_name") for t in (record.get("topics") or [])[:2]]
    hint = [*places, record.get("host_organization_name"), record.get("type"), record.get("country_code"),
            name(record, "subfield"), name(record, "field"), *topics]
    return {
        "id": short(record["id"]),
        "name": record.get("display_name"),
        "hint": "; ".join(str(h) for h in hint if h),
        "works_count": record.get("works_count"),
        "cited_by_count": record.get("cited_by_count"),
        "h_index": (record.get("summary_stats") or {}).get("h_index"),
        "external_id": record.get("orcid") or record.get("ror") or record.get("issn_l"),
    }


def view(args, is_work):
    """The select= value to send, and the function that shapes a record."""
    if args.select:
        return None if args.select == "all" else args.select, dict
    if is_work:
        fields = WORK_FIELDS + (",abstract_inverted_index" if args.abstract else "")
        return fields, lambda record: compact_work(record, args.abstract)
    return None, compact_entity


def write(run, args, rows):
    if isinstance(rows, list):
        fields = list(dict.fromkeys(key for row in rows for key in row))
    else:
        rows = iter(rows)
        first = next(rows, None)  # a refused query fails here, before --out is overwritten
        fields = list(first or ())
        rows = itertools.chain([first] if first else [], rows)
    if args.columns and fields:
        wanted = args.columns.split(",")
        if unknown := [column for column in wanted if column not in fields]:
            raise Fail(f"no column {', '.join(unknown)}; there are: {', '.join(fields)}")
        fields = wanted
        rows = ({column: row.get(column) for column in wanted} for row in rows)
    count = 0
    with whole_file(args.out) if args.out else nullcontext(sys.stdout) as stream:
        if args.select or (args.out or "").endswith(".jsonl"):
            put = lambda row: stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        else:
            writer = csv.DictWriter(stream, fields, lineterminator="\n")
            if fields:
                writer.writeheader()
            put = writer.writerow
        for row in rows:
            most = LONGEST if args.out else ABSTRACT
            if len(text := row.get("abstract") or "") > most:
                row = {**row, "abstract": f"{text[:most]} [{len(text) - most:,} more characters{'' if args.out else ', --out FILE keeps more'}]"}
            put(row)
            count += 1
            run.rows += not args.out
    run.rows += count if args.out else 0  # after a failure the file holds none of them


def bare_doi(text):
    text = text or ""
    if text.startswith("http"):
        text = re.sub("%2f", "/", text, flags=re.I)
        text = re.sub(r"(10\.\d{4,9}/[^\s?#&]*)(?<!;2-)[?#&]\S*", r"\1", text)  # what follows the DOI in an address; an old one can end in ;2-#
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


def identify(raw):
    """{kind: value} for one identifier or address; empty when it is none."""
    text = raw.strip()
    if doi := bare_doi(text):
        paper = re.fullmatch(rf"10\.48550/arxiv\.({ARXIV})(v\d+)?", doi, re.I)
        return {"doi": f"10.48550/arxiv.{paper[1]}", "arxiv": paper[1]} if paper else {"doi": doi}
    if found := re.fullmatch(rf"(?:https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)?({ARXIV})(v\d+)?(?:\.pdf)?/?(?:[?#]\S*)?",
                             text, re.I):
        return {"arxiv": found[1], "doi": f"10.48550/arxiv.{found[1].lower()}"}
    if found := re.search(r"\bPMC\d+", text, re.I):
        return {"pmcid": found[0].upper()}
    if found := re.fullmatch(r"(?:pmid:\s*|https?://(?:pubmed\.ncbi\.nlm\.nih\.gov|(?:www\.)?ncbi\.nlm\.nih\.gov/pubmed)/)(\d+)/?(?:[?#]\S*)?", text, re.I):
        return {"pmid": found[1]}
    if found := re.fullmatch(r"(?:https?://(?:api\.)?openalex\.org/(?:works/)?)?(W\d+)", text, re.I):
        return {"openalex": found[1].upper()}
    if found := re.search(r"https?://cran\.r-project\.org/(?:package=|web/packages/)([a-z][a-z0-9.]*[a-z0-9])", text, re.I):
        return {"doi": CRAN + found[1].lower()}
    return {}


def locate(raw):
    """Map any identifier to (entity, API id)."""
    ids = identify(raw)
    if kind := next((kind for kind in ("doi", "pmid", "pmcid") if kind in ids), None):
        return "works", f"{kind}:{ids[kind]}"
    text = re.sub(r"^(?:https?://)?(?:api\.)?openalex\.org/(?:[a-z-]+/)?", "", raw.strip())
    text = re.sub(r"^https?://(orcid|ror)\.org/", r"\1:", text)
    if re.fullmatch(r"(\d{4}-){3}\d{3}[\dXx]", text):
        text = "orcid:" + text
    elif re.fullmatch(r"\d{4}-\d{3}[\dXx]", text):
        text = "issn:" + text
    prefix = text.partition(":")[0].lower()
    if prefix in PREFIXES:
        return PREFIXES[prefix], prefix + text[len(prefix):]
    if re.fullmatch(r"[A-Za-z]\d+", text) and text[0].upper() in LETTERS:
        return LETTERS[text[0].upper()], text.upper()
    raise Fail(f"unknown identifier: {raw}")


def given_ids(args):
    """The identifiers of the command or of stdin, each once. They replace the `-`, because stdin can be read only once."""
    args.ids = list(dict.fromkeys(sys.stdin.read().split() if args.ids == ["-"] else args.ids))
    return args.ids


def read_ids(args):
    wanted = {i: locate(i) for i in given_ids(args)}
    entities = {entity for entity, _ in wanted.values()}
    if len(entities) != 1:
        raise Fail(f"give IDs of one entity type per call, got: {', '.join(sorted(entities)) or 'none'}")
    return entities.pop(), {given: key for given, (_, key) in wanted.items()}


def single(run, entity, name, extra):
    """The record of one identifier, for free, or None."""
    if (entity, name) in run.unknown:
        return None
    try:
        return call(run, f"/{entity}/{urllib.parse.quote(name, safe=':/')}", extra)
    except Fail as problem:
        if problem.code == 404:
            run.unknown.add((entity, name))
        elif problem.code != 400 or "not a valid field" in str(problem):  # of --select; else the identifier is malformed
            raise


def known_works(run, wanted, select, problems=None):
    """The records of {"openalex", "doi" or "pmid": identifiers}, in any order; what OpenAlex does not know is left out.

    A request for 100 works has a price, one for a single work has none. Asked alone are: a few works without budget,
    a batch that one malformed identifier refused, and identifiers with a sign of the filter language.
    A failure ends it, or goes to the list `problems` when the caller can use a part.
    """
    few, extra, refusals = sum(map(len, wanted.values())) <= ALONE, {"select": select} if select else {}, []

    def failed(problem):
        if problems is None:
            raise problem
        problems.append(problem)

    def look(job):
        kind, batch = job
        found, left = [], [value for value in batch if re.search(r"[,|+]", value)]
        try:
            if plain := [value for value in batch if value not in left]:
                found = call(run, "/works", {"filter": f"{kind}:{'|'.join(plain)}", "per_page": PAGE, **extra})["results"]
        except Fail as problem:
            if problem.code == 400:
                refusals.append(problem)
            if problem.code == 400 or problem.spent() and few:
                left = batch
            else:
                failed(problem)
        return found, [value if kind == "openalex" else f"{kind}:{value}" for value in left]

    def alone(name):
        try:
            return single(run, "works", name, extra)
        except Fail as problem:
            failed(problem)

    with pool() as workers:
        parts = list(workers.map(look, [(kind, batch) for kind, values in wanted.items() for batch in chunks(values, PAGE)]))
        works = [work for found, _ in parts for work in found]
        works += filter(None, workers.map(alone, [name for _, left in parts for name in left]))
    if refusals and not works and not any(("works", name) in run.unknown for _, left in parts for name in left):  # the question is refused, not one identifier
        failed(refusals[0])
    return works


def resolve(run, entity, wanted, select):
    """Yield (given ID, record or None) in the order given."""
    if select and entity == "works":  # id and doi match the answers to the input
        select = ",".join(dict.fromkeys(["id", "doi", *select.split(",")]))
    found, many = {}, entity == "works" and len(wanted) > 1  # one alone is free
    batches = {"openalex": [key for key in wanted.values() if many and key.startswith("W")],
               "doi": [key[4:] for key in wanted.values() if many and key.startswith("doi:")]}
    for record in known_works(run, batches, select):
        found[short(record["id"])] = found["doi:" + short(record.get("doi")).lower()] = record

    def lookup(key):
        return found.get(key if key.startswith("W") else key.lower()) or single(run, entity, key, {"select": select} if select else {})

    with pool() as workers:
        yield from zip(wanted, workers.map(lookup, wanted.values()))


def get(run, args):
    entity, wanted = read_ids(args)
    select, shape = view(args, entity == "works")
    missing = []

    def rows():
        for given, record in resolve(run, entity, wanted, select):
            if record is None:
                missing.append(given)
            else:
                yield {"input": given, **shape(record)}
        if len(missing) == len(wanted):  # before `write` opens the file
            raise Fail(f"not in OpenAlex: {' '.join(missing)}")

    write(run, args, rows())
    if missing:
        raise Fail(f"not in OpenAlex: {' '.join(missing)}")


def cocited(lists, seeds):
    """Score works by the company they keep: {id: (score, lists that hold it)}.

    Each reference list, with the work that owns it, adds k^2/n to its members: k seeds among n works.
    That is the squared cosine between the list and the seed set, up to a constant, so long lists count less.
    """
    scores, links = collections.Counter(), collections.Counter()
    for members in lists:
        weight = len(members & seeds) ** 2 / len(members)
        for work in members - seeds:
            scores[work] += weight
            links[work] += 1
    return {work: (score, links[work]) for work, score in scores.items() if score}


def similar(texts, seeds, about, against=()):
    """Cosine of each text with the sum of the seed texts and the topic sentence, on TF-IDF weights.

    The texts in `against` count as much as the seeds, with the opposite sign (Rocchio).

    `texts` maps an id to its word counts. Every vector has length 1, so a long abstract counts no more.
    """
    spread = collections.Counter(word for words in texts.values() for word in words)

    def vector(words):
        weights = {w: (1 + math.log(n)) * math.log(len(texts) / spread[w]) for w, n in words.items() if w in spread}
        length = math.hypot(*weights.values()) or 1
        return {word: weight / length for word, weight in weights.items()}

    vectors = {work: vector(words) for work, words in texts.items()}
    query = collections.defaultdict(float)
    for part in [vector(about), *(vectors[seed] for seed in sorted(seeds & vectors.keys()))]:
        for word, weight in part.items():
            query[word] += weight
    for work in sorted(against):
        for word, weight in vectors[work].items():
            query[word] -= weight * len(seeds) / len(against)
    length = math.hypot(*query.values()) or 1
    return {work: math.fsum(w * query[word] for word, w in words.items() if word in query) / length
            for work, words in vectors.items()}


def word_counts(record):
    counts = collections.Counter()
    index = record.get("abstract_inverted_index") or {}
    texts = [(record.get("display_name") or "", 1), *((word, len(places)) for word, places in index.items())]
    for text, times in texts:
        for word in re.findall(r"\w{3,}", text.lower()):
            counts[word] += times
    return counts


def fused(*rankings):
    """Reciprocal rank fusion with its usual constant; a tie keeps the order of the first ranking."""
    joined = collections.Counter()
    for ranking in rankings:
        for rank, work in enumerate(ranking, 1):
            joined[work] += 1 / (60 + rank)
    return sorted(joined, key=joined.get, reverse=True)


def topic(run, text):
    """What a search by meaning takes of a text."""
    if len(text) > SENTENCE:
        run.warn(f"only the first {SENTENCE:,} characters of the topic are used")
    return text[:SENTENCE]


PAPERS = "type:!peer-review"  # a review report repeats the reference list of its paper


def near(run, about, select="id", years=""):
    """The 50 works closest in meaning to a sentence."""
    return call(run, "/works", {"search.semantic": topic(run, about), "filter": PAPERS + years, "per_page": 50, "select": select})["results"]


def citing(run, seed, years=""):
    """Works that cite the seed, a sample when there are many, with the works they cite."""
    return call(run, "/works", {"filter": f"cites:{seed},{PAPERS}{years}", "sample": CITERS, "seed": 1, "per_page": CITERS,
                                "select": "id,referenced_works"})["results"]


def given_works(run, args, select):
    """The records of the works in the command, with a warning that names those OpenAlex lacks."""
    entity, wanted = read_ids(args)
    if entity != "works":
        raise Fail(f"{args.command} takes works, got: {entity}")
    found = list(resolve(run, entity, wanted, select))
    if missing := [given for given, record in found if not record]:
        run.warn(f"not in OpenAlex: {' '.join(missing)}")
    return [record for _, record in found if record]


def expected(run, args):
    """What recent papers on a topic cite, most expected first.

    Fame does not enter: in tests the order by citations in all literature or by impact of the journal found almost nothing.
    """
    seeds = {short(record["id"]) for record in given_works(run, args, "id")} if args.ids else set()
    since = args.since or datetime.date.today().year - 5
    years = f",publication_year:>{since - 1}"
    with pool() as workers:
        search = workers.submit(near, run, args.about, "id,referenced_works", years)
        records = [record for part in workers.map(lambda seed: citing(run, seed, years), sorted(seeds)) for record in part]
        records += search.result()
    lists = {short(record["id"]): {*map(short, record.get("referenced_works") or ())} for record in records}
    # counted apart: `cocited` also counts the own entry of a paper
    links = collections.Counter(work for members in lists.values() for work in members - seeds)
    scores = cocited([{work, *members} for work, members in lists.items()], seeds)
    if seeds and not scores:
        run.warn("no recent paper shares a reference with yours: ranked as if you gave none")
    score = {work: value for work, (value, _) in scores.items()} or links
    if not score:
        raise Fail("no recent paper with a reference list is close to this topic; use other words or an earlier --since")
    order = sorted(score, key=lambda work: (-score[work], -links[work], work))
    run.total = len(order)
    run.oql = f"works cited by {sum(map(bool, lists.values()))} recent papers since {since} on: {args.about}"
    if seeds:
        run.oql += f"; {len(seeds)} references: {' '.join(sorted(seeds)[:20])}"
    if not args.out and not args.select:
        args.columns = args.columns or "id,title,year,authors,source,type,links" + ",abstract" * args.abstract
    select, shape = view(args, True)
    write(run, args, ({**shape(record), "links": links[work], "score": round(score[work], 4)}
                      for work, record in resolve(run, "works", {work: work for work in order[:args.limit]}, select) if record))


def snowball(run, args):
    known = "\n".join(Path(file).read_text(encoding="utf-8-sig", errors="replace") for file in args.exclude)
    read = set(re.findall(r"\bW\d+\b", known))
    cells = re.findall(r'(?m)(?:^|[,;\t])"?(10\.\d{4,9}/[^\s",]+)', known)  # those that start with a DOI
    read_dois = {form.lower() for doi in cells for form in (doi, doi.partition(";")[0])}  # Excel writes a semicolon in many countries
    lists, seeds, extra, seed_texts = {}, set(), [], {}

    def add(record):
        lists[short(record["id"])] = {short(record["id"]), *map(short, record.get("referenced_works") or ())}

    for record in given_works(run, args, TEXT_FIELDS + ",referenced_works,related_works"):
        add(record)
        seeds.add(short(record["id"]))
        seed_texts[short(record["id"])] = word_counts(record)
        extra += map(short, record.get("related_works") or ())
    if not seeds:
        raise Fail("no seed is in OpenAlex")

    def texts(batch):
        query = {"filter": ",".join([f"openalex:{'|'.join(batch)}", *args.filter]), "per_page": PAGE,
                 "select": TEXT_FIELDS + ",doi"}
        return {short(record["id"]): word_counts(record) for record in call(run, "/works", query)["results"]
                if short(record.get("doi")).lower() not in read_dois}

    def load(works):
        return workers.map(texts, chunks(works, PAGE))

    with pool() as workers:
        search = workers.submit(near, run, args.about) if args.about else None
        for records in workers.map(lambda seed: citing(run, seed), sorted(seeds)):
            for record in records:
                add(record)
        scores = cocited(lists.values(), seeds)
        order = [work for work in sorted(scores, key=lambda work: (-scores[work][0], work)) if work not in read]
        if args.filter and len(order) > CANDIDATES:
            run.warn(f"the filter saw only the best {CANDIDATES:,} of {len(order):,} co-cited works")
        candidates = order[:CANDIDATES]
        answers = [load(candidates)]  # these load while the search still runs
        if search:
            extra += [short(record["id"]) for record in search.result()]
        extra = [work for work in dict.fromkeys(extra) if work not in seeds | read | set(candidates)]
        candidates += extra
        answers.append(load(extra))
        found = {work: words for part in itertools.chain(*answers) for work, words in part.items()}
    likeness = similar({**found, **seed_texts}, seeds, word_counts({"display_name": args.about}))
    kept = [work for work in candidates if work in found]
    ranked = fused([work for work in kept if work in scores], sorted(kept, key=lambda work: -likeness[work]))
    run.total = len(ranked)
    run.oql = f"works close to {len(seeds)} seeds: {' '.join(sorted(seeds)[:20])}" + (" ..." if len(seeds) > 20 else "")
    run.oql += f"; best {min(CANDIDATES, len(order)):,} of {len(order):,} co-cited works compared"
    select, shape = view(args, True)

    def rows():
        for work, record in resolve(run, "works", {work: work for work in ranked[:args.limit]}, select):
            if record:
                score, links = scores.get(work, (0, 0))
                yield {**shape(record), "links": links, "score": round(score, 4),
                       "similarity": round(likeness[work], 3)}

    write(run, args, rows())


def by_year(run, path, params, total):
    """Split a list of works into (fetch, count) parts: ranges of years that numbered pages can reach."""
    query = {key: value for key, value in params.items() if key != "select"}
    groups = call(run, path, {**query, "group_by": "publication_year", "per_page": GROUPS})["group_by"]
    if len(groups) >= GROUPS:
        return []  # years may be missing from the table
    spans = []
    for year, count in sorted((int(group["key"]), group["count"]) for group in groups):
        if spans and spans[-1][2] + count <= DEEP:
            spans[-1] = spans[-1][0], year, spans[-1][2] + count
        else:
            spans.append((year, year, count))
    parts = [(f"{first}-{last}" if first < last else first, count) for first, last, count in spans]
    if (rest := total - sum(count for _, count in parts)) > 0:
        parts.append(("null", rest))  # the table leaves out works without a year

    def reader(span):
        chosen = ",".join(filter(None, [params.get("filter"), f"publication_year:{span}"]))
        return lambda **page: call(run, path, {**params, "filter": chosen, **page})

    return [(reader(span), count) for span, count in parts]


def list_(run, args):
    if args.group_by and args.sample:
        raise Fail("--group-by takes no --sample: it counts all records")
    params = dict(pair.partition("=")[::2] for pair in args.param)
    is_work = args.entity == "works"
    scope = "search.title_abstract_keywords" if is_work and not args.full_text else "search"
    for key, value in ((scope, args.search), ("search.semantic", args.semantic and topic(run, args.semantic)),
                       ("filter", ",".join(args.filter)), ("sort", args.sort), ("group_by", args.group_by)):
        if value:
            params[key] = value
    path = "/" + args.entity
    if is_work and args.search and args.limit > 1 and not (
            args.sample or params.keys() & {"sort", "group_by", "sample", "search.semantic"}):
        params.setdefault("rerank", "true")  # +$0.001, once per search
    if args.group_by:
        write(run, args, table(run, call(run, path, {**params, "per_page": GROUPS}), GROUPS))
        return
    select, shape = view(args, is_work)
    if select:
        params["select"] = select if "id" in select.split(",") else "id," + select

    def fetch(**page):
        return call(run, path, {**params, **page})

    if args.sample:
        seed = random.randrange(10**6) if args.seed is None else args.seed
        records = draw(run, fetch, args.sample, seed)
    elif args.semantic:
        records = walk(run, fetch, args.limit, size=50)
        if args.limit > 50:
            run.warn("semantic search returns the 50 to 70 closest works, never the full set")
    else:
        plain = is_work and not params.keys() - {"filter", "select"}
        split = (lambda total: by_year(run, path, params, total)) if plain else None
        records = walk(run, fetch, args.limit, split=split)
    write(run, args, map(shape, records))


def oql(run, args):
    plan = call(run, "/query", body={"oql": args.query})
    if args.check:
        check = plan.get("check") or {}
        print(json.dumps({"oql": plan["oql"], "oxurl": plan.get("oxurl"), "cost": check.get("cost"),
                          "estimate": check.get("estimate"), "warnings": plan["validation"]["warnings"]},
                         indent=1, ensure_ascii=False))
        return
    run.oql, query = plan["oql"], plan["oqo"]
    if query.get("group_by") or query.get("calculate"):
        page = call(run, "/", body={"oql": args.query, "per_page": GROUPS})
        write(run, args, table(run, page, GROUPS))
        return
    select, shape = view(args, query["get_rows"] == "works")
    body = {"oql": args.query}
    if select:
        body["select"] = select if "id" in select.split(",") else "id," + select
    write(run, args, map(shape, walk(run, lambda **page: call(run, "/", body={**body, **page}), args.limit)))


def log(args, lines, *merged):
    """Append what a methods section needs: a row for each (source, query, hits, rows read), and the sum of several sources."""
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
    since, until = getattr(args, "since", None), getattr(args, "until", None)
    span = f"{since or ''}-{until or ''}" if since or until else "all" if merged else ""  # a query of openalex.py holds its years
    rows = "".join(f"| {today} | {name} | `{' '.join(query.split()).replace('|', chr(92) + '|')}` | {span} | {'' if total is None else total} | {count} |" + "\n"
                   for name, query, total, count in lines)
    rows += "".join(f"| {today} | merged | {text} | | | |\n" for text in merged)

    def append(text, **how):
        with open(args.log, "a", encoding="utf-8", errors="replace", **how) as stream:
            stream.write(text)

    try:  # of two commands that start the file together, one creates it
        append("| UTC | Source | Query as sent | Years | Hits | Read |\n|---|---|---|---|---|---|\n" + rows,
               opener=lambda file, flags: os.open(file, flags | os.O_EXCL, 0o666))
    except FileExistsError:
        append(rows)


def positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--out", help="write to this file: JSON lines for *.jsonl, else CSV")
    shape = shared.add_mutually_exclusive_group()
    shape.add_argument("--select", help="raw API fields as JSON lines: a,b,c or all")
    shape.add_argument("--columns", help="write only these columns, for example id,title,year")
    shared.add_argument("--fresh", action="store_true", help="ignore answers saved in the last 24 hours")
    shared.add_argument("--abstract", action="store_true", help="add the abstract to works")
    shared.add_argument("--log", metavar="FILE", help="append date, query and hits of a search to this Markdown table, as papers.py does")

    one = commands.add_parser("list", parents=[shared], help="search, filter, sample or group one entity type")
    one.add_argument("entity", help="works, authors, institutions, sources, topics, funders, publishers, awards")
    one.add_argument("--search", help='words, "phrases", AND OR NOT; for works in title, abstract, keywords')
    one.add_argument("--full-text", action="store_true", help="--search the full text of works too")
    one.add_argument("--semantic", help="match by meaning: a sentence or an abstract")
    one.add_argument("--filter", action="append", default=[], help="field:value; repeat for AND, a|b for OR")
    one.add_argument("--sort", help="for example cited_by_count:desc")
    one.add_argument("--sample", type=positive, help="random sample of this size")
    one.add_argument("--seed", type=int)
    one.add_argument("--group-by", help="count per value of a field, up to three fields: a,b,c")
    one.add_argument("--limit", type=positive, default=25)
    one.add_argument("--param", action="append", default=[], metavar="K=V", help="any other API parameter")
    one.set_defaults(run=list_)

    two = commands.add_parser("get", parents=[shared], help="look up records by ID; exit 1 if one is missing")
    two.add_argument("ids", nargs="+", help="OpenAlex ID, DOI, PMID, PMCID, arXiv, ORCID, ROR or ISSN; - reads stdin")
    two.set_defaults(run=get)

    four = commands.add_parser("snowball", parents=[shared], help="find works that are cited together with known works")
    four.add_argument("ids", nargs="+", help="known relevant works, 3 to 20 work best; - reads stdin")
    four.add_argument("--about", help="the topic in one sentence; ranks by it and adds a semantic search")
    four.add_argument("--filter", action="append", default=[], help="limit the results, as in list")
    four.add_argument("--exclude", action="append", default=[], metavar="FILE",
                      help="leave out every W-ID in this file, for example the --out file of an earlier round")
    four.add_argument("--limit", type=positive, default=50)
    four.set_defaults(run=snowball)

    five = commands.add_parser("expected", parents=[shared], help="what recent papers on a topic cite, and your references lack")
    five.add_argument("ids", nargs="*", help="the references that you have, if any; - reads stdin")
    five.add_argument("--about", required=True, help="the topic in one sentence, or the title and abstract")
    five.add_argument("--since", type=int, metavar="YEAR", help="first year of the papers that are read; 5 years ago if left out")
    five.add_argument("--limit", type=positive, default=50)
    five.set_defaults(run=expected)

    three = commands.add_parser("oql", parents=[shared], help="run a query in the OpenAlex Query Language")
    three.add_argument("query")
    three.add_argument("--check", action="store_true", help="validate and price it, free, without running it")
    three.add_argument("--limit", type=positive, default=25)
    three.set_defaults(run=oql)

    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    run = Run(args.fresh)
    drop_old_answers()
    try:
        check_targets(args)
        with guarded():
            args.run(run, args)
        query = run.oql or args.command == "list" and shlex.join(argv or sys.argv[1:])  # an answer can lack its query
        if args.log and query:
            log(args, [(f"openalex {args.command}", query, run.total, run.rows)])
    except (Fail, OSError) as problem:  # OSError: a file named by the user
        run.report()
        print(f"ERROR after {run.rows:,} rows: {problem}", file=sys.stderr)
        return 1
    run.report()
    return 0


def start(main):
    for stream in (sys.stdout, sys.stderr):  # Windows has its own encoding, without most letters
        stream.reconfigure(encoding="utf-8", errors="replace")  # an answer can hold half of a character
    sys.exit(main())


if __name__ == "__main__":
    start(main)
