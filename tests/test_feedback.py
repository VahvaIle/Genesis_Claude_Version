import json
import unittest

from genesis import catalogue, db, feedback, merge, score
from genesis.llm import FakeLLM
from tests.test_merge import school_signals, yes


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        school_signals(self.conn)
        merge.run(self.conn, FakeLLM(self.conn, yes))
        score.run(self.conn, FakeLLM(self.conn, lambda n, v: {"sales_note": "N.", "suggested_action": "A"}),
                  catalogue.load(), today="2026-11-28")
        self.pid = self.conn.execute("SELECT id FROM projects").fetchone()[0]

    def test_add_feedback_validation(self):
        fid = feedback.add_feedback(self.conn, self.pid, " Anna ", "useful", " good lead ")
        row = self.conn.execute("SELECT * FROM feedback WHERE id=?", (fid,)).fetchone()
        self.assertEqual((row["user"], row["comment"]), ("Anna", "good lead"))
        with self.assertRaises(ValueError):
            feedback.add_feedback(self.conn, self.pid, "Anna", "maybe")
        with self.assertRaises(ValueError):
            feedback.add_feedback(self.conn, 999, "Anna", "useful")

    def test_set_status(self):
        feedback.set_status(self.conn, self.pid, "in_progress")
        self.assertEqual(self.conn.execute("SELECT status FROM projects").fetchone()[0], "in_progress")
        with self.assertRaises(ValueError):
            feedback.set_status(self.conn, self.pid, "done")
        with self.assertRaises(ValueError):
            feedback.set_status(self.conn, 999, "sent")

    def test_summary_and_export(self):
        feedback.add_feedback(self.conn, self.pid, "Anna", "useful")
        feedback.add_feedback(self.conn, self.pid, "Ben", "wrong", "not a real project")
        s = feedback.feedback_summary(self.conn)
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["by_verdict"], {"useful": 1, "not_useful": 0, "wrong": 1})
        self.assertEqual(s["by_category"]["education_building"]["wrong"], 1)
        rows = feedback.export_feedback(self.conn)
        self.assertEqual(len(rows), 2)
        r = rows[1]
        self.assertEqual(r["verdict"], "wrong")
        self.assertEqual(r["project"]["sales_note"], "N.")
        self.assertEqual(r["project"]["suggested_action"], "A")
        self.assertEqual(len(r["signals"]), 2)
        self.assertEqual(r["signals"][0]["_extract_prompt_version"], "extract-v1")
        self.assertTrue(any(v.startswith("merge:same-project") for v in r["prompt_versions"]))
        self.assertTrue(any(v.startswith("sales_note:") for v in r["prompt_versions"]))
        json.dumps(rows)  # JSON-serialisable

    def test_list_and_get_project(self):
        rows = feedback.list_projects(self.conn, stages=["budgeted"], min_score=1, statuses=["new"])
        self.assertEqual([r["id"] for r in rows], [self.pid])
        self.assertNotIn("embedding", rows[0])
        self.assertEqual(feedback.list_projects(self.conn, categories=["transport"]), [])
        p = feedback.get_project(self.conn, self.pid)
        self.assertEqual(len(p["history"]), 2)
        self.assertEqual(p["note"], "N.")
        self.assertIsNone(feedback.get_project(self.conn, 999))
        self.assertIn("budgeted", feedback.filter_options(self.conn)["stages"])


if __name__ == "__main__":
    unittest.main()
