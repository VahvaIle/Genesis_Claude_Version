import unittest

from genesis import db, pilot_sample


def add(conn, url, doc_type="decision", body="Kaupunginhallitus", date="2026-01-01", att=None, case=None, read=None):
    cur = conn.execute(
        "INSERT INTO raw_documents(url,content_hash,doc_type,org,retrieved_at,text,body,meeting_date,attachment_of,case_id,read_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (url, "h" + url, doc_type, "City of Helsinki", "2026-01-01", "text", body, date, att, case, read))
    return cur.lastrowid


def make():
    c = db.connect(":memory:")
    c.execute("INSERT INTO sources(org,url,adapter_type) VALUES('City of Helsinki','http://s','helsinki')")
    reg = add(c, "https://x/hel-2026-004209/b0d70a42", body="Other", date="2020-01-01", read="2026-01-02")
    add(c, "https://x/att-reg", doc_type="attachment", body="Other", att=reg)
    for i in range(10):
        p = add(c, f"https://x/item{i}", date=f"2026-02-{i + 1:02d}")
        add(c, f"https://x/item{i}/att", doc_type="attachment", att=p)
    return c


class PilotSampleTest(unittest.TestCase):
    def test_regression_first_and_cap(self):
        s = pilot_sample.build_sample(make(), n_docs=5)
        self.assertEqual(len(s["documents"]), 5)
        self.assertEqual([d["reason"] for d in s["documents"][:2]], ["regression"] * 2)
        self.assertIn("https://x/att-reg", [d["url"] for d in s["documents"]])
        self.assertEqual(s["queued_items"], [])

    def test_deterministic(self):
        c = make()
        self.assertEqual(pilot_sample.build_sample(c, 8, 3), pilot_sample.build_sample(c, 8, 3))

    def test_copy_maps_attachments_and_resets_read_at(self):
        src = make()
        s = pilot_sample.build_sample(src, 30)
        dst = db.connect(":memory:")
        st = pilot_sample.copy_sample(src, dst, s)
        self.assertEqual(st["documents"], len(s["documents"]))
        row = dst.execute("SELECT read_at FROM raw_documents WHERE url='https://x/hel-2026-004209/b0d70a42'").fetchone()
        self.assertIsNone(row[0])
        a = dst.execute("SELECT p.url FROM raw_documents a JOIN raw_documents p ON p.id=a.attachment_of "
                        "WHERE a.url='https://x/item3/att'").fetchone()
        self.assertEqual(a[0], "https://x/item3")


if __name__ == "__main__":
    unittest.main()
