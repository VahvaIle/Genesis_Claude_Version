"""Adapter tests on trimmed real pages from paatokset.hel.fi (tests/fixtures/helsinki/, fetched 2026-11-28;
officials' phone numbers and e-mails replaced by placeholders)."""
import datetime as dt
import unittest
from pathlib import Path

from genesis.adapters.base import Fetched
from genesis.adapters.helsinki_ahjo import HelsinkiAhjo, block_text, case_id_from_url, fi_date, scrub_contacts
from tests.test_read import make_pdf

FIX = Path(__file__).parent / "fixtures" / "helsinki"
BASE = "https://paatokset.hel.fi"
ARCHIVE = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat?year=2026&page=0"
MINUTES = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat/00400202640"
AGENDA = f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat/00400202641"
ITEM = f"{BASE}/fi/asia/hel-2026-006394/fdb03795-5979-4234-a17e-0de94726b86d"
AGENDA_ITEM = f"{BASE}/fi/asia/hel-2026-012955/1a8f829b-f7cf-4b06-aeec-f134aea32a21"
FORMAL = f"{BASE}/fi/asia/345f46b5-ce0d-4f2f-9c17-61d0f0b429da"
TODAY = dt.date(2026, 11, 28)
CONFIG = {"bodies": [{"slug": "kaupunginhallitus", "name": "Kaupunginhallitus"},
                     {"slug": "kasvatus-ja-koulutuslautakunta", "name": "Kasvatus- ja koulutuslautakunta"}],
          "from_year": 2025, "_today": TODAY}


def page(name, url):
    return Fetched(url, "text/html; charset=utf-8", (FIX / name).read_bytes())


class SeedTests(unittest.TestCase):
    def test_seeds_per_body_and_year_newest_first(self):
        a = HelsinkiAhjo(CONFIG)
        seeds = a.seeds()
        self.assertEqual(len(seeds), 2 * 3)                               # 2027, 2026, 2025
        self.assertEqual(seeds[0].url, f"{BASE}/fi/paattajat/kaupunginhallitus/asiakirjat?year=2027&page=0")
        self.assertEqual({s.kind for s in seeds}, {"archive"})
        refresh = {s.meta["year"]: s.refresh_after_days for s in seeds}
        self.assertEqual(refresh, {2027: 1, 2026: 1, 2025: None})         # closed years never refresh

    def test_years_back_and_default_range(self):
        self.assertEqual(HelsinkiAhjo({"bodies": ["x"], "years_back": 1, "_today": TODAY}).years, [2027, 2026, 2025])
        self.assertEqual(HelsinkiAhjo({"bodies": ["x"], "_today": TODAY}).years, [2027, 2026, 2025, 2024, 2023])

    def test_previous_year_refreshed_in_january(self):
        a = HelsinkiAhjo({**CONFIG, "_today": dt.date(2027, 1, 10)})
        self.assertEqual(a.archive_refresh(2026, 0), 1)
        self.assertIsNone(a.archive_refresh(2026, 1))
        self.assertIsNone(a.archive_refresh(2025, 0))


class ArchiveTests(unittest.TestCase):
    def test_archive_page(self):
        a = HelsinkiAhjo(CONFIG)
        res = a.handle({"kind": "archive", "url": ARCHIVE, "meta": {"slug": "kaupunginhallitus", "year": 2026, "page": 0}},
                       page("archive_kaupunginhallitus_2026_p0.html", ARCHIVE))
        meetings = [q for q in res.enqueue if q.kind == "meeting"]
        self.assertEqual([q.url for q in meetings][:2], [AGENDA, MINUTES])
        agenda, minutes = meetings[0], meetings[1]
        self.assertEqual(agenda.meta["meeting_date"], "2026-11-30")
        self.assertFalse(agenda.meta["minutes"])
        self.assertEqual(agenda.refresh_after_days, 2)
        self.assertEqual(minutes.meta, {"body": "Kaupunginhallitus", "slug": "kaupunginhallitus", "meeting": "42/2026",
                                        "meeting_label": "Pöytäkirja 42 - 2026", "meeting_date": "2026-11-23",
                                        "minutes": True})
        self.assertIsNone(minutes.refresh_after_days)
        # "43 asiakirjaa" > 25 on page 0 -> page 1 is enqueued.
        nxt = [q for q in res.enqueue if q.kind == "archive"]
        self.assertEqual([q.url for q in nxt], [ARCHIVE.replace("page=0", "page=1")])
        self.assertEqual(res.refresh_after_days, 1)

    def test_empty_archive_page_stops(self):
        a = HelsinkiAhjo(CONFIG)
        url = ARCHIVE.replace("page=0", "page=5")
        res = a.handle({"kind": "archive", "url": url, "meta": {}}, page("archive_empty.html", url))
        self.assertEqual(res.enqueue, [])
        self.assertEqual(res.refresh_after_days, 0)


