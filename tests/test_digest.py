import json
import os
import tempfile
import unittest
from unittest import mock

from genesis import catalogue, db, digest, merge, score
from genesis.llm import FakeLLM
from tests.test_merge import add_signal, school_signals

CAT = catalogue.load()
EVIL = 'Koulun <script>alert("x")</script> & "lainaus" | putki'


def note(name, values):
    return {"sales_note": "Fits our architecture <b>work</b>.", "suggested_action": "Call Education Division Q1"}


class DigestTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        school_signals(self.conn)
        add_signal(self.conn, "Malmin koulun tietoverkko", "tender_open", quote=EVIL,
                   url="https://x/evil", doc_date="2026-10-01", category="IT",
                   timeline={"planning_start": None, "procurement": "2026-12", "completion": None})
        add_signal(self.conn, "Muu hanke", "planning", quote="Muu hanke suunnitellaan.",
                   url="javascript:alert(1)", doc_date="2026-10-01", category="other")
        merge.run(self.conn, FakeLLM(self.conn, lambda n, v: {"same_project": "Pasila" in json.dumps(v["project_b"])}))
        score.run(self.conn, FakeLLM(self.conn, note), CAT, today="2026-11-28")

    def test_sorted_by_score_with_spec_columns(self):
        res = digest.build(self.conn)
        scores = [r["score"] for r in res["rows"]]
        self.assertEqual(len(scores), 3)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertIn("| Score | Project | Org | Stage | When | Action |", res["markdown"])
        top = res["rows"][0]
        self.assertTrue(top["project"].startswith("Pasilan"))
        self.assertEqual(top["stage"], "Budgeted")
        self.assertEqual(top["when"], "2026")
        self.assertEqual(top["action"], "Call Education Division Q1")
        self.assertEqual([h["stage_label"] for h in top["history"]], ["Need identified", "Budgeted"])
        for c in digest.COLUMNS:
            self.assertIn(f">{c}</th>", res["html"])
        self.assertIn("https://paatokset.hel.fi/a", res["markdown"])

    def test_html_escapes_untrusted_text(self):
        h = digest.build(self.conn)["html"]
        self.assertNotIn("<script>", h)
        self.assertIn("&lt;script&gt;", h)
        self.assertNotIn("<b>work</b>", h)
        self.assertNotIn('href="javascript:', h)
        self.assertIn("\\|", digest.build(self.conn)["markdown"])  # pipes escaped in markdown table

    def test_since_and_dismissed_and_padding(self):
        pid = digest.build(self.conn)["rows"][0]["id"]
        self.conn.execute("UPDATE projects SET status='dismissed' WHERE id=?", (pid,))
        rows = digest.build(self.conn)["rows"]
        self.assertNotIn(pid, [r["id"] for r in rows])
        # nothing changed in the window -> padded with top open projects
        self.conn.execute("UPDATE projects SET created_at='2020-01-01', updated_at='2020-01-01'")
        res = digest.build(self.conn, since="2026-01-01")
        self.assertEqual({r["section"] for r in res["rows"]}, {"open"})
        self.assertIn("Top open projects", res["markdown"])
        self.assertEqual(digest.build(self.conn, min_score=101)["rows"], [])

    def test_write_mark_sent_email_noop(self):
        res = digest.build(self.conn)
        with tempfile.TemporaryDirectory() as d:
            paths = digest.write(res, d)
            self.assertTrue(all(os.path.exists(p) for p in paths))
        ids = [r["id"] for r in res["rows"]]
        self.assertEqual(digest.mark_sent(self.conn, ids), 3)
        self.assertEqual(digest.mark_sent(self.conn, ids), 0)
        with mock.patch("sys.stderr"):
            self.assertFalse(digest.send_email(res, "a@b.fi", env={})["sent"])
            self.assertFalse(digest.send_slack(res, webhook_url="")["sent"])

    def test_send_email_uses_smtp(self):
        res = digest.build(self.conn)
        with mock.patch("smtplib.SMTP") as smtp:
            out = digest.send_email(res, ["sales@example.com"],
                                    env={"SMTP_HOST": "smtp.example.com", "SMTP_PORT": "587",
                                         "SMTP_USER": "u", "SMTP_PASSWORD": "p", "DIGEST_FROM": "d@example.com"})
        self.assertTrue(out["sent"])
        s = smtp.return_value.__enter__.return_value
        s.login.assert_called_once_with("u", "p")
        s.send_message.assert_called_once()

    def test_slack_text_top_lines(self):
        txt = digest.slack_text(digest.build(self.conn), top=2)
        self.assertEqual(len(txt.splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
