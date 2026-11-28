import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genesis import db, read


def make_pdf(pages):
    """Minimal PDF; each entry of `pages` is a list of text lines (empty list = no text layer)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        ops = "".join(f"BT /F1 11 Tf 50 {780 - 16 * i} Td ({l}) Tj ET\n" for i, l in enumerate(lines))
        objs.append(f"<< /Length {len(ops.encode('latin-1'))} >>\nstream\n{ops}endstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


MINUTES = """Helsingin kaupunki            Pöytäkirja        42/2026
Kaupunginhallitus
23.11.2026

§              Asia
830            Asia/1         Kokouksen laillisuuden ja päätösvaltaisuuden toteaminen
831            Asia/2         Sophie Mannerheimin pääkoulun hankesuunnitelma
832            Asia/3         Kaivokadun katusuunnitelma

§ 830
Kokouksen laillisuuden ja päätösvaltaisuuden toteaminen sekä pöytä-
kirjan tarkastajien valinta

Päätös
                               Kaupunginhallitus päätti todeta kokouksen laillisesti koolle kutsutuksi ja
                               päätösvaltaiseksi. Samalla kaupunginhallitus valitsi pöytäkirjantarkastajiksi
                               kaksi jäsentä sekä varatarkastajat.

§ 831
V 16.12.2026, Sophie Mannerheimin pääkoulun perusparannuksen ja laajennuksen
hankesuunnitelma (Lääkärinkatu 6, Laakso)

HEL 2026-012955 T 10 06 00

Päätösehdotus
                               Kaupunginhallitus esittää kaupunginvaltuustolle, että se hyväksyy
                               hankesuunnitelman siten, että rakentamiskustannusten enimmäishinta-arvio on
                               arvonlisäverottomana 19 997 000 euroa toukokuun 2026 kustannustasossa.

Esittelijän perustelut
                               Hankkeen rakentaminen on tarkoitus aloittaa vuonna 2027 ja tilat
                               valmistuvat käyttöön vuonna 2029. Väistötiloja ei tarvita.

               Kasvatus- ja koulutuslautakunta 20.10.2026 § 436
                               Lautakunta antoi hankesuunnitelmasta puoltavan lausunnon ja edellyttää,
                               että kustannusseurantaan kiinnitetään erityistä huomiota.

§ 832
Kaivokadun katusuunnitelma

Päätös
                               Kaupunginhallitus hyväksyi Kaivokadun katusuunnitelman nro 31234.
                               Suunnitelman toteuttamisen kustannusarvio on noin 2,4 miljoonaa euroa ja
                               rakentaminen ajoittuu vuosille 2027–2028. Lain 24 §:n mukaan
                               asiasta tiedotetaan.
