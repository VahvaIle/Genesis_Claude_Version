"""Tests for genesis.tables on trimmed text fixtures extracted (pypdf layout mode) from the
City of Helsinki budget book 2027 and the 2025-2034 building programme attachment."""
import re
import unittest
from pathlib import Path

from genesis import tables

FIX = Path(__file__).parent / "fixtures" / "finance"


def load(name):
    return (FIX / name).read_text(encoding="utf-8")


def by_name(rows):
    return {r["name"]: r for r in rows}


class ProgrammeRowTests(unittest.TestCase):
    def test_building_programme_rows_with_units_and_years(self):
        rows = by_name(tables.parse_programme_rows(load("ta2027_liite4_p329.txt")))
        r = rows["Itäkeskuksen peruskoulu"]
        self.assertEqual(r["total_cost_eur"], 41_900_000)                     # 41,90 milj. €
        self.assertEqual(r["years"][2026], 1_080_000)
        self.assertEqual(r["years"][2027], 4_870_000)
        self.assertEqual(r["years"][2029], 16_460_000)
        self.assertEqual(r["years"][2035], 0)
        self.assertEqual((r["start_year"], r["end_year"]), (2027, 2029))      # "2027-" / "2029"
        self.assertEqual(r["location"], "Jäätanssipolku 1")
        self.assertEqual(r["unit"], "milj. €")
        self.assertEqual(r["page"], 329)
        self.assertFalse(r["uncertain"])
        self.assertIn("Talonrakennushankkeiden rakentamisohjelma", r["section"])

    def test_wrapped_names_are_joined(self):
        rows = by_name(tables.parse_programme_rows(load("ta2027_liite4_p329.txt")))
        self.assertIn("Hertsikan ala-aste ja Päiväkoti Siilitie", rows)        # continuation carries "2030"
        self.assertIn("Hernesaaren koulu ja päiväkoti", rows)                  # lower-case continuation
        self.assertIn("KOONTIHANKE Koulujen pihojen viherryttäminen, ilmastomuutokseen sopeutuminen", rows)
        self.assertEqual(rows["Kruunuvuorenrannan palvelukortteli"]["total_cost_eur"], 70_830_000)
        self.assertEqual(len(rows), 13)

    def test_rows_whose_numbers_sit_below_an_open_timing_line(self):
        rows = by_name(tables.parse_programme_rows(load("ta2027_liite4_p332.txt")))
        r = rows["Koskelan seniorikeskus, Päiväkoti Koskela ja Daghemmet Fenix"]
        self.assertEqual(r["total_cost_eur"], 17_300_000)
        self.assertEqual((r["start_year"], r["end_year"]), (2028, 2030))
        self.assertIn("Maunulan ala-aste (ala-asteen koulu, nuorisotalo, Månsas lågstadieskola)", rows)
        # "20364" = 2036 + footnote 4
        self.assertEqual(rows["Haagan peruskoulu, Päiväkoti Haagan eskarit, Hoplaxskolan väistö (Haga enheten)"]
                         ["end_year"], 2036)

    def test_subtotals_and_group_rows_are_not_projects(self):
        names = [r["name"] for r in tables.parse_programme_rows(load("ta2027_liite4_p329.txt"))]
        self.assertFalse([n for n in names if re.match(r"\d \d\d", n)], names)
        self.assertNotIn("Uudis- ja lisärakennushankkeet, lautakunnan käytettäväksi", " | ".join(names))
        everything = tables.parse_programme_rows(load("ta2027_liite4_p329.txt"), include_aggregates=True)
        self.assertTrue(any(r["aggregate"] and r["name"].startswith("8 02 01") for r in everything))

    def test_aggregate_investment_programme_appendix_gives_no_projects(self):
        self.assertEqual(tables.parse_programme_rows(load("ta2027_liite3_p323.txt")), [])
        self.assertEqual(tables.parse_programme_rows(load("ta2027_narrative_p233.txt")), [])

    def test_street_programme_three_year_table(self):
        rows = by_name(tables.parse_programme_rows(load("ta2027_liite6_p343.txt")))
        r = rows["Vattuniemen keskus"]
        self.assertEqual(r["total_cost_eur"], 9_000_000)
        self.assertEqual(r["years"], {2027: 2_000_000, 2028: 1_400_000, 2029: 2_600_000})
        self.assertEqual((r["start_year"], r["end_year"]), (2025, 2030))
        self.assertEqual(r["group"], "Eteläinen suurpiiri")
        self.assertNotIn("Eteläinen suurpiiri", rows)

    def test_hkl_table_drops_subsidy_and_sum_rows(self):
        rows = tables.parse_programme_rows(load("ta2027_liite11_p375.txt"))
        names = [r["name"] for r in rows]
        r = by_name(rows)["M400 metrojunahankinta"]
        self.assertEqual(r["total_cost_eur"], 249_100_000)
        self.assertEqual(r["years"][2027], 8_000_000)
        self.assertEqual(r["actuals"].get(2026), 5_900_000)                  # "Ennuste 2026" column
        self.assertEqual(r["period_total_eur"], 230_800_000)                 # "Investointikustannukset 2026-2035"
        self.assertFalse([n for n in names if "MAL" in n or "YHTEENSÄ" in n or "jälkeen" in n], names)
        self.assertTrue(all(v >= 0 for r in rows for v in r["years"].values()))

    def test_rent_table(self):
        r = by_name(tables.parse_programme_rows(load("ta2027_liite10_p371.txt")))["Pohjois-Pasilan koulu ja päiväkoti"]
        self.assertEqual(r["annual_rent_eur"], 1_849_000)
        self.assertIsNone(r["total_cost_eur"])
        self.assertEqual((r["start_year"], r["end_year"]), (2027, 2047))

    def test_drifting_layout_keeps_names_and_totals_but_not_guessed_years(self):
        rows = by_name(tables.parse_programme_rows(load("rakennusohjelma_drift.txt")))
        r = rows["Malmin hautausmaa, vainajatilat"]
        self.assertEqual(r["total_cost_eur"], 12_200_000)
        self.assertEqual(r["location"], "Malmin kalmistotie")
        self.assertEqual(r["years"], {})                                     # 1 of 4 year cells: position unknown
        self.assertTrue(r["uncertain"])
        full = rows["Malmin sairaala"]                                       # all 4 year cells present
        self.assertEqual(full["total_cost_eur"], 380_000_000)
        self.assertEqual(full["years"], {2025: 1_320_000, 2026: 1_740_000, 2027: 6_300_000, 2028: 40_200_000})
        self.assertNotIn("Sosiaali- ja terveystoimen uudis- ja lisärakennushankkeet", rows)

    def test_unit_factor(self):
        self.assertEqual(tables.unit_factor("TA 2027 milj. €"), 1_000_000)
        self.assertEqual(tables.unit_factor("1 000 €"), 1_000)
        self.assertEqual(tables.unit_factor("Arvioitu pääomavuokra € / vuosi"), 1)
        self.assertIsNone(tables.unit_factor("Laajuus brm2"))