class MeetingTests(unittest.TestCase):
    def test_minutes_page(self):
        a = HelsinkiAhjo(CONFIG)
        res = a.handle({"kind": "meeting", "url": MINUTES, "meta": {"body": "Kaupunginhallitus", "minutes": True}},
                       page("meeting_minutes.html", MINUTES))
        self.assertEqual(len(res.enqueue), 6)
        self.assertTrue(all(q.kind == "item" and q.priority % 100 == 2 for q in res.enqueue))
        first = res.enqueue[0]
        self.assertEqual(first.url, FORMAL)
        self.assertIsNone(first.meta["case_id"])                         # formal item without a case
        item = next(q for q in res.enqueue if q.url == ITEM)
        self.assertEqual(item.meta["case_id"], "HEL 2026-006394")
        self.assertEqual((item.meta["item_no"], item.meta["section"]), ("16", "845"))
        self.assertTrue(item.meta["item_title"].startswith("Kasvatuksen ja koulutuksen toimialan lisä- ja väistötilojen"))
        self.assertEqual(item.meta["meeting_date"], "2026-11-23")
        self.assertTrue(item.meta["minutes"])
        self.assertFalse(any("ahjojulkaisu" in q.url for q in res.enqueue))   # whole-meeting PDF never fetched
        self.assertEqual(res.refresh_after_days, 0)                          # minutes are final

    def test_agenda_page_refreshes(self):
        a = HelsinkiAhjo(CONFIG)
        res = a.handle({"kind": "meeting", "url": AGENDA, "meta": {"body": "Kaupunginhallitus", "minutes": False}},
                       page("meeting_agenda.html", AGENDA))
        self.assertEqual(len(res.enqueue), 3)
        self.assertTrue(all(q.meta["minutes"] is False for q in res.enqueue))
        sophie = next(q for q in res.enqueue if q.url == AGENDA_ITEM)
        self.assertEqual((sophie.meta["item_no"], sophie.meta["section"]), ("6", None))
        self.assertEqual(sophie.meta["meeting_date"], "2026-11-30")
        self.assertEqual(res.refresh_after_days, 2)

    def test_skip_dropped_items(self):
        a = HelsinkiAhjo({**CONFIG, "skip_dropped_items": True})
        res = a.handle({"kind": "meeting", "url": MINUTES, "meta": {}}, page("meeting_minutes.html", MINUTES))
        urls = [q.url for q in res.enqueue]
        self.assertNotIn(FORMAL, urls)
        self.assertIn(ITEM, urls)


