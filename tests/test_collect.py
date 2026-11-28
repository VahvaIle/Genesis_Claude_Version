import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from genesis import collect, db, fetch, read
from tests.test_read import make_pdf

SEED = "https://paatokset.hel.fi/fi"
DECISION = "https://paatokset.hel.fi/fi/asia/hel-2026-012955/1a8f"
MEETING = "https://paatokset.hel.fi/fi/paattajat/kaupunginhallitus/asiakirjat/00400202640"
PDF = "https://ahjojulkaisu.hel.fi/53F88B62.pdf"
SCAN = "https://ahjojulkaisu.hel.fi/SCANNED.pdf"
EVIL = "https://paatokset.hel.fi.evil.example.com/fi/asia/hel-2026-1"
PLAIN = "http://paatokset.hel.fi/fi/asia/hel-2026-2"
CASE = "https://paatokset.hel.fi/fi/asia/hel-2026-012955"   # case overview, followed by helsinki.collect

PAGES = {
    SEED: ("text/html; charset=utf-8", f"""<html><main>
        <a href="{DECISION}">Sophie Mannerheimin koulun hankesuunnitelma</a>
        <a href="{MEETING}">Pöytäkirja 42 - 2026</a>
        <a href="{EVIL}">Ulkopuolinen</a><a href="{PLAIN}">http</a></main></html>""".encode()),
    DECISION: ("text/html; charset=utf-8", f"""<html><head>
        <title>V 16.12.2026, Sophie Mannerheimin pääkoulun hankesuunnitelma – Kasvatus- ja koulutuslautakunta | Päätökset | Helsingin kaupunki</title>
        <meta property="article:published_time" content="2026-11-26T13:53:51+0200"></head><body><main>
        <h2>Sophie Mannerheimin pääkoulun hankesuunnitelma</h2>
        <p>Kaupunginvaltuusto hyväksyy hankesuunnitelman, jonka enimmäishinta-arvio on 19 997 000 euroa.</p>
        <a href="{PDF}">1. Hankesuunnitelma 5.10.2026 Sophie Mannerheimin koulu</a>
        <a href="{SCAN}">2. Skannattu liite</a></main></body></html>""".encode()),
    MEETING: ("text/html; charset=utf-8", """<html><head><title>Kaupunginhallitus 42/2026 | Päätökset | Helsingin kaupunki</title></head>
        <body><main><h1>Pöytäkirja</h1><p>Kaupunginhallitus 42/2026. Kokousaika 23.11.2026. Asialista: hankesuunnitelmat.</p></main></body></html>""".encode()),
    PDF: ("application/pdf", make_pdf([["Hankesuunnitelma Sophie Mannerheimin koulu perusparannus ja laajennus"],
                                        ["Kustannusarvio 19 997 000 euroa ja rakentaminen vuosina 2027-2029"]])),
    SCAN: ("application/pdf", make_pdf([[], []])),
    CASE: ("text/html", b"<main>Asia</main>"),
}


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raw_dir = Path(self.tmp.name) / "raw"
        self.conn = db.connect(":memory:")
        self.calls = []

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def fake_get(self, city, url):
        self.calls.append(url)
        if not fetch.permitted(city, url):
            raise AssertionError(f"crawler requested a non-allowlisted URL: {url}")
        ctype, raw = PAGES[url]
        return url, ctype, raw

    def run_collect(self, **kw):
        return collect.run(self.conn, limit=20, get=self.fake_get, raw_dir=self.raw_dir, seeds=[SEED],
                           legacy_frontier=None, **kw)

    def test_collect_stores_raw_documents(self):
        stats = self.run_collect()
        self.assertEqual(stats["errors"], [])
        self.assertEqual(stats["new_documents"], 4)       # decision, meeting, text PDF, scanned PDF
        self.assertEqual(stats["visited"], 6)
        rows = {r["url"]: r for r in self.conn.execute("SELECT * FROM raw_documents")}
        self.assertNotIn(SEED, rows)                       # index pages are not documents
        d = rows[DECISION]
        self.assertEqual(d["doc_type"], "decision")
        self.assertEqual(d["org"], "City of Helsinki")
        self.assertEqual(d["department"], "Kasvatus- ja koulutuslautakunta")
        self.assertEqual(d["title"], "V 16.12.2026, Sophie Mannerheimin pääkoulun hankesuunnitelma")
        self.assertEqual(d["published_at"], "2026-11-26")
        self.assertIsNone(d["read_at"])
        m = rows[MEETING]
        self.assertEqual(m["doc_type"], "meeting_minutes")
        self.assertEqual(m["department"], "Kaupunginhallitus")
        self.assertIsNone(m["published_at"])
        p = rows[PDF]
        self.assertEqual(p["doc_type"], "attachment")
        self.assertEqual(p["title"], "Hankesuunnitelma 5.10.2026 Sophie Mannerheimin koulu")
        self.assertEqual(p["department"], "Kasvatus- ja koulutuslautakunta")
        self.assertTrue(p["file_path"].endswith(f"{p['content_hash']}.pdf"))
        self.assertEqual(Path(p["file_path"]).read_bytes(), PAGES[PDF][1])
        self.assertEqual(Path(p["file_path"]).parent.name, p["content_hash"][:2])
        self.assertTrue(d["file_path"].endswith(".html"))
        source = self.conn.execute("SELECT * FROM sources").fetchone()
        self.assertEqual((source["url"], source["adapter_type"], source["org"]), (SEED, "helsinki_portal", "City of Helsinki"))
        self.assertEqual({r["source_id"] for r in rows.values()}, {source["id"]})
        # Step 2 reads them; the scanned PDF is flagged, not retried.
        stats = read.run(self.conn)
        self.assertEqual(stats["needs_ocr"], 1)
        self.assertEqual(stats["errors"], [])
        self.assertGreaterEqual(stats["chunks"], 3)

    def test_dedupe_by_hash_and_frontier_persisted(self):
        first = self.run_collect()
        self.assertEqual(first["new_documents"], 4)
        state = db.get_state(self.conn, "helsinki_frontier")
        self.assertIn(DECISION, state["checked"])
        # Resumed crawl: already-checked pages are not refetched.
        self.calls.clear()
        second = self.run_collect()
        self.assertEqual(second["new_documents"], 0)
        self.assertNotIn(DECISION, self.calls)
        # Fresh frontier: everything is refetched, but identical bytes are never stored twice.
        db.set_state(self.conn, "helsinki_frontier", {})
        third = self.run_collect()
        self.assertEqual(third["new_documents"], 0)
        self.assertEqual(third["duplicates"], 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM raw_documents").fetchone()[0], 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)

    def test_allowlist_enforced(self):
        self.run_collect()
        self.assertNotIn(EVIL, self.calls)
        self.assertNotIn(PLAIN, self.calls)
        self.assertFalse(fetch.permitted("Helsinki", EVIL))
        self.assertFalse(fetch.permitted("Helsinki", PLAIN))
        self.assertFalse(fetch.permitted("Helsinki", "https://user:pw@paatokset.hel.fi/fi"))
        with patch("genesis.fetch.SESSION") as session:
            with self.assertRaisesRegex(ValueError, "allowlist"):
                fetch.get("Helsinki", EVIL)
            session.get.assert_not_called()

    def test_redirect_off_allowlist_rejected(self):
        response = MagicMock(is_redirect=True, headers={"Location": "https://evil.example.com/x.pdf"})
        response.__enter__.return_value = response
        with patch("genesis.fetch.SESSION") as session, patch("genesis.fetch.time.sleep"):
            session.get.return_value = response
            with self.assertRaisesRegex(ValueError, "allowlist"):
                fetch.get("Helsinki", PDF)
            self.assertEqual(session.get.call_count, 1)

    def test_size_cap(self):
        response = MagicMock(is_redirect=False, headers={"Content-Type": "application/pdf"})
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([b"x" * 65536] * 400)
        with patch("genesis.fetch.SESSION") as session, patch("genesis.fetch.time.sleep"):
            session.get.return_value = response
            with self.assertRaisesRegex(ValueError, "25 MB"):
                fetch.get("Helsinki", PDF)

    def test_legacy_frontier_migrated(self):
        legacy = Path(self.tmp.name) / "helsinki_frontier.json"
        legacy.write_text(json.dumps({"checked": {DECISION: "2999-01-01"}, "pending": [], "ranks": {}}), encoding="utf-8")
        collect.run(self.conn, limit=20, get=self.fake_get, raw_dir=self.raw_dir, seeds=[SEED], legacy_frontier=legacy)
        self.assertNotIn(DECISION, self.calls)            # migrated "checked" entry respected
        self.assertIn(DECISION, db.get_state(self.conn, "helsinki_frontier")["checked"])

    def test_fetch_errors_reported(self):
        def broken(city, url):
            if url == DECISION:
                raise ValueError("HTTP 503")
            return self.fake_get(city, url)
        stats = collect.run(self.conn, limit=20, get=broken, raw_dir=self.raw_dir, seeds=[SEED], legacy_frontier=None)
        self.assertEqual(stats["errors"], [{"url": DECISION, "error": "HTTP 503"}])
        self.assertIn(DECISION, db.get_state(self.conn, "helsinki_frontier")["pending"])  # retried next run


if __name__ == "__main__":
    unittest.main()
