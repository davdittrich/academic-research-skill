"""Runs the CLI against a local stand-in for api.openalex.org.

  python3 -m unittest discover -s skills/academic-research/test

OPENALEX_LIVE=1 also runs every documented command on the live API (about $0.02 of the free budget).
"""

import collections
import contextlib
import csv
import datetime
import io
import json
import os
import re
import shlex
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, unquote, urlsplit

SKILL = Path(__file__).parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import openalex  # noqa: E402

WORKS = 25_000
# Seeds are W1 and W2. W50 stands beside both of them in two lists, W60 beside one seed in a long list.
# W72 stands beside W1 in the same long list as W70 and W71, but only W72 has the words of the seeds.
TEXT = {1: "kelp forest", 2: "kelp forest", 72: "kelp forest", 500: "blood donors"}
CITING = {"W1": {901: [1, 2, 50], 902: [1, 2, 50, 51], 903: [1, 60, *range(70, 90)]}, "W2": {901: [1, 2, 50], 902: [1, 2, 50, 51]}}


def documented():
    """Every `oa` command in the documentation, as argument lists."""
    for name in ("SKILL.md", "references/openalex.md"):
        for block in re.findall(r"```bash\n(.*?)```", (SKILL / name).read_text(), re.S):
            for line in block.splitlines():
                if line.startswith("oa "):
                    yield shlex.split(line.partition(" < ")[0])[1:]


def year(n):
    """20 works without a year, seven years of about 1,850 works, and one year above the page limit."""
    return None if n < 20 else 2023 if n >= 13_000 else 2000 + n % 7


def in_year(n, wanted):
    if wanted == "null":
        return year(n) is None
    first, _, last = wanted.partition("-")
    return int(first) <= (year(n) or 0) <= int(last or first)


def work(n):
    index = {word: [at] for at, word in enumerate(TEXT[n].split())} if n in TEXT else {"again": [2], "Trust": [0, 3], "games": [1]}
    return {"id": f"https://openalex.org/W{n}", "doi": f"https://doi.org/10.1000/{n}", "display_name": f"Work {n}",
            "abstract_inverted_index": index, "related_works": ["https://openalex.org/W600"]}


