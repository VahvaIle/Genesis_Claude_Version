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
class HelsinkiTests(unittest.TestCase):
    def test_routes_and_all_sectors(self):
        import helsinki
        self.assertEqual(helsinki.route("https://paatokset.hel.fi/fi/asia/hel-2026-123456"),"decision")
        self.assertEqual(helsinki.route("https://www.hel.fi/static/helsinki/talousarvio/budget.pdf"),"attachment")
        self.assertIsNone(helsinki.route("https://www.hankintailmoitukset.fi/fi/"))
        self.assertIsNone(helsinki.route("https://ted.europa.eu/"))
        self.assertTrue(helsinki.SIGNALS.search("Tietojärjestelmän uudistaminen"))
    def test_discovery_no_mandatory_keyword_and_resume(self):
        import helsinki
        seed="https://paatokset.hel.fi/fi"
        item="https://paatokset.hel.fi/fi/asia/hel-2026-123456"
        next_item="https://paatokset.hel.fi/fi/asia/hel-2026-123457"
        pages={seed: f'<main><a href="{item}">A</a><a href="{next_item}">B</a></main>',
               item: "<main>Uusi kaupungin palvelu otetaan käyttöön vuonna 2028.</main>",
               next_item: "<main>Toimintaa muutetaan tulevina vuosina erillisessä kokonaisuudessa.</main>"}
        def fetch(city,url):
            return url,"text/html; charset=utf-8",pages[url].encode()
        docs,health,state=helsinki.collect(fetch,parse,permitted,2,seeds=[seed])
        self.assertEqual(len(docs),1)
        self.assertIn(next_item,state["pending"])
        docs,health,state=helsinki.collect(fetch,parse,permitted,2,state,seeds=[seed])
        self.assertEqual([d["url"] for d in docs],[next_item])
    def test_finance_navigation_is_not_a_document(self):
        import helsinki
        self.assertIsNone(helsinki.route(helsinki.FINANCE+"/strategia/kaupunkistrategian-mittarit"))
        self.assertIsNone(helsinki.route(helsinki.FINANCE+"/toimintaympariston-muutokset"))
        self.assertEqual(helsinki.route(helsinki.FINANCE+"/talousarvio"),"finance")
    def test_decisions_not_starved_by_finance(self):
        import helsinki
        budget=helsinki.FINANCE+"/talousarvio"
        archive=helsinki.DECISIONS+"/paattajat/kaupunginhallitus/asiakirjat"
        meeting=archive+"/00400202640"
        decision=helsinki.DECISIONS+"/asia/hel-2026-011303"
        pdfs=[f"https://www.hel.fi/static/helsinki/talousarvio/budget-{i}.pdf" for i in range(20)]
        pages={budget:"<main>"+ "".join(f'<a href="{u}">Budget</a>' for u in pdfs)+"</main>",
               archive:f'<main><a href="{meeting}">Pöytäkirja 42 - 2026</a></main>',
               meeting:f'<main><a href="{decision}">Kaivokadun hankesuunnitelma</a> Kokouksen pöytäkirjan sisältö ja päätökset.</main>',
               decision:"<main>Kaivokadun hankesuunnitelma ja kustannusarvio on hyväksytty.</main>"}
        pages.update({u:"<main>Budget table and project information in euros for year 2027.</main>" for u in pdfs})
        def fetch(city,url):
            return url,"text/html; charset=utf-8",pages[url].encode()
        docs,health,state=helsinki.collect(fetch,parse,permitted,8,seeds=[budget,archive])
        self.assertGreaterEqual(health["decision_documents"],1)
        self.assertGreaterEqual(health["meeting_documents"],1)
        self.assertTrue(any(d["url"] in pdfs for d in docs))
        self.assertFalse(any(d["url"]==budget for d in docs))
    def test_evidence_validation(self):
        from agent import validate_project
        text="Tietojärjestelmähanke. Aloitus 2028. Kustannusarvio 2 miljoonaa euroa."
        p={"name":"Tietojärjestelmähanke","evidence":"Tietojärjestelmähanke",
           "planned_start":"2028","planned_end":"2029","budget_eur":2000000,
           "field_evidence":{"planned_start":"Aloitus 2028","budget_eur":"Kustannusarvio 2 miljoonaa euroa"},
           "milestones":[{"event":"test","date_type":"planned","evidence":"invented"}]}
        result=validate_project(p,text)
        self.assertEqual(result["planned_start"],"2028")
        self.assertIsNone(result["planned_end"])
        self.assertEqual(result["budget_eur"],2000000)
        self.assertEqual(result["milestones"],[])
    def test_table_rows_preserved(self):
        text,_=parse("https://www.hel.fi/fi","text/html",b"<main><table><tr><td>Project</td><td>2028</td><td>5</td></tr></table></main>")
        self.assertIn("Project | 2028 | 5",text)

class OpenRouterTests(unittest.TestCase):
    def test_client_uses_only_openrouter(self):
        from agent import make_ai_client
        with patch.dict("os.environ",{"OPENROUTER_API_KEY":"test-key","OPENAI_API_KEY":"wrong-key"},clear=True), patch("openai.OpenAI") as factory:
            make_ai_client()
        factory.assert_called_once_with(api_key="test-key",base_url="https://openrouter.ai/api/v1",timeout=90.0,max_retries=2)
    def test_missing_openrouter_key_does_not_fall_back(self):
        from agent import make_ai_client
        with patch.dict("os.environ",{"OPENAI_API_KEY":"wrong-key"},clear=True):
            with self.assertRaisesRegex(ValueError,"OPENROUTER_API_KEY"):
                make_ai_client()
    def test_model_selection(self):
        from agent import model_name
        with patch.dict("os.environ",{"OPENROUTER_MODEL":""},clear=True):
            self.assertEqual(model_name(),"openai/gpt-4.1-mini")
        with patch.dict("os.environ",{"OPENROUTER_MODEL":"google/gemini-2.5-flash"},clear=True):
            self.assertEqual(model_name(),"google/gemini-2.5-flash")

if __name__=="__main__": unittest.main()
