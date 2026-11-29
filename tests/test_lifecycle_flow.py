"""End-to-end: filter -> extract -> merge -> score -> digest over a small synthetic
multi-document case, with FakeLLM (no network). Checks case-ID consolidation, rule
pre-filter, lifecycle separation, estimates vs facts, and idempotency (second run =
zero LLM calls)."""
from tests import LEGACY_CATALOGUE
import json
import unittest

from genesis import catalogue, db, digest, extract, feedback, filter as flt, merge, score
from genesis.llm import FakeLLM

CAT = catalogue.load(LEGACY_CATALOGUE)
TODAY = "2026-11-28"
CASE_SCHOOL = "HEL 2025-004321"
CASE_SWIM = "HEL 2023-000999"
SCHOOL = "New primary school, Kalasatama (Kalasataman peruskoulu)"
SWIM = "Kontula swimming hall renovation (Kontulan uimahallin peruskorjaus)"

SCHOOL_HISTORY = [
    {"body": "Kasvatus- ja koulutuslautakunta", "meeting": "4/2025", "date": "2025-03-10",
     "url": "https://paatokset.hel.fi/fi/asia/hel-2025-004321/kasko"},
    {"body": "Kaupunginhallitus", "meeting": "5/2026", "date": "2026-02-02",
     "url": "https://paatokset.hel.fi/fi/asia/hel-2025-004321/kh"},
    {"body": "Kaupunginvaltuusto", "meeting": "4/2026", "date": "2026-02-25",
     "url": "https://paatokset.hel.fi/fi/asia/hel-2025-004321/kv"},
]

T_NEED = ("Kalasataman alueen oppilasmäärä kasvaa voimakkaasti. Kalasatamaan tarvitaan uusi "
          "peruskoulu noin 700 oppilaalle. Lautakunta hyväksyy tarveselvityksen.")
T_PLAN = ("Kaupunginhallitus hyväksyy Kalasataman peruskoulun hankesuunnitelman. Hankkeen "
          "enimmäishinta on 32 miljoonaa euroa. Urakan kilpailutus on tarkoitus käynnistää "
          "arviolta vuonna 2027 ja koulu valmistuu elokuussa 2029. Esittelijä: kaupunginjohtaja. "
          "Lisätiedot: projektipäällikkö, puh. 09 310 12345, etunimi.sukunimi@hel.fi")
T_ATTACH = ("Liite: Kalasataman peruskoulun hankesuunnitelma. Tilaohjelma käsittää 9 000 m2. "
            "Hankkeen enimmäishinta on 32 miljoonaa euroa.")
T_ELECTION = "Kaupunginhallitus valitsee jäsenet vaalilautakuntaan hankkeen ajaksi."
T_FORMAL = "Kokouksen laillisuus ja päätösvaltaisuus todettiin."
T_SWIM_TENDER = "Kontulan uimahallin peruskorjauksen urakka on kilpailutettu ja urakkasopimus allekirjoitetaan."
T_SWIM_DONE = "Kontulan uimahallin peruskorjaus valmistui ja halli otettiin käyttöön syyskuussa 2026."


def add_doc(conn, n, text, *, doc_type="decision", published_at, case_id=None, body=None,
            meeting_date=None, item_title=None, case_history=None, rule=None, attachment_of=None):
    doc = conn.execute(
        "INSERT INTO raw_documents(url, content_hash, doc_type, org, published_at, retrieved_at, read_at,"
        " case_id, body, meeting_date, item_title, case_history, rule_result, attachment_of)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f"https://paatokset.hel.fi/doc{n}", f"hash{n}", doc_type, "City of Helsinki", published_at,
         db.now(), db.now(), case_id, body, meeting_date, item_title,
         json.dumps(case_history) if case_history else None, json.dumps(rule) if rule else None,
         attachment_of)).lastrowid
    conn.execute("INSERT INTO document_chunks(document_id, seq, section_title, text) VALUES (?,?,?,?)",
                 (doc, 1, item_title, text))
    return doc


def sig(name, stage, lifecycle, quote, **kw):
    s = {"project_name": name, "organization": "City of Helsinki", "department": None,
         "category": "education_building", "signal_stage": stage, "lifecycle": lifecycle,
         "summary_en": kw.pop("summary", name), "expected_timeline": kw.pop("timeline", {}),
         "timeline_basis": kw.pop("basis", {}), "estimated_budget_eur": kw.pop("budget", None),
         "budget_confidence": kw.pop("budget_confidence", "not_stated"),
         "services_needed": kw.pop("services", ["architecture"]),
         "stakeholders": kw.pop("stakeholders", []),
         "evidence": [{"quote_original": quote, "quote_en": None}], "contact_hint": None,
         "confidence": 0.9}
    s.update(kw)
    return s


