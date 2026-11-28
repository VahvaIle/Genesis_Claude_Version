import unittest
from agent import permitted, parse, merge, report, crawl, SOURCES
from unittest.mock import patch

class TestAgent(unittest.TestCase):
    def test_allowed(self):
        self.assertTrue(permitted("Helsinki","https://paatokset.hel.fi/fi"))
        self.assertFalse(permitted("Helsinki","https://paatokset.hel.fi.evil.com/"))
    def test_parse(self):
        text, links = parse("https://paatokset.hel.fi/fi","text/html",b'<a href="/fi/asia/123">Minutes</a><p>Budget 100</p>')
        self.assertIn("Budget 100",text)
        self.assertEqual(links[0][0],"https://paatokset.hel.fi/fi/asia/123")
    def test_tweb_direct_archive_and_numeric_links(self):
        for city in ("Vantaa", "Oulu"):
            with self.subTest(city=city):
                seed=SOURCES[city][0]
                origin=seed.split("/ktweb")[0]
                meeting=origin+"/ktwebscr/pk_asil_tweb.htm?bid=123"
                document=origin+"/ktwebscr/fileshow?docid=456&doctype=3"
                html={seed: b'<a href="/ktwebscr/pk_asil_tweb.htm?bid=123">10.11.2026</a>',
                      meeting: b'<a href="/ktwebscr/fileshow?docid=456&amp;doctype=3">Koulun uudisrakennus</a>',
                      document: ("<html><body>Hankesuunnitelma. " + "Uusi koulu rakennetaan vuonna 2028. "*20+"</body></html>").encode()}
                def fake_get(city,url):
                    return url,"text/html; charset=utf-8",html[url]
                with patch("agent.SOURCES",{city:[seed]}),patch("agent.get",side_effect=fake_get):
                    docs,health=crawl(city,10)
                self.assertEqual(health["candidate_documents"],1)
                self.assertEqual(docs[0]["url"],document)
    def test_tweb_frame_and_encoding(self):
        url="https://asiakirjat.ouka.fi/ktwebscr/index.htm"
        html='<html><base href="/ktwebscr/"><frameset><frame src="pk_kokl_tweb.htm?+kirjaamo=690"></frameset><p>Pöytäkirja</p></html>'.encode("cp1252")
        text,links=parse(url,"text/html; charset=windows-1252",html)
        self.assertIn("Pöytäkirja",text)
        self.assertIn(("https://asiakirjat.ouka.fi/ktwebscr/pk_kokl_tweb.htm?+kirjaamo=690",""),links)
    def test_merge(self):
        p={"city":"Helsinki","name":"School","source_url":"https://paatokset.hel.fi/fi","evidence":"School","retrieved_at":"2025-01-01"}
        self.assertEqual(len(merge([p],[dict(p,retrieved_at="2025-01-02")])),1)
        self.assertIn("School",report([p],[]))
if __name__=="__main__": unittest.main()
