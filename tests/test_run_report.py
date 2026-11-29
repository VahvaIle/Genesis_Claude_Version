import json
import os
import tempfile
import unittest

from genesis import db, run_report


def seeded():
    c = db.connect(":memory:")
    c.execute("INSERT INTO raw_documents(url,content_hash,org,retrieved_at,read_at) VALUES('http://d','h','o','t','t')")
    c.execute("INSERT INTO raw_documents(url,content_hash,org,retrieved_at,read_error) VALUES('http://e','h2','o','t','boom')")
    c.execute("INSERT INTO document_chunks(document_id,seq,text,filter_result,extract_error) VALUES(1,0,'x',?,'bad schema')",
              (json.dumps({"relevant": False, "method": "rule"}),))
    c.execute("INSERT INTO crawl_queue(url,org,adapter,kind,status,discovered_at,last_error) VALUES('http://q','o','a','item','error','t','404')")
    c.execute("INSERT INTO llm_calls(step,model,prompt_name,prompt_version,cost_usd,ok,error,ref,created_at,cached,list_cost_usd)"
              " VALUES('filter','m','p','1',0.5,0,'timeout','chunk:1','t',0,0.5)")
    c.execute("INSERT INTO projects(name,org,relevance_score,created_at,updated_at) VALUES('Koulu A','o',80,'t','t')")
    c.commit()
    return c


class RunReportTest(unittest.TestCase):
    def test_build_and_render(self):
        c = seeded()
        meta = {"run_id": "r1", "steps": {"filter": 2.5}, "cost_usd": 0.5, "cumulative_usd": 0.5}
        rep = run_report.build(c, run_meta=meta,
                               checks={"c1": {"pass": False, "detail": "d"}},
                               kpis={"precision": {"value": 0.8, "target": ">=0.7", "n": 30, "pass": True}})
        self.assertEqual(rep["funnel"]["documents"], 2)
        self.assertEqual(rep["funnel"]["filtered_out_by_method"]["rule"], 1)
        self.assertEqual(rep["errors"]["counts"], {"fetch": 1, "parse": 1, "llm": 1, "extract": 1})
        self.assertEqual(rep["errors"]["llm"][0]["url"], "http://d")
        md = run_report.render_markdown(rep)
        for s in ("## Funnel", "## Errors", "FAIL", "precision", "filter"):
            self.assertIn(s, md)

    def test_missing_columns(self):
        c = seeded()
        c.execute("DROP TABLE llm_calls")
        c.execute("CREATE TABLE llm_calls(id INTEGER PRIMARY KEY, step TEXT, cost_usd REAL, ok INTEGER)")
        rep = run_report.build(c, run_meta={})
        self.assertIn(rep["funnel"]["shown"], (None, 0))
        run_report.render_markdown(rep)

    def test_diff_and_classes(self):
        c = seeded()
        if "project_class" not in {r[1] for r in c.execute("PRAGMA table_info(projects)")}:
            c.execute("ALTER TABLE projects ADD COLUMN project_class TEXT")
        c.execute("UPDATE projects SET project_class='act_now'")
        rep = run_report.build(c, run_meta={}, previous={"koulu a": "monitor", "gone": "monitor"})
        self.assertEqual(rep["project_classes"], {"koulu a": "act_now"})
        self.assertEqual(rep["diff"]["removed"], ["gone"])
        self.assertEqual(rep["diff"]["reclassified"][0]["to"], "act_now")
        self.assertEqual(rep["funnel"]["shown"], 1)
        self.assertEqual(rep["examples"][0]["name"], "Koulu A")

    def test_files_and_ledger(self):
        rep = run_report.build(seeded(), run_meta={"run_id": "r1"})
        with tempfile.TemporaryDirectory() as d:
            paths = run_report.write(rep, os.path.join(d, "r"))
            self.assertTrue(os.path.exists(paths["markdown"]) and os.path.exists(paths["json"]))
            run_report.append_history(rep, os.path.join(d, "h.csv"))
            lp = os.path.join(d, "l.csv")
            self.assertEqual(run_report.ledger_total(lp), 0.0)
            run_report.append_ledger(lp, "a", 0.25, "x")
            run_report.append_ledger(lp, "b", 0.5, "y")
            self.assertAlmostEqual(run_report.ledger_total(lp), 0.75)


if __name__ == "__main__":
    unittest.main()
