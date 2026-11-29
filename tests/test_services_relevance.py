"""Step 2: company services, per-service windows, no core service -> never Act now, and the
not-a-project exclusion of the six items the judge rejected in the 28 Nov run."""
import json
import unittest

from genesis import catalogue, db, engagement, relevance, services
from tests.test_engagement import add_project, opps

CAT = catalogue.load()
TODAY = "2026-11-28"


def run_engage(conn):
    relevance.run(conn)
    engagement.run(conn, CAT, today=TODAY, cap=relevance.cap(CAT))


def pclass(conn, pid):
    r = conn.execute("SELECT project_class, engagement, relevance_class FROM projects WHERE id=?", (pid,)).fetchone()
    return r["project_class"], json.loads(r["engagement"]), r["relevance_class"]


class CatalogueTest(unittest.TestCase):
    def test_every_service_has_timing_lead_time_and_supplier_profile(self):
        ids = {s["id"] for s in CAT["services"]}
        self.assertEqual(ids, {"project_management", "design", "main_contract", "renovation", "building_services",
                               "infrastructure_works", "furniture_fixtures", "other"})
        for s in CAT["services"]:
            self.assertTrue(s["anchor"] and s["lead_time_months"]["typical"] and len(s["supplier_profile"]) > 40, s["id"])
        core = {s["id"] for s in CAT["services"] if s["core"]}
        self.assertEqual(core, {"project_management", "main_contract", "renovation", "building_services",
                                "infrastructure_works"})
        self.assertEqual(services.by_id(CAT)["other"]["weight"] if hasattr(services, "by_id") else
                         catalogue.by_id(CAT)["other"]["weight"], 0.2)

    def test_project_types(self):
        self.assertEqual(services.project_type({"category": "education_building", "name": "Uusi koulu"}), "new_build")
        self.assertEqual(services.project_type({"category": "education_building",
                                                "name": "Koulun peruskorjaus"}), "renovation")
        self.assertEqual(services.project_type({"category": "transport", "name": "Raitiotie"}), "infrastructure")
        self.assertEqual(services.project_type({"category": "IT", "name": "Asiakasjärjestelmä"}), "other")


class ServiceWindowsTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_school_new_build_gets_separate_service_opportunities(self):
        pid = add_project(self.conn, "New primary school, Kalasatama", "education_building", [
            {"date": "2026-10-01", "stage": "planning", "body": "Kaupunginhallitus",
             "quote": "Kalasataman uuden peruskoulun tarveselvitys hyväksyttiin.",
             "timeline": {"completion": "2030"}, "basis": {"completion": "estimated"}}],
            services=(), budget=30_000_000)
        run_engage(self.conn)
        o = opps(self.conn, pid)
        got = {sid for sid, _ in o}
        for sid in ("project_management", "design", "main_contract", "building_services", "furniture_fixtures"):
            self.assertIn(sid, got)
        main = o[("main_contract", "construction_procurement")]["milestone_date"]
        furn = o[("furniture_fixtures", "completion")]["milestone_date"]
        pm = o[("project_management", "design_procurement")]["milestone_date"]
        design = o[("design", "design_procurement")]["milestone_date"]
        self.assertLess(main, furn)              # furniture after the main contract
        self.assertLess(pm, design)              # project management before design
        for r in o.values():
            if r["window_start"]:
                self.assertGreaterEqual(r["window_start"], r["first_evidence"])

    def test_software_project_has_no_construction_services_and_is_never_act_now(self):
        pid = add_project(self.conn, "Customer feedback system renewal", "IT", [
            {"date": "2026-10-01", "stage": "planning", "quote": "Palautejärjestelmä uudistetaan vuonna 2027.",
             "timeline": {"procurement": "2027-H1"}, "basis": {"procurement": "stated"}}], services=())
        run_engage(self.conn)
        o = opps(self.conn, pid)
        self.assertEqual({sid for sid, _ in o}, {"other"})
        cls, eng, _ = pclass(self.conn, pid)
        self.assertNotEqual(cls, "act_now")
        self.assertFalse(services.has_core(self.conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone(), CAT))


JUDGE_REJECTED = [
    # (name, category, quote, item title, model field, expected reason)
    ("Housing projects by Helsingin kaupungin asunnot Oy", "housing",
     "Tytäryhteisöistä merkittävimmin lainakanta kasvoi Helsingin kaupungin asunnot Oy:ssä, noin 224 miljoonaa euroa",
     "Helsingin kaupungin vuoden 2025 tilinpäätöksen hyväksyminen", None, "company_finance"),
    ("Eteläsataman Islands zoning plan", "other_building",
     "Asemakaavan pohjakartta on hyväksytty kaavoitustyön pohjaksi.", "Eteläsataman saarten asemakaava", None,
     "zoning_base_map"),
    ("Promotion of children's nature contact in maternity clinics", "health_social_services",
     "valtuutettu Emma Karin aloite lasten luontokosketuksen edistämisestä Helsingin neuvoloissa",
     "Kokouksessa jätetyt aloitteet", None, "initiative_only"),
    ("Development of home education supervision", "services",
     "Kotiopetuksen valvontaa kehitetään yhteistyössä toimialan kanssa.", "Kotiopetuksen valvonta", "policy", "policy"),
    ("Implementation of New S2 Curriculum for Immigrant Students", "services",
     "Uudet S2-opetussuunnitelman perusteet otetaan käyttöön.", "Opetussuunnitelman muutos", None, "curriculum"),
    ("Renewal of Helsinki Building Code (Rakennusjärjestyksen uusiminen)", "other",
     "Rakennusjärjestyksen uusiminen käynnistetään.", "Rakennusjärjestyksen uusiminen", None, "regulation"),
]