"""


class SplitTests(unittest.TestCase):
    def test_agenda_items_split_on_paragraph_markers(self):
        chunks = read.split_chunks(MINUTES, "meeting_minutes", "Kaupunginhallitus 42/2026")
        titles = [c["section_title"] for c in chunks]
        self.assertEqual(len(chunks), 4)
        self.assertEqual(titles[0], "Kaupunginhallitus 42/2026")      # cover + table of contents
        self.assertTrue(titles[1].startswith("§ 830 Kokouksen laillisuuden"))
        self.assertIn("pöytäkirjan tarkastajien valinta", titles[1])   # hyphenated heading re-joined
        self.assertTrue(titles[2].startswith("§ 831 V 16.12.2026, Sophie Mannerheimin"))
        self.assertEqual(titles[3], "§ 832 Kaivokadun katusuunnitelma")
        # An earlier treatment and an inline "24 §:n" reference stay inside their item.
        self.assertIn("Kasvatus- ja koulutuslautakunta 20.10.2026 § 436", chunks[2]["text"])
        self.assertIn("Lain 24 §:n", chunks[3]["text"])
        self.assertEqual([c["seq"] for c in chunks], [0, 1, 2, 3])
        self.assertTrue(all(c["language"] == "fi" for c in chunks))
        self.assertIsNone(chunks[0]["page"])

    def test_no_text_is_dropped(self):
        chunks = read.split_chunks(MINUTES, "meeting_minutes")
        joined = " ".join(" ".join(c["text"] for c in chunks).split())
        for word in set(MINUTES.split()):
            self.assertIn(word, joined)

    def test_pdf_page_numbers(self):
        text = "[page 1]\nHelsingin kaupunki  Pöytäkirja\n" + "Kansilehti ja sisällys. " * 10 + \
               "\n[page 2]\nHelsingin kaupunki  Pöytäkirja  2 (3)\nKaupunginhallitus\n\n§ 5\nKoulun peruskorjaus\n" + \
               "Päätös\n" + "Kaupunginhallitus hyväksyi koulun peruskorjauksen hankesuunnitelman. " * 5 + \
               "\n[page 3]\n" + "Rakentaminen alkaa vuonna 2027 ja päättyy vuonna 2028. " * 5 + \
               "\n§ 6\nPäiväkodin laajennus\nPäätös\n" + "Kaupunginhallitus hyväksyi laajennuksen ja sen kustannukset. " * 5
        chunks = read.split_chunks(text, "meeting_minutes", "Pöytäkirja")
        self.assertEqual([c["page"] for c in chunks], [1, 2, 3])
        self.assertTrue(chunks[1]["text"].startswith("[page 2]"))    # running page header moves with the item
        self.assertEqual(chunks[1]["section_title"], "§ 5 Koulun peruskorjaus")
        self.assertIn("[page 3]", chunks[1]["text"])

    def test_long_budget_split_by_pages_with_overlap(self):
        pages = [f"[page {i}]\n" + "\n".join(f"Investointikohde {i}-{j} | 2027 | 1 500 000 | 2028 | 2 000 000"
                                               for j in range(80)) for i in range(1, 9)]
        text = "\n".join(pages)
        chunks = read.split_chunks(text, "budget", "Talousarvio 2027")
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c["text"]) <= read.MAX_CHARS for c in chunks))
        self.assertEqual(chunks[0]["page"], 1)
        self.assertTrue(chunks[0]["section_title"].startswith("Talousarvio 2027 (p. 1"))
        self.assertTrue(all(c["page"] for c in chunks))
        joined = "\n".join(c["text"] for c in chunks)
        for i in range(1, 9):
            self.assertIn(f"Investointikohde {i}-79 ", joined)

    def test_long_item_without_breaks_is_size_limited(self):
        text = "§ 1\nSuuri hanke\n" + ("Tämä on pitkä perustelu ja se jatkuu. " * 40 + "\n") * 30
        chunks = read.split_chunks(text, "decision")
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c["text"]) <= read.MAX_CHARS for c in chunks))
        self.assertTrue(all(c["section_title"].startswith("§ 1 Suuri hanke (part ") for c in chunks))

    def test_decision_page_split_by_earlier_treatments(self):
        text = ("V 16.12.2026, Koulun hankesuunnitelma\nKaupunginhallitus\nPäätösehdotus\n"
                + "Kaupunginvaltuusto hyväksyy hankesuunnitelman ja sen kustannukset. " * 4 +
                "\nKasvatus- ja koulutuslautakunta 20.10.2026 § 436\nLausunto\n"
                + "Lautakunta antoi puoltavan lausunnon ja edellyttää aikataulun pitävän. " * 4)
        chunks = read.split_chunks(text, "decision", "V 16.12.2026, Koulun hankesuunnitelma")
        self.assertEqual([c["section_title"] for c in chunks],
                         ["V 16.12.2026, Koulun hankesuunnitelma", "Kasvatus- ja koulutuslautakunta 20.10.2026 § 436"])

    def test_empty_chunks_dropped(self):
        self.assertEqual(read.split_chunks("  \n\n [page 1]\n \n", "other"), [])


class LanguageTests(unittest.TestCase):
    def test_languages(self):
        self.assertEqual(read.detect_language(
            "Stadsstyrelsen beslutade att godkänna projektplanen för skolan och att bygget ska inledas år 2027 "
            "enligt förslaget. Beslutet är inte slutligt."), "sv")
        self.assertEqual(read.detect_language(
            "Kaupunginhallitus päätti hyväksyä koulun hankesuunnitelman ja esittää, että rakentaminen "
            "aloitetaan vuonna 2027 sekä että hanke on valmis vuonna 2029."), "fi")
        self.assertEqual(read.detect_language(
            "The city council approved the project plan for the school, and the construction will start in 2027."), "en")
        self.assertIsNone(read.detect_language("1 500 000 | 2027 | 2028"))

    def test_swedish_chunk(self):
        text = ("§ 12\nProjektplan för skolan\nBeslut\n"
                "Stadsstyrelsen beslutade att godkänna projektplanen för skolan. Bygget ska inledas år 2027 och "
                "kostnaderna är enligt förslaget 12 miljoner euro. Beslutet har fattats i enlighet med förslaget.")
        chunks = read.split_chunks(text, "meeting_minutes")
        self.assertEqual(chunks[-1]["language"], "sv")
        self.assertEqual(chunks[-1]["section_title"], "§ 12 Projektplan för skolan")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = db.connect(":memory:")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, name, raw, ctype, doc_type="meeting_minutes"):
        path = self.dir / name
        if raw is not None:
            path.write_bytes(raw)
        cur = self.conn.execute(
            "INSERT INTO raw_documents(url, content_hash, doc_type, title, org, retrieved_at, content_type, file_path) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (f"https://ahjojulkaisu.hel.fi/{name}", name, doc_type, "Pöytäkirja", "City of Helsinki", db.now(),
             ctype, str(path)))
        return cur.lastrowid

    def test_pdf_markers_pages_and_read_at(self):
        pdf = make_pdf([["Helsingin kaupunki Poytakirja 1/2026", "Kansilehti ja asialista kokoukselle"],
                        ["Paragraph 1 Koulun peruskorjaus ja laajennus hyvaksyttiin kokouksessa"],
                        ["Rakentaminen alkaa vuonna 2027 ja valmistuu vuonna 2028"]])
        doc = self.add("a.pdf", pdf, "application/pdf")
        stats = read.run(self.conn)
        self.assertEqual((stats["documents"], stats["errors"]), (1, []))
        row = self.conn.execute("SELECT text, read_at, read_error FROM raw_documents WHERE id=?", (doc,)).fetchone()
        self.assertIn("[page 3]", row["text"])
        self.assertIsNotNone(row["read_at"])
        self.assertIsNone(row["read_error"])
        chunks = self.conn.execute("SELECT * FROM document_chunks WHERE document_id=? ORDER BY seq", (doc,)).fetchall()
        self.assertEqual(chunks[0]["page"], 1)
        self.assertGreaterEqual(stats["chunks"], 1)
        self.assertEqual(read.run(self.conn)["documents"], 0)           # idempotent

    def test_scanned_pdf_needs_ocr(self):
        doc = self.add("scan.pdf", make_pdf([[], []]), "application/pdf")
        with patch("genesis.read.ocr_available", return_value=False):
            stats = read.run(self.conn)
        self.assertEqual(stats["needs_ocr"], 1)
        row = self.conn.execute("SELECT read_at, read_error FROM raw_documents WHERE id=?", (doc,)).fetchone()
        self.assertEqual(row["read_error"], "needs_ocr")
        self.assertIsNotNone(row["read_at"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0], 0)

    def test_missing_file(self):
        doc = self.add("gone.html", None, "text/html")
        stats = read.run(self.conn)
        self.assertEqual(len(stats["errors"]), 1)
        row = self.conn.execute("SELECT read_at, read_error FROM raw_documents WHERE id=?", (doc,)).fetchone()
        self.assertTrue(row["read_error"].startswith("missing file"))
        self.assertIsNotNone(row["read_at"])

    def test_html_chrome_removed(self):
        html = ("<html><body><div>Selaimesi on vanhentunut</div><main><h2>Kaivokadun hankesuunnitelma</h2>"
                "<p>Kaupunginhallitus hyväksyi hankesuunnitelman ja kustannusarvion on noin 2 miljoonaa euroa.</p>"
                "<p>Jaa Facebook-palvelussa</p></main></body></html>").encode()
        doc = self.add("d.html", html, "text/html; charset=utf-8", "decision")
        read.run(self.conn)
        text = self.conn.execute("SELECT text FROM raw_documents WHERE id=?", (doc,)).fetchone()["text"]
        self.assertIn("Kaupunginhallitus hyväksyi", text)
        self.assertNotIn("Jaa Facebook", text)
        chunk = self.conn.execute("SELECT * FROM document_chunks WHERE document_id=?", (doc,)).fetchone()
        self.assertEqual(chunk["section_title"], "Pöytäkirja")
        self.assertIsNone(chunk["page"])
        self.assertEqual(chunk["language"], "fi")


ITEM_TEXT = """Koulun perusparannuksen hankesuunnitelma
Kaupunginhallitus kokous 42, 23.11.2026, 16. / 845 §
Diaarinumero HEL 2026-006394

