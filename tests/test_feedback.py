from tests import LEGACY_CATALOGUE
import json
import unittest

from genesis import catalogue, db, feedback, merge, score
from genesis.llm import FakeLLM
from tests.test_merge import add_signal, school_signals, yes


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        school_signals(self.conn)
        merge.run(self.conn, FakeLLM(self.conn, yes))
        score.run(self.conn, FakeLLM(self.conn, lambda n, v: {"sales_note": "N.", "suggested_action": "A"}),
                  catalogue.load(LEGACY_CATALOGUE), today="2026-11-28")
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


class ProjectViewTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        school_signals(self.conn)
        add_signal(self.conn, "Kontulan uimahalli", "tender_open", quote="Kontulan uimahallin urakka kilpailutetaan.",
                   url="https://x/swim", doc_date="2026-10-02", category="other_building", lifecycle="tendered",
                   case_id="HEL 2026-000777",
                   stakeholders=[{"role": "contractor", "name": "Rakennus Oy"}],
                   case_history=[{"body": "Kaupunginhallitus", "meeting": "12/2026", "date": "2026-03-01",
                                  "url": "https://x/kh"}])
        merge.run(self.conn, FakeLLM(self.conn, lambda n, v: {"same_project": "Pasila" in json.dumps(v["project_b"])}))
        score.run(self.conn, FakeLLM(self.conn, lambda n, v: {"sales_note": "N.", "suggested_action": "A"}),
                  catalogue.load(LEGACY_CATALOGUE), today="2026-11-28")

    def test_active_split_and_detail(self):
        active = feedback.list_projects(self.conn, active=True)
        closed = feedback.list_projects(self.conn, active=False)
        self.assertEqual([p["name"] for p in active], ["Pasilan peruskoulun peruskorjaus"])
        self.assertEqual([p["name"] for p in closed], ["Kontulan uimahalli"])
        self.assertEqual(active[0]["budget_text"], "EUR 12.0M (confirmed)")
        self.assertEqual((active[0]["opportunities"], active[0]["best_classification"]), ([], None))
        self.conn.execute(
            "INSERT INTO opportunities(project_id, service_id, milestone, milestone_date_text, milestone_basis,"
            " window_start, window_end, classification, confidence, reasoning, computed_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (active[0]["id"], "architecture", "design_procurement", "2027-H1", "source_estimate",
             "2026-12-01", "2027-03-31", "act_now", 0.8, "Design tender expected in 2027-H1.", db.now()))
        self.assertTrue(feedback.opportunities_available(self.conn))
        v = feedback.list_projects(self.conn, active=True)[0]
        self.assertEqual((v["best_classification"], v["best_classification_label"], v["when"]),
                         ("act_now", "Act now", "2026-12 - 2027-03"))
        o = v["opportunities"][0]
        self.assertEqual((o["service"], o["milestone_label"], o["date_text"], o["confidence_text"]),
                         ("architecture", "Design procurement", "2027-H1 (est. by source)", "0.80"))  # name from config/services.yaml; legacy id falls back to itself
        self.assertEqual(feedback.list_projects(self.conn, lifecycles=["tendered"])[0]["name"], "Kontulan uimahalli")
        self.assertIn("tendered", feedback.filter_options(self.conn)["lifecycles"])
        d = feedback.get_project(self.conn, closed[0]["id"])
        self.assertEqual(d["stakeholder_lines"], ["Contractor: Rakennus Oy"])
        self.assertEqual([(e["date"], e["source"]) for e in d["decision_timeline"]],
                         [("2026-03-01", "portal"), ("2026-10-02", "document")])
        self.assertIn("https://x/kh", d["sources"])
        self.assertIn(("Case IDs", "HEL 2026-000777"), d["facts"]["facts"])

    def test_dashboard_renders_with_stub_streamlit(self):
        import importlib
        import os
        import sys
        import tempfile
        from unittest import mock

        st = mock.MagicMock()
        st.sidebar.multiselect.return_value = []
        st.sidebar.slider.return_value = 0
        st.sidebar.text_input.return_value = ""
        st.tabs.side_effect = lambda labels: [mock.MagicMock() for _ in labels]
        st.columns.side_effect = lambda n: [mock.MagicMock() for _ in range(n if isinstance(n, int) else len(n))]
        st.selectbox.side_effect = lambda label, options, **kw: list(options)[kw.get("index", 0)]
        st.button.return_value = False
        st.text_area.return_value = ""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.sqlite")
            conn = db.connect(path)
            school_signals(conn)
            merge.run(conn, FakeLLM(conn, yes))
            score.run(conn, FakeLLM(conn, lambda n, v: {"sales_note": "N.", "suggested_action": "A"}),
                      catalogue.load(LEGACY_CATALOGUE), today="2026-11-28")
            conn.close()
            with mock.patch.dict(sys.modules, {"streamlit": st}), mock.patch.dict(os.environ, {"GENESIS_DB": path}):
                sys.modules.pop("dashboard", None)
                importlib.import_module("dashboard")
                sys.modules.pop("dashboard", None)
        st.header.assert_called_with("Pasilan peruskoulun peruskorjaus")
        self.assertTrue(st.link_button.called)


if __name__ == "__main__":
    unittest.main()
