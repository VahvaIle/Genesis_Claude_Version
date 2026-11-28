import datetime as dt
import json
import unittest

from genesis import catalogue, db, extract
from genesis.llm import FakeLLM, LLMError

CAT = {"services": [{"id": "architecture", "name": "Architecture"},
                    {"id": "consulting", "name": "Consulting"}]}

TEXT = ("Kasvatuksen ja koulutuksen toimiala esittää, että Kalasataman uuden peruskoulun "
        "hankesuunnitelma hyväksytään. Hankkeen enimmäishinta on 32 miljoonaa euroa. "
        "Rakentaminen alkaa vuonna 2027 ja koulu valmistuu elokuussa 2029.")
QUOTE = "Hankkeen enimmäishinta on 32 miljoonaa euroa."


def add_chunk(conn, text=TEXT, doc_type="meeting_minutes", published_at="2026-10-01",
              relevant=True, seq=1, department="Education Division"):
    doc = conn.execute(
        "INSERT INTO raw_documents(url, content_hash, doc_type, org, department, published_at, retrieved_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (f"https://paatokset.hel.fi/doc{seq}", f"hash{seq}-{doc_type}-{published_at}", doc_type,
         "City of Helsinki", department, published_at, db.now()),
    ).lastrowid
    return conn.execute(
        "INSERT INTO document_chunks(document_id, seq, text, page, keyword_hit, filter_result, filtered_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (doc, seq, text, 3, 1, json.dumps({"relevant": relevant, "method": "llm"}), db.now()),
    ).lastrowid


def signal(**over):
    s = {"project_name": "New primary school, Kalasatama", "organization": None, "department": None,
         "category": "education_building", "signal_stage": "planning",
         "summary_en": "Project plan for a new school.",
         "expected_timeline": {"planning_start": None, "procurement": "2027", "completion": "2029-08"},
         "estimated_budget_eur": 32000000, "budget_confidence": "stated",
         "services_needed": ["architecture", "plumbing"],
         "evidence": [{"quote_original": QUOTE, "quote_en": "Max price is EUR 32 million."}],
         "contact_hint": "Education Division", "confidence": 0.8}
    s.update(over)
    return s


