import contextlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from genesis import db, evaluate
from genesis.llm import FakeLLM, LLMError

QUOTE_A1 = "Pasilan peruskoulun tilat ovat huonokuntoiset ja vaativat peruskorjauksen."
QUOTE_A2 = "Pasilan peruskoulun peruskorjaukseen varataan 12 milj. euroa vuodelle 2027."
QUOTE_B = "Malmin uimahallin laajennuksen hankesuunnitelma hyväksytään."
QUOTE_C = "Kalasataman uuden päiväkodin urakka kilpailutetaan syksyllä 2026."


def _doc(conn, url, text, doc_type="meeting_minutes", date="2026-02-10", rule_result=None):
    return conn.execute(
        "INSERT INTO raw_documents(url, content_hash, org, retrieved_at, published_at, doc_type, text,"
        " read_at, rule_result, item_title) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (url, f"h-{url}", "City of Helsinki", "2026-01-01T00:00:00+00:00", date, doc_type, text,
         "2026-01-01T00:00:00+00:00", json.dumps(rule_result) if rule_result else None,
         "Item " + url[-2:])).lastrowid


def _chunk(conn, doc, text, result=None, seq=0):
    return conn.execute(
        "INSERT INTO document_chunks(document_id, seq, section_title, text, filter_result, filtered_at)"
        " VALUES (?,?,?,?,?,?)", (doc, seq, "Section", text, json.dumps(result) if result else None,
                                  "2026-01-02T00:00:00+00:00" if result else None)).lastrowid


def _signal(conn, chunk, name, stage, quote, url, date, budget=None, lifecycle="pre_tender"):
    n = [conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] + 1]
    sig = {"project_name": name, "organization": "City of Helsinki", "department": None,
           "category": "education_building", "signal_stage": stage, "lifecycle": lifecycle,
           "summary_en": name,
           "expected_timeline": {"planning_start": None, "procurement": None, "completion": None},
           "timeline_basis": {"planning_start": None, "procurement": None, "completion": None},
           "estimated_budget_eur": budget, "budget_confidence": "stated" if budget else "not_stated",
           "services_needed": [], "contact_hint": None, "confidence": 0.8,
           "evidence": [{"quote_original": quote, "quote_en": None, "source_url": url,
                         "document_type": "meeting_minutes", "document_date": date, "page": None}]}
    return conn.execute(
        "INSERT INTO signals(signal_id, chunk_id, signal, confidence, prompt_version, created_at, merged_at,"
        " lifecycle) VALUES (?,?,?,?,?,?,?,?)",
        (f"sig_{n[0]:04d}", chunk, json.dumps(sig, ensure_ascii=False), 0.8, "extract-v2",
         f"2026-01-03T00:00:{n[0] % 60:02d}+00:00", "2026-01-04T00:00:00+00:00", lifecycle)).lastrowid


def _project(conn, name, signal_ids, stage, lifecycle="pre_tender", score=None, first_seen=None):
    pid = conn.execute(
        "INSERT INTO projects(name, org, category, current_stage, lifecycle, relevance_score, first_seen_date,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (name, "City of Helsinki", "education_building", stage, lifecycle, score, first_seen,
         "2026-01-04T00:00:00+00:00", "2026-01-04T00:00:00+00:00")).lastrowid
    for s in signal_ids:
        conn.execute("INSERT INTO project_signals(project_id, signal_id) VALUES (?,?)", (pid, s))
    return pid