def responder(name, v):
    if name == "filter":
        return {"relevant": True, "category": "building", "reason": "project"}
    if name == "same_project":
        a, b = json.dumps(v["project_a"]), json.dumps(v["project_b"])
        return {"same_project": ("Kalasata" in a) == ("Kalasata" in b)}
    if name == "sales_note":
        return {"sales_note": "Early chance for architecture. Contact the Education Division.",
                "suggested_action": "Intro with Education Division in Q1 2027"}
    text = v["text"]
    if text == T_NEED:
        return {"signals": [sig(SCHOOL, "need_identified", "pre_tender", "Kalasatamaan tarvitaan uusi peruskoulu",
                                stakeholders=[{"role": "decision_body", "name": "Kasvatus- ja koulutuslautakunta"}])]}
    if text == T_PLAN:
        return {"signals": [sig(SCHOOL, "planning", "pre_tender", "Hankkeen enimmäishinta on 32 miljoonaa euroa.",
                                budget=32e6, budget_confidence="stated",
                                timeline={"procurement": "2027", "completion": "2029-08"},
                                basis={"procurement": "estimated", "completion": "stated"},
                                stakeholders=[{"role": "decision_body", "name": "Kaupunginhallitus"},
                                              {"role": "presenter", "name": "Kaupunginjohtaja"},
                                              {"role": "contact",
                                               "name": "projektipäällikkö, puh. 09 310 12345, etunimi.sukunimi@hel.fi"}])]}
    if text == T_ATTACH:
        return {"signals": [sig("Kalasatama primary school project plan", "planning", "pre_tender",
                                "Tilaohjelma käsittää 9 000 m2.")]}
    if text == T_SWIM_TENDER:
        return {"signals": [sig(SWIM, "tender_open", "tendered", "Kontulan uimahallin peruskorjauksen urakka on kilpailutettu",
                                category="other_building")]}
    if text == T_SWIM_DONE:
        return {"signals": [sig(SWIM, "tender_open", "completed", "Kontulan uimahallin peruskorjaus valmistui",
                                category="other_building")]}
    return {"signals": []}


def build_case(conn):
    add_doc(conn, 1, T_NEED, published_at="2025-03-12", meeting_date="2025-03-10", case_id=CASE_SCHOOL,
            body="Kasvatus- ja koulutuslautakunta", item_title="Kalasataman peruskoulun tarveselvitys",
            case_history=SCHOOL_HISTORY[:1], rule={"keep": True, "project": True})
    item = add_doc(conn, 2, T_PLAN, published_at="2026-02-04", meeting_date="2026-02-02", case_id=CASE_SCHOOL,
                   body="Kaupunginhallitus", item_title="Kalasataman peruskoulun hankesuunnitelma",
                   case_history=SCHOOL_HISTORY)
    add_doc(conn, 3, T_ATTACH, doc_type="attachment", published_at="2026-02-04", attachment_of=item)
    add_doc(conn, 4, T_ELECTION, published_at="2026-02-04", meeting_date="2026-02-02",
            body="Kaupunginhallitus", item_title="Vaalilautakunnan jäsenten valinta",
            rule={"keep": False, "reason": "election"})
    add_doc(conn, 5, T_FORMAL, published_at="2026-02-04", item_title="Kokouksen järjestäytyminen")
    add_doc(conn, 6, T_SWIM_TENDER, published_at="2024-05-02", meeting_date="2024-04-29", case_id=CASE_SWIM,
            body="Kaupunkiympäristölautakunta", item_title="Kontulan uimahallin urakka")
    add_doc(conn, 7, T_SWIM_DONE, published_at="2026-10-05", meeting_date="2026-10-01", case_id=CASE_SWIM,
            body="Kulttuuri- ja vapaa-aikalautakunta", item_title="Kontulan uimahallin käyttöönotto")


def run_all(conn, llm):
    return {"filter": flt.run(conn, llm, workers=4), "extract": extract.run(conn, llm, CAT, workers=4),
            "merge": merge.run(conn, llm), "score": score.run(conn, llm, CAT, today=TODAY, workers=4)}


class LifecycleFlowTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        build_case(self.conn)
        self.llm = FakeLLM(self.conn, responder)
        self.stats = run_all(self.conn, self.llm)

    def project(self, prefix):
        r = self.conn.execute("SELECT id FROM projects WHERE name LIKE ?", (prefix + "%",)).fetchone()
        return feedback.get_project(self.conn, r["id"])

    def test_rules_and_gates_before_ai(self):
        f = self.stats["filter"]
        self.assertEqual((f["rule_skipped"], f["keyword_skipped"], f["llm_calls"]), (1, 1, 5))
        filtered_texts = [v["text"] for n, v in self.llm.calls if n == "filter"]
        self.assertNotIn(T_ELECTION, filtered_texts)
        self.assertNotIn(T_FORMAL, filtered_texts)

    def test_consolidated_projects(self):
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 2)
        m = self.stats["merge"]
        self.assertEqual(m["llm_calls"], 0)          # all joins via case ID
        self.assertEqual(m["case_joined"], 3)        # 2 more school signals + 1 swim signal
        school = self.project("New primary school")
        self.assertEqual(school["case_ids"], [CASE_SCHOOL])
        self.assertEqual(len(school["history"]), 3)  # need, plan, attachment
        self.assertEqual((school["lifecycle"], school["current_stage"]), ("pre_tender", "planning"))
        self.assertEqual((school["estimated_budget_eur"], school["budget_confidence"]), (32e6, "stated"))
        self.assertEqual(school["procurement_text"], "2027 (est. by source)")
        self.assertEqual(school["implementation_text"], "2029-08 (confirmed)")
        self.assertEqual(school["first_seen_date"], "2025-03-10")
        self.assertEqual(school["last_event_date"], "2026-02-25")   # council decision from case history
        names = [s["name"] for s in school["stakeholders"]]
        self.assertIn("Kaupunginhallitus", names)
        self.assertIn("Kasvatus- ja koulutuslautakunta", names)
        self.assertNotIn("@", json.dumps(school["stakeholders"]))
        self.assertNotIn("310 12345", json.dumps(school["stakeholders"]))
        # facts vs estimates
        self.assertIn(("Budget", "EUR 32.0M"), school["facts"]["facts"])
        self.assertIn(("Completion", "2029-08"), school["facts"]["facts"])
        self.assertIn(("Procurement", "2027", "estimated"), school["facts"]["estimates"])
        # decision timeline: our documents + the council decision only known from the portal
        tl = [(e["date"], e["source"]) for e in school["decision_timeline"]]
        self.assertEqual(tl[0], ("2025-03-10", "document"))
        self.assertIn(("2026-02-25", "portal"), tl)
        self.assertEqual([e["date"] for e in school["decision_timeline"]],
                         sorted(e["date"] for e in school["decision_timeline"]))
        self.assertTrue(all(e["url"] for e in school["decision_timeline"]))
        # signals carry case_id and lifecycle columns; attachment inherited the case
        rows = self.conn.execute("SELECT case_id, lifecycle FROM signals ORDER BY id").fetchall()
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(r["case_id"] for r in rows))
        ctx = [v for n, v in self.llm.calls if n == "extract" and v["text"] == T_ATTACH][0]
        self.assertEqual(ctx["parent_title"], "Kalasataman peruskoulun hankesuunnitelma")

    def test_lifecycle_separation_and_digest(self):
        school, swim = self.project("New primary school"), self.project("Kontula")
        self.assertEqual(swim["lifecycle"], "completed")
        self.assertIsNone(swim["note"])            # closed lifecycle: no sales-note LLM call
        self.assertIsNotNone(school["note"])
        self.assertFalse(swim["active"])
        self.assertTrue(school["active"])
        self.assertEqual(self.stats["score"]["notes"], 1)
        res = digest.build(self.conn, since="2000-01-01")
        sections = {r["project"]: r["section"] for r in res["rows"]}
        self.assertEqual(sections, {school["name"]: "active", swim["name"]: "closed"})
        self.assertIn("2027 (est. by source)", res["markdown"])
        self.assertIn("https://paatokset.hel.fi/fi/asia/hel-2025-004321/kv", res["html"])

    def test_second_run_makes_no_llm_calls(self):
        before = self.conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0]
        self.assertEqual(before, len(self.llm.calls))
        llm2 = FakeLLM(self.conn, lambda n, v: self.fail(f"unexpected {n} call"))
        stats = run_all(self.conn, llm2)
        self.assertEqual(llm2.calls, [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0], before)
        self.assertEqual((stats["filter"]["chunks"], stats["extract"]["chunks"], stats["merge"]["signals"],
                          stats["score"]["projects"]), (0, 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
