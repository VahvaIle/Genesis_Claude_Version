import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from genesis import collect, db, fetch, read
from genesis.adapters.helsinki_ahjo import HelsinkiAhjo
from tests.test_read import make_pdf

FIX = Path(__file__).parent / "fixtures" / "helsinki"
BASE = "https://paatokset.hel.fi"
ARCHIVE0 = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat?year=2026&page=0"
ARCHIVE1 = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat?year=2026&page=1"
MINUTES = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat/00400202640"
AGENDA = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat/00400202641"
GONE = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat/00400202639"
ITEM = f"{BASE}/fi/asia/hel-2026-006394/fdb03795-5979-4234-a17e-0de94726b86d"
AGENDA_ITEM = f"{BASE}/fi/asia/hel-2026-012955/1a8f829b-f7cf-4b06-aeec-f134aea32a21"
FORMAL = f"{BASE}/fi/asia/345f46b5-ce0d-4f2f-9c17-61d0f0b429da"
PLAN1 = "https://ahjojulkaisu.hel.fi/EE0D2271-19FD-CF28-9F94-A13A16100001.pdf"
PLAN2 = "https://ahjojulkaisu.hel.fi/8B74E408-9871-CAEC-9F08-9ECA24B00003.pdf"
STATEMENT = "https://ahjojulkaisu.hel.fi/23369612-E30B-CCBD-9607-A15453200000.pdf"
SOPHIE_PLAN = "https://ahjojulkaisu.hel.fi/53F88B62-4B4F-C2A1-8A5E-9A3A3E700000.pdf"
EVIL = "https://paatokset.hel.fi.evil.example.com/fi/asia/hel-2026-1"
PDF = "https://ahjojulkaisu.hel.fi/53F88B62.pdf"

HTML = "text/html; charset=utf-8"
PLAN_PDF = make_pdf([["Hankesuunnitelma Kankarepuiston lisatilat ja paviljonki"],
                     ["Kustannusarvio 1 200 000 euroa, rakentaminen vuonna 2027"]])
PAGES = {
    ARCHIVE0: (HTML, "archive_kaupunginhallitus_2026_p0.html"),
    ARCHIVE1: (HTML, "archive_empty.html"),
    MINUTES: (HTML, "meeting_minutes.html"),
    AGENDA: (HTML, "meeting_agenda.html"),
    ITEM: (HTML, "item_decision.html"),
    AGENDA_ITEM: (HTML, "item_agenda.html"),
    FORMAL: (HTML, "item_formal.html"),
    PLAN1: ("application/pdf", PLAN_PDF),
    PLAN2: ("application/pdf", make_pdf([["Hankesuunnitelma Lansi-Herttoniemen vaistotilat paviljonki"]])),
    STATEMENT: ("application/pdf", make_pdf([[], []])),      # scanned: no text layer
}
CONFIG = {"adapter": "helsinki_ahjo", "org": "City of Helsinki",
          "bodies": [{"slug": "kaupunginhallitus", "name": "Kaupunginhallitus"}],
          "from_year": 2026, "to_year": 2026, "_today": dt.date(2026, 11, 28)}