def build_dataset():
    conn = db.connect(":memory:")
    rel = {"relevant": True, "method": "llm"}
    d1 = _doc(conn, "https://paatokset.hel.fi/a1", QUOTE_A1, date="2025-01-15")
    d2 = _doc(conn, "https://paatokset.hel.fi/a2", "Talousarvio. " + QUOTE_A2, date="2026-03-01")
    d3 = _doc(conn, "https://paatokset.hel.fi/b1", QUOTE_B, date="2026-02-01")
    d4 = _doc(conn, "https://paatokset.hel.fi/c1", QUOTE_C, date="2026-06-01")
    s1 = _signal(conn, _chunk(conn, d1, QUOTE_A1, rel), "Pasila school renovation", "need_identified",
                 QUOTE_A1, "https://paatokset.hel.fi/a1", "2025-01-15")
    s2 = _signal(conn, _chunk(conn, d2, "Talousarvio. " + QUOTE_A2, rel), "Pasila school renovation",
                 "procurement_coming", QUOTE_A2, "https://paatokset.hel.fi/a2", "2026-03-01", budget=12e6)
    s3 = _signal(conn, _chunk(conn, d3, QUOTE_B, rel), "Malmi swimming hall extension", "planning",
                 QUOTE_B, "https://paatokset.hel.fi/b1", "2026-02-01")
    # a hallucinated quote that is NOT in the source text
    s4 = _signal(conn, _chunk(conn, d4, QUOTE_C, rel), "Kalasatama day care centre", "tender_open",
                 "Kalasataman päiväkodin rakentaminen alkaa heti vuonna 2025.", "", "2026-06-01",
                 lifecycle="tendered")
    p1 = _project(conn, "Pasila school renovation", [s1, s2], "procurement_coming", score=72)
    p2 = _project(conn, "Malmi swimming hall extension", [s3], "planning", score=45)
    p3 = _project(conn, "Kalasatama day care centre", [s4], "tender_open", lifecycle="tendered")
    _project(conn, "Pasila school renovation", [], "planning")  # orphan + duplicate name
    # filtered-out chunks: 3 keyword, 2 fast model, 1 rule chunk + 1 rule-dropped document
    dk = _doc(conn, "https://paatokset.hel.fi/k1", "x")
    for i in range(3):
        _chunk(conn, dk, f"Kokouksen avaus {i}", {"relevant": False, "method": "keyword"}, seq=i)
    dl = _doc(conn, "https://paatokset.hel.fi/l1", "y")
    _chunk(conn, dl, "Lausunto koulun hankkeesta, uusi koulu tarvitaan Vuosaareen.",
           {"relevant": False, "method": "llm", "reason": "statement"}, seq=0)
    _chunk(conn, dl, "Henkilöstöasia.", {"relevant": False, "method": "llm"}, seq=1)
    dr = _doc(conn, "https://paatokset.hel.fi/r1", "z")
    _chunk(conn, dr, "Valitus", {"relevant": False, "method": "rule"}, seq=0)
    _doc(conn, "https://paatokset.hel.fi/r2", "Jäsenen valinta", rule_result={"drop": True, "rule": "election"})
    # investment programme reference document
    _doc(conn, "https://www.hel.fi/inv", "PROGRAMME", doc_type="investment_programme")
    # llm calls: one with logged cost, one estimated from PRICES
    for step, model, i, o, cost in (("filter", "openai/gpt-4.1-nano", 1000, 100, None),
                                    ("extract", "openai/gpt-4.1-mini", 2000, 500, 0.01),
                                    ("extract", "openai/gpt-4.1-mini", 2000, 500, None)):
        conn.execute("INSERT INTO llm_calls(step, model, prompt_name, prompt_version, input_tokens,"
                     " output_tokens, cost_usd, latency_ms, ok, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (step, model, step, "v1", i, o, cost, 500, 1, "2026-01-02T00:00:00+00:00"))
    conn.execute("INSERT INTO runs(started_at, finished_at, ok, stats) VALUES (?,?,?,?)",
                 ("2026-01-02T00:00:00+00:00", "2026-01-02T00:30:00+00:00", 1,
                  json.dumps({"collect": {"new_documents": 10, "seconds": 600}, "filter": {"seconds": 60}})))
    for i, st in enumerate(("pending", "pending", "done")):
        conn.execute("INSERT INTO crawl_queue(url, org, adapter, kind, status, discovered_at) VALUES (?,?,?,?,?,?)",
                     (f"https://q/{i}", "City of Helsinki", "helsinki_ahjo", "meeting", st, f"2026-01-0{i + 1}"))
    conn.execute("INSERT INTO feedback(project_id, verdict, created_at) VALUES (?,?,?)", (p1, "useful", "2026-01-05"))
    conn.execute("INSERT INTO feedback(project_id, verdict, created_at) VALUES (?,?,?)", (p2, "wrong", "2026-01-05"))
    conn.commit()
    return conn, {"p1": p1, "p2": p2, "p3": p3, "s4": s4}


def fake_parse_rows(text):
    return [{"name": "Pasilan peruskoulun peruskorjaus", "budget_eur": 12e6},
            {"name": "Vuosaaren uusi lukio", "budget_eur": 30e6},
            {"name": "Malmin uimahallin laajennus"}]


def judge_responder(prompt, values):
    if prompt == "judge_signal":
        real = "no" if "Kalasatama" in json.dumps(values["signal"]) else "yes"
        return {"real_project": real, "stage_correct": True, "lifecycle_correct": True,
                "budget_correct": True, "timeline_supported": True, "basis_correct": False,
                "reason": "ok"}
    if prompt == "judge_missed":
        hit = "Vuosaare" in values["text"]
        return {"contains_project": "yes" if hit else "no",
                "project_title": "Vuosaari school" if hit else None, "reason": "r"}
    if prompt == "judge_merge":
        return {"same_project": True, "different_records": [], "reason": "same"}
    raise AssertionError(prompt)


class WilsonTest(unittest.TestCase):
    def test_known_values(self):
        w = evaluate.wilson(35, 50)
        self.assertEqual(w["rate"], 0.7)
        self.assertAlmostEqual(w["lo"], 0.5625, places=3)
        self.assertAlmostEqual(w["hi"], 0.8090, places=3)

    def test_edges(self):
        self.assertIsNone(evaluate.wilson(0, 0)["rate"])
        w = evaluate.wilson(0, 10)
        self.assertEqual(w["lo"], 0.0)
        self.assertGreater(w["hi"], 0.2)
        self.assertEqual(evaluate.wilson(10, 10)["hi"], 1.0)


class SamplingTest(unittest.TestCase):
    def test_stratified_covers_all_strata_and_is_deterministic(self):
        items = [("a", i) for i in range(90)] + [("b", i) for i in range(9)] + [("c", 0)]
        s1 = evaluate.stratified_sample(items, lambda x: x[0], 10, random.Random(1))
        s2 = evaluate.stratified_sample(items, lambda x: x[0], 10, random.Random(1))
        self.assertEqual(s1, s2)
        self.assertEqual(len(s1), 10)
        self.assertEqual({x[0] for x in s1}, {"a", "b", "c"})
        self.assertEqual(len(set(s1)), 10)

    def test_small_population_returns_all(self):
        self.assertEqual(len(evaluate.stratified_sample([1, 2], lambda x: x, 50, random.Random(0))), 2)


class IntegrityTest(unittest.TestCase):
    def test_detects_fake_quote_missing_url_and_duplicates(self):
        conn, ids = build_dataset()
        r = evaluate.integrity(conn)
        self.assertEqual(r["signals"], 4)
        self.assertEqual(r["pct_all_quotes_verbatim"], 75.0)
        self.assertEqual([b["signal_id"] for b in r["signals_with_unverified_quote"]], ["sig_0004"])
        self.assertEqual(r["signals_missing_url"], ["sig_0004"])
        self.assertIn("päiväkodin rakentaminen", r["signals_with_unverified_quote"][0]["quote"])
        self.assertEqual(r["pct_with_source_url"], 75.0)
        self.assertEqual(r["projects_without_signals"], 1)
        self.assertEqual(r["duplicate_project_names"], 1)
        self.assertEqual(r["pct_schema_valid"], 100.0)
        self.assertFalse(r["pass"])

    def test_schema_problems(self):
        self.assertIn("no evidence", evaluate.schema_problems({"project_name": "x", "signal_stage": "planning",
                                                               "category": "IT", "confidence": 0.5,
                                                               "budget_confidence": "not_stated",
                                                               "expected_timeline": {}}))
        self.assertEqual(evaluate.schema_problems("x"), ["not a JSON object"])


class FilterRecallTest(unittest.TestCase):
    def test_units_per_method(self):
        conn, _ = build_dataset()
        units = evaluate.filtered_out_units(conn)
        self.assertEqual({m: len(v) for m, v in units.items()}, {"keyword": 3, "fast_model": 2, "rule": 2})
        self.assertIn("doc:", " ".join(u["ref"] for u in units["rule"]))

    def test_miss_rate_per_method_and_list_of_misses(self):
        conn, _ = build_dataset()
        judge = evaluate.Judge(FakeLLM(conn, judge_responder))
        r = evaluate.filter_recall(conn, judge, 50, random.Random(1))
        fm = r["methods"]["fast_model"]
        self.assertEqual(fm["judged"], 2)
        self.assertEqual(fm["miss_rate"]["k"], 1)
        self.assertEqual(fm["misses"][0]["project"], "Vuosaari school")
        self.assertEqual(fm["misses"][0]["url"], "https://paatokset.hel.fi/l1")
        self.assertEqual(r["methods"]["keyword"]["miss_rate"]["k"], 0)
        self.assertAlmostEqual(r["weighted_miss_rate"], (2 / 7) * 0.5, places=3)
        self.assertFalse(r["pass"])  # ~7 misses per 50 > 2

    def test_miss_already_captured_elsewhere_is_not_a_coverage_loss(self):
        conn, _ = build_dataset()
        conn.execute("INSERT INTO projects(name, org, category, summary_en, created_at, updated_at)"
                     " VALUES('Vuosaaren koulu', 'City of Helsinki', 'education_building', 'Vuosaari school', 'x', 'x')")
        seen = []

        def responder(prompt, values):
            if prompt == "judge_missed" and "Vuosaare" in values["text"]:
                seen.append(values["candidates"])
                n = next((i for i, line in enumerate(values["candidates"].splitlines(), 1)
                          if "Vuosaaren koulu" in line), None)
                return {"contains_project": "yes", "project_title": "Vuosaari school",
                        "already_captured": n, "reason": "r"}
            return judge_responder(prompt, values)

        r = evaluate.filter_recall(conn, evaluate.Judge(FakeLLM(conn, responder)), 50, random.Random(1))
        fm = r["methods"]["fast_model"]
        self.assertTrue(seen and "Vuosaaren koulu" in seen[0])
        self.assertEqual(fm["miss_rate"]["k"], 0)
        self.assertEqual(fm["miss_rate_incl_captured"]["k"], 1)
        self.assertEqual(fm["misses"][0]["captured_as"]["name"], "Vuosaaren koulu")
        self.assertEqual(r["expected_misses_per_50"], 0)

    def test_sample_respects_n(self):
        conn, _ = build_dataset()
        judge = evaluate.Judge(FakeLLM(conn, judge_responder))
        r = evaluate.filter_recall(conn, judge, 2, random.Random(1))
        self.assertEqual(r["methods"]["keyword"]["sample"], 2)
        self.assertEqual(r["methods"]["keyword"]["population"], 3)


class PrecisionMergeTest(unittest.TestCase):
    def test_precision_and_field_accuracy(self):
        conn, _ = build_dataset()
        judge = evaluate.Judge(FakeLLM(conn, judge_responder))
        r = evaluate.precision(conn, judge, 50, random.Random(1))
        self.assertEqual(r["judged"], 4)
        self.assertEqual(r["precision"]["k"], 3)
        self.assertTrue(r["pass"])
        self.assertEqual(r["field_accuracy"]["basis_correct"]["rate"], 0.0)
        self.assertEqual(r["field_accuracy"]["stage_correct"]["rate"], 1.0)
        self.assertEqual(len(r["false_positives"]), 1)
        # judge input is compact and centred on the quote
        _, values = next(c for c in judge.llm.calls if c[0] == "judge_signal")
        self.assertLessEqual(len(values["text"]), evaluate.JUDGE_CHARS + 20)

    def test_merge_over_and_under(self):
        conn, ids = build_dataset()
        judge = evaluate.Judge(FakeLLM(conn, judge_responder))
        r = evaluate.merge_quality(conn, judge, 50, random.Random(1))
        self.assertEqual(r["projects_multi_signal"], 1)
        self.assertEqual(r["over_merge"]["judged"], 1)
        self.assertEqual(r["over_merge"]["rate"]["k"], 0)
        # the orphan duplicate "Pasila school renovation" is a similar distinct pair
        self.assertGreaterEqual(r["candidate_pairs"], 1)
        self.assertEqual(r["under_merge"]["rate"]["k"], r["under_merge"]["judged"])

    def test_fatal_judge_error_stops_judging(self):
        conn, _ = build_dataset()

        def boom(prompt, values):
            raise LLMError("no key", fatal=True)
        judge = evaluate.Judge(FakeLLM(conn, boom))
        r = evaluate.precision(conn, judge, 50, random.Random(1))
        self.assertEqual(r["judged"], 0)
        self.assertEqual(len(judge.llm.calls), 1)
        self.assertFalse(judge.available)


class CoverageTest(unittest.TestCase):
    def test_name_tokens_handle_inflection(self):
        self.assertTrue(evaluate.name_tokens("Pasilan peruskoulun") <= evaluate.name_tokens(QUOTE_A1))
        self.assertIn("koulu", evaluate.name_tokens("Koulun"))

    def test_reference_coverage(self):
        conn, _ = build_dataset()
        r = evaluate.coverage(conn, parse_rows=fake_parse_rows)
        self.assertEqual(r["reference_rows"], 3)
        self.assertEqual(r["covered"]["k"], 2)
        self.assertEqual([u["name"] for u in r["top_unmatched"]], ["Vuosaaren uusi lukio"])

    def test_no_reference_rows(self):
        conn, _ = build_dataset()
        r = evaluate.coverage(conn, parse_rows=lambda text: [])
        self.assertEqual(r["reference_rows"], 0)
        self.assertNotIn("covered", r)
        conn.execute("DELETE FROM raw_documents WHERE doc_type='investment_programme'")
        rows, note = evaluate.reference_rows(conn, parse_rows=fake_parse_rows)
        self.assertEqual(rows, [])
        self.assertIn("no investment_programme", note)

    def test_first_seen_and_lead_time(self):
        conn, ids = build_dataset()
        r = evaluate.coverage(conn, parse_rows=fake_parse_rows)
        self.assertEqual(r["first_seen_by_year"], {2025: 1, 2026: 3})
        lt = r["lead_time"]
        self.assertEqual(lt["projects_reaching_procurement"], 2)   # Pasila + Kalasatama
        self.assertEqual(lt["caught_only_at_procurement"], 1)      # Kalasatama
        self.assertEqual(lt["buckets"], {"<1 month": 1, "12-24 months": 1})
        self.assertAlmostEqual(lt["median_months"], 13.5 / 2, delta=0.5)


class CostTest(unittest.TestCase):
    def test_cost_aggregation_with_estimates(self):
        conn, _ = build_dataset()
        r = evaluate.cost_speed(conn)
        nano = (1000 * 0.10 + 100 * 0.40) / 1e6
        mini = (2000 * 0.40 + 500 * 1.60) / 1e6
        self.assertAlmostEqual(r["per_step"]["filter"]["cost_usd"], round(nano, 4), places=4)
        self.assertEqual(r["per_step"]["extract"]["calls"], 2)
        self.assertEqual(r["per_step"]["extract"]["estimated_cost_calls"], 1)
        self.assertAlmostEqual(r["pipeline_cost_usd"], round(nano + 0.01 + mini, 4), places=4)
        self.assertEqual(r["evaluation_cost_usd"], 0.0)
        self.assertEqual(r["runs"]["docs_per_hour"], 20.0)
        self.assertEqual(r["runs"]["step_wall_s"]["collect"]["total_s"], 600)
        self.assertEqual(r["crawl_backlog"]["pending"], 2)
        self.assertEqual(r["crawl_backlog"]["oldest_pending"], "2026-01-01")

    def test_call_cost(self):
        self.assertEqual(evaluate.call_cost("x", 1, 1, 0.5), (0.5, False))
        usd, est = evaluate.call_cost("unknown/model", 1_000_000, 0, None)
        self.assertTrue(est)
        self.assertEqual(usd, evaluate.PRICES["default"][0])


class ReportTest(unittest.TestCase):
    def test_lifecycle_and_feedback(self):
        conn, _ = build_dataset()
        lc = evaluate.lifecycle_split(conn)
        self.assertEqual(lc["counts"], {"pre_tender": 3, "tendered": 1})
        self.assertEqual(lc["active_pre_tender"], 3)
        self.assertEqual(lc["score_buckets"], {"40-59": 1, "60-79": 1})
        fb = evaluate.feedback_metrics(conn)
        self.assertEqual(fb["verdicts"], 2)
        self.assertEqual(fb["by_stage"]["planning"]["wrong"], 1.0)
        self.assertEqual(fb["by_extract_prompt_version"]["extract-v2"]["n"], 2)

    def test_full_report_with_judge(self):
        conn, _ = build_dataset()
        llm = FakeLLM(conn, judge_responder)
        rep = evaluate.evaluate(conn, llm=llm, sample=50, seed=1)
        self.assertEqual(rep["precision"]["judged"], 4)
        self.assertGreater(rep["cost_speed"]["per_step"]["evaluate"]["calls"], 0)
        self.assertGreater(rep["cost_speed"]["evaluation_calls_this_run"], 0)
        self.assertTrue(rep["acceptance"]["precision>=70%"])
        with tempfile.TemporaryDirectory() as d:
            path = evaluate.write(rep, d)
            md = path.read_text(encoding="utf-8")
            self.assertIn("## 2. Precision", md)
            self.assertIn("Vuosaari school", md)
            data = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))
            self.assertIn("feedback_metrics", data)

    def test_no_judge_path(self):
        conn, _ = build_dataset()
        rep = evaluate.evaluate(conn, llm=None, sample=50)
        self.assertEqual(rep["precision"]["skipped"], "no judge")
        self.assertIsNone(rep["acceptance"]["precision>=70%"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM llm_calls WHERE step='evaluate'").fetchone()[0], 0)
        self.assertIn("Skipped", evaluate.render_markdown(rep))

    def test_cli_no_judge(self):
        with tempfile.TemporaryDirectory() as d:
            dbp = str(Path(d) / "g.sqlite")
            src, _ = build_dataset()
            dst = db.connect(dbp)
            src.backup(dst)
            dst.close()
            out = str(Path(d) / "eval")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(evaluate.main(["--db", dbp, "--no-judge", "--out", out, "--sample", "5"]), 0)
                self.assertEqual(evaluate.main(["--db", str(Path(d) / "missing.sqlite"), "--no-judge"]), 2)
            self.assertTrue((Path(out) / "report.md").exists())
            self.assertIn("Skipped", (Path(out) / "report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
