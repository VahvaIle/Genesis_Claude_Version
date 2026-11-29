"""Regression cases from the 28 Nov 2026 run (owner's MVP prompt, Step 1), plus one unit
test per window / class rule. Fixtures mirror the real documents' dates and stated values."""
import datetime as dt
import json
import unittest

from genesis import catalogue, dates, db, engagement, notes
from genesis.llm import FakeLLM
from tests.test_engagement import add_project, opps

CAT = catalogue.load()
TODAY = "2026-11-28"
D = dt.date.fromisoformat


def project(conn, pid):
    r = conn.execute("SELECT project_class, engagement, sales_note FROM projects WHERE id=?", (pid,)).fetchone()
    return r["project_class"], json.loads(r["engagement"]), json.loads(r["sales_note"]) if r["sales_note"] else None


class RuleTest(unittest.TestCase):
    def test_year_only_is_1_july_half_and_quarter_are_midpoints(self):
        self.assertEqual(dates.parse("2027").date, D("2027-07-01"))
        self.assertEqual(dates.parse("2027").precision, "year")
        self.assertEqual(dates.parse("2027-H1").date, D("2027-04-01"))
        self.assertEqual(dates.parse("2027-H2").date, D("2027-10-01"))
        self.assertEqual(dates.parse("Q3 2027").date, D("2027-08-15"))
        self.assertEqual(dates.parse("2026-06..2026-09").end, D("2026-09-30"))

    def test_window_start_is_clamped_to_first_evidence(self):
        start, end, clamped = engagement.window(D("2027-06-01"), 12, D("2026-10-07"), 2)
        self.assertEqual(start, D("2026-10-07"))
        self.assertTrue(clamped)
        self.assertEqual(end.isoformat()[:7], "2027-04")

    def test_unclamped_window(self):
        start, end, clamped = engagement.window(D("2028-06-01"), 12, D("2026-10-07"), 2)
        self.assertFalse(clamped)
        self.assertEqual(start.isoformat()[:7], "2027-06")

    def test_classes(self):
        s, e = D("2027-01-01"), D("2027-06-01")
        self.assertEqual(engagement.classify(D("2026-12-01"), s, e, False), "monitor")
        self.assertEqual(engagement.classify(D("2027-02-01"), s, e, False), "act_now")
        self.assertEqual(engagement.classify(D("2027-02-01"), s, e, True), "act_now_urgent")
        self.assertEqual(engagement.classify(D("2027-07-01"), s, e, False), "expired")

    def test_project_class(self):
        pc = engagement.project_class
        self.assertEqual(pc([{"classification": "monitor"}, {"classification": "act_now", "window_end": "2027-01-01"}])["class"], "act_now")
        self.assertTrue(pc([{"classification": "act_now_urgent", "window_end": "2027-01-01"}])["urgent"])
        self.assertEqual(pc([{"classification": "expired"}, {"classification": "monitor", "window_start": "2027-01-01"}])["class"], "monitor")
        hidden = pc([{"classification": "expired"}, {"classification": "too_late"}])
        self.assertEqual((hidden["class"], hidden["hidden_reason"]), ("hidden", "expired"))
        self.assertEqual(pc([{"classification": "act_now"}], "tendered")["class"], "hidden")

    def test_no_late_class_left(self):
        self.assertNotIn("late", engagement.CLASS_ORDER)

    def test_newer_document_wins_for_the_same_milestone(self):
        conn = db.connect(":memory:")
        pid = add_project(conn, "Koulu", "education_building", [
            {"date": "2026-02-01", "stage": "budgeted", "timeline": {"procurement": "2027"}, "basis": {"procurement": "estimated"}},
            {"date": "2026-09-01", "stage": "budgeted", "timeline": {"procurement": "2028-H2"}, "basis": {"procurement": "estimated"}}],
            services=("main_contract",))
        engagement.run(conn, CAT, today=TODAY)
        o = opps(conn, pid)[("main_contract", "construction_procurement")]
        self.assertEqual(o["milestone_date_text"], "2028-H2")


class RegressionTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def engage(self):
        engagement.run(self.conn, CAT, today=TODAY)

    def assert_no_window_before_first_evidence(self):
        for r in self.conn.execute("SELECT window_start, first_evidence FROM opportunities WHERE window_start IS NOT NULL"):
            self.assertGreaterEqual(r["window_start"], r["first_evidence"])

    def test_impact_assessment_year_only_window_not_before_need(self):
        pid = add_project(self.conn, "Impact assessment of employment services reform", "services", [
            {"date": "2026-10-07", "stage": "need_identified", "body": "Kaupunginvaltuusto",
             "timeline": {"planning_start": "2026"}, "basis": {"planning_start": "stated"},
             "quote": "Nykyisillä tietojärjestelmillä tekstiviestin lähettäminen ei ole mahdollista."}],
            services=("other",))
        self.engage()
        for o in opps(self.conn, pid).values():
            if o["window_start"]:
                self.assertGreaterEqual(o["window_start"], "2026-10-07", o["reasoning"])
        self.assert_no_window_before_first_evidence()

    def test_survey_2027_uses_mid_2027_and_is_not_hidden(self):
        pid = add_project(self.conn, "Survey of outdoor sports facilities 2027", "services", [
            {"date": "2026-11-23", "stage": "need_identified", "body": "Kaupunginvaltuusto",
             "timeline": {"planning_start": "2027"}, "basis": {"planning_start": "stated"},
             "quote": "Vuoden 2027 aikana toteutetaan selvitys peruskoulujen pihojen ulkoliikuntaolosuhteista."}],
            services=("other",))
        self.engage()
        o = opps(self.conn, pid)[("other", "service_procurement")]
        ev = [e for e in engagement.reconstruct_timeline(self.conn, pid, today=TODAY) if e["kind"] == "planned"]
        self.assertEqual((ev[0]["date"], ev[0]["precision"]), ("2027-07-01", "year"))   # mid-2027
        self.assertGreaterEqual(o["milestone_date"], "2027-07-01")
        self.assertIn("2027", o["reasoning"])
        cls, eng, _ = project(self.conn, pid)
        self.assertNotEqual(cls, "hidden", o["reasoning"])

    def test_harbonkatu_timing_from_2026_decisions_not_old_2024_date(self):
        pid = add_project(self.conn, "Permanent daycare centre, Harbonkatu 8", "education_building", [
            {"date": "2026-08-26", "stage": "budgeted", "body": "Kaupunginvaltuusto",
             "timeline": {"planning_start": "2024-01"}, "basis": {"planning_start": "stated"},
             "quote": "Kaupunginvaltuusto hyväksyi asemakaavan muutoksen."}],
            services=("main_contract",), budget=7_300_000)
        self.engage()
        o = opps(self.conn, pid)[("main_contract", "construction_procurement")]
        self.assertGreater(o["milestone_date"], "2026-08-26")          # anchored on the 2026 decision
        self.assertNotIn("2024-01", o["reasoning"])
        self.assertIn(o["classification"], ("act_now", "act_now_urgent"))
        cls, _, _ = project(self.conn, pid)
        self.assertEqual(cls, "act_now")

    def test_apollonkatu_confirmed_past_procurement_is_hidden(self):
        pid = add_project(self.conn, "Apollonkatu tram stop", "infrastructure", [
            {"date": "2026-08-26", "stage": "planning", "body": "Kaupunginvaltuusto",
             "timeline": {"procurement": "2026-06..2026-09"}, "basis": {"procurement": "stated"},
             "quote": "Urakka kilpailutetaan kesä-syyskuussa 2026."}],
            services=("infrastructure_works",))
        self.engage()
        o = opps(self.conn, pid)[("infrastructure_works", "construction_procurement")]
        self.assertEqual(o["classification"], "too_late")
        cls, eng, _ = project(self.conn, pid)
        self.assertEqual(cls, "hidden")
        self.assertIn(eng["hidden_reason"], ("too_late", "expired"))

    def test_mellinintie_same_date_and_class_everywhere(self):
        pid = add_project(self.conn, "Mellinintie group home", "health_social_building", [
            {"date": "2026-11-04", "stage": "planning", "body": "Kaupunginvaltuusto",
             "quote": "Mellinintien ryhmäkodin hankesuunnitelma hyväksyttiin."}],
            services=("main_contract",))
        self.engage()
        cls, eng, _ = project(self.conn, pid)
        self.assertIn(cls, ("act_now", "monitor"))

        def responder(name, v):   # the model tries to slip in its own date: must be rejected
            return {"sales_note": "Great fit for us; procurement is expected in 2028-H2."}
        stats = notes.run(self.conn, FakeLLM(self.conn, responder), CAT)
        self.assertEqual(stats["rejected_dates"], 1)
        cls, eng, note = project(self.conn, pid)
        best = eng["best"]
        self.assertEqual(note["action"], eng["next_step"])
        self.assertTrue(notes.dates_consistent(note["note"], note["dates"]))
        if cls == "act_now":
            self.assertIn(best["window_end"][:7], note["action"])
            self.assertIn("now", note["action"])
        else:
            self.assertIn(best["window_start"][:7], note["action"])
        self.assertIn(best["classification"], ("act_now", "act_now_urgent", "monitor"))
        self.assert_no_window_before_first_evidence()

    def test_llm_note_with_allowed_dates_is_kept(self):
        pid = add_project(self.conn, "Koulu", "education_building", [
            {"date": "2026-09-01", "stage": "budgeted", "timeline": {"procurement": "2028-H1"},
             "basis": {"procurement": "stated"}}], services=("main_contract",), budget=8_000_000)
        self.engage()
        stats = notes.run(self.conn, FakeLLM(self.conn, lambda n, v: {
            "sales_note": "A school build that needs construction management; the tender is estimated for 2028-H1."}), CAT)
        self.assertEqual(stats["llm_notes"], 1)
        _, _, note = project(self.conn, pid)
        self.assertEqual(note["source"], "llm")


if __name__ == "__main__":
    unittest.main()
