"""Deterministic, representative pilot sample of the crawled corpus.

build_sample() picks documents (regression cases first, then finance docs,
expected-nothing items, money-spending bodies) plus pending queue items with
missing bodies. copy_sample() copies the chosen rows into a fresh pilot DB.

CLI: python -m genesis.pilot_sample --cache data/cache.sqlite --out runs/pilot_sample.json --n 200
"""
import argparse
import json
import random
import sqlite3
from collections import Counter
from pathlib import Path

DEFAULT_PATH = "runs/pilot_sample.json"

REGRESSION_URL_PARTS = [
    "bcb3038b-f932-4e65-bc72-ebac518e2d81", "hel-2026-004209/b0d70a42",
    "hel-2026-009154/4e20409b", "hel-2024-001285/a990ad50", "hel-2026-004222/6fa40889",
    "hel-2026-001842/6f4e045a", "hel-2025-002724/c088b571", "hel-2019-001658/17bae8a5",
]
MONEY_BODIES = ["Kaupunginvaltuusto", "Kaupunginhallitus", "Kaupunkiympäristölautakunta"]
MISSING_BODIES = ["Liikenneliikelaitoksen johtokunta", "Sosiaali-, terveys- ja pelastuslautakunta"]
FORMAL_WORDS = ("nimenhuuto", "pöytäkirjan tarkast", "laillisuus", "kyselytunti", "ilmoitusasiat")