def http_error(code):
    resp = requests.Response()
    resp.status_code = code
    return requests.HTTPError(f"{code} Client Error", response=resp)


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raw_dir = Path(self.tmp.name) / "raw"
        self.conn = db.connect(":memory:")
        self.calls = []

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def fake_get(self, hosts, url):
        self.calls.append(url)
        if not fetch.permitted(hosts, url):
            raise AssertionError(f"collector requested a non-allowlisted URL: {url}")
        if url not in PAGES:
            raise http_error(404)
        ctype, body = PAGES[url]
        return url, ctype, body if isinstance(body, bytes) else (FIX / body).read_bytes()

    def run_collect(self, limit=200, **kw):
        kw.setdefault("configs", [CONFIG])
        return collect.run(self.conn, limit=limit, get=self.fake_get, raw_dir=self.raw_dir, **kw)

    def queue(self):
        return {r["url"]: r for r in self.conn.execute("SELECT * FROM crawl_queue")}

    def docs(self):
        return {r["url"]: r for r in self.conn.execute("SELECT * FROM raw_documents")}

    def test_concurrent_fetch_same_result_as_sequential(self):
        seq = self.run_collect()
        seq_docs, seq_queue = set(self.docs()), {u: r["status"] for u, r in self.queue().items()}
        self.conn.close()
        self.conn = db.connect(":memory:")
        par = self.run_collect(fetch_workers_n=3)
        self.assertEqual(par["fetch_workers"], 3)
        self.assertEqual(set(self.docs()), seq_docs)
        self.assertEqual({u: r["status"] for u, r in self.queue().items()}, seq_queue)
        self.assertEqual((par["new_documents"], par["fetched"]), (seq["new_documents"], seq["fetched"]))

    def test_full_crawl_from_fixtures(self):
        stats = self.run_collect()
        q, d = self.queue(), self.docs()
        # archive -> meetings -> items -> attachments, all in one run by priority.
        self.assertEqual(stats["by_kind"]["archive"], 2)
        self.assertEqual(stats["by_kind"]["meeting"], 3)
        self.assertEqual(self.calls[0], ARCHIVE0)
        # Depth-first: the first meeting is fetched before the next archive page.
        self.assertRegex(self.calls[1], r"/asiakirjat/\d{11}$")
        self.assertLess(self.calls.index(ITEM), self.calls.index(ARCHIVE1))
        self.assertLess(self.calls.index(ITEM), self.calls.index(PLAN1))
        self.assertEqual(stats["backlog"]["total_pending"], 0)
        self.assertEqual(stats["documents_by_type"], {"decision": 2, "agenda": 1, "attachment": 3})
        self.assertEqual(stats["new_documents"], 6)
        self.assertEqual((stats["rule_kept"], stats["rule_dropped"]), (2, 1))
        self.assertEqual(stats["parse_failures"], 0)
        # Item page: clean text, case fields, rule_result; no raw file by default.
        item = d[ITEM]
        self.assertEqual((item["doc_type"], item["case_id"], item["meeting_date"], item["published_at"], item["body"]),
                         ("decision", "HEL 2026-006394", "2026-11-23", "2026-11-23", "Kaupunginhallitus"))
        self.assertTrue(item["item_title"].startswith("Kasvatuksen ja koulutuksen toimialan"))
        self.assertEqual(len(json.loads(item["case_history"])), 8)
        self.assertIn("Esittelijän perustelut", item["text"])
        self.assertIsNone(item["file_path"])
        self.assertIsNone(item["read_at"])
        rule = json.loads(item["rule_result"])
        self.assertEqual((rule["keep"], rule["project_hint"]), (True, True))
        formal = d[FORMAL]
        self.assertEqual(json.loads(formal["rule_result"])["keep"], False)
        self.assertEqual(d[AGENDA_ITEM]["doc_type"], "agenda")
        # Attachments link to their item, carry the case id; text in DB, no file unless scanned.
        plan = d[PLAN1]
        self.assertEqual((plan["attachment_of"], plan["case_id"], plan["doc_type"]), (item["id"], "HEL 2026-006394", "attachment"))
        self.assertTrue(plan["text"].startswith("[page 1]"))
        self.assertIsNone(plan["file_path"])
        self.assertIsNone(plan["rule_result"])
        scan = d[STATEMENT]
        self.assertIsNone(scan["text"])
        self.assertTrue(Path(scan["file_path"]).exists())               # raw kept so step 2 can OCR / flag it
        # Formal item: no attachments or history were followed; whole-meeting PDFs never requested.
        self.assertFalse(any("9AE49239" in u or "AB3A04DA" in u for u in self.calls))
        # Missing pages (404) are given up at once; history links of other bodies were enqueued.
        self.assertEqual((q[GONE]["status"], q[GONE]["attempts"]), ("error", collect.MAX_ATTEMPTS))
        hist = [r for r in q.values() if r["kind"] == "item" and r["priority"] % 100 == 4]
        self.assertGreaterEqual(len(hist), 4)
        self.assertGreater(stats["gave_up"], 0)
        self.assertEqual(stats["error_count"], len([r for r in q.values() if r["status"] == "error"]))
        # Refresh bookkeeping: open archive page 0 and the agenda meeting refresh; minutes are final.
        self.assertIsNotNone(q[ARCHIVE0]["refresh_after"])
        self.assertIsNone(q[ARCHIVE1]["refresh_after"])
        self.assertIsNotNone(q[AGENDA]["refresh_after"])
        self.assertIsNone(q[MINUTES]["refresh_after"])
        self.assertEqual(json.loads(q[MINUTES]["meta"])["meeting"], "42/2026")
        source = self.conn.execute("SELECT * FROM sources").fetchone()
        self.assertEqual((source["adapter_type"], source["org"]), ("helsinki_ahjo", "City of Helsinki"))
        self.assertEqual({r["source_id"] for r in d.values()}, {source["id"]})
        self.assertFalse(self.raw_dir.exists() and any(p.suffix == ".html" for p in self.raw_dir.rglob("*")))

        # Step 2: item pages are not re-parsed; the dropped formal item gets no chunks.
        rstats = read.run(self.conn)
        self.assertEqual(rstats["skipped_by_rule"], 1)
        self.assertEqual(rstats["needs_ocr"], 1)
        self.assertEqual(rstats["errors"], [])
        chunks = self.conn.execute("SELECT * FROM document_chunks WHERE document_id=?", (item["id"],)).fetchall()
        self.assertGreaterEqual(len(chunks), 1)
        self.assertTrue(chunks[0]["section_title"].startswith("Kasvatuksen ja koulutuksen toimialan"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM document_chunks WHERE document_id=?",
                                           (formal["id"],)).fetchone()[0], 0)

    def test_incremental_rerun_refresh_and_dedupe(self):
        self.run_collect()
        self.calls.clear()
        second = self.run_collect()
        self.assertEqual(second["fetched"], 0)                          # nothing due, nothing new
        self.assertEqual(self.calls, [])
        # Refresh due: the agenda meeting page is fetched again; known items are not re-enqueued.
        self.conn.execute("UPDATE crawl_queue SET refresh_after='2000-01-01T00:00:00+00:00' WHERE url=?", (AGENDA,))
        third = self.run_collect()
        self.assertEqual((third["refreshed"], third["fetched"], third["enqueued"]), (1, 1, 0))
        # An unchanged item page fetched again is a duplicate (hash of url + clean text).
        self.conn.execute("UPDATE crawl_queue SET status='pending' WHERE url=?", (ITEM,))
        fourth = self.run_collect()
        self.assertEqual((fourth["new_documents"], fourth["duplicates"]), (0, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM raw_documents WHERE url=?", (ITEM,)).fetchone()[0], 1)

    def test_limit_and_time_budget(self):
        stats = self.run_collect(limit=3)
        self.assertEqual(stats["fetched"], 3)
        self.assertGreater(stats["backlog"]["total_pending"], 0)
        self.assertIn("meeting", stats["queue_pending"])
        stats = self.run_collect(time_budget_s=0)
        self.assertEqual(stats["fetched"], 0)
        self.assertEqual(stats["note"], "time budget reached")

    def test_transient_errors_retried_then_given_up(self):
        def flaky(hosts, url):
            if url == MINUTES:
                raise requests.ConnectionError("connection reset")
            return self.fake_get(hosts, url)
        for attempt in range(1, collect.MAX_ATTEMPTS + 1):
            stats = collect.run(self.conn, limit=200, get=flaky, raw_dir=self.raw_dir, configs=[CONFIG])
            row = self.queue()[MINUTES]
            self.assertEqual((row["status"], row["attempts"]), ("error", attempt))
            self.assertIn("connection reset", row["last_error"])
        self.assertEqual(stats["retried"], 1)
        stats = collect.run(self.conn, limit=200, get=flaky, raw_dir=self.raw_dir, configs=[CONFIG])
        self.assertEqual(stats["retried"], 0)                           # gave up after MAX_ATTEMPTS

    def test_parse_failure_recorded(self):
        with patch.object(HelsinkiAhjo, "handle_meeting", side_effect=RuntimeError("layout changed")):
            stats = self.run_collect()
        self.assertEqual(stats["parse_failures"], 2)          # meeting 639 is a 404, not a parse
        self.assertTrue(self.queue()[MINUTES]["last_error"].startswith("parse: RuntimeError"))

    def test_keep_raw_writes_files(self):
        self.run_collect(keep_raw=True)
        item = self.docs()[ITEM]
        self.assertTrue(item["file_path"].endswith(".html"))
        self.assertTrue(Path(item["file_path"]).exists())
        self.assertIsNotNone(item["text"])

    def test_configs_from_directory(self):
        src = Path(self.tmp.name) / "sources"
        src.mkdir()
        (src / "helsinki.json").write_text(json.dumps({**CONFIG, "_today": None, "from_year": 2026, "to_year": 2026}),
                                           encoding="utf-8")
        (src / "off.json").write_text(json.dumps([{"adapter": "helsinki_ahjo", "enabled": False, "bodies": ["x"]}]),
                                      encoding="utf-8")
        self.assertEqual(len(collect.load_configs(src)), 1)
        stats = collect.run(self.conn, limit=1, get=self.fake_get, raw_dir=self.raw_dir, sources_dir=src)
        self.assertEqual(stats["fetched"], 1)
        empty = collect.run(self.conn, limit=1, get=self.fake_get, sources_dir=Path(self.tmp.name) / "none")
        self.assertEqual(empty["fetched"], 0)
        self.assertIn("no enabled source configs", empty["note"])

    def test_repo_config_is_valid(self):
        configs = collect.load_configs("config/sources")
        ahjo = [c for c in configs if c["adapter"] == "helsinki_ahjo"]
        self.assertEqual(len(ahjo), 1)
        a = collect.make_adapter(ahjo[0])
        slugs = [b["slug"] for b in a.bodies]
        self.assertIn("kaupunginhallitus", slugs)
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(a.years[-1], 2023)
        for cfg in configs:                                             # every repo config has a registered adapter
            self.assertEqual(collect.make_adapter(cfg).name, cfg["adapter"])

    def test_unknown_adapter_reported_not_fatal(self):
        stats = self.run_collect(limit=1, configs=[{"adapter": "no_such_adapter", "_file": "x.json"}, CONFIG])
        self.assertEqual(stats["fetched"], 1)
        self.assertEqual(stats["adapters"], ["helsinki_ahjo"])
        self.assertIn("no_such_adapter", stats["config_errors"][0]["error"])

    def test_backlog(self):
        self.run_collect(limit=2)
        b = collect.backlog(self.conn)
        self.assertEqual((b["done"]["archive"], b["done"]["meeting"]), (1, 1))   # depth-first
        self.assertEqual(b["total_pending"], sum(b["pending"].values()))


class FetchTests(unittest.TestCase):
    def test_allowlist(self):
        hosts = HelsinkiAhjo.hosts
        self.assertTrue(fetch.permitted(hosts, ARCHIVE0))
        self.assertTrue(fetch.permitted("Helsinki", ARCHIVE0))           # legacy city-name API
        for bad in (EVIL, "http://paatokset.hel.fi/fi/asia/hel-2026-2", "https://user:pw@paatokset.hel.fi/fi",
                    "https://www.hel.fi/fi"):
            self.assertFalse(fetch.permitted(hosts, bad), bad)
        with patch("genesis.fetch.SESSION") as session:
            with self.assertRaisesRegex(ValueError, "allowlist"):
                fetch.get(hosts, EVIL)
            with self.assertRaisesRegex(ValueError, "allowlist"):
                fetch.get("Helsinki", EVIL)
            session.get.assert_not_called()

    def test_redirect_off_allowlist_rejected(self):
        response = MagicMock(is_redirect=True, headers={"Location": "https://evil.example.com/x.pdf"})
        response.__enter__.return_value = response
        with patch("genesis.fetch.SESSION") as session, patch("genesis.fetch.time.sleep"):
            session.get.return_value = response
            with self.assertRaisesRegex(ValueError, "allowlist"):
                fetch.get(HelsinkiAhjo.hosts, PDF)
            self.assertEqual(session.get.call_count, 1)

    def test_size_cap(self):
        response = MagicMock(is_redirect=False, headers={"Content-Type": "application/pdf"})
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([b"x" * 65536] * 400)
        with patch("genesis.fetch.SESSION") as session, patch("genesis.fetch.time.sleep"):
            session.get.return_value = response
            with self.assertRaisesRegex(ValueError, "25 MB"):
                fetch.get("Helsinki", PDF)


if __name__ == "__main__":
    unittest.main()