class Api(BaseHTTPRequestHandler):
    """Behaves like the live API did on 2026-12-28 for what the script relies on."""

    def log_message(self, *_):
        pass

    def reply(self, code, body, **headers):
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        self.do_GET(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def do_GET(self, body=None):
        url = urlsplit(self.path)
        pairs = parse_qsl(url.query)
        params = {**dict(pairs), **(body or {})}
        self.server.seen.append((unquote(url.path), pairs, dict(self.headers), body))
        if self.server.meeting and not self.server.met and re.search(self.server.meeting[0], unquote(self.path)):
            with contextlib.suppress(threading.BrokenBarrierError):
                self.server.meeting[1].wait(2)
                self.server.met = True
        if self.server.failures:
            code, answer, headers = self.server.failures.pop(0)
            return self.reply(code, answer, **headers)
        if url.path == "/query":
            table = "count" in body["oql"]
            return self.reply(200, {"oql": body["oql"] + " (full)", "validation": {"warnings": []},
                                    "oqo": {"get_rows": "works", **({"group_by": ["year"]} if table else {})}})
        if params.get("group_by") == "publication_year" and not self.server.groups:
            counts = collections.Counter(year(n) for n in range(20, WORKS))
            return self.reply(200, {"meta": {"count": WORKS}, "group_by": [{"key": str(y), "count": c} for y, c in counts.items()]})
        if params.get("group_by") or "count" in params.get("oql", ""):
            return self.reply(200, {"meta": {"count": 9, "more_groups": False}, "group_by": self.server.groups})
        if url.path.startswith("/works/"):
            key = unquote(url.path[7:])
            key = key if key.startswith("W") else key.lower()  # live lookups ignore DOI case
            known = {"W7": 7, "pmid:70": 7, "doi:10.1000/a,b": 8}
            return self.reply(200, work(known[key])) if key in known else self.reply(404, {"message": "no"})
        size = int(params["per_page"])
        if params.get("filter", "").startswith("cites:"):
            lists = CITING.get(params["filter"][6:].partition(",")[0], {})
            rows = [{"id": work(n)["id"], "referenced_works": [work(m)["id"] for m in refs]} for n, refs in lists.items()]
            return self.reply(200, {"meta": {"count": len(rows)}, "results": rows})
        if "search.semantic" in params:
            return self.reply(200, {"meta": {"count": 2}, "results": [
                {**work(n), "referenced_works": [work(m)["id"] for m in refs]} for n, refs in self.server.near.items()]})
        if params.get("filter", "").startswith(("doi:", "openalex:")):
            field, _, values = params["filter"].partition(",")[0].partition(":")
            wanted = [v.lower().removeprefix("10.1000/").removeprefix("w") for v in values.split("|")]
            found = [work(int(v)) for v in wanted if v.isdigit() and int(v) < 1000]
            if "year:2020" in params["filter"]:
                found = [w for w in found if w["id"].endswith("1")]
            return self.reply(200, {"meta": {"count": len(found)}, "results": found})
        total, offset = WORKS, 0
        if "sample" in params:
            total, offset = min(int(params["sample"]), WORKS), int(params["seed"]) * 9_500
        if "cursor" in params:
            start = 0 if params["cursor"] == "*" else int(params["cursor"])
        else:
            start = (int(params["page"]) - 1) * size
            if start + size > 10_000:
                return self.reply(400, {"message": "too deep"})
        chosen = range(offset, offset + total)
        for part in params.get("filter", "").split(","):
            if part.startswith("publication_year:"):
                chosen = [n for n in chosen if in_year(n, part.partition(":")[2])]
        total = len(chosen)
        rows = [work(n % WORKS) for n in chosen[start:start + size]]
        self.reply(200, {"meta": {"count": total, "next_cursor": str(start + size)}, "results": rows},
                   X_RateLimit_Cost_USD="0.0001", X_RateLimit_Remaining_USD=self.server.left, X_RateLimit_Reset="7200")


class OpenAlexTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.server.seen, self.server.failures, self.server.groups = [], [], []
        self.server.near = {500: [], 51: []}
        self.server.left, self.server.meeting, self.server.met = "0.5", None, False
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name, "academic-research")
        self.key_file = Path(folder.name, "environment.d", "openalex.conf")
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.sleep = mock.Mock()
        for patch in (mock.patch.object(openalex, "API", f"http://127.0.0.1:{self.server.server_port}"),
                      mock.patch.object(openalex.time, "sleep", self.sleep),
                      mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "", "XDG_CACHE_HOME": folder.name, "XDG_CONFIG_HOME": folder.name})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = openalex.main(argv)
        self.err = err.getvalue()
        return code, list(csv.DictReader(io.StringIO(out.getvalue())))

    def ids(self, rows):
        return {row["id"] for row in rows}

    def test_sample_larger_than_one_page_is_complete(self):
        code, rows = self.run_cli("list", "works", "--sample", "300", "--seed", "1")
        self.assertEqual((code, len(self.ids(rows))), (0, 300))

    def test_sample_above_the_cap_draws_further_seeds(self):
        code, rows = self.run_cli("list", "works", "--sample", "12000", "--seed", "0")
        self.assertEqual((code, len(rows), len(self.ids(rows))), (0, 12_000, 12_000))
        self.assertFalse([p for _, p, _, _ in self.server.seen if "cursor" in dict(p)])

    def test_sample_larger_than_the_population_says_so(self):
        _, rows = self.run_cli("list", "works", "--sample", "40000", "--seed", "0")
        self.assertLessEqual(len(rows), WORKS)
        self.assertIn("of the 40,000 records asked for", self.err)

    def test_deep_list_uses_the_cursor_with_a_key(self):
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "secret"}):
            code, rows = self.run_cli("list", "works", "--limit", "10250")
        self.assertEqual((code, len(self.ids(rows))), (0, 10_250))

    def test_deep_list_without_a_key_stops_and_says_so(self):
        code, rows = self.run_cli("list", "works", "--limit", "10250")
        self.assertEqual((code, len(rows)), (0, 10_000))
        self.assertIn("WARNING: stopped at 10,000 of 10,250", self.err)

    def test_a_whole_set_is_read_by_year_in_numbered_pages(self):
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "secret"}):
            code, rows = self.run_cli("list", "works", "--filter", "is_oa:true", "--limit", "99999")
        self.assertEqual((code, len(rows), len(self.ids(rows))), (0, WORKS, WORKS))
        self.assertNotIn("WARNING", self.err)
        sent = [dict(pairs) for _, pairs, _, _ in self.server.seen]
        self.assertEqual({p["filter"] for p in sent if "cursor" in p}, {"is_oa:true,publication_year:2023"})
        self.assertTrue(any(p["filter"] == "is_oa:true,publication_year:2000-2004" for p in sent))

    def test_a_full_year_table_falls_back_to_the_cursor(self):
        self.server.groups = [{"key": str(y), "count": 1} for y in range(1800, 2000)]
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "secret"}):
            _, rows = self.run_cli("list", "works", "--limit", "99999")
        self.assertEqual(len(rows), WORKS)
        self.assertFalse([p for _, p, _, _ in self.server.seen if "publication_year" in dict(p).get("filter", "")])

    def test_a_sorted_whole_set_keeps_its_order(self):
        for extra in (["--sort", "publication_date:desc"], ["--param", "sort=publication_date:desc"]):
            with self.subTest(extra), mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "secret"}):
                self.server.seen.clear()
                _, rows = self.run_cli("list", "works", *extra, "--limit", "99999", "--fresh")
                self.assertEqual([r["id"] for r in rows], [f"W{n}" for n in range(WORKS)])

    def test_the_key_file_is_used_when_the_variable_is_missing(self):
        self.key_file.parent.mkdir()
        self.key_file.write_text("OTHER=x\nOPENALEX_API_KEY=from-file\n")
        self.run_cli("list", "works", "--limit", "1")
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "from-variable"}):
            self.run_cli("list", "works", "--limit", "1", "--fresh")
        self.assertEqual([h.get("Authorization") for _, _, h, _ in self.server.seen], ["Bearer from-file", "Bearer from-variable"])

    def test_key_travels_in_the_header_only(self):
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "secret"}):
            self.run_cli("list", "works", "--limit", "1")
        path, pairs, headers, _ = self.server.seen[0]
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertNotIn("secret", path + str(pairs) + self.err)

    def test_a_redirect_does_not_carry_the_key(self):
        self.server.failures = [(302, {}, {"Location": openalex.API + "/works/W7"})]
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "secret"}):
            self.assertEqual(self.run_cli("get", "W1")[0], 0, self.err)
        self.assertEqual(["Authorization" in headers for _, _, headers, _ in self.server.seen], [True, False])

    def test_an_answer_in_another_form(self):
        for code, body, told in ((200, ["odd"], "ERROR after 0 rows: unexpected answer, AttributeError"), (400, ["odd"], 'HTTP 400: ["odd"]'),
                                 (400, {"validation": {"errors": [{"message": None}]}, "message": "bad"}, "HTTP 400: bad")):
            with self.subTest(told):
                self.server.failures = [(code, body, {})]
                self.assertEqual(self.run_cli("list", "works", "--limit", "1")[0], 1)
                self.assertIn(told, self.err)
        self.server.failures = [(503, ["busy"], {})]
        self.assertEqual(self.run_cli("list", "works", "--limit", "1")[0], 0, self.err)

    def test_short_429_is_retried_after_the_time_asked(self):
        self.server.failures = [(429, {"message": "slow down"}, {"Retry_After": "7"})]
        code, rows = self.run_cli("list", "works", "--limit", "1")
        self.assertEqual((code, len(rows), len(self.server.seen)), (0, 1, 2))
        self.assertGreaterEqual(self.sleep.call_args[0][0], 7)

    def test_no_retry_when_waiting_cannot_help(self):
        for code, body, headers in ((429, {"message": "spent", "reason": "daily_budget"}, {}),
                                    (429, {"message": "wait"}, {"Retry_After": "4000"}),
                                    (403, {"message": "paid plan"}, {}),
                                    (504, {"message": "slow", "reason": "query_timeout"}, {})):
            with self.subTest(body["message"]):
                self.server.seen.clear()
                self.server.failures = [(code, body, headers)]
                self.assertEqual(self.run_cli("list", "works")[0], 1)
                self.assertEqual(len(self.server.seen), 1)
                self.assertIn(body["message"], self.err)

    def test_a_refused_query_leaves_the_old_file_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder, "rows.csv")
            out.write_text("old")
            self.server.failures = [(400, {"message": "bad"}, {})]
            self.assertEqual(self.run_cli("list", "works", "--out", str(out))[0], 1)
            self.assertEqual(out.read_text(), "old")

    def test_unknown_filter_names_the_closest_fields(self):
        fields = ", ".join(["authorships.author.id", "publication_year"] + [f"x{n}" for n in range(300)])
        self.server.failures = [(400, {"message": f"publication_yer is not a valid field. Valid fields are "
                                                  f"underscore or hyphenated versions of: {fields}"}, {})]
        self.run_cli("list", "works", "--filter", "publication_yer:2020")
        self.assertIn("Closest: publication_year", self.err)
        self.assertLess(len(self.err), 300)

    def test_repeated_filters_are_joined_with_a_comma(self):
        self.run_cli("list", "works", "--filter", "a.id:I1", "--filter", "a.id:I2", "--limit", "1")
        self.assertEqual(dict(self.server.seen[0][1])["filter"], "a.id:I1,a.id:I2")

    def test_get_keeps_the_input_order_and_reports_missing_ids(self):
        code, rows = self.run_cli("get", "10.1000/5", "W7", "10.1000/A,b", "pmid:70", "10.1000/9999", "https://doi.org/10.1000/6")
        self.assertEqual(code, 1)
        self.assertEqual([r["id"] for r in rows], ["W5", "W7", "W8", "W7", "W6"])
        self.assertIn("not in OpenAlex: 10.1000/9999", self.err)

    def test_get_batches_many_dois(self):
        code, rows = self.run_cli("get", *(f"10.1000/{n}" for n in range(250)))
        self.assertEqual((code, len(rows), len(self.server.seen)), (0, 250, 3))

    def test_batches_travel_together_and_keep_the_input_order(self):
        self.server.meeting = "filter=doi:", threading.Barrier(3)
        given = [f"10.1000/{n}" for n in range(249, -1, -1)]
        _, rows = self.run_cli("get", *given)
        self.assertTrue(self.server.met)
        self.assertEqual([r["input"] for r in rows], given)

    def test_a_refused_batch_falls_back_to_single_lookups(self):
        self.server.failures = [(400, {"message": "malformed"}, {})]
        code, rows = self.run_cli("get", "W7", "W7000")
        self.assertEqual((code, [r["id"] for r in rows]), (1, ["W7"]))

    def test_columns_choose_and_order_what_is_written(self):
        _, rows = self.run_cli("list", "works", "--limit", "2", "--columns", "title,id")
        self.assertEqual([list(r.items()) for r in rows], [[("title", f"Work {n}"), ("id", f"W{n}")] for n in range(2)])

    def test_columns_apply_to_tables_and_json_lines(self):
        self.server.groups = [{"key": "2024", "key_display_name": "2024", "count": 3}]
        self.assertEqual(self.run_cli("list", "works", "--group-by", "x", "--columns", "count")[1], [{"count": "3"}])
        out = Path(self.cache.parent, "rows.jsonl")
        self.run_cli("list", "works", "--limit", "1", "--columns", "id", "--out", str(out))
        self.assertEqual(json.loads(out.read_text()), {"id": "W0"})

    def test_an_unknown_column_leaves_the_old_file_alone(self):
        out = Path(self.cache.parent, "rows.csv")
        out.write_text("old")
        self.assertEqual(self.run_cli("list", "works", "--columns", "id,name", "--out", str(out))[0], 1)
        self.assertIn("no column name; there are: id, title, year", self.err)
        self.assertEqual(out.read_text(), "old")

    def test_abstract_is_rebuilt_in_order(self):
        _, rows = self.run_cli("list", "works", "--limit", "1", "--abstract")
        self.assertEqual(rows[0]["abstract"], "Trust games again Trust")

    def test_full_group_page_warns(self):
        self.server.groups = [{"key": str(n), "key_display_name": str(n), "count": 1} for n in range(200)]
        _, rows = self.run_cli("list", "works", "--group-by", "x")
        self.assertEqual(len(rows), 200)
        self.assertIn("WARNING: groups are cut at 200", self.err)
        self.assertIn("200 rows from 9 records", self.err)

    def test_nested_groups_keep_the_id_of_each_level(self):
        year = {"key": "2024", "key_display_name": "2024", "count": 3}
        self.server.groups = [{"key": "https://openalex.org/I1", "key_display_name": "MIT", "groups": [year]}]
        _, rows = self.run_cli("oql", "get the count of works by institution and year")
        self.assertEqual(rows, [{"group1": "MIT", "id1": "I1", "group2": "2024", "count": "3"}])

    def test_oql_list_is_paged_and_echoes_the_full_query(self):
        code, rows = self.run_cli("oql", "get works", "--limit", "250")
        self.assertEqual((code, len(self.ids(rows))), (0, 250))
        self.assertIn("# query: get works (full)", self.err)

    def sent(self, at=0):
        return dict(self.server.seen[at][1])

    def test_works_search_covers_title_abstract_keywords_and_reranks(self):
        self.run_cli("list", "works", "--search", "kelp")
        self.assertEqual((self.sent()["search.title_abstract_keywords"], self.sent()["rerank"]), ("kelp", "true"))
        self.assertNotIn("search", self.sent())

    def test_full_text_and_other_entities_use_the_plain_search(self):
        self.run_cli("list", "works", "--search", "kelp", "--full-text")
        self.run_cli("list", "authors", "--search", "kelp")
        self.assertEqual((self.sent(0)["search"], self.sent(1)["search"]), ("kelp", "kelp"))
        self.assertNotIn("rerank", self.sent(1))

    def test_no_rerank_where_the_api_refuses_it(self):
        for extra in (["--sort", "fwci:desc"], ["--param", "sort=fwci:desc"], ["--sample", "5"], ["--group-by", "type"],
                      ["--param", "rerank=false"], ["--limit", "1"]):
            with self.subTest(extra):
                self.server.seen.clear()
                self.run_cli("list", "works", "--search", "kelp", *extra)
                self.assertNotEqual(self.sent().get("rerank"), "true")

    def test_snowball_ranks_what_stands_beside_the_seeds(self):
        code, rows = self.run_cli("snowball", "W1", "10.1000/2", "--limit", "4")
        self.assertEqual(code, 0)
        self.assertEqual([r["id"] for r in rows[:2]], ["W50", "W901"])
        self.assertEqual(rows[3]["id"], "W72")
        self.assertGreater(float(rows[3]["similarity"]), float(rows[0]["similarity"]))
        self.assertFalse({"W1", "W2"} & self.ids(rows))
        self.assertEqual((rows[0]["links"], float(rows[0]["score"])), ("2", round(4 / 4 + 4 / 5, 4)))

    def test_snowball_filter_and_topic_sentence(self):
        _, rows = self.run_cli("snowball", "W1", "W2", "--filter", "publication_year:2020")
        self.assertEqual({i[-1] for i in self.ids(rows)}, {"1"})
        _, rows = self.run_cli("snowball", "W1", "W2", "--about", "trust")
        self.assertIn("W500", self.ids(rows))
        _, rows = self.run_cli("snowball", "W1", "W2", "--about", "blood donors")
        self.assertGreater(float({r["id"]: r for r in rows}["W500"]["similarity"]), 0)

    def test_snowball_warns_of_the_cut_only_where_a_filter_hides_rows(self):
        with mock.patch.object(openalex, "CANDIDATES", 5):
            self.run_cli("snowball", "W1", "W2")
            self.assertNotIn("WARNING", self.err)
            self.assertIn("best 5 of 26 co-cited works compared", self.err)
            self.run_cli("snowball", "W1", "W2", "--filter", "publication_year:2020")
            self.assertIn("WARNING: the filter saw only the best 5 of 26", self.err)

    def test_snowball_takes_in_the_related_works_of_the_seeds(self):
        self.assertIn("W600", self.ids(self.run_cli("snowball", "W1", "W2")[1]))

    def test_a_later_round_leaves_out_what_was_read(self):
        read = Path(self.cache.parent, "read.csv")
        read.write_text("id,title\nW50,a\nhttps://openalex.org/W901,b\nW600,c\n10.1000/902,d\n")
        code, rows = self.run_cli("snowball", "W1", "W2", "--exclude", str(read))
        self.assertEqual(code, 0)
        self.assertIn("W903", self.ids(rows))
        self.assertFalse({"W50", "W901", "W600", "W902"} & self.ids(rows))
        read.write_bytes("id;title\nW50;f\u00fcr\nW901;b\nW600;c\n10.1000/902;d\n".encode("cp1252"))  # as Excel saves it
        again = self.run_cli("snowball", "W1", "W2", "--exclude", str(read))[1]
        self.assertEqual(self.ids(again), self.ids(rows))

    def test_a_plain_pmcid(self):
        self.assertEqual(openalex.locate("PMC5815332"), ("works", "pmcid:PMC5815332"))

    def test_a_missing_exclude_file_is_named_before_any_call(self):
        self.assertEqual(self.run_cli("snowball", "W1", "--exclude", "/no/such.csv")[0], 1)
        self.assertIn("/no/such.csv", self.err)
        self.assertFalse(self.server.seen)

    def test_a_folder_that_takes_no_file_is_named_before_any_call(self):
        file = str(self.cache.with_name("new.csv"))
        with mock.patch.object(openalex.os, "access", lambda place, _: Path(place).exists() and not Path(place).is_dir()):
            for option in ("--out", "--log"):
                self.assertEqual(self.run_cli("list", "works", option, file)[0], 1)
                self.assertIn(file, self.err)
                for old in (__file__, os.devnull):  # no new file is needed
                    openalex.check_targets(openalex.arguments(["list", "works", option, old]))
        with mock.patch.object(openalex.os, "access", lambda place, _: Path(place).is_dir()):  # the file is read-only, its folder is not
            openalex.check_targets(openalex.arguments(["list", "works", "--out", __file__]))  # is replaced
            self.assertEqual(self.run_cli("list", "works", "--log", __file__)[0], 1)
        self.assertFalse(self.server.seen)

    def test_snowball_searches_while_it_reads_citations(self):
        for other in ("cites:W1,", "openalex:W50"):  # the citations, then the texts of the co-cited works
            with self.subTest(other):
                self.server.meeting, self.server.met = (f"search.semantic|{other}", threading.Barrier(2)), False
                self.run_cli("snowball", "W1", "W2", "--about", "trust", "--fresh")
                self.assertTrue(self.server.met)

    def test_snowball_goes_on_without_a_missing_seed(self):
        code, rows = self.run_cli("snowball", "W1", "W2", "10.1000/9999")
        self.assertEqual((code, rows[0]["id"]), (0, "W50"))
        self.assertIn("WARNING: not in OpenAlex: 10.1000/9999", self.err)

    def test_expected_without_references_counts_recent_papers(self):
        self.server.near = {500: [70, 71, 72], 51: [71, 72], 52: [72, 500]}
        code, rows = self.run_cli("expected", "--about", "trust and culture", "--since", "2021")
        self.assertEqual((code, [(row["id"], row["links"]) for row in rows]), (0, [("W72", "3"), ("W71", "2"), ("W500", "1"), ("W70", "1")]))
        self.assertEqual(list(rows[0]), "id,title,year,authors,source,type,links".split(","))
        self.assertIn("abstract", self.run_cli("expected", "--about", "trust and culture", "--abstract")[1][0])
        self.assertIn("3 recent papers", self.err)
        (_, sent, *_), *_ = [one for one in self.server.seen if "search.semantic" in dict(one[1])]
        self.assertEqual((dict(sent)["search.semantic"], dict(sent)["filter"]), ("trust and culture", "type:!peer-review,publication_year:>2020"))

    def test_expected_with_references_follows_those_who_share_them(self):
        self.server.near = {500: [70, 71], 51: [70, 71], 52: [1, 2, 80], 53: [80, 1]}
        code, rows = self.run_cli("expected", "W1", "10.1000/2", "10.1000/9999", "--about", "trust")
        self.assertEqual(code, 0)
        self.assertEqual([row["id"] for row in rows][0], "W50")  # two papers that cite both references cite it
        self.assertEqual({row["id"]: row["links"] for row in rows}["W80"], "3")  # the lists of 903, 52 and 53
        self.assertEqual({row["id"]: row["links"] for row in rows}["W902"], "0")  # it cites W1, and nobody cites it yet
        self.assertNotIn("W500", self.ids(rows))  # near the topic, but shares nothing with the draft
        self.assertFalse({"W1", "W2"} & self.ids(rows))
        self.assertIn("WARNING: not in OpenAlex: 10.1000/9999", self.err)
        filters = [dict(one[1]).get("filter", "") for one in self.server.seen]
        years = f"publication_year:>{datetime.date.today().year - 6}"  # five years and this one
        self.assertEqual({one for one in filters if "publication_year" in one}, {f"type:!peer-review,{years}", f"cites:W1,type:!peer-review,{years}", f"cites:W2,type:!peer-review,{years}"})
        self.assertRegex(self.err, r"# query: .* on: trust; 2 references: W1 W2\n")

    def test_expected_falls_back_to_the_count(self):
        self.server.near = {500: [70, 71], 51: [70]}
        code, rows = self.run_cli("expected", "W7", "--about", "trust")  # nobody near cites it
        self.assertEqual((code, rows[0]["id"]), (0, "W70"))
        self.assertIn("WARNING: no recent paper shares a reference", self.err)
        self.server.near = {}
        self.assertEqual(self.run_cli("expected", "--about", "nonsense")[0], 1)

    def test_a_repeated_run_costs_nothing(self):
        first = self.run_cli("list", "works", "--limit", "250")
        sent = len(self.server.seen)
        self.assertEqual(self.run_cli("list", "works", "--limit", "250"), first)
        self.assertEqual(len(self.server.seen), sent)
        self.assertIn("cost $0.0000, 3 saved answers used", self.err)
        self.run_cli("list", "works", "--limit", "250", "--fresh")
        self.assertEqual(len(self.server.seen), 2 * sent)

    def test_old_answers_are_dropped_and_refusals_never_kept(self):
        self.server.failures = [(400, {"message": "bad"}, {})]
        self.run_cli("list", "works", "--limit", "1")
        self.assertEqual(self.run_cli("list", "works", "--limit", "1")[0], 0)
        (old,) = self.cache.iterdir()
        os.utime(old, (0, 0))
        self.run_cli("list", "topics", "--limit", "1")
        self.assertFalse(old.exists())

    def test_an_unusable_cache_folder_is_no_error(self):
        self.cache.write_text("a file, not a folder")
        self.assertEqual(self.run_cli("list", "works", "--limit", "1")[0], 0)

    def test_a_list_the_budget_cannot_pay_stops_after_one_page(self):
        self.server.left = "0.0005"
        for argv in (("--limit", "1000"), ("--sample", "1000", "--seed", "1")):
            with self.subTest(argv):
                self.server.seen.clear()
                self.assertEqual(self.run_cli("list", "works", *argv)[0], 1)
                self.assertEqual(len(self.server.seen), 1)
                self.assertIn("needs about $0.0009 more, $0.0005 is left; it refills in 2.0 h", self.err)

    def test_a_long_topic_is_cut_and_named(self):
        for argv in (["list", "works", "--semantic"], ["snowball", "W1", "W2", "--about"], ["expected", "--about"]):
            self.server.near = {500: [60], 51: [60]}
            with self.subTest(argv[0]):
                self.server.seen.clear()
                self.assertEqual(self.run_cli(*argv, "word " * 400)[0], 0, self.err)
                sent, = [dict(pairs)["search.semantic"] for _, pairs, *_ in self.server.seen if "search.semantic" in dict(pairs)]
                self.assertEqual(len(sent), 1500)
                self.assertIn("WARNING: only the first 1,500 characters of the topic are used", self.err)

    def test_a_timed_out_answer_is_named(self):
        late = {"meta": {"count": 1, "timed_out": True}, "results": []}
        for argv in (["snowball", "W1", "W2"], ["list", "works"]):
            self.server.failures = [(200, {"meta": {"count": 1}, "results": [work(1), work(2)]}, {})] * (argv[0] == "snowball") + [(200, late, {})]
            self.run_cli(*argv, "--fresh")
            self.assertIn("WARNING: the search ran out of time", self.err, argv)

    def test_addresses_are_identifiers(self):
        for address, known in (("https://www.doi.org/10.1000/2", ("works", "doi:10.1000/2")), ("doi.org/10.1000/2", ("works", "doi:10.1000/2")),
                               ("https://pubmed.ncbi.nlm.nih.gov/12/", ("works", "pmid:12")), ("openalex.org/W1", ("works", "W1")),
                               ("https://arxiv.org/abs/1706.03762", ("works", "doi:10.48550/arxiv.1706.03762")),
                               ("https://arxiv.org/pdf/1706.03762v5.pdf", ("works", "doi:10.48550/arxiv.1706.03762")),
                               ("https://arxiv.org/abs/1706.03762/", ("works", "doi:10.48550/arxiv.1706.03762")),
                               ("https://doi.org/10.1002/(sici)1097-0258(19991230)18:24<3389::aid-sim458>3.0.co;2-#",
                                ("works", "doi:10.1002/(sici)1097-0258(19991230)18:24<3389::aid-sim458>3.0.co;2-#")),
                               ("1706.03762", ("works", "doi:10.48550/arxiv.1706.03762")),
                               ("https://doi.org/10.7717/peerj.4375?utm=1", ("works", "doi:10.7717/peerj.4375")),
                               ("https://www.frontiersin.org/articles/10.3389/fpsyg.2018.01234/full", ("works", "doi:10.3389/fpsyg.2018.01234")),
                               ("https://pmc.ncbi.nlm.nih.gov/articles/PMC55/", ("works", "pmcid:PMC55")), ("pmcid:55", ("works", "pmcid:55")),
                               ("https://orcid.org/0000-0002-1825-0097", ("authors", "orcid:0000-0002-1825-0097")), ("2041-1723", ("sources", "issn:2041-1723")),
                               ("https://openalex.org/authors/A5", ("authors", "A5")), ("https://openalex.org/works/W1", ("works", "W1"))):
            self.assertEqual(openalex.locate(address), known)

    def test_a_date_in_retry_after(self):
        self.server.failures = [(503, {"message": "busy"}, {"Retry_After": "Fri, 01 Jan 2027 10:00:00 GMT"})]
        self.assertEqual(self.run_cli("list", "works", "--limit", "1")[0], 0, self.err)

    def test_a_sample_has_no_groups(self):
        self.assertEqual(self.run_cli("list", "works", "--sample", "5", "--group-by", "type")[0], 1)
        self.assertIn("--group-by takes no --sample", self.err)
        self.assertEqual(self.server.seen, [])

    def test_log_of_a_query(self):
        log = self.cache.parent / "log.md"
        self.server.near = {500: [60], 51: [60]}
        self.run_cli("snowball", "W1", "W2", "--log", str(log))
        self.run_cli("expected", "--about", "kelp|trust", "--since", "2024", "--log", str(log))
        self.run_cli("list", "works", "--log", str(log), "--limit", "3")
        self.run_cli("oql", "get works", "--log", str(log), "--limit", "3")
        self.assertIn(f"| openalex list | `list works --log {log} --limit 3` |  | 25000 | 3 |", log.read_text(encoding="utf-8"))  # the answer named no query
        self.run_cli("get", "W7", "--log", str(log))  # no search
        text = log.read_text(encoding="utf-8")
        self.assertEqual(text.count("| UTC |"), 1)
        self.assertRegex(text, r"\| openalex snowball \| `works close to 2 seeds: W1 W2.*` \|  \| \d+ \| \d+ \|\n")
        self.assertRegex(text, r"\| openalex expected \| `.*kelp\\\|trust` \| 2024- \|")
        self.assertRegex(text, r"\| openalex oql \| `get works \(full\)` \|  \| 25000 \| 3 \|")
        self.assertEqual(len(text.splitlines()), 2 + text.count("| openalex "))
        self.server.seen.clear()
        self.run_cli("list", "works", "--sample", "5", "--log", str(log))
        self.assertNotIn("None", log.read_text(encoding="utf-8"))

    def test_a_used_up_budget_in_few_words(self):
        self.server.failures = [(429, {"error": "insufficient_credits", "message": "Insufficient budget. This request costs $0.002 but you only have $0 remaining. "
                                                "Resets at 07:14 UTC. Need more? Add funds at https://openalex.org/pricing"}, {})]
        with self.assertRaises(openalex.Fail) as caught:
            openalex.call(openalex.Run(), "/works", {"filter": "doi:1"})
        self.assertEqual(str(caught.exception), "HTTP 429: too little of the OpenAlex budget of the day is left. Resets at 07:14 UTC")
        self.server.failures = [(429, {"message": "No budget", "reason": "daily_budget"}, {})]
        with self.assertRaises(openalex.Fail) as caught:
            openalex.call(openalex.Run(), "/works", {"filter": "doi:2"})
        self.assertTrue(caught.exception.spent())

    def test_a_cut_answer(self):
        packed = openalex.gzip.compress(b'{"results": []}' * 50)
        for code in (200, 500):
            def cut(handler, *_):
                handler.send_response(code)
                handler.send_header("Content-Encoding", "gzip")
                handler.end_headers()
                handler.wfile.write(packed[:-12])
            with mock.patch.object(Api, "do_GET", cut), self.assertRaises(openalex.Fail):
                openalex.call(openalex.Run(), "/works", {"filter": f"doi:{code}"})
            self.assertEqual(self.sleep.call_count, openalex.TRIES - 1)
            self.sleep.reset_mock()

    def test_a_failure_leaves_the_old_file(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        old = Path(folder.name, "old.csv")
        old.write_text("mine")
        args = openalex.arguments(["get", "W1", "--out", str(old)])
        for error in (openalex.Fail("no"), KeyboardInterrupt()):
            def rows():
                yield {"id": "W1"}
                raise error
            with self.assertRaises(type(error)):
                openalex.write(openalex.Run(), args, rows())
        self.run_cli("get", "W999999999", "--out", str(old))
        self.assertEqual((old.read_text(), os.listdir(folder.name)), ("mine", ["old.csv"]))
        with mock.patch.object(openalex.os, "access", return_value=False):  # a folder that takes no second file
            with self.assertRaises(KeyboardInterrupt):
                openalex.write(openalex.Run(), args, rows())
            self.assertEqual(old.read_text(), "mine")
            openalex.write(openalex.Run(), args, [{"id": "W1"}])
            self.assertEqual(old.read_text(), "id\nW1\n")
        link, target = Path(folder.name, "link.csv"), Path(folder.name, "old.csv")
        link.symlink_to(target)
        openalex.write(openalex.Run(), openalex.arguments(["get", "W1", "--out", str(link)]), [{"id": "W1"}])
        self.assertEqual((link.is_symlink(), target.read_text()), (True, "id\nW1\n"))

    def test_one_header_when_two_commands_start_a_log(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        args = openalex.arguments(["list", "works", "--log", str(Path(folder.name, "log.md"))])
        with mock.patch.object(openalex.Path, "exists", return_value=False):  # what both see at the same moment
            for name in ("one", "two"):
                openalex.log(args, [(name, "trust | x", 5, 1)])
        lines = Path(args.log).read_text().splitlines()
        self.assertEqual((len(lines), lines[0][:5], lines[3].count("two")), (4, "| UTC", 1))

    def test_documented_commands_parse(self):
        commands = list(documented())
        self.assertGreater(len(commands), 30)
        for argv in commands:
            with self.subTest(argv):
                openalex.arguments(argv)


@unittest.skipUnless(os.environ.get("OPENALEX_LIVE"), "set OPENALEX_LIVE=1")
class LiveTest(unittest.TestCase):
    def test_documented_commands_run(self):
        for argv in documented():
            if argv[0] == "oql":
                argv = [*argv[:2], "--check"]  # free
            elif "-" in argv:  # reads stdin
                continue
            elif argv[0] == "list" and "--sample" not in argv and "--group-by" not in argv:
                argv = [*argv, "--limit", "1"]
            argv = [a if not a.endswith((".csv", ".jsonl")) else os.devnull for a in argv]
            err = io.StringIO()
            with self.subTest(argv), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(openalex.main(argv), 0, err.getvalue())


if __name__ == "__main__":
    unittest.main()