def _cols(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _attachments_of(conn, ids):
    """Ids of raw_documents that are attachments of any of ids."""
    if not ids or "attachment_of" not in _cols(conn, "raw_documents"):
        return []
    out, ids = [], list(ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        out += [r[0] for r in conn.execute(
            f"SELECT id FROM raw_documents WHERE attachment_of IN ({','.join('?' * len(part))}) ORDER BY id", part)]
    return out


def _url(conn, rid):
    return conn.execute("SELECT url FROM raw_documents WHERE id=?", (rid,)).fetchone()[0]


def _is_nothing(row):
    try:
        if json.loads(row["rule_result"] or "{}").get("keep") is False:
            return True
    except (ValueError, TypeError, AttributeError):
        pass
    t = (row["item_title"] or row["title"] or "").lower()
    return any(w in t for w in FORMAL_WORDS)


def build_sample(conn, n_docs=200, seed=1):
    """Return the sample dict {version, seed, created_from, documents, queued_items}."""
    conn.row_factory = sqlite3.Row
    cols = set(_cols(conn, "raw_documents"))
    rng = random.Random(seed)
    sel = {}  # raw_documents.id -> (url, reason), insertion ordered

    # Budget books and investment programmes are out of the MVP scope; their huge tables also
    # overflow the extraction output (invalid JSON) and would eat the pilot's $1 cap.
    finance = {r["id"] for r in conn.execute(
        "SELECT id FROM raw_documents WHERE doc_type IN ('budget','investment_programme')")}

    def add(rid, url, reason):
        if rid not in sel and rid not in finance and len(sel) < n_docs:
            sel[rid] = (url, reason)

    # 1. regression documents, their case siblings and attachments
    reg = {}
    for part in REGRESSION_URL_PARTS:
        for r in conn.execute("SELECT id,url FROM raw_documents WHERE instr(url,?)>0", (part,)):
            reg[r["id"]] = r["url"]
    for rid in _attachments_of(conn, list(reg)):
        reg[rid] = _url(conn, rid)
    for rid in sorted(reg):
        add(rid, reg[rid], "regression")

    sel_cols = "id,url,title" + ",rule_result,item_title" * ("rule_result" in cols and "item_title" in cols)
    has_meta = {"rule_result", "item_title", "body", "meeting_date"} <= cols
    items = "attachment_of IS NULL AND doc_type IN ('decision','agenda')"
    order = "ORDER BY COALESCE(meeting_date,'') DESC, id"

    if has_meta:
        # 4. recent items of money-spending bodies, round robin, attachments follow their item
        per = {b: [r for r in conn.execute(
            f"SELECT {sel_cols} FROM raw_documents WHERE {items} AND body=? {order}", (b,))
            if r["id"] not in sel and not _is_nothing(r)] for b in MONEY_BODIES}
        while len(sel) < n_docs and any(per.values()):
            for b in MONEY_BODIES:
                if per[b] and len(sel) < n_docs:
                    r = per[b].pop(0)
                    add(r["id"], r["url"], "recent_money_body")
                    for aid in _attachments_of(conn, [r["id"]]):
                        add(aid, _url(conn, aid), "recent_money_body")

    documents = [{"url": u, "reason": why} for u, why in sel.values()]

    queued = []

    return {"version": 1, "seed": seed, "created_from": "data-main",
            "documents": documents, "queued_items": queued}


def save_sample(sample, path=DEFAULT_PATH):
    """Write the sample JSON."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(sample, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_sample(path=DEFAULT_PATH):
    """Load a sample JSON file."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def copy_sample(src_conn, dst_conn, sample):
    """Copy sampled raw_documents (+ their sources) into a fresh DB. Returns a stats dict.

    read_at is reset to NULL, attachment_of is mapped to the new ids; chunks/signals/projects
    are not copied."""
    src_conn.row_factory = sqlite3.Row
    dcols = set(_cols(dst_conn, "raw_documents"))
    urls = [d["url"] for d in sample["documents"]]
    rows = []
    for i in range(0, len(urls), 500):
        part = urls[i:i + 500]
        rows += src_conn.execute(
            f"SELECT * FROM raw_documents WHERE url IN ({','.join('?' * len(part))}) ORDER BY id", part).fetchall()
    smap = {}
    for sid in sorted({r["source_id"] for r in rows if r["source_id"] is not None}):
        s = src_conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        if s is None:
            continue
        dst_conn.execute("INSERT OR IGNORE INTO sources(org,url,adapter_type,active) VALUES(?,?,?,?)",
                         (s["org"], s["url"], s["adapter_type"], s["active"]))
        smap[sid] = dst_conn.execute("SELECT id FROM sources WHERE url=?", (s["url"],)).fetchone()[0]
    idmap, skipped = {}, 0
    for r in rows:
        keys = [k for k in r.keys() if k in dcols and k not in ("id", "attachment_of")]
        vals = [None if k == "read_at" else smap.get(r[k]) if k == "source_id" else r[k] for k in keys]
        cur = dst_conn.execute(
            f"INSERT OR IGNORE INTO raw_documents({','.join(keys)}) VALUES({','.join('?' * len(keys))})", vals)
        if cur.rowcount:
            idmap[r["id"]] = cur.lastrowid
        else:
            skipped += 1
    remapped = 0
    if "attachment_of" in dcols and "attachment_of" in (rows[0].keys() if rows else ()):
        for r in rows:
            old = r["attachment_of"]
            if old is not None and r["id"] in idmap and old in idmap:
                dst_conn.execute("UPDATE raw_documents SET attachment_of=? WHERE id=?",
                                 (idmap[old], idmap[r["id"]]))
                remapped += 1
    dst_conn.commit()
    return {"documents": len(idmap), "skipped": skipped, "sources": len(smap),
            "attachments_remapped": remapped, "not_found": len(urls) - len(rows)}


def sample_stats(conn, sample):
    """Counts by reason / doc_type / body for a sample."""
    out = {"reason": Counter(), "doc_type": Counter(), "body": Counter()}
    for d in sample["documents"]:
        out["reason"][d["reason"]] += 1
        r = conn.execute("SELECT doc_type, body FROM raw_documents WHERE url=?", (d["url"],)).fetchone()
        if r:
            out["doc_type"][r[0]] += 1
            out["body"][r[1]] += 1
    for q in sample["queued_items"]:
        out["reason"][q["reason"]] += 1
        out["body"][q["body"] + " (queued)"] += 1
    return {k: dict(v) for k, v in out.items()}


def main(argv=None):
    """CLI entry point."""
    ap = argparse.ArgumentParser(description="Build the pilot sample from a crawl cache DB.")
    ap.add_argument("--cache", default="data/cache.sqlite")
    ap.add_argument("--out", default=DEFAULT_PATH)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    conn = sqlite3.connect(f"file:{a.cache}?mode=ro", uri=True)
    sample = build_sample(conn, a.n, a.seed)
    save_sample(sample, a.out)
    print(json.dumps(sample_stats(conn, sample), ensure_ascii=False, indent=1))
    print(f"{len(sample['documents'])} documents, {len(sample['queued_items'])} queued -> {a.out}")


if __name__ == "__main__":
    main()