class ItemTests(unittest.TestCase):
    def handle(self, url, name, meta, config=CONFIG):
        return HelsinkiAhjo(config).handle({"kind": "item", "url": url, "meta": meta}, page(name, url))

    def test_decision_item(self):
        res = self.handle(ITEM, "item_decision.html",
                          {"body": "Kaupunginhallitus", "meeting_date": "2026-11-23", "minutes": True,
                           "case_id": "HEL 2026-006394"})
        doc = res.documents[0]
        self.assertEqual(doc.doc_type, "decision")
        self.assertEqual(doc.case_id, "HEL 2026-006394")
        self.assertEqual((doc.meeting_date, doc.published_at), ("2026-11-23", "2026-11-23"))
        self.assertEqual(doc.body, "Kaupunginhallitus")
        self.assertTrue(doc.item_title.startswith("Kasvatuksen ja koulutuksen toimialan lisä- ja väistötilojen"))
        self.assertEqual(doc.title, doc.item_title)
        # Decision history across bodies.
        self.assertEqual(doc.case_history[0], {"body": "Kaupunginhallitus", "meeting": "42", "date": "2026-11-23", "url": ITEM})
        self.assertEqual(len(doc.case_history), 8)
        self.assertEqual(doc.case_history[-1]["body"], "Kaupunkiympäristölautakunnan rakennusten ja yleisten alueiden jaosto")
        self.assertEqual(doc.case_history[-1]["date"], "2026-04-29")
        lines = doc.text.split("\n")
        self.assertEqual(lines[0], doc.item_title)
        self.assertIn("Kaupunginhallitus kokous 42, 23.11.2026, 16. / 845 §", lines)
        self.assertIn("Diaarinumero HEL 2026-006394", lines)
        for heading in ("Päätös", "Käsittely", "Päätösehdotus", "Esittelijän perustelut", "Päätöshistoria", "Liitteet"):
            self.assertIn(heading, lines)
        self.assertIn("Kaupunkiympäristölautakunnan rakennusten ja yleisten alueiden jaosto 03.07.2026 § 89", lines)
        self.assertIn("Jukka-Pekka Ujula, Kansliapäällikkö", lines)       # presenter kept as name + title
        # Chrome, appeal boilerplate and personal contact details are stripped.
        for junk in ("Selaimesi on vanhentunut", "Muutoksenhaku", "OHJEET OIKAISUVAATIMUKSEN", "@hel.fi", "09 310",
                     "Sulje alue", "Avaa kaikki", "Lataa tulostusversio", "Virhe päätöstä ladattaessa"):
            self.assertNotIn(junk, doc.text)
        self.assertIn("3. Vuokrasopimus ja vuokrasopimukseen tehtävät muutokset (ns. lisälehti) (ei julkaista internetissä)", lines)
        self.assertTrue(res.note.startswith("keep"))
        # Attachments: the three published PDFs (the unpublished one has no link).
        att = [q for q in res.enqueue if q.kind == "attachment"]
        self.assertEqual(len(att), 3)
        self.assertTrue(all(q.url.startswith("https://ahjojulkaisu.hel.fi/") for q in att))
        self.assertEqual(att[0].meta["label"], "1. Hankesuunnitelma Kankarepuiston lisätilat_korjattu 13.10.2026")
        self.assertEqual((att[0].meta["case_id"], att[0].meta["parent"]), ("HEL 2026-006394", ITEM))
        self.assertTrue(all(q.priority % 100 == 1 for q in att))          # attachments first (depth-first)
        # History: the jaosto is not configured -> its 4 handlings are enqueued; KH handlings are covered.
        hist = [q for q in res.enqueue if q.kind == "item"]
        self.assertEqual(len(hist), 4)
        self.assertTrue(all(q.priority % 100 == 4 and q.meta["from_history"] for q in hist))
        self.assertTrue(all(q.meta["body"].startswith("Kaupunkiympäristölautakunnan") for q in hist))

    def test_history_of_configured_body_not_enqueued(self):
        cfg = {**CONFIG, "bodies": CONFIG["bodies"] + [
            {"slug": "kaupunkiymparistolautakunnan-rakennusten-ja-yleisten-alueiden-jaosto",
             "name": "Kaupunkiympäristölautakunnan rakennusten ja yleisten alueiden jaosto"}]}
        res = self.handle(ITEM, "item_decision.html", {"minutes": True}, cfg)
        self.assertEqual([q for q in res.enqueue if q.kind == "item"], [])
        res = self.handle(ITEM, "item_decision.html", {"minutes": True}, {**CONFIG, "follow_history": False, "attachments": False})
        self.assertEqual(res.enqueue, [])

    def test_agenda_item_case_id_from_url(self):
        res = self.handle(AGENDA_ITEM, "item_agenda.html", {"body": "Kaupunginhallitus", "meeting_date": "2026-11-30",
                                                             "minutes": False})
        doc = res.documents[0]
        self.assertEqual(doc.doc_type, "agenda")
        self.assertEqual(doc.case_id, "HEL 2026-012955")                 # page shows no diaarinumero
        self.assertTrue(doc.item_title.startswith("V 16.12.2026, Sophie Mannerheimin pääkoulun"))
        self.assertIn("Asia: Hankesuunnitelma, perusparannus ja laajennus, Sophie Mannerheimin koulu", doc.text)
        self.assertIn("Päätösehdotus", doc.text.split("\n"))
        self.assertEqual([q.meta["label"] for q in res.enqueue if q.kind == "attachment"],
                         ["1. Hankesuunnitelma 5.10.2026 Sophie Mannerheimin koulu"])

    def test_history_item_type_from_page(self):
        res = self.handle(ITEM, "item_decision.html", {"from_history": True})
        self.assertEqual(res.documents[0].doc_type, "decision")
        self.assertEqual(res.documents[0].meeting_date, "2026-11-23")     # from the selected history entry
        self.assertEqual(res.documents[0].body, "Kaupunginhallitus")
        res = self.handle(AGENDA_ITEM, "item_agenda.html", {"from_history": True})
        self.assertEqual(res.documents[0].doc_type, "agenda")

    def test_formal_item_dropped_without_followups(self):
        res = self.handle(FORMAL, "item_formal.html", {"body": "Kaupunginhallitus", "meeting_date": "2026-11-23",
                                                       "minutes": True})
        doc = res.documents[0]
        self.assertIsNone(doc.case_id)
        self.assertTrue(res.note.startswith("drop: drop:meeting_formality"))
        self.assertEqual(res.enqueue, [])

    def test_layout_change_raises(self):
        with self.assertRaises(ValueError):
            HelsinkiAhjo(CONFIG).handle({"kind": "item", "url": ITEM, "meta": {}},
                                        Fetched(ITEM, "text/html", b"<html><body><p>nothing</p></body></html>"))


