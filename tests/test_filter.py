import json
import unittest

from genesis import db, filter as flt
from genesis.llm import FakeLLM, LLMError


def add_chunk(conn, text, doc_type="meeting_minutes", seq=None, title=None):
    doc = conn.execute(
        "INSERT INTO raw_documents(url, content_hash, doc_type, org, published_at, retrieved_at)"
        " VALUES (?,?,?,?,?,?)",
        (f"https://example.test/{text[:10]}{seq}", f"h-{id(text)}-{seq}-{len(text)}", doc_type,
         "City of Helsinki", "2026-10-01", db.now()),
    ).lastrowid
    return conn.execute(
        "INSERT INTO document_chunks(document_id, seq, section_title, text) VALUES (?,?,?,?)",
        (doc, seq or 1, title, text),
    ).lastrowid


def chunk(conn, cid):
    return conn.execute("SELECT * FROM document_chunks WHERE id=?", (cid,)).fetchone()


IRRELEVANT = "Kokouksen laillisuus ja päätösvaltaisuus todettiin. Pöytäkirjan tarkastajiksi valittiin kaksi jäsentä."
PROJECT_FI = "Kaupunginhallitus päättää hyväksyä Kalasataman koulun hankesuunnitelman."
PROJECT_SV = "Stadsstyrelsen beslutar om ombyggnad av skolan i Kronohagen."


class KeywordTest(unittest.TestCase):
    def test_keywords(self):
        self.assertTrue(flt.keyword_hit(PROJECT_FI))
        self.assertTrue(flt.keyword_hit(PROJECT_SV))
        self.assertTrue(flt.keyword_hit("Upphandling av datasystem"))
        self.assertTrue(flt.keyword_hit("Investointiohjelma 2027-2030"))
        self.assertFalse(flt.keyword_hit(IRRELEVANT))
        self.assertFalse(flt.keyword_hit(""))

    def test_truncate(self):
        long = "a" * 5000 + "MIDDLE" + "b" * 10000 + "END"
        t = flt.truncate_for_filter(long)
        self.assertLess(len(t), 8000)
        self.assertTrue(t.startswith("a" * 100) and t.endswith("END"))
        self.assertEqual(flt.truncate_for_filter("short"), "short")


class FilterRunTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def test_keyword_gate_skips_llm(self):
        cid = add_chunk(self.conn, IRRELEVANT)
        llm = FakeLLM(self.conn, lambda name, v: self.fail("LLM must not be called"))
        stats = flt.run(self.conn, llm)
        row = chunk(self.conn, cid)
        self.assertEqual(row["keyword_hit"], 0)
        self.assertEqual(json.loads(row["filter_result"]), {"relevant": False, "method": "keyword"})
        self.assertIsNotNone(row["filtered_at"])
        self.assertEqual(stats["keyword_skipped"], 1)
        self.assertEqual(llm.calls, [])

    def test_llm_relevant_and_irrelevant_stored(self):
        a = add_chunk(self.conn, PROJECT_FI, seq=1)
        b = add_chunk(self.conn, PROJECT_SV, seq=2)

        def responder(name, v):
            if "Kalasataman" in v["text"]:
                return {"relevant": True, "category": "building", "reason": "new school plan"}
            return {"relevant": False, "category": "nonsense", "reason": "x"}

        llm = FakeLLM(self.conn, responder)
        stats = flt.run(self.conn, llm)
        ra, rb = json.loads(chunk(self.conn, a)["filter_result"]), json.loads(chunk(self.conn, b)["filter_result"])
        self.assertEqual(ra, {"relevant": True, "category": "building", "reason": "new school plan", "method": "llm"})
        self.assertFalse(rb["relevant"])
        self.assertIsNone(rb["category"])
        self.assertEqual(chunk(self.conn, a)["filter_prompt_version"], llm.prompt("filter").version)
        self.assertEqual(chunk(self.conn, b)["keyword_hit"], 1)  # Swedish keyword hit
        self.assertEqual((stats["relevant"], stats["irrelevant"], stats["llm_calls"]), (1, 1, 2))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM llm_calls WHERE step='filter'").fetchone()[0], 2)

        # idempotent: a second run makes no calls
        llm2 = FakeLLM(self.conn, lambda name, v: self.fail("no calls expected"))
        self.assertEqual(flt.run(self.conn, llm2)["chunks"], 0)

    def test_new_prompt_version_rescreens_only_rejected_chunks(self):
        a = add_chunk(self.conn, PROJECT_FI, seq=1)
        b = add_chunk(self.conn, PROJECT_SV, seq=2)
        flt.run(self.conn, FakeLLM(self.conn, lambda n, v: {"relevant": "Kalasataman" in v["text"], "reason": "x"}))
        self.conn.execute("UPDATE document_chunks SET filter_prompt_version='filter-v0'")
        seen = []

        def responder(name, v):
            seen.append(v["text"])
            return {"relevant": True, "category": "building", "reason": "now relevant"}

        stats = flt.run(self.conn, FakeLLM(self.conn, responder))
        self.assertEqual(stats["rescreened"], 1)
        self.assertEqual(seen, [PROJECT_SV])                     # the accepted chunk is not re-screened
        self.assertTrue(json.loads(chunk(self.conn, b)["filter_result"])["relevant"])
        self.assertEqual(chunk(self.conn, a)["filter_prompt_version"], "filter-v0")

    def test_capped_run_screens_investment_programme_first(self):
        add_chunk(self.conn, PROJECT_FI, doc_type="attachment", seq=1)
        add_chunk(self.conn, PROJECT_FI + " 2", doc_type="decision", seq=2)
        prog = add_chunk(self.conn, "Investointiohjelma: Pasilan koulu 12 milj. euroa 2028", doc_type="investment_programme", seq=3)
        stats = flt.run(self.conn, FakeLLM(self.conn, lambda n, v: {"relevant": True, "reason": "x"}), limit=1)
        self.assertEqual(stats["llm_calls"], 1)
        self.assertIsNotNone(chunk(self.conn, prog)["filtered_at"])

    def test_non_bool_relevant_treated_as_true(self):
        cid = add_chunk(self.conn, PROJECT_FI)
        stats = flt.run(self.conn, FakeLLM(self.conn, lambda n, v: {"relevant": "maybe"}))
        res = json.loads(chunk(self.conn, cid)["filter_result"])
        self.assertTrue(res["relevant"])
        self.assertIn("note", res)
        self.assertEqual(stats["invalid_json"], 1)

    def test_fatal_error_propagates(self):
        add_chunk(self.conn, PROJECT_FI)

        def boom(n, v):
            raise LLMError("no credits", fatal=True, status_code=402)

        with self.assertRaises(LLMError):
            flt.run(self.conn, FakeLLM(self.conn, boom))

    def test_transient_error_leaves_row_for_retry(self):
        cid = add_chunk(self.conn, PROJECT_FI)

        def flaky(n, v):
            raise LLMError("timeout")

        stats = flt.run(self.conn, FakeLLM(self.conn, flaky))
        self.assertEqual(stats["errors"], 1)
        self.assertIsNone(chunk(self.conn, cid)["filtered_at"])
        stats = flt.run(self.conn, FakeLLM(self.conn, lambda n, v: {"relevant": True}))
        self.assertEqual(stats["relevant"], 1)
        self.assertIsNotNone(chunk(self.conn, cid)["filtered_at"])

    def test_long_chunk_truncated_for_filter(self):
        add_chunk(self.conn, "hanke " * 5000)
        llm = FakeLLM(self.conn, lambda n, v: {"relevant": True})
        flt.run(self.conn, llm)
        self.assertLess(len(llm.calls[0][1]["text"]), 8000)

    def test_limit_caps_llm_calls(self):
        for i in range(3):
            add_chunk(self.conn, PROJECT_FI, seq=i + 1)
        add_chunk(self.conn, IRRELEVANT, seq=9)
        llm = FakeLLM(self.conn, lambda n, v: {"relevant": True})
        stats = flt.run(self.conn, llm, limit=1)
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual((stats["keyword_skipped"], stats["deferred_by_limit"]), (1, 2))


