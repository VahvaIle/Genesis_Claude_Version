import json
import unittest

from genesis import db, merge
from genesis.llm import FakeLLM, LLMError

_n = [0]


def add_signal(conn, name, stage, *, quote, url, doc_date, org="City of Helsinki", summary=None,
               category="education_building", timeline=None, budget=None, services=None,
               department="Education Division", chunk_id=None, confidence=0.8, case_id=None,
               lifecycle=None, stakeholders=None, timeline_basis=None, body=None, case_history=None,
               budget_confidence=None):
    """Insert a source document + chunk + signal row; returns signals.id."""
    _n[0] += 1
    n = _n[0]
    if chunk_id is None:
        doc = conn.execute(
            "INSERT INTO raw_documents(url, content_hash, org, retrieved_at, published_at, doc_type,"
            " case_id, body, meeting_date, case_history) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (url, f"h{n}", org, "2026-01-01T00:00:00+00:00", doc_date, "meeting_minutes", case_id, body,
             doc_date if case_id else None,
             json.dumps(case_history) if case_history is not None else None)).lastrowid
        chunk_id = conn.execute("INSERT INTO document_chunks(document_id, seq, text) VALUES (?,?,?)",
                                (doc, 0, quote)).lastrowid
    timeline = timeline or {"planning_start": None, "procurement": None, "completion": None}
    sig = {
        "signal_id": f"sig_2026_01_01_{n:04d}", "project_name": name, "organization": org,
        "department": department, "category": category, "signal_stage": stage,
        "summary_en": summary or name, "expected_timeline": timeline,
        "earliest_date": None, "estimated_budget_eur": budget,
        "budget_confidence": budget_confidence or ("stated" if budget else "not_stated"),
        "services_needed": services or [], "contact_hint": None, "confidence": confidence,
        "evidence": [{"quote_original": quote, "quote_en": None, "source_url": url,
                      "document_type": "meeting_minutes", "document_date": doc_date, "page": None}],
        "relevance_score": None, "suggested_action": None,
    }
    if case_id is not None or lifecycle is not None:   # v2 fields (absent in v1 signals)
        sig.update({"case_id": case_id, "lifecycle": lifecycle, "stakeholders": stakeholders or [],
                    "timeline_basis": timeline_basis or {}})
    from genesis.signals import earliest_date
    sig["earliest_date"] = earliest_date(timeline)
    return conn.execute(
        "INSERT INTO signals(signal_id, chunk_id, signal, confidence, earliest_date, prompt_version, created_at,"
        " case_id, lifecycle) VALUES (?,?,?,?,?,?,?,?,?)",
        (sig["signal_id"], chunk_id, json.dumps(sig), confidence, sig["earliest_date"], "extract-v1",
         f"2026-01-01T00:00:{n % 60:02d}+00:00", case_id, lifecycle)).lastrowid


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


def fail_llm(test):
    def responder(name, values):
        test.fail(f"no LLM call expected, got {name}")
    return responder


CASE = "HEL 2025-001234"


class CaseMergeTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def projects(self):
        return self.conn.execute("SELECT * FROM projects ORDER BY id").fetchall()

    def test_same_case_joins_without_llm(self):
        add_signal(self.conn, "Kalasatama new primary school (Kalasataman peruskoulu)", "need_identified",
                   quote="Kalasatamaan tarvitaan uusi peruskoulu.", url="https://x/1", doc_date="2025-03-01",
                   case_id=CASE, lifecycle="pre_tender")
        add_signal(self.conn, "Kalasataman peruskoulun hankesuunnitelma", "planning",
                   quote="Kalasataman peruskoulun hankesuunnitelma hyväksytään.", url="https://x/2",
                   doc_date="2026-02-01", case_id=CASE, lifecycle="pre_tender", category="other")
        stats = merge.run(self.conn, FakeLLM(self.conn, fail_llm(self)))
        self.assertEqual((stats["created"], stats["case_joined"], stats["llm_calls"]), (1, 1, 0))
        p = self.projects()[0]
        self.assertEqual(json.loads(p["case_ids"]), [CASE])
        self.assertEqual(p["current_stage"], "planning")

    def test_case_with_several_projects(self):
        # one decision (same chunk) covers two projects -> two projects in the case
        a = add_signal(self.conn, "Pasilan peruskoulun peruskorjaus", "planning",
                       quote="Pasilan peruskoulun ja Malmin päiväkodin hankkeet.", url="https://x/1",
                       doc_date="2025-05-01", case_id=CASE, lifecycle="pre_tender")
        chunk = self.conn.execute("SELECT chunk_id FROM signals WHERE id=?", (a,)).fetchone()[0]
        add_signal(self.conn, "Malmin päiväkodin uudisrakennus", "planning",
                   quote="Pasilan peruskoulun ja Malmin päiväkodin hankkeet.", url="https://x/1",
                   doc_date="2025-05-01", case_id=CASE, lifecycle="pre_tender", chunk_id=chunk)
        llm = FakeLLM(self.conn, fail_llm(self))
        self.assertEqual(merge.run(self.conn, llm)["created"], 2)
        # a later decision in the case about one of them -> joins it by name, no LLM
        add_signal(self.conn, "Malmin päiväkoti, uudisrakennus", "procurement_coming",
                   quote="Malmin päiväkodin urakka päätetään kilpailuttaa.", url="https://x/2",
                   doc_date="2026-01-10", case_id=CASE, lifecycle="pre_tender")
        stats = merge.run(self.conn, llm)
        self.assertEqual((stats["case_joined"], stats["llm_calls"]), (1, 0))
        malmi = [p for p in self.projects() if p["name"].startswith("Malmin")][0]
        self.assertEqual(malmi["current_stage"], "procurement_coming")
        # an unrelated name in the same case -> the LLM decides among the case's projects
        add_signal(self.conn, "Vuosaaren kirjaston laajennus", "planning",
                   quote="Vuosaaren kirjaston laajennuksen suunnittelu.", url="https://x/3",
                   doc_date="2026-02-10", case_id=CASE, lifecycle="pre_tender", category="other_building")
        asked = []

        def no_and_record(name, values):
            asked.append(values["project_a"]["name"])
            return {"same_project": False}
        stats = merge.run(self.conn, FakeLLM(self.conn, no_and_record))
        self.assertEqual(stats["created"], 1)
        self.assertEqual(len(asked), 2)
        self.assertEqual(set(asked), {"Pasilan peruskoulun peruskorjaus", "Malmin päiväkodin uudisrakennus"})

    def test_single_case_project_but_clearly_different_name_asks(self):
        add_signal(self.conn, "Pasilan peruskoulun peruskorjaus", "planning",
                   quote="Pasilan peruskoulun peruskorjaus.", url="https://x/1", doc_date="2025-05-01",
                   case_id=CASE, lifecycle="pre_tender")
        add_signal(self.conn, "Kalasataman raitiotie", "planning", quote="Kalasataman raitiotie.",
                   url="https://x/2", doc_date="2025-06-01", case_id=CASE, lifecycle="pre_tender",
                   category="transport")
        llm = FakeLLM(self.conn, no)
        stats = merge.run(self.conn, llm)
        self.assertEqual((stats["created"], stats["llm_calls"]), (2, 1))

    def test_lifecycle_latest_by_document_date_terminal_sticky(self):
        name = "Vuosaaren päiväkoti"
        add_signal(self.conn, name, "procurement_coming", quote="Vuosaaren päiväkoti valmistui.",
                   url="https://x/done", doc_date="2026-03-01", case_id=CASE, lifecycle="completed")
        merge.run(self.conn, FakeLLM(self.conn, fail_llm(self)))
        # processed later, but OLDER document: must not reopen the project or lower the stage
        add_signal(self.conn, name, "need_identified", quote="Vuosaareen tarvitaan päiväkoti.",
                   url="https://x/old", doc_date="2024-01-01", case_id=CASE, lifecycle="pre_tender")
        merge.run(self.conn, FakeLLM(self.conn, fail_llm(self)))
        # same-date signal saying pre_tender: completed is sticky
        add_signal(self.conn, name, "planning", quote="Vuosaaren päiväkodin hanke.",
                   url="https://x/same", doc_date="2026-03-01", case_id=CASE, lifecycle="pre_tender")
        merge.run(self.conn, FakeLLM(self.conn, fail_llm(self)))
        p = self.projects()[0]
        self.assertEqual(len(self.projects()), 1)
        self.assertEqual((p["lifecycle"], p["current_stage"]), ("completed", "procurement_coming"))
        self.assertEqual((p["first_seen_date"], p["last_event_date"]), ("2024-01-01", "2026-03-01"))
        self.assertIsNone(p["procurement_estimate"])   # completed: no estimate
        # a strictly later document says otherwise -> reopened
        add_signal(self.conn, name, "planning", quote="Vuosaaren päiväkodin laajennus.",
                   url="https://x/new", doc_date="2026-09-01", case_id=CASE, lifecycle="pre_tender")
        merge.run(self.conn, FakeLLM(self.conn, fail_llm(self)))
        self.assertEqual(self.projects()[0]["lifecycle"], "pre_tender")

    def test_order_independent_fields(self):
        docs = [
            dict(name="Kontulan uimahallin peruskorjaus", stage="need_identified", doc_date="2025-01-15",
                 quote="Kontulan uimahalli on peruskorjattava.", url="https://x/a",
                 stakeholders=[{"role": "decision_body", "name": "Kulttuuri- ja vapaa-aikalautakunta"}],
                 timeline={"planning_start": "2025", "procurement": None, "completion": None},
                 timeline_basis={"planning_start": "stated"}),
            dict(name="Kontulan uimahalli, peruskorjaus", stage="planning", doc_date="2026-04-01",
                 quote="Kontulan uimahallin hankesuunnitelma hyväksytään.", url="https://x/b", budget=8e6,
                 budget_confidence="estimated",
                 stakeholders=[{"role": "decision_body", "name": "Kaupunginhallitus"},
                               {"role": "decision_body", "name": "kulttuuri- ja vapaa-aikalautakunta"}],
                 timeline={"planning_start": None, "procurement": None, "completion": "2029"},
                 timeline_basis={"completion": "estimated"}),
        ]
        history = [{"body": "Kaupunginvaltuusto", "meeting": "6/2026", "date": "2026-05-20",
                    "url": "https://x/kv"},
                   {"body": "Kaupunginhallitus", "date": "2026-04-01", "url": "https://x/b"}]
        results = []
        for order in (docs, list(reversed(docs))):
            conn = db.connect(":memory:")
            for d in order:
                add_signal(conn, d["name"], d["stage"], quote=d["quote"], url=d["url"], doc_date=d["doc_date"],
                           budget=d.get("budget"), budget_confidence=d.get("budget_confidence"),
                           case_id=CASE, lifecycle="pre_tender", stakeholders=d["stakeholders"],
                           timeline=d["timeline"], timeline_basis=d["timeline_basis"],
                           category="other_building", body="Kaupunginhallitus", case_history=history)
            merge.run(conn, FakeLLM(conn, fail_llm(self)))
            p = dict(conn.execute("SELECT * FROM projects").fetchone())
            tl_entries = merge.decision_timeline(conn, p["id"])
            results.append((p, tl_entries))
            conn.close()
        (p1, t1), (p2, t2) = results
        keys = ["current_stage", "lifecycle", "timeline", "timeline_basis", "estimated_budget_eur",
                "budget_confidence", "stakeholders", "first_seen_date", "last_event_date",
                "procurement_estimate", "procurement_basis", "case_ids"]
        self.assertEqual({k: p1[k] for k in keys}, {k: p2[k] for k in keys})
        p = p1
        self.assertEqual(p["current_stage"], "planning")
        self.assertEqual(json.loads(p["timeline"]), {"planning_start": "2025", "procurement": None,
                                                     "completion": "2029"})
        self.assertEqual(json.loads(p["timeline_basis"]), {"planning_start": "stated", "procurement": None,
                                                           "completion": "estimated"})
        self.assertEqual((p["estimated_budget_eur"], p["budget_confidence"]), (8e6, "estimated"))
        self.assertEqual(len(json.loads(p["stakeholders"])), 2)   # case-insensitive dedup
        self.assertEqual(p["last_event_date"], "2026-05-20")        # from the portal case history
        # planning approved -> procurement +6..12 months after the last event (midpoint +9) -> 2027-H1
        self.assertEqual((p["procurement_estimate"], p["procurement_basis"]), ("2027-H1", "system_estimate"))
        self.assertEqual([(e["date"], e["source"]) for e in t1],
                         [("2025-01-15", "document"), ("2026-04-01", "document"), ("2026-05-20", "portal")])
        self.assertEqual(t1[-1]["url"], "https://x/kv")
        self.assertEqual(t1, t2)


if __name__ == "__main__":
    unittest.main()