class ChunkTests(unittest.TestCase):
    def assert_never_orphaned(self, chunks, header_word="Kohde"):
        for c in chunks:
            body = c["text"]
            rows = [l for l in body.split("\n") if re.search(r"\d,\d\d?\s*$|\d,\d\d?\s{2,}", l)]
            if rows:
                self.assertIn(header_word, body, body[:300])
                self.assertRegex(body, r"milj\. ?€")

    def test_split_table_repeats_header_and_units(self):
        chunks = tables.split_investment_tables(load("ta2027_liite4_p332.txt"), max_chars=2500)
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(len(c["text"]) <= 2500 for c in chunks))
        self.assert_never_orphaned(chunks)
        for c in chunks[1:]:
            first = c["text"].lstrip("\n").split("\n")
            self.assertTrue(any("Kohde" in l for l in first[:4]), first[:4])
            self.assertEqual(c["page"], 332)
            self.assertIn("Talonrakennushankkeiden", c["section_title"])

    def test_rows_are_not_cut(self):
        text = load("ta2027_liite4_p332.txt")
        chunks = tables.split_investment_tables(text, max_chars=2500)
        joined = "\n".join(c["text"] for c in chunks)
        # a multi-line row stays inside one chunk
        hit = [c for c in chunks if "Koskelan seniorikeskus," in c["text"]]
        self.assertEqual(len(hit), 1)
        self.assertIn("Daghemmet Fenix", hit[0]["text"])
        self.assertIn("Hospitaalinkulku 7", hit[0]["text"])
        # no non-space text is lost (only whitespace columns are narrowed)
        squash = lambda s: re.sub(r"\s+", "", re.sub(r"\[page \d+\]", "", s))
        self.assertIn(squash("Koskelan seniorikeskus,"), squash(joined))
        self.assertLessEqual(len(squash(text)), len(squash(joined)))

    def test_default_size_and_whitespace_compression(self):
        text = load("ta2027_liite4_p329.txt")
        chunks = tables.split_investment_tables(text)
        self.assertTrue(all(len(c["text"]) <= 10_000 for c in chunks))
        self.assertLess(sum(len(c["text"]) for c in chunks), len(text))

    def test_narrative_text_is_kept(self):
        chunks = tables.split_investment_tables(load("ta2027_narrative_p233.txt"))
        self.assertTrue(chunks)
        self.assertTrue(any("82 Talonrakennusinvestoinnit" in c["section_title"] for c in chunks))
        self.assertTrue(all(c["page"] == 233 for c in chunks))


if __name__ == "__main__":
    unittest.main()
