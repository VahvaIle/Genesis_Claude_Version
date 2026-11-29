"""Pipeline cost cap and --max-docs scope (FakeLLM, no network)."""
import unittest

from genesis import db, pipeline
from genesis.llm import BudgetExceeded, FakeLLM
from tests.test_lifecycle_flow import build_case, responder


class PipelineCapTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        build_case(self.conn)

    def test_cap_stops_ai_steps_but_deterministic_steps_and_outputs_still_run(self):
        def capped(name, v):
            if name == "extract":
                raise BudgetExceeded("cost cap $1.00 reached")
            return responder(name, v)
        ok, stats = pipeline.run(self.conn, steps=("filter", "extract", "merge", "score", "engage"),
                                 llm=FakeLLM(self.conn, capped), log=lambda *_: None)
        self.assertTrue(ok)
        self.assertIn("cost cap", stats["stopped_at_cap"])
        self.assertIn("filter", stats)
        self.assertNotIn("merge", stats)          # AI steps after the cap are skipped
        self.assertIn("engage", stats)            # deterministic step still ran
        self.assertIn("cost", stats)

    def test_max_docs_limits_the_documents_the_ai_steps_touch(self):
        llm = FakeLLM(self.conn, responder)
        ok, stats = pipeline.run(self.conn, steps=("filter",), llm=llm, max_docs=2, log=lambda *_: None)
        self.assertTrue(ok)
        self.assertEqual(stats["max_docs"], {"limit": 2, "documents": 2})
        filtered_docs = {r[0] for r in self.conn.execute(
            "SELECT document_id FROM document_chunks WHERE filtered_at IS NOT NULL")}
        self.assertEqual(len(filtered_docs), 2)
        # the scope is temporary: a later run without the cap sees every document
        pipeline.run(self.conn, steps=("filter",), llm=llm, log=lambda *_: None)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM document_chunks WHERE filtered_at IS NULL").fetchone()[0], 0)

    def test_cli_refuses_paid_calls_without_allow_paid(self):
        from genesis.llm import LLM
        llm = LLM(self.conn, allow_paid=False)
        ok, stats = pipeline.run(self.conn, steps=("filter",), llm=llm, log=lambda *_: None)
        self.assertFalse(ok)
        self.assertIn("--allow-paid", stats["fatal_error"])


if __name__ == "__main__":
    unittest.main()
