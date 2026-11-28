import json
import unittest

from genesis import catalogue, db, merge, score
from genesis.llm import FakeLLM, LLMError
from tests.test_merge import add_signal, school_signals, yes

CAT = catalogue.load()
TODAY = "2026-11-28"


def proj(**kw):
    p = {"category": "education_building", "current_stage": "planning", "services_needed": "[]",
         "timeline": json.dumps({"planning_start": None, "procurement": "2027-09", "completion": None}),
         "earliest_date": "2027-09-01", "estimated_budget_eur": 5e6}
    p.update(kw)
    return p


SIGS = [{"confidence": 0.8, "services_needed": ["architecture"]}]


def note_responder(name, values):
    return {"sales_note": "Matters for us. Call them in Q1.", "suggested_action": "Intro in Q1 2027"}


class ScoreProjectTest(unittest.TestCase):
    def s(self, p, sigs=SIGS, fb=(), today=TODAY):
        return score.score_project(p, sigs, CAT, fb, today)

    def test_range_and_deterministic(self):
        v = self.s(proj())
        self.assertTrue(0 <= v <= 100)
        self.assertEqual(v, self.s(proj()))

    def test_early_stage_beats_tender(self):
        order = [self.s(proj(current_stage=st)) for st in
                 ["need_identified", "budgeted", "procurement_coming", "tender_open"]]
        self.assertEqual(order, sorted(order, reverse=True))
        self.assertGreater(order[0], order[-1])
        self.assertEqual(self.s(proj(current_stage="planning")), order[0])

    def test_category_weight(self):
        self.assertGreater(self.s(proj(category="education_building")), self.s(proj(category="transport")))
        self.assertGreater(self.s(proj(category="transport")), self.s(proj(category="other")))

    def test_timeline(self):
        def t(proc):
            return self.s(proj(timeline=json.dumps({"procurement": proc}), earliest_date=None))
        self.assertGreater(t("2028"), t("2020"))       # 6-24 months > past
        self.assertGreater(t("2028"), t("2035"))       # 6-24 months > far future
        self.assertGreater(t("2028"), t("2026-12"))    # 6-24 months > imminent

    def test_budget_and_evidence(self):
        self.assertGreater(self.s(proj(estimated_budget_eur=20e6)), self.s(proj(estimated_budget_eur=None)))
        three = [{"confidence": 0.9}] * 3
        self.assertGreater(self.s(proj(), three), self.s(proj(), [{"confidence": 0.3}]))

    def test_feedback(self):
        base = self.s(proj())
        self.assertLessEqual(self.s(proj(), fb=["wrong"]), base - 40)
        self.assertLessEqual(self.s(proj(), fb=["not_useful"]), base - 25)
        self.assertGreater(self.s(proj(), fb=["wrong", "useful"]), base)   # latest verdict counts
        self.assertEqual(self.s(proj(current_stage="tender_open", category="other"), fb=["wrong"]), 0)

    def test_breakdown_sums(self):
        parts = score.score_breakdown(proj(), SIGS, CAT, today=TODAY)
        self.assertEqual(set(parts), {"category", "services", "stage", "timeline", "budget", "evidence", "feedback"})
        self.assertEqual(sum(parts.values()), self.s(proj()))

    def test_parse_sales_note(self):
        self.assertEqual(score.parse_sales_note('{"note": "N", "action": "A"}'), ("N", "A"))
        self.assertEqual(score.parse_sales_note("plain text"), ("plain text", None))
        self.assertEqual(score.parse_sales_note(None), (None, None))


class ScoreRunTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        school_signals(self.conn)   # education, budgeted, 12M, procurement 2027 -> high score
        add_signal(self.conn, "Kalasataman raitiotie", "tender_open",
                   quote="Kalasataman raitiotien urakka on kilpailutuksessa.", url="https://x/t",
                   doc_date="2026-10-01", category="other", department="Urban Environment",
                   timeline={"planning_start": None, "procurement": "2025", "completion": None},
                   summary="tram tender", confidence=0.3)
        merge.run(self.conn, FakeLLM(self.conn, lambda n, v: {"same_project": "Pasila" in json.dumps(v["project_b"])}))
        self.ids = {r["name"][:5]: r["id"] for r in self.conn.execute("SELECT id, name FROM projects")}

    def get(self, key):
        return self.conn.execute("SELECT * FROM projects WHERE id=?", (self.ids[key],)).fetchone()

    def test_note_only_above_threshold(self):
        llm = FakeLLM(self.conn, note_responder)
        stats = score.run(self.conn, llm, CAT, today=TODAY)
        self.assertEqual(stats["projects"], 2)
        school, tram = self.get("Pasil"), self.get("Kalas")
        self.assertGreaterEqual(school["relevance_score"], 50)
        self.assertLess(tram["relevance_score"], 50)
        self.assertEqual(score.parse_sales_note(school["sales_note"]),
                         ("Matters for us. Call them in Q1.", "Intro in Q1 2027"))
        self.assertEqual(school["sales_note_prompt_version"], llm.prompt("sales_note").version)
        self.assertIsNone(tram["sales_note"])
        self.assertEqual(len(llm.calls), 1)
        values = llm.calls[0][1]
        self.assertEqual(values["today"], TODAY)
        self.assertEqual(len(values["project_json"]["history"]), 2)
        self.assertIsNotNone(tram["scored_at"])

    def test_idempotent(self):
        score.run(self.conn, FakeLLM(self.conn, note_responder), CAT, today=TODAY)
        llm = FakeLLM(self.conn, note_responder)
        self.assertEqual(score.run(self.conn, llm, CAT, today=TODAY)["projects"], 0)
        self.assertEqual(llm.calls, [])

    def test_dismissed_no_llm(self):
        self.conn.execute("UPDATE projects SET status='dismissed'")
        llm = FakeLLM(self.conn, note_responder)
        score.run(self.conn, llm, CAT, today=TODAY)
        self.assertEqual(llm.calls, [])
        self.assertIsNotNone(self.get("Pasil")["relevance_score"])

    def test_llm_error_keeps_score_and_retries(self):
        def boom(n, v):
            raise LLMError("timeout")
        stats = score.run(self.conn, FakeLLM(self.conn, boom), CAT, today=TODAY)
        self.assertEqual(stats["llm_errors"], 1)
        school = self.get("Pasil")
        self.assertIsNotNone(school["relevance_score"])
        self.assertIsNone(school["scored_at"])
        self.assertIsNone(school["sales_note"])
        llm = FakeLLM(self.conn, note_responder)
        self.assertEqual(score.run(self.conn, llm, CAT, today=TODAY)["notes"], 1)
        with self.assertRaises(LLMError):
            self.conn.execute("UPDATE projects SET scored_at=NULL")
            score.run(self.conn, FakeLLM(self.conn, lambda n, v: (_ for _ in ()).throw(LLMError("x", fatal=True))),
                      CAT, today=TODAY)

    def test_feedback_triggers_rescore_without_new_note(self):
        score.run(self.conn, FakeLLM(self.conn, note_responder), CAT, today=TODAY)
        before = self.get("Pasil")["relevance_score"]
        self.conn.execute("UPDATE projects SET scored_at='2026-01-01T00:00:00+00:00', updated_at='2025-12-01T00:00:00+00:00'")
        self.conn.execute("INSERT INTO feedback(project_id, verdict, created_at) VALUES (?,?,?)",
                          (self.ids["Pasil"], "wrong", "2026-02-01T00:00:00+00:00"))
        llm = FakeLLM(self.conn, note_responder)
        stats = score.run(self.conn, llm, CAT, today=TODAY)
        self.assertEqual(stats["projects"], 1)
        self.assertEqual(llm.calls, [])   # note kept
        self.assertLess(self.get("Pasil")["relevance_score"], before - 40)

    def test_updated_project_rescored(self):
        score.run(self.conn, FakeLLM(self.conn, note_responder), CAT, today=TODAY)
        self.conn.execute("UPDATE projects SET updated_at='2999-01-01T00:00:00+00:00' WHERE id=?",
                          (self.ids["Pasil"],))
        llm = FakeLLM(self.conn, note_responder)
        self.assertEqual(score.run(self.conn, llm, CAT, today=TODAY)["projects"], 1)
        self.assertEqual(len(llm.calls), 1)


if __name__ == "__main__":
    unittest.main()
