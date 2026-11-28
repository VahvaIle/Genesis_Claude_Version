import json
import unittest

from genesis import db, merge
from genesis.llm import FakeLLM, LLMError

_n = [0]


def add_signal(conn, name, stage, *, quote, url, doc_date, org="City of Helsinki", summary=None,
               category="education_building", timeline=None, budget=None, services=None,
               department="Education Division", chunk_id=None, confidence=0.8):
    """Insert a source document + chunk + signal row; returns signals.id."""
    _n[0] += 1
    n = _n[0]
    if chunk_id is None:
        doc = conn.execute(
            "INSERT INTO raw_documents(url, content_hash, org, retrieved_at, published_at, doc_type)"
            " VALUES (?,?,?,?,?,?)", (url, f"h{n}", org, "2026-01-01T00:00:00+00:00", doc_date,
                                       "meeting_minutes")).lastrowid
        chunk_id = conn.execute("INSERT INTO document_chunks(document_id, seq, text) VALUES (?,?,?)",
                                (doc, 0, quote)).lastrowid
    timeline = timeline or {"planning_start": None, "procurement": None, "completion": None}
    sig = {
        "signal_id": f"sig_2026_01_01_{n:04d}", "project_name": name, "organization": org,
        "department": department, "category": category, "signal_stage": stage,
        "summary_en": summary or name, "expected_timeline": timeline,
        "earliest_date": None, "estimated_budget_eur": budget,
        "budget_confidence": "stated" if budget else "not_stated",
        "services_needed": services or [], "contact_hint": None, "confidence": confidence,
        "evidence": [{"quote_original": quote, "quote_en": None, "source_url": url,
                      "document_type": "meeting_minutes", "document_date": doc_date, "page": None}],
        "relevance_score": None, "suggested_action": None,
    }
    from genesis.signals import earliest_date
    sig["earliest_date"] = earliest_date(timeline)
    return conn.execute(
        "INSERT INTO signals(signal_id, chunk_id, signal, confidence, earliest_date, prompt_version, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (sig["signal_id"], chunk_id, json.dumps(sig), confidence, sig["earliest_date"], "extract-v1",
         f"2026-01-01T00:00:{n % 60:02d}+00:00")).lastrowid


def school_signals(conn):
    a = add_signal(conn, "Pasilan peruskoulun peruskorjaus", "need_identified",
                   quote="Pasilan peruskoulun tilat ovat huonokuntoiset ja vaativat peruskorjauksen.",
                   url="https://paatokset.hel.fi/a", doc_date="2026-02-10",
                   summary="Renovation need of Pasila comprehensive school",
                   timeline={"planning_start": "2026", "procurement": None, "completion": None})
    b = add_signal(conn, "Pasilan peruskoulu, peruskorjaus", "budgeted",
                   quote="Pasilan peruskoulun peruskorjaukseen varataan 12 milj. euroa vuodelle 2027.",
                   url="https://paatokset.hel.fi/b", doc_date="2026-09-01",
                   summary="Budget reserved for Pasila school renovation", budget=12_000_000,
                   timeline={"planning_start": None, "procurement": "2027", "completion": "2029"},
                   services=["architecture"])
    return a, b


def yes(name, values):
    return {"same_project": True, "reason": "same school"}


def no(name, values):
    return {"same_project": False, "reason": "different"}


