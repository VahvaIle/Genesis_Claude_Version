import copy
import json
import os
import re
import unittest
from pathlib import Path

from genesis import dashboard_html
from genesis.jsonschema_lite import validate

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "dashboard"
SNAPSHOT = FIXTURES / "dashboard.snapshot.html"


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class DashboardHtmlTest(unittest.TestCase):
    def setUp(self):
        self.schema = _load(ROOT / "schemas" / "projects.schema.json")
        self.data = _load(FIXTURES / "projects.json")

    def test_fixture_valid(self):
        self.assertEqual(validate(self.data, self.schema), [])

    def test_broken_fixture_has_errors(self):
        bad = copy.deepcopy(self.data)
        del bad["projects"][0]["org"]
        bad["projects"][1]["score"] = 150
        bad["projects"][2]["class"] = "later"
        bad["run_date"] = 5
        errors = validate(bad, self.schema)
        self.assertTrue(any("$.projects[0]" in e and "org" in e for e in errors))
        self.assertTrue(any("$.projects[1].score" in e for e in errors))
        self.assertTrue(any("$.projects[2].class" in e for e in errors))
        self.assertTrue(any("$.run_date" in e for e in errors))

    def test_snapshot(self):
        html = dashboard_html.render(self.data)
        if os.environ.get("GENESIS_UPDATE_SNAPSHOTS") == "1":
            SNAPSHOT.write_bytes(html.encode("utf-8"))
        print("\n(to regenerate the snapshot: GENESIS_UPDATE_SNAPSHOTS=1 python -m unittest tests.test_dashboard_html)")
        self.assertEqual(html, SNAPSHOT.read_bytes().decode("utf-8"))

    def test_deterministic(self):
        self.assertEqual(dashboard_html.render(self.data), dashboard_html.render(self.data))

    def test_no_external_requests(self):
        html = dashboard_html.render(self.data)
        for pattern in (r"<script[^>]*\ssrc=", r"<link\b", r"<img\b", r"@import", r"url\("):
            self.assertIsNone(re.search(pattern, html), pattern)

    def test_contains_project_names_and_no_feedback_ui(self):
        html = dashboard_html.render(self.data)
        for p in self.data["projects"]:
            self.assertIn(p["name"], html)
        self.assertNotIn("Export feedback", html)

    def test_escaping(self):
        data = copy.deepcopy(self.data)
        data["projects"][0]["name"] = "</script><b>x"
        html = dashboard_html.render(data)
        self.assertNotIn("</script><b>", html)
        m = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)
        self.assertEqual(json.loads(m.group(1)), data)

    def test_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = dashboard_html.write(self.data, d)
            self.assertEqual(path.name, "dashboard.html")
            self.assertEqual(path.read_text(encoding="utf-8"), dashboard_html.render(self.data))


if __name__ == "__main__":
    unittest.main()