def add_doc_chunk(conn, text, seq, rule=None, attachment_of=None, **doc):
    cols = {"url": f"https://example.test/doc{seq}", "content_hash": f"hd-{seq}", "doc_type": "decision",
            "org": "City of Helsinki", "published_at": "2026-10-01", "retrieved_at": db.now(),
            "rule_result": json.dumps(rule) if rule is not None else None, "attachment_of": attachment_of}
    cols.update(doc)
    doc_id = conn.execute(f"INSERT INTO raw_documents({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          list(cols.values())).lastrowid
    cid = conn.execute("INSERT INTO document_chunks(document_id, seq, text) VALUES (?,?,?)",
                       (doc_id, 1, text)).lastrowid
    return doc_id, cid


class RuleAndContextTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_rule_keep_false_never_reaches_llm(self):
        doc, cid = add_doc_chunk(self.conn, PROJECT_FI, 1, rule={"keep": False, "reason": "election"})
        _, att = add_doc_chunk(self.conn, PROJECT_FI, 2, attachment_of=doc)  # inherits parent's rule
        llm = FakeLLM(self.conn, lambda n, v: self.fail("rule-dropped chunks must not be sent"))
        stats = flt.run(self.conn, llm)
        for c in (cid, att):
            res = json.loads(chunk(self.conn, c)["filter_result"])
            self.assertEqual((res["relevant"], res["method"]), (False, "rule"))
            self.assertIsNotNone(chunk(self.conn, c)["filtered_at"])
        self.assertEqual(stats["rule_skipped"], 2)

    def test_rule_projecty_bypasses_keyword_gate(self):
        _, cid = add_doc_chunk(self.conn, IRRELEVANT, 1, rule={"keep": True, "project": True})
        _, plain = add_doc_chunk(self.conn, IRRELEVANT, 2, rule={"keep": True})
        llm = FakeLLM(self.conn, lambda n, v: {"relevant": True})
        stats = flt.run(self.conn, llm)
        self.assertEqual(len(llm.calls), 1)
        self.assertTrue(json.loads(chunk(self.conn, cid)["filter_result"])["relevant"])
        self.assertEqual(json.loads(chunk(self.conn, plain)["filter_result"])["method"], "keyword")
        self.assertEqual(stats["keyword_skipped"], 1)

    def test_item_title_keyword_and_context_passed(self):
        _, cid = add_doc_chunk(self.conn, IRRELEVANT, 1, body="Kaupunginhallitus", case_id="HEL 2026-000123",
                               item_title="Kalasataman koulun hankesuunnitelma", meeting_date="2026-09-14")
        llm = FakeLLM(self.conn, lambda n, v: {"relevant": True})
        flt.run(self.conn, llm, workers=1)
        v = llm.calls[0][1]
        self.assertEqual((v["body"], v["case_id"], v["item_title"], v["date"]),
                         ("Kaupunginhallitus", "HEL 2026-000123", "Kalasataman koulun hankesuunnitelma",
                          "2026-09-14"))

    def test_fast_model_gets_at_most_6k_chars(self):
        add_doc_chunk(self.conn, "hanke " * 3000, 1)
        llm = FakeLLM(self.conn, lambda n, v: {"relevant": True})
        flt.run(self.conn, llm)
        self.assertLessEqual(len(llm.calls[0][1]["text"]), flt.MAX_LLM_CHARS + 50)


class ConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_workers_4_all_results_and_logs_written(self):
        import threading
        import time
        ids = [add_doc_chunk(self.conn, f"{PROJECT_FI} nro {i}", i)[1] for i in range(12)]
        threads = set()

        def slow(name, v):
            threads.add(threading.get_ident())
            time.sleep(0.02)
            return {"relevant": "nro 3" not in v["text"], "category": "building"}

        stats = flt.run(self.conn, FakeLLM(self.conn, slow), workers=4)
        self.assertGreater(len(threads), 1)
        self.assertEqual((stats["llm_calls"], stats["relevant"], stats["irrelevant"]), (12, 11, 1))
        for i, cid in enumerate(ids):
            self.assertEqual(json.loads(chunk(self.conn, cid)["filter_result"])["relevant"], i != 3)
        refs = {r[0] for r in self.conn.execute("SELECT ref FROM llm_calls WHERE step='filter'")}
        self.assertEqual(refs, {f"chunk:{c}" for c in ids})
        self.assertEqual(flt.run(self.conn, FakeLLM(self.conn, lambda n, v: self.fail("no calls")),
                                 workers=4)["chunks"], 0)

    def test_fatal_stops_and_keeps_completed(self):
        import time
        ids = [add_doc_chunk(self.conn, f"{PROJECT_FI} nro {i}", i)[1] for i in range(30)]

        def responder(name, v):
            if "nro 5" in v["text"]:
                raise LLMError("no credits", fatal=True, status_code=402)
            time.sleep(0.01)
            return {"relevant": True}

        llm = FakeLLM(self.conn, responder)
        with self.assertRaises(LLMError):
            flt.run(self.conn, llm, workers=4)
        done = [c for c in ids if chunk(self.conn, c)["filtered_at"]]
        self.assertGreaterEqual(len(done), 5)          # results before the failure are saved
        self.assertLess(len(llm.calls), 30)              # no new work after the fatal error
        self.assertIsNone(chunk(self.conn, ids[5])["filtered_at"])
        logged = self.conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0]
        self.assertEqual(logged, len(llm.calls))         # every call logged, incl. the failed one


if __name__ == "__main__":
    unittest.main()