class EmbedTest(unittest.TestCase):
    def test_deterministic_normalised(self):
        v = merge.embed("Pasilan peruskoulu")
        self.assertEqual(v, merge.embed("Pasilan peruskoulu"))
        self.assertEqual(len(v), merge.DIMS)
        self.assertAlmostEqual(sum(x * x for x in v), 1.0, places=3)
        self.assertEqual(merge.embed(""), [0.0] * merge.DIMS)

    def test_inflection_closer_than_unrelated(self):
        a = merge.embed("Pasilan peruskoulun peruskorjaus")
        b = merge.embed("Pasilan peruskoulu peruskorjaukseen")
        c = merge.embed("Kalasataman raitiotien rakentaminen")
        self.assertGreater(merge.cosine(a, b), 0.5)
        self.assertLess(merge.cosine(a, c), 0.2)


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_same_school_two_documents_one_project(self):
        school_signals(self.conn)
        llm = FakeLLM(self.conn, yes)
        stats = merge.run(self.conn, llm)
        self.assertEqual(stats["created"], 1)
        self.assertEqual(stats["merged"], 1)
        projects = self.conn.execute("SELECT * FROM projects").fetchall()
        self.assertEqual(len(projects), 1)
        p = projects[0]
        self.assertEqual(p["current_stage"], "budgeted")
        self.assertEqual(p["earliest_date"], "2026-01-01")
        self.assertEqual(p["estimated_budget_eur"], 12_000_000)
        self.assertEqual(json.loads(p["timeline"])["procurement"], "2027")
        self.assertEqual(p["summary_en"], "Budget reserved for Pasila school renovation")
        self.assertEqual(json.loads(p["services_needed"]), ["architecture"])
        self.assertEqual(len(json.loads(p["embedding"])), merge.DIMS)
        hist = merge.project_history(self.conn, p["id"])
        self.assertEqual([h["stage"] for h in hist], ["need_identified", "budgeted"])
        self.assertEqual([h["url"] for h in hist], ["https://paatokset.hel.fi/a", "https://paatokset.hel.fi/b"])
        self.assertEqual(llm.calls[0][0], "same_project")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM signals WHERE merged_at IS NULL").fetchone()[0], 0)

    def test_older_signal_does_not_overwrite_newer_fields_or_lower_stage(self):
        # the later-dated (budgeted) document is inserted first
        b = add_signal(self.conn, "Pasilan peruskoulu, peruskorjaus", "budgeted",
                       quote="Pasilan peruskoulun peruskorjaukseen varataan 12 milj. euroa.",
                       url="https://x/b", doc_date="2026-09-01", summary="newer", budget=12e6)
        a = add_signal(self.conn, "Pasilan peruskoulun peruskorjaus", "need_identified",
                       quote="Pasilan peruskoulun tilat vaativat peruskorjauksen.",
                       url="https://x/a", doc_date="2026-02-10", summary="older")
        merge.run(self.conn, FakeLLM(self.conn, yes))
        p = self.conn.execute("SELECT * FROM projects").fetchone()
        self.assertEqual(p["current_stage"], "budgeted")
        self.assertEqual(p["summary_en"], "newer")
        self.assertEqual(p["estimated_budget_eur"], 12e6)

    def test_llm_no_keeps_separate(self):
        school_signals(self.conn)
        stats = merge.run(self.conn, FakeLLM(self.conn, no))
        self.assertEqual(stats["created"], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 2)

    def test_unrelated_projects_no_llm_call(self):
        add_signal(self.conn, "Pasilan peruskoulun peruskorjaus", "planning",
                   quote="Pasilan peruskoulun peruskorjauksen hankesuunnitelma hyväksytään.",
                   url="https://x/1", doc_date="2026-03-01")
        add_signal(self.conn, "Kalasataman raitiotie", "planning",
                   quote="Kalasataman raitiotien rakentamisen suunnittelu käynnistyy.",
                   url="https://x/2", doc_date="2026-03-02", category="transport",
                   department="Urban Environment", summary="Kalasatama tram line")
        llm = FakeLLM(self.conn, yes)
        stats = merge.run(self.conn, llm)
        self.assertEqual(stats["created"], 2)
        self.assertEqual(llm.calls, [])

    def test_different_org_never_merged(self):
        add_signal(self.conn, "Pasilan peruskoulun peruskorjaus", "planning",
                   quote="Pasilan peruskoulun peruskorjaus alkaa.", url="https://x/1", doc_date="2026-03-01")
        add_signal(self.conn, "Pasilan peruskoulun peruskorjaus", "planning", org="City of Espoo",
                   quote="Pasilan peruskoulun peruskorjaus alkaa.", url="https://x/2", doc_date="2026-03-01")
        llm = FakeLLM(self.conn, yes)
        self.assertEqual(merge.run(self.conn, llm)["created"], 2)
        self.assertEqual(llm.calls, [])

    def test_auto_merge_identical_name_without_llm(self):
        for i, stage in enumerate(["planning", "procurement_coming"]):
            add_signal(self.conn, "Vuosaaren päiväkoti", stage,
                       quote="Vuosaaren päiväkodin uudisrakennuksen hankesuunnitelma.",
                       url=f"https://x/{i}", doc_date=f"2026-0{i + 1}-01", summary="Vuosaari daycare")
        llm = FakeLLM(self.conn, no)
        stats = merge.run(self.conn, llm)
        self.assertEqual(stats["auto_merged"], 1)
        self.assertEqual(llm.calls, [])
        self.assertEqual(self.conn.execute("SELECT current_stage FROM projects").fetchone()[0],
                         "procurement_coming")

    def test_same_chunk_two_signals_stay_separate(self):
        sid = add_signal(self.conn, "Vuosaaren päiväkoti", "planning", quote="Vuosaaren päiväkoti.",
                         url="https://x/1", doc_date="2026-01-01")
        chunk = self.conn.execute("SELECT chunk_id FROM signals WHERE id=?", (sid,)).fetchone()[0]
        add_signal(self.conn, "Vuosaaren päiväkoti", "planning", quote="Vuosaaren päiväkoti.",
                   url="https://x/1", doc_date="2026-01-01", chunk_id=chunk)
        self.assertEqual(merge.run(self.conn, FakeLLM(self.conn, yes))["created"], 2)

    def test_idempotent(self):
        school_signals(self.conn)
        merge.run(self.conn, FakeLLM(self.conn, yes))
        llm = FakeLLM(self.conn, yes)
        stats = merge.run(self.conn, llm)
        self.assertEqual(stats["signals"], 0)
        self.assertEqual(llm.calls, [])

    def test_nonfatal_error_leaves_unmerged_fatal_raises(self):
        school_signals(self.conn)

        def boom(name, values):
            raise LLMError("timeout")
        stats = merge.run(self.conn, FakeLLM(self.conn, boom))
        self.assertEqual(stats["llm_errors"], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM signals WHERE merged_at IS NULL").fetchone()[0], 1)
        self.assertEqual(merge.run(self.conn, FakeLLM(self.conn, yes))["merged"], 1)

        conn2 = db.connect(":memory:")
        self.addCleanup(conn2.close)
        school_signals(conn2)

        def fatal(name, values):
            raise LLMError("no credits", fatal=True)
        with self.assertRaises(LLMError):
            merge.run(conn2, FakeLLM(conn2, fatal))

    def test_limit(self):
        school_signals(self.conn)
        self.assertEqual(merge.run(self.conn, FakeLLM(self.conn, yes), limit=1)["signals"], 1)


if __name__ == "__main__":
    unittest.main()
