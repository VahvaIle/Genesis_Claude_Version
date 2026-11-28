"""Tests for the helsinki_finance adapter (no network: fixtures only)."""
import json
import unittest
from pathlib import Path

from genesis.adapters import REGISTRY
from genesis.adapters import helsinki_finance as hf
from genesis.adapters.base import Fetched
from tests.test_read import make_pdf

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures" / "finance"
LISTING = "https://www.hel.fi/fi/paatoksenteko-ja-hallinto/strategia-ja-talous/talous/talouden-julkaisut"
BOOK = "https://www.hel.fi/static/helsinki/talousarvio/helsinki-talousarvio-2027.pdf"


def config():
    return json.loads((ROOT / "config" / "sources" / "helsinki_finance.json").read_text(encoding="utf-8"))


class HelsinkiFinanceTests(unittest.TestCase):
    def setUp(self):
        self.adapter = REGISTRY["helsinki_finance"](config())

    def test_registered_and_config(self):
        self.assertIs(REGISTRY["helsinki_finance"], hf.HelsinkiFinance)
        cfg = config()
        self.assertEqual((cfg["adapter"], cfg["org"]), ("helsinki_finance", "City of Helsinki"))
        self.assertEqual(self.adapter.org, "City of Helsinki")
        self.assertLessEqual({"www.hel.fi", "hel.fi"}, self.adapter.hosts)

    def test_seeds_are_listing_pages(self):
        seeds = self.adapter.seeds()
        self.assertEqual(len(seeds), 2)
        for s in seeds:
            self.assertEqual(s.kind, "finance")
            self.assertEqual(s.refresh_after_days, 7)
            self.assertTrue(s.url.startswith("https://www.hel.fi/fi/paatoksenteko-ja-hallinto/strategia-ja-talous/"))

    def test_listing_enqueues_only_relevant_pdfs(self):
        raw = (FIX / "talouden_julkaisut.html").read_bytes()
        res = self.adapter.handle({"url": LISTING, "kind": "finance", "meta": {"role": "listing"}},
                                  Fetched(LISTING, "text/html; charset=utf-8", raw))
        self.assertEqual(res.documents, [])
        got = {(q.meta["category"], q.meta["year"]): q.url for q in res.enqueue}
        self.assertEqual(len(got), len(res.enqueue))                            # duplicate link enqueued once
        self.assertEqual(got[("budget", 2027)], BOOK)
        self.assertEqual(got[("budget", 2023)],
                         "https://www.hel.fi/static/kanslia/Julkaisut/2022/helsinki-talousarvio-2023.pdf")
        self.assertEqual({k for k in got if k[0] == "budget"},
                         {("budget", y) for y in (2023, 2024, 2025, 2026, 2027)})
        self.assertEqual({k for k in got if k[0] == "financial_statements"},
                         {("financial_statements", y) for y in (2023, 2024, 2025)})
        urls = " ".join(got.values())
        for skipped in ("tiivistelma", "tiivistelm", "raami", "noudattamisohjeet", "yhteisoraportti",
                        "pks-raportti", "ahjojulkaisu", "julkaisut.hel.fi", "talousarvio-2022"):
            self.assertNotIn(skipped, urls)
        self.assertTrue(all(q.kind == "finance" and q.meta["role"] == "pdf" for q in res.enqueue))

    def test_classify(self):
        self.assertEqual(hf.classify(BOOK, "Talousarvio 2027 kokonaisuudessaan"), ("budget", 2027))
        self.assertEqual(hf.classify("https://www.hel.fi/static/helsinki/talousarvio/talousarvioehdotus-2027.pdf",
                                     "Pormestarin talousarvioehdotus 2027"), ("budget_proposal", 2027))
        self.assertEqual(hf.classify("https://www.hel.fi/static/x/talonrakennushankkeiden-rakentamisohjelma-2027-2036.pdf"),
                         ("investment_programme", 2027))
        self.assertIsNone(hf.classify("https://www.hel.fi/static/helsinki/talousarvio/helsinki-talousarvio-tiivistelma-2027.pdf",
                                      "Talousarviosta on julkaistu myös tiivistelmä"))
        self.assertIsNone(hf.classify("http://www.hel.fi/static/helsinki/talousarvio/helsinki-talousarvio-2027.pdf"))
        self.assertIsNone(hf.classify("https://evil.example.com/helsinki-talousarvio-2027.pdf"))
        self.assertIsNone(hf.classify("https://www.hel.fi/fi/uutiset/kaupunginvaltuusto-hyvaksyi-talousarvion-vuodelle-2027"))

    def test_pdf_becomes_budget_document_with_page_markers(self):
        raw = make_pdf([["Helsingin kaupungin talousarvio 2027 ja taloussuunnitelma 2027-2029",
                         "Kaupunginvaltuusto 18.11.2026"],
                        ["Liite 4 Talonrakennushankkeiden rakentamisohjelma vuosiksi 2026-2035"]])
        item = {"url": BOOK, "kind": "finance",
                "meta": {"role": "pdf", "category": "budget", "year": 2027, "label": "Talousarvio 2027"}}
        res = self.adapter.handle(item, Fetched(BOOK, "application/pdf", raw))
        self.assertEqual(res.enqueue, [])
        (doc,) = res.documents
        self.assertEqual(doc.doc_type, "budget")
        self.assertEqual(doc.org, "City of Helsinki")
        self.assertEqual(doc.body, "Kaupunginvaltuusto (talousarvio)")
        self.assertIsNone(doc.meeting_date)
        self.assertEqual(doc.published_at, "2026-11-18")
        self.assertIn("2027", doc.title)
        self.assertTrue(doc.text.startswith("[page 1]\n"))
        self.assertIn("[page 2]", doc.text)
        self.assertIn("Talonrakennushankkeiden rakentamisohjelma", doc.text)
        self.assertEqual(doc.raw, raw)

    def test_standalone_programme_pdf_without_meta(self):
        url = "https://www.hel.fi/static/kanslia/talonrakennushankkeiden-rakentamisohjelma-2027-2036.pdf"
        res = self.adapter.handle({"url": url, "kind": "finance", "meta": {}},
                                  Fetched(url, "application/pdf", make_pdf([["Rakentamisohjelma"]])))
        self.assertEqual(res.documents[0].doc_type, "investment_programme")
        self.assertIsNone(res.documents[0].published_at)

    def test_cover_date(self):
        self.assertEqual(hf.cover_date(["Talousarvio 2027", "Kaupungin     valtuusto     18.11.2026"]), "2026-11-18")
        self.assertEqual(hf.cover_date(["Kaupunginhallitus 2.10.2026"]), "2026-10-02")
        self.assertIsNone(hf.cover_date(["Talousarvio 2027"]))


if __name__ == "__main__":
    unittest.main()
