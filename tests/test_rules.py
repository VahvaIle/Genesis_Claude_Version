import unittest

from genesis import rules

# Real titles from paatokset.hel.fi (Kaupunginhallitus / Kasvatus- ja koulutuslautakunta, 2026).
KEEP = [
    ("V 16.12.2026, Sophie Mannerheimin pääkoulun perusparannuksen ja laajennuksen hankesuunnitelma (Lääkärinkatu 6, Laakso)", "project_term"),
    ("Kasvatuksen ja koulutuksen toimialan lisä- ja väistötilojen vuokrasopimuksen muuttaminen (Siilitie 16, Länsi-Herttoniemi ja Orkotie 7, Jakomäki)", "project_term"),
    ("V 16.12.2026, Lahdenväylän ja Ilmasillan eritasoliittymän toteutussopimus", "project_term"),
    ("Helsingin kaupungin sisätautien poliklinikan yleissisätautien ja gastroenterologisen erikoissairaanhoidon siirtäminen liikkeenluovutuksella HUS-yhtymälle", "project_term"),
    ("Kankarepuiston peruskoulun ja päiväkodin väliaikaisten lisätilojen tarveselvitys", "project_term"),
    ("Hankintapäätöksen oikaisuvaatimus, oppilashuollon tietojärjestelmä", "project_term"),   # appeal about a procurement: keep
    ("V 2.12.2026, Valtuutettu Sami Muttilaisen aloite Käpylinnan kunnostamisesta", "initiative"),
    ("Valtuutettu Suvi Pulkkisen toivomusponsi satamatunnelihankkeen liiketaloudellisen kannattavuuden arvioinnista", "project_term"),
    ("Valtuutettu Silvia Modigin toivomusponsi Helsingin Satama Oy:ltä saamatta jäävien tulojen selvittämisestä", "initiative"),
    ("V 16.12.2026, Malmin Kirkonkyläntie 10:n ja 12:n asemakaavan muutos (nro 12998) (sis. liikennesuunnitelman)", "soft_term"),
    ("Kauniimpi Helsinki -ohjelma 2026-2029", "soft_term"),
    ("Viran perustaminen rakentamispalveluliikelaitokseen 1.1.2027 lukien", "keep"),          # new posts can hint at new units
    ("Opetussuunnitelman muuttaminen", "soft_term"),
    ("Jokin täysin uusi asia", "default"),
]

DROP = [
    ("Kokouksen laillisuuden ja päätösvaltaisuuden toteaminen sekä pöytäkirjan tarkastajien valinta", "meeting_formality"),
    ("V 2.12.2026, Kasvatus- ja koulutuslautakunnan suomenkielisen jaoston jäsenen ja varajäsenen valinta", "election_appointment"),
    ("Eron myöntäminen luottamustoimesta ja täydentävä vaali", "election_appointment"),
    ("Yhtiökokousedustajan nimeäminen", "election_appointment"),
    ("Oikaisuvaatimus opetuspäällikön päätöksestä koskien oppilaaksiottoa", "appeal"),
    ("Helsingin hallinto-oikeuden päätös kunnallisvalituksesta", "appeal"),
    ("Kaupunginvaltuuston 18.11.2026 tekemien päätösten täytäntöönpano", "decision_monitoring"),
    ("Kaupungin viranomaisten päätösten seuraaminen", "decision_monitoring"),
    ("Vahingonkorvausvaatimus", "damages"),
    ("Toiminta-avustukset nuorisojärjestöille vuodelle 2027", "association_grant"),
    ("Lausunto ympäristöministeriölle luonnoksesta valtioneuvoston päätökseksi valtakunnallisten alueidenkäyttötavoitteiden muuttamisesta", "statement_to_others"),
    ("Kaupunginvaltuuston kokouksessa 18.11.2026 jätettyihin aloitteisiin vastaaminen", "initiative_routing"),
]


class KeepItemTests(unittest.TestCase):
    def test_kept_titles(self):
        for title, why in KEEP:
            with self.subTest(title=title):
                keep, reason = rules.keep_item(title)
                self.assertTrue(keep, reason)
                self.assertTrue(reason.startswith("keep:"), reason)
                self.assertIn(why, reason)

    def test_dropped_titles(self):
        for title, why in DROP:
            with self.subTest(title=title):
                keep, reason = rules.keep_item(title)
                self.assertFalse(keep, reason)
                self.assertTrue(reason.startswith(f"drop:{why}"), reason)

    def test_statement_rescued_by_text_about_own_project(self):
        title = "Lausunto kaupunginhallitukselle Malmin koulun asiasta"
        self.assertFalse(rules.keep_item(title, "Lautakunta antaa lausunnon.")[0])
        keep, reason = rules.keep_item(title, "Lautakunta puoltaa 5.10.2026 päivättyä hankesuunnitelmaa.")
        self.assertTrue(keep)
        self.assertIn("statement_about_project", reason)

    def test_classify_marks_project_items(self):
        r = rules.classify("Koulun perusparannuksen hankesuunnitelma")
        self.assertEqual((r["keep"], r["project_hint"]), (True, True))
        r = rules.classify("Kauniimpi Helsinki -ohjelma 2026-2029")
        self.assertEqual((r["keep"], r["project_hint"]), (True, False))
        r = rules.classify("Kokouksen laillisuuden ja päätösvaltaisuuden toteaminen")
        self.assertEqual((r["keep"], r["project_hint"]), (False, False))
        self.assertEqual(rules.classify(None)["keep"], True)       # no title: keep (recall)

    def test_referral_prefix_ignored(self):
        self.assertEqual(rules.keep_item("V 2.12.2026, Varajäsenen valinta")[0], False)
        self.assertEqual(rules.keep_item("V 2.12.2026, Varajäsenen valinta")[1],
                         rules.keep_item("Varajäsenen valinta")[1])


class AttachmentTests(unittest.TestCase):
    def test_wanted(self):
        for label in ["1. Hankesuunnitelma Kankarepuiston lisätilat_korjattu 13.10.2026",
                      "2. Tarveselvitys Malmin päiväkoti", "Investointiohjelma 2027-2036",
                      "4. Kasvatus- ja koulutuslautakunnan lausunto 5.5.2026 § 162_Kankarepuisto pk ja lpk hankesuunnitelma",
                      "3. Katusuunnitelmakartta nro 31234", "Liite 2 Kustannusarvio"]:
            with self.subTest(label=label):
                self.assertTrue(rules.attachment_wanted(label)[0], rules.attachment_wanted(label))

    def test_skipped(self):
        for label in ["Lataa tulostusversio (pdf)", "3. Vuokrasopimus (salassa pidettävä)", "Sijaintikartta",
                      "2. Valokuvia kohteesta", "Muistutukset ja vastineet", "Liite 1", ""]:
            with self.subTest(label=label):
                self.assertFalse(rules.attachment_wanted(label)[0], rules.attachment_wanted(label))


if __name__ == "__main__":
    unittest.main()