Päätösehdotus
{proposal}

Esittelijän perustelut
Rahoitus
{reasons}

Päätöshistoria
Kasvatus- ja koulutuslautakunta 20.10.2026 § 436
Päätös
{history1}
Kaupunkiympäristölautakunnan rakennusten ja yleisten alueiden jaosto 29.10.2026 § 120
Esitys
{history2}

Esittelijä
Jukka-Pekka Ujula, Kansliapäällikkö"""


class ItemSplitTests(unittest.TestCase):
    def test_short_item_is_one_chunk(self):
        text = ITEM_TEXT.format(proposal="Kaupunginhallitus esittää hyväksyttäväksi.", reasons="Hanke maksaa 5 milj. euroa.",
                                history1="Lautakunta puolsi.", history2="Jaosto esitti.")
        chunks = read.chunk_document(text, "decision", "Koulun perusparannuksen hankesuunnitelma",
                                     "Koulun perusparannuksen hankesuunnitelma")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["section_title"], "Koulun perusparannuksen hankesuunnitelma")
        self.assertEqual(chunks[0]["text"], text)
        self.assertIsNone(chunks[0]["page"])

    def test_long_item_split_on_section_headings(self):
        para = "Kaupunginhallitus hyväksyy hankkeen ja sen kustannukset ovat noin viisi miljoonaa euroa. "
        text = ITEM_TEXT.format(proposal=para * 40, reasons=(para * 20 + "\n") * 8, history1=para * 100, history2=para * 100)
        chunks = read.split_item(text, "Koulun hankesuunnitelma")
        titles = [c["section_title"] for c in chunks]
        self.assertTrue(all(len(c["text"]) <= read.MAX_CHARS for c in chunks))
        self.assertEqual(titles[0], "Koulun hankesuunnitelma")                    # header + Päätösehdotus
        self.assertTrue(any(t.startswith("Koulun hankesuunnitelma / Esittelijän perustelut") for t in titles))
        self.assertIn("Koulun hankesuunnitelma / Päätöshistoria", titles)        # heading + first earlier handling
        self.assertTrue(any("rakennusten ja yleisten alueiden jaosto 29.10.2026 § 120" in t for t in titles))
        # "Päätös" inside the history does not start a new section; nothing is lost.
        self.assertFalse(any(t.endswith("/ Päätös") for t in titles))
        joined = "\n".join(c["text"] for c in chunks)
        for line in ("Diaarinumero HEL 2026-006394", "Rahoitus", "Jukka-Pekka Ujula, Kansliapäällikkö"):
            self.assertIn(line, joined)
        self.assertEqual([c["seq"] for c in chunks], list(range(len(chunks))))

    def test_tables_hook_used_for_budget_books(self):
        fake = [{"section_title": "Investointiohjelma / Rakennukset", "text": "Koulu X | 2027 | 1 000", "page": 12}]
        with patch("genesis.tables.split_investment_tables", return_value=fake, create=True):
            chunks = read.chunk_document("[page 12]\nKoulu X | 2027 | 1 000", "investment_programme", "Talousarvio")
        self.assertEqual([(c["section_title"], c["page"]) for c in chunks], [("Investointiohjelma / Rakennukset", 12)])
        with patch("genesis.tables.split_investment_tables", return_value=[], create=True):
            chunks = read.chunk_document("[page 3]\n" + "Investointikohde | 2027 | 1 500 000\n" * 5, "budget", "Talousarvio")
        self.assertEqual(chunks[0]["page"], 3)                                     # fallback: generic split


class PreExtractedRunTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def add(self, url, text, doc_type="decision", item_title=None, rule=None):
        return self.conn.execute(
            "INSERT INTO raw_documents(url, content_hash, doc_type, title, org, retrieved_at, content_type, text,"
            " item_title, rule_result) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (url, url, doc_type, item_title, "City of Helsinki", db.now(), "text/html", text, item_title, rule)).lastrowid

    def test_text_used_without_file_and_rule_dropped_skipped(self):
        kept = self.add("https://paatokset.hel.fi/fi/asia/a", ITEM_TEXT.format(
            proposal="Esitetään hyväksyttäväksi hankesuunnitelma.", reasons="Kustannukset 5 milj. euroa.",
            history1="Puollettiin.", history2="Esitettiin."), item_title="Koulun perusparannuksen hankesuunnitelma",
            rule='{"keep": true, "reason": "keep:project_term", "project": true}')
        dropped = self.add("https://paatokset.hel.fi/fi/asia/b", "Kokouksen laillisuus\nPäätös\nTodettiin laillinen.",
                           item_title="Kokouksen laillisuus", rule='{"keep": false, "reason": "drop:meeting_formality"}')
        pdf = self.add("https://ahjojulkaisu.hel.fi/x.pdf", "[page 1]\nHankesuunnitelma\n[page 2]\nKustannusarvio 5 milj. euroa",
                       doc_type="attachment")
        stats = read.run(self.conn)
        self.assertEqual((stats["documents"], stats["skipped_by_rule"], stats["pre_extracted"], stats["errors"]),
                         (3, 1, 2, []))
        count = lambda d: self.conn.execute("SELECT COUNT(*) FROM document_chunks WHERE document_id=?", (d,)).fetchone()[0]
        self.assertEqual((count(kept), count(dropped)), (1, 0))
        self.assertGreaterEqual(count(pdf), 1)
        page = self.conn.execute("SELECT page FROM document_chunks WHERE document_id=? ORDER BY seq", (pdf,)).fetchone()[0]
        self.assertEqual(page, 1)
        rows = self.conn.execute("SELECT read_at, read_error, text FROM raw_documents").fetchall()
        self.assertTrue(all(r["read_at"] and r["read_error"] is None and r["text"] for r in rows))


if __name__ == "__main__":
    unittest.main()