class AttachmentTests(unittest.TestCase):
    def test_pdf_attachment(self):
        url = "https://ahjojulkaisu.hel.fi/EE0D2271-19FD-CF28-9F94-A13A16100001.pdf"
        pdf = make_pdf([["Hankesuunnitelma Kankarepuiston lisatilat"], ["Kustannusarvio 1 200 000 euroa vuonna 2027"]])
        res = HelsinkiAhjo(CONFIG).handle(
            {"kind": "attachment", "url": url, "parent_url": ITEM,
             "meta": {"label": "1. Hankesuunnitelma Kankarepuiston lisätilat_korjattu 13.10.2026", "case_id": "HEL 2026-006394",
                      "parent": ITEM, "meeting_date": "2026-11-23", "body": "Kaupunginhallitus"}},
            Fetched(url, "application/pdf", pdf))
        doc = res.documents[0]
        self.assertEqual((doc.doc_type, doc.case_id, doc.attachment_of_url), ("attachment", "HEL 2026-006394", ITEM))
        self.assertEqual(doc.title, "Hankesuunnitelma Kankarepuiston lisätilat_korjattu 13.10.2026")
        self.assertTrue(doc.text.startswith("[page 1]\n"))
        self.assertIn("[page 2]", doc.text)
        self.assertIsNone(doc.item_title)

    def test_doc_type_by_label_and_scanned_pdf(self):
        a = HelsinkiAhjo(CONFIG)
        url = "https://ahjojulkaisu.hel.fi/X.pdf"
        res = a.handle({"kind": "attachment", "url": url, "meta": {"label": "2. Investointiohjelma 2027-2036"}},
                       Fetched(url, "application/pdf", make_pdf([["Investointiohjelma 2027 2036 rakennukset ja kadut"]])))
        self.assertEqual(res.documents[0].doc_type, "investment_programme")
        res = a.handle({"kind": "attachment", "url": url, "meta": {"label": "Talousarvioehdotus 2027"}},
                       Fetched(url, "application/pdf", make_pdf([[]])))
        self.assertEqual(res.documents[0].doc_type, "budget")
        self.assertIsNone(res.documents[0].text)                          # scan: raw bytes go to read/OCR


class HelperTests(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(fi_date("Kokousaika: 3.7.2026 - 16:00"), "2026-07-03")
        self.assertIsNone(fi_date("31.2.2026"))
        self.assertEqual(case_id_from_url(ITEM), "HEL 2026-006394")
        self.assertIsNone(case_id_from_url(FORMAL))
        self.assertEqual(scrub_contacts("Maria Laine, projektipäällikkö\npuhelin: 09 310 00000,\netu.suku@hel.fi\n,"),
                         "Maria Laine, projektipäällikkö")

    def test_block_text_keeps_inline_text_together(self):
        from bs4 import BeautifulSoup
        el = BeautifulSoup("<div><p>Hanke <strong>maksaa</strong> 5 milj. euroa.</p><ul><li>A</li><li>B</li></ul>"
                           "<button>Sulje</button><span class='visually-hidden'>x</span></div>", "html.parser").div
        self.assertEqual(block_text(el), "Hanke maksaa 5 milj. euroa.\n- A\n- B")


if __name__ == "__main__":
    unittest.main()