class NotAProjectTest(unittest.TestCase):
    def test_signal_reasons(self):
        for name, cat, quote, title, field, want in JUDGE_REJECTED:
            sig = {"project_name": name, "category": cat, "signal_stage": "need_identified",
                   "expected_timeline": {}, "evidence": [{"quote_original": quote}], "not_a_project": field}
            self.assertEqual(relevance.signal_reason(sig, title), want, name)

    def test_six_judge_rejected_items_are_excluded(self):
        conn = db.connect(":memory:")
        pids = []
        for name, cat, quote, title, field, want in JUDGE_REJECTED:
            pid = add_project(conn, name, cat, [{"date": "2026-10-01", "stage": "need_identified", "quote": quote,
                                                  "title": title}], services=())
            if field:
                r = conn.execute("SELECT s.id, s.signal FROM signals s JOIN project_signals ps ON ps.signal_id=s.id"
                                 " WHERE ps.project_id=?", (pid,)).fetchone()
                sig = dict(json.loads(r["signal"]), not_a_project=field)
                conn.execute("UPDATE signals SET signal=? WHERE id=?", (json.dumps(sig), r["id"]))
            pids.append(pid)
        run_engage(conn)
        for pid, case in zip(pids, JUDGE_REJECTED):
            cls, eng, rc = pclass(conn, pid)
            self.assertEqual(cls, "hidden", case[0])
            self.assertTrue(rc.startswith("not_a_project"), (case[0], rc))

    def test_initiative_answer_with_planned_work_is_kept(self):
        sig = {"project_name": "Olympiastadion square renovation", "signal_stage": "need_identified",
               "expected_timeline": {"planning_start": "2029"},
               "evidence": [{"quote_original": "Aukio peruskorjataan vuosikymmenen vaihteessa."}]}
        self.assertIsNone(relevance.signal_reason(sig, "Valtuutettu Rauramon aloite Olympiastadionin etukentästä"))

    def test_pilot4_findings(self):
        youth = {"project_name": "Outdoor lighting improvement in Northern Helsinki", "signal_stage": "need_identified",
                 "expected_timeline": {}, "evidence": [{"quote_original": "Valaistusta parannetaan tarpeen mukaan."}]}
        self.assertEqual(relevance.signal_reason(youth, "Kaupunkiympäristölautakunnan vastaus nuorten aloitteeseen"),
                         "initiative_only")
        sale = {"project_name": "Pre-sale of plots in Kruunuvuorenranta", "signal_stage": "planning",
                "expected_timeline": {"completion": "2028"},
                "evidence": [{"quote_original": "Kaupunginvaltuusto hyväksyi tonttien esisopimuksen."}]}
        self.assertEqual(relevance.signal_reason(sale, "Kiinteistökauppa"), "land_sale")
        school = {"project_name": "New school and daycare buildings, Hermanni", "signal_stage": "planning",
                  "summary_en": "Leasing principles for plot 21689/1 where a new school and daycare will be built.",
                  "expected_timeline": {}, "evidence": [{"quote_original": "Tontille rakennetaan koulu ja päiväkoti."}]}
        self.assertIsNone(relevance.signal_reason(school, "Vuokrausperiaatteiden määrittäminen tontille 21689/1"))

    def test_project_mostly_regulation_is_excluded(self):
        conn = db.connect(":memory:")
        sigs = [{"date": "2026-10-01", "stage": "planning", "quote": "Rakennusjärjestyksen uusiminen, aidat.",
                 "title": "Rakennusjärjestyksen uusiminen"} for _ in range(4)]
        sigs.append({"date": "2026-10-01", "stage": "planning", "quote": "Katujen ja aukioiden päällysteet uusitaan.",
                     "title": "Ohjeet"})
        pid = add_project(conn, "Building code renewal", "other", sigs, services=())
        run_engage(conn)
        cls, _, rc = pclass(conn, pid)
        self.assertEqual((cls, rc), ("hidden", "not_a_project:regulation"))

    def test_real_school_project_is_kept(self):
        sig = {"project_name": "New school", "signal_stage": "planning", "expected_timeline": {},
               "evidence": [{"quote_original": "Hankkeen enimmäishinta on 32 miljoonaa euroa."}]}
        self.assertIsNone(relevance.signal_reason(sig, "Kalasataman peruskoulun hankesuunnitelma"))


if __name__ == "__main__":
    unittest.main()
