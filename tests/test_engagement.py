from tests import LEGACY_CATALOGUE
import copy
import datetime as dt
import json
import unittest

from genesis import catalogue, db, engagement

CAT = catalogue.load(LEGACY_CATALOGUE)
TODAY = "2026-11-28"
_n = [0]


def add_project(conn, name, category, signals, *, lifecycle="pre_tender", services=("architecture",),
                budget=None, status="new", case_id=None):
    """signals: [{date, body, title, quote, stage, timeline, basis, lifecycle}] oldest first."""
    _n[0] += 1
    cur = conn.execute(
        "INSERT INTO projects(name, org, category, lifecycle, services_needed, estimated_budget_eur, status,"
        " case_ids, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (name, "City of Helsinki", category, lifecycle, json.dumps(list(services)), budget, status,
         json.dumps([case_id] if case_id else []), "2026-01-01", "2026-01-01"))
    pid = cur.lastrowid
    for s in signals:
        _n[0] += 1
        url = f"https://example.test/{pid}/{_n[0]}"
        doc = conn.execute(
            "INSERT INTO raw_documents(url, content_hash, org, retrieved_at, meeting_date, body, item_title, case_id)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (url, f"h{_n[0]}", "City of Helsinki", "2026-01-01", s["date"], s.get("body", "Kaupunginhallitus"),
             s.get("title"), case_id)).lastrowid
        chunk = conn.execute("INSERT INTO document_chunks(document_id, seq, text) VALUES(?,?,?)",
                             (doc, 0, "x")).lastrowid
        sig = {"project_name": name, "category": category, "signal_stage": s.get("stage", "planning"),
               "lifecycle": s.get("lifecycle", lifecycle), "summary_en": s.get("summary", name),
               "expected_timeline": s.get("timeline") or {}, "timeline_basis": s.get("basis") or {},
               "evidence": [{"quote_original": s.get("quote", "Asia käsiteltiin."), "source_url": url,
                             "document_date": s["date"]}]}
        sid = conn.execute("INSERT INTO signals(signal_id, chunk_id, signal, created_at) VALUES(?,?,?,?)",
                           (f"sig{_n[0]}", chunk, json.dumps(sig), s["date"])).lastrowid
        conn.execute("INSERT INTO project_signals VALUES(?,?)", (pid, sid))
    conn.commit()
    return pid


def opps(conn, pid):
    return {(r["service_id"], r["milestone"]): r for r in conn.execute(
        "SELECT * FROM opportunities WHERE project_id=?", (pid,))}


class EngagementTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def run_engine(self, today=TODAY, **kw):
        return engagement.run(self.conn, CAT, today=today, **kw)

    def test_four_classes_and_confirmed_vs_estimated(self):
        # act_now: need identified 2026-10 -> design procurement ~2027-10 (9+3 typical months), window open
        a = add_project(self.conn, "Koulu A", "education_building", [
            {"date": "2026-10-01", "stage": "need_identified"}], budget=8_000_000)
        # monitor: stated procurement 2029 (programme row)
        m = add_project(self.conn, "Koulu M", "education_building", [
            {"date": "2026-09-01", "stage": "budgeted", "timeline": {"procurement": "2029"}, "basis": {"procurement": "stated"}}],
            services=("construction_management",), budget=8_000_000)
        # late: estimated procurement long gone, no tender evidence
        l = add_project(self.conn, "Koulu L", "education_building", [
            {"date": "2024-01-15", "stage": "need_identified", "timeline": {"procurement": "2025-H1"}, "basis": {"procurement": "estimated"}}],
            services=("construction_management",), budget=8_000_000)
        # too_late: tender published
        t = add_project(self.conn, "Koulu T", "education_building", [
            {"date": "2026-10-01", "stage": "tender_open", "lifecycle": "tendered",
             "quote": "Urakkatarjouspyyntö julkaistiin syyskuussa."}],
            services=("construction_management",), lifecycle="tendered")
        self.run_engine()
        self.assertEqual(opps(self.conn, a)[("architecture", "design_procurement")]["classification"], "act_now")
        o = opps(self.conn, m)[("construction_management", "construction_procurement")]
        self.assertEqual(o["classification"], "monitor")
        self.assertEqual(o["milestone_basis"], "source_estimate")     # a planned future year is the source's plan, not a fact
        self.assertEqual(o["milestone_date_text"], "2029")
        self.assertEqual(opps(self.conn, l)[("construction_management", "construction_procurement")]["classification"], "expired")
        self.assertEqual(opps(self.conn, l)[("construction_management", "construction_procurement")]["milestone_basis"], "source_estimate")
        o = opps(self.conn, t)[("construction_management", "construction_procurement")]
        self.assertEqual(o["classification"], "tendered")       # hidden: already tendered
        self.assertIn("https://example.test", o["evidence"])
        est = opps(self.conn, a)[("architecture", "design_procurement")]
        self.assertEqual(est["milestone_basis"], "system_estimate")
        self.assertIn("estimate by Genesis", est["reasoning"])
        self.assertTrue(json.loads(est["evidence"])[0]["url"])
        for r in self.conn.execute("SELECT * FROM opportunities"):
            self.assertTrue(3 <= r["lead_time_months"] <= 24)
            self.assertTrue(0 <= r["confidence"] <= 1)

    def test_several_opportunities_one_project_different_classes(self):
        pid = add_project(self.conn, "Pasilan koulu", "education_building", [
            {"date": "2026-09-01", "title": "Suunnittelijan valinta", "quote": "Pääsuunnittelijaksi valittiin X.",
             "timeline": {"procurement": "2028-H1"}, "basis": {"procurement": "estimated"}}],
            services=("architecture", "construction_management", "IT_infrastructure"), budget=15_000_000)
        self.run_engine()
        o = opps(self.conn, pid)
        self.assertEqual(len(o), 3)
        self.assertEqual(o[("architecture", "design_procurement")]["classification"], "too_late")
        self.assertEqual(o[("construction_management", "construction_procurement")]["classification"], "monitor")
        self.assertEqual(o[("IT_infrastructure", "it_procurement")]["classification"], "monitor")
        self.assertLess(o[("construction_management", "construction_procurement")]["milestone_date"],
                        o[("IT_infrastructure", "it_procurement")]["milestone_date"])
        eng = json.loads(self.conn.execute("SELECT engagement FROM projects WHERE id=?", (pid,)).fetchone()[0])
        self.assertEqual(eng["class"], "monitor")
        self.assertEqual(eng["best"]["classification"], "monitor")
        self.assertEqual(eng["opportunities"], 3)
        self.assertTrue(eng["next_window_start"])

    def test_cancelled(self):
        pid = add_project(self.conn, "Peruttu", "education_building",
                          [{"date": "2026-05-01", "stage": "planning", "lifecycle": "cancelled"}],
                          lifecycle="cancelled")
        self.run_engine()
        o = opps(self.conn, pid)[("architecture", "design_procurement")]
        self.assertEqual(o["classification"], "too_late")
        self.assertIn("cancelled", o["reasoning"])

    def test_today_dependence(self):
        pid = add_project(self.conn, "Koulu", "education_building", [
            {"date": "2026-09-01", "stage": "budgeted", "timeline": {"procurement": "2028-H1"},
             "basis": {"procurement": "stated"}}], services=("construction_management",), budget=8_000_000)
        seen = []
        for today in ("2026-11-28", "2027-07-01", "2027-09-15", "2028-03-01"):
            self.run_engine(today=today)
            seen.append(opps(self.conn, pid)[("construction_management", "construction_procurement")]["classification"])
        self.assertEqual(seen, ["monitor", "act_now", "act_now", "expired"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)  # upsert, no duplicates

    def test_stale_rows_deleted_and_dismissed_skipped(self):
        pid = add_project(self.conn, "Koulu", "education_building", [{"date": "2026-09-01"}])
        gone = add_project(self.conn, "Hylätty", "education_building", [{"date": "2026-09-01"}], status="dismissed")
        self.conn.execute("INSERT INTO opportunities(project_id, service_id, milestone, classification, computed_at)"
                          " VALUES(?,?,?,?,?)", (gone, "architecture", "design_procurement", "monitor", "x"))
        self.conn.execute("INSERT INTO opportunities(project_id, service_id, milestone, classification, computed_at)"
                          " VALUES(?,?,?,?,?)", (pid, "consulting", "needs_assessment_approved", "monitor", "x"))
        stats = self.run_engine()
        self.assertEqual(stats["deleted"], 2)
        self.assertEqual(set(opps(self.conn, pid)), {("architecture", "design_procurement")})

    def test_lead_time_clamping(self):
        cat = copy.deepcopy(CAT)
        svc = cat["services"][0]
        svc["lead_time_months"] = {"min": 1, "typical": 60, "max": 80}       # typical far above 24
        pid = add_project(self.conn, "Iso", "education_building", [{"date": "2026-09-01"}], budget=500_000_000)
        engagement.run(self.conn, cat, today=TODAY)
        self.assertEqual(opps(self.conn, pid)[("architecture", "design_procurement")]["lead_time_months"], 24)
        svc["lead_time_months"] = {"min": 0.5, "typical": 1, "max": 2}       # below 3
        engagement.run(self.conn, cat, today=TODAY)
        self.assertEqual(opps(self.conn, pid)[("architecture", "design_procurement")]["lead_time_months"], 3)

    def test_lead_time_grows_with_budget(self):
        small = add_project(self.conn, "Pieni", "education_building", [{"date": "2026-09-01"}], budget=500_000)
        big = add_project(self.conn, "Suuri", "education_building", [{"date": "2026-09-01"}], budget=60_000_000)
        self.run_engine()
        k = ("architecture", "design_procurement")
        self.assertLess(opps(self.conn, small)[k]["lead_time_months"], opps(self.conn, big)[k]["lead_time_months"])

    def test_calibration_switches_at_n5(self):
        def project(i, gap):
            start = dt.date(2025, 1, 1) + dt.timedelta(days=i)
            end = start + dt.timedelta(days=int(gap * 30.4375))
            add_project(self.conn, f"IT {i}", "IT", [
                {"date": start.isoformat(), "title": "Tarveselvityksen hyväksyminen", "quote": "Tarveselvitys hyväksyttiin."},
                {"date": end.isoformat(), "title": "Hankinnan käynnistäminen", "quote": "Päätti käynnistää hankinnan."}],
                services=("software_development",))
        for i in range(4):
            project(i, 11)
        cyc = engagement.calibrate(self.conn, today=TODAY)
        step = cyc["categories"]["IT"]["steps"]["procurement_decision"]
        self.assertEqual(step["source"], "prior")
        self.assertEqual(step["n"], 4)
        self.assertEqual(step["months"]["typical"], 5)
        project(4, 11)
        cyc = engagement.calibrate(self.conn, today=TODAY)
        step = cyc["categories"]["IT"]["steps"]["procurement_decision"]
        self.assertEqual((step["source"], step["n"]), ("empirical", 5))
        self.assertAlmostEqual(step["months"]["typical"], 11, delta=0.2)

    def test_reconstruct_timeline_labels_dates(self):
        pid = add_project(self.conn, "Koulu", "education_building", [
            {"date": "2026-03-01", "title": "Tarveselvitys", "quote": "Tarveselvitys hyväksyttiin."},
            {"date": "2026-09-01", "stage": "budgeted", "timeline": {"procurement": "2027-H2"},
             "basis": {"procurement": "estimated"}}])
        ev = engagement.reconstruct_timeline(self.conn, pid, today=TODAY)
        self.assertEqual([e["date"] for e in ev], sorted(e["date"] for e in ev))
        by_kind = {e["kind"]: e for e in ev if e["kind"] == "planned"}
        self.assertEqual(by_kind["planned"]["date_basis"], "source_estimate")
        self.assertEqual(by_kind["planned"]["milestone"], "construction_procurement")
        past = [e for e in ev if e["kind"] == "signal"]
        self.assertTrue(all(e["date_basis"] == "confirmed" and e["url"] for e in past))
        self.assertEqual(past[0]["milestone"], "needs_assessment_approved")

    def test_past_stated_date_is_history_not_milestone(self):
        # A 2026 council decision says zoning planning started 2019: that must not anchor
        # the estimates in 2019 (which made every window "late").
        pid = add_project(self.conn, "Mellunmäen keskus", "infrastructure", [
            {"date": "2026-11-18", "stage": "need_identified", "timeline": {"planning_start": "2019-03-05"},
             "basis": {"planning_start": "stated"}}],
            services=("architecture", "construction_management"), budget=25_000_000)
        self.run_engine()
        for o in opps(self.conn, pid).values():
            self.assertNotEqual(o["classification"], "late", o["reasoning"])
            self.assertGreater(o["milestone_date"], "2026-11-18")
            self.assertEqual(o["milestone_basis"], "system_estimate")

    def test_estimate_not_before_latest_evidence(self):
        # need identified 2019, still discussed (pre-tender) in 2026: the cycle prior alone
        # would put design procurement in 2020 -> it is floored after the 2026 evidence.
        pid = add_project(self.conn, "Vanha hanke", "education_building", [
            {"date": "2019-01-10", "stage": "need_identified"},
            {"date": "2026-10-01", "stage": "need_identified", "quote": "Asiaa käsiteltiin uudelleen."}],
            budget=8_000_000)
        self.run_engine()
        o = opps(self.conn, pid)[("architecture", "design_procurement")]
        self.assertGreaterEqual(o["milestone_date"], "2027-01-01")


if __name__ == "__main__":
    unittest.main()