def signals(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM signals ORDER BY id")]


class ExtractTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def run_with(self, responder, limit=None):
        llm = FakeLLM(self.conn, responder)
        return extract.run(self.conn, llm, CAT, limit=limit), llm

    def test_stores_valid_rejects_hallucinated_quote(self):
        cid = add_chunk(self.conn)
        bad = signal(project_name="Fake", evidence=[{"quote_original": "Tätä lausetta ei ole tekstissä lainkaan."}])
        stats, llm = self.run_with(lambda n, v: {"signals": [signal(), bad]})
        rows = signals(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["signals_stored"], 1)
        self.assertEqual(stats["rejected"], {"no evidence quote found verbatim in source": 1})
        sig = json.loads(rows[0]["signal"])
        self.assertEqual(sig["services_needed"], ["architecture"])  # 'plumbing' not in catalogue
        self.assertEqual(sig["organization"], "City of Helsinki")  # default from document
        self.assertEqual(sig["department"], "Education Division")
        self.assertEqual(sig["evidence"][0]["source_url"], "https://paatokset.hel.fi/doc1")
        self.assertEqual(sig["evidence"][0]["page"], 3)
        self.assertEqual(sig["signal_stage"], "planning")
        self.assertEqual(rows[0]["earliest_date"], "2027-01-01")
        self.assertEqual(rows[0]["prompt_version"], llm.prompt("extract").version)
        self.assertEqual(sig["signal_id"], rows[0]["signal_id"])
        ch = self.conn.execute("SELECT extracted_at, extract_error FROM document_chunks WHERE id=?", (cid,)).fetchone()
        self.assertIsNotNone(ch["extracted_at"])
        self.assertIsNone(ch["extract_error"])
        self.assertIn("architecture", llm.calls[0][1]["service_catalogue"])

    def test_signal_ids_unique_and_formatted(self):
        add_chunk(self.conn, seq=1)
        add_chunk(self.conn, seq=2)
        self.run_with(lambda n, v: {"signals": [signal(), signal(project_name="Other")]})
        ids = [r["signal_id"] for r in signals(self.conn)]
        self.assertEqual(len(ids), 4)
        self.assertEqual(len(set(ids)), 4)
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y_%m_%d")
        for i, sid in enumerate(ids, 1):
            self.assertRegex(sid, rf"^sig_{today}_\d{{4}}$")
            self.assertTrue(sid.endswith(f"{i:04d}"))

    def test_idempotent_and_skips_irrelevant(self):
        add_chunk(self.conn, seq=1)
        add_chunk(self.conn, seq=2, relevant=False)
        stats, llm = self.run_with(lambda n, v: {"signals": [signal()]})
        self.assertEqual(len(llm.calls), 1)
        stats, llm = self.run_with(lambda n, v: self.fail("no calls expected"))
        self.assertEqual(stats["llm_calls"], 0)

    def test_agenda_downgrade(self):
        add_chunk(self.conn, seq=1, doc_type="agenda")
        future = (dt.date.today() + dt.timedelta(days=30)).isoformat()
        add_chunk(self.conn, seq=2, doc_type="meeting_minutes", published_at=future)
        add_chunk(self.conn, seq=3, doc_type="agenda")
        add_chunk(self.conn, seq=4, doc_type="meeting_minutes", published_at="2026-01-01")

        def responder(n, v):
            stage = "budgeted" if v["url"].endswith("doc3") else "procurement_coming"
            return {"signals": [signal(signal_stage=stage)]}

        stats, _ = self.run_with(responder)
        stages = [json.loads(r["signal"])["signal_stage"] for r in signals(self.conn)]
        self.assertEqual(stages, ["need_identified", "need_identified", "budgeted", "procurement_coming"])
        self.assertEqual(stats["stage_downgraded"], 2)

    def test_low_confidence_dropped(self):
        add_chunk(self.conn)
        stats, _ = self.run_with(lambda n, v: {"signals": [signal(confidence=0.1)]})
        self.assertEqual(signals(self.conn), [])
        self.assertEqual(stats["low_confidence"], 1)

    def test_long_chunk_sent_whole(self):
        long = TEXT + " " + ("Lisätietoja hankkeesta. " * 2000)
        add_chunk(self.conn, text=long)
        stats, llm = self.run_with(lambda n, v: {"signals": [signal()]})
        self.assertEqual(llm.calls[0][1]["text"], long)
        self.assertEqual(stats["signals_stored"], 1)

    def test_fatal_error_propagates(self):
        add_chunk(self.conn)

        def boom(n, v):
            raise LLMError("unauthorised", fatal=True, status_code=401)

        with self.assertRaises(LLMError):
            self.run_with(boom)

    def test_transient_errors_retry_then_give_up(self):
        cid = add_chunk(self.conn)

        def flaky(n, v):
            raise LLMError("timeout")

        for attempt in (1, 2):
            stats, _ = self.run_with(flaky)
            row = self.conn.execute("SELECT * FROM document_chunks WHERE id=?", (cid,)).fetchone()
            self.assertIsNone(row["extracted_at"])
            self.assertTrue(row["extract_error"].startswith(f"attempt {attempt}:"))
        stats, _ = self.run_with(lambda n, v: {"no": "signals"})  # bad shape = 3rd failure
        row = self.conn.execute("SELECT * FROM document_chunks WHERE id=?", (cid,)).fetchone()
        self.assertIsNotNone(row["extracted_at"])
        self.assertTrue(row["extract_error"].startswith("gave up after 3 attempts"))
        self.assertEqual(stats["gave_up"], 1)
        stats, llm = self.run_with(lambda n, v: self.fail("no more retries"))
        self.assertEqual(llm.calls, [])

    def test_real_catalogue_renders(self):
        add_chunk(self.conn)
        llm = FakeLLM(self.conn, lambda n, v: {"signals": []})
        stats = extract.run(self.conn, llm, catalogue.load())
        self.assertEqual((stats["chunks"], stats["signals_stored"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
