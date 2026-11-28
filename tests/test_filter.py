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


if __name__ == "__main__":
    unittest.main()
