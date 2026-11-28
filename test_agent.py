import unittest
from agent import permitted, parse, merge, report

class TestAgent(unittest.TestCase):
    def test_allowed(self):
        self.assertTrue(permitted("Helsinki","https://paatokset.hel.fi/fi"))
        self.assertFalse(permitted("Helsinki","https://paatokset.hel.fi.evil.com/"))
    def test_parse(self):
        text, links = parse("https://paatokset.hel.fi/fi","text/html",b'<a href="/fi/asia/123">Minutes</a><p>Budget 100</p>')
        self.assertIn("Budget 100",text)
        self.assertEqual(links[0][0],"https://paatokset.hel.fi/fi/asia/123")
    def test_merge(self):
        p={"city":"Helsinki","name":"School","source_url":"https://paatokset.hel.fi/fi","evidence":"School","retrieved_at":"2025-01-01"}
        self.assertEqual(len(merge([p],[dict(p,retrieved_at="2025-01-02")])),1)
        self.assertIn("School",report([p],[]))
if __name__=="__main__": unittest.main()
