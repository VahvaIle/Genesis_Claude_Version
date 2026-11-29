from tests import LEGACY_CATALOGUE
import json
import os
import tempfile
import unittest
from unittest import mock

from genesis import catalogue, db, digest, merge, score
from genesis.llm import FakeLLM
from tests.test_merge import add_signal, school_signals

CAT = catalogue.load(LEGACY_CATALOGUE)
EVIL = 'Koulun <script>alert("x")</script> & "lainaus" | putki'


def note(name, values):
    return {"sales_note": "Fits our architecture <b>work</b>.", "suggested_action": "Call Education Division Q1"}


class DigestTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        school_signals(self.conn)
        add_signal(self.conn, "Malmin koulun tietoverkko", "planning", quote=EVIL,
                   url="https://x/evil", doc_date="2026-10-01", category="IT",
                   timeline={"planning_start": None, "procurement": "2026-12", "completion": None})
        add_signal(self.conn, "Kontulan uimahalli", "tender_open", quote="Kontulan uimahallin urakka kilpailutetaan.",
                   url="https://x/swim", doc_date="2026-10-02", category="other_building")
        add_signal(self.conn, "Muu hanke", "planning", quote="Muu hanke suunnitellaan.",
                   url="javascript:alert(1)", doc_date="2026-10-01", category="other")
        merge.run(self.conn, FakeLLM(self.conn, lambda n, v: {"same_project": "Pasila" in json.dumps(v["project_b"])}))
        score.run(self.conn, FakeLLM(self.conn, note), CAT, today="2026-11-28")

    def test_sorted_by_score_with_spec_columns(self):
        res = digest.build(self.conn)
        active = [r for r in res["rows"] if r["section"] == "active"]
        closed = [r for r in res["rows"] if r["section"] == "closed"]
        scores = [r["score"] for r in active]
        self.assertEqual(len(scores), 3)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual([r["project"] for r in closed], ["Kontulan uimahalli"])
        self.assertEqual(closed[0]["lifecycle"], "tendered")
        self.assertIn("| Score | Project | Org | Stage | When | Budget | Milestone | Action |", res["markdown"])
        self.assertIn("## Active pre-tender opportunities", res["markdown"])
        self.assertIn("## Already tendered / in implementation / completed / cancelled", res["markdown"])
        self.assertLess(res["markdown"].index("Pasilan"), res["markdown"].index("Kontulan"))
        top = active[0]
        self.assertTrue(top["project"].startswith("Pasilan"))
        self.assertEqual(top["stage"], "Budgeted")
        self.assertEqual(top["budget"], "EUR 12.0M (confirmed)")
        self.assertEqual(top["procurement"], "2027 (est. by source)")   # no basis in v1 signals
        self.assertEqual(top["when"], "2026")       # no opportunities -> year of the earliest date
        self.assertIsNone(top["group"])
        self.assertNotIn("Act now", res["markdown"])
        self.assertEqual(top["action"], "Call Education Division Q1")
        self.assertEqual([h["stage_label"] for h in top["history"]], ["Need identified", "Budgeted"])
        self.assertEqual([e["url"] for e in top["timeline"]],
                         ["https://paatokset.hel.fi/a", "https://paatokset.hel.fi/b"])
        for c in digest.COLUMNS + digest.CLOSED_COLUMNS:
            self.assertIn(f">{c}</th>", res["html"])
        self.assertIn("https://paatokset.hel.fi/a", res["markdown"])
        self.assertIn("Estimates (not confirmed)", res["html"])
        self.assertIn("Facts (stated in the sources)", res["markdown"])
        other = next(r for r in active if r["project"] == "Muu hanke")
        self.assertTrue(other["procurement"].endswith("(est. by Genesis)"))

    def test_html_escapes_untrusted_text(self):
        h = digest.build(self.conn)["html"]
        self.assertNotIn("<script>", h)
        self.assertIn("&lt;script&gt;", h)
        self.assertNotIn("<b>work</b>", h)
        self.assertNotIn('href="javascript:', h)
        md = digest.build(self.conn)["markdown"]
        self.assertIn("\\|", md)  # pipes escaped in markdown
        self.assertNotIn("<script>", md)
        self.assertNotIn("<javascript:", md)

    def test_since_and_dismissed_and_padding(self):
        pid = digest.build(self.conn)["rows"][0]["id"]
        self.conn.execute("UPDATE projects SET status='dismissed' WHERE id=?", (pid,))
        rows = digest.build(self.conn)["rows"]
        self.assertNotIn(pid, [r["id"] for r in rows])
        # nothing changed in the window -> padded with top open projects
        self.conn.execute("UPDATE projects SET created_at='2020-01-01', updated_at='2020-01-01'")
        res = digest.build(self.conn, since="2026-01-01")
        self.assertEqual({r["section"] for r in res["rows"]}, {"active"})   # closed ones are not padded
        self.assertFalse(any(r["changed"] for r in res["rows"]))
        self.assertIn("top open", res["markdown"])
        self.assertEqual(digest.build(self.conn, min_score=101)["rows"], [])

    def add_opp(self, pid, service, milestone, cls, basis="system_estimate", start="2027-01-01"):
        self.conn.execute(
            "INSERT INTO opportunities(project_id, service_id, milestone, milestone_date, milestone_date_text,"
            " milestone_basis, lead_time_months, window_start, window_end, classification, confidence,"
            " reasoning, evidence, computed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, service, milestone, "2027-07-01", "2027-H2", basis, 6, start, "2027-06-30", cls, 0.7,
             'Design <procurement> ~6 months "before" construction', "[]", "2026-11-28T00:00:00+00:00"))

    def test_grouped_by_best_opportunity(self):
        ids = {r["project"][:5]: r["id"] for r in digest.build(self.conn)["rows"]}
        self.add_opp(ids["Muu h"], "consulting", "design_procurement", "act_now", basis="confirmed")
        self.add_opp(ids["Pasil"], "architecture", "design_procurement", "too_late")
        self.add_opp(ids["Pasil"], "construction_management", "construction_procurement", "monitor",
                     start="2027-03-01")
        res = digest.build(self.conn)
        active = [r for r in res["rows"] if r["section"] == "active"]
        self.assertEqual([(r["project"][:5], r["group"]) for r in active],
                         [("Muu h", "act_now"), ("Pasil", "monitor"), ("Malmi", "unassessed")])
        md, h = res["markdown"], res["html"]
        self.assertLess(md.index("### Act now"), md.index("### Monitor"))
        self.assertLess(md.index("### Monitor"), md.index("### Not yet assessed"))
        self.assertNotIn("### Too late", md)                 # Pasila's best is monitor
        pasila = active[1]
        self.assertEqual([o["classification"] for o in pasila["opportunities"]], ["monitor", "too_late"])
        self.assertEqual(pasila["when"], "2027-03 - 2027-06")
        self.assertIn("2027-H2 (est. by Genesis)", md)
        self.assertIn("2027-H2 (confirmed)", md)
        for c in digest.OPP_COLUMNS:
            self.assertIn(f">{c}</th>", h)
        self.assertIn("Design &lt;procurement&gt;", h)
        self.assertNotIn("<procurement>", h)
        self.assertNotIn("<procurement>", md)

    def test_write_mark_sent_email_noop(self):
        res = digest.build(self.conn)
        with tempfile.TemporaryDirectory() as d:
            paths = digest.write(res, d)
            self.assertTrue(all(os.path.exists(p) for p in paths))
        ids = [r["id"] for r in res["rows"]]
        self.assertEqual(digest.mark_sent(self.conn, ids), 4)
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
        self.assertEqual(len(txt.splitlines()), 4)   # title + 2 active + closed count
        self.assertIn("+1 already tendered", txt)


if __name__ == "__main__":
    unittest.main()
