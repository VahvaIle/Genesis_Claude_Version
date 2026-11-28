"""Step 1 — Collect: generic queue-driven collector over source adapters. No AI.

Sources are configured in `config/sources/*.json` (an object or a list of objects), each
naming an adapter from `genesis.adapters.REGISTRY` (module `genesis/adapters/<adapter>.py`
is imported on demand). One run:

  1. instantiate the enabled adapters and INSERT OR IGNORE their seeds into `crawl_queue`;
  2. re-queue rows whose `refresh_after` has passed (open archives, agendas) and failed
     rows with attempts < MAX_ATTEMPTS;
  3. repeatedly pop the next pending row (priority, then discovery order), fetch it with
     the adapter's host allowlist, call `adapter.handle`, store its Documents and insert the
     QueueItems it discovered -- until `limit` rows are fetched, the queue is empty or the
     time budget is spent. New discoveries are processed in the same run by priority.
     With GENESIS_FETCH_WORKERS=N the top N pending rows are fetched concurrently (network
     only); handling and all database writes stay on the main thread, in priority order.

Storage: one `raw_documents` row per distinct content hash. The hash is sha256 of the raw
bytes, except for HTML documents whose text the adapter extracted: the portal embeds random
element ids in every render, so for those the hash is sha256(url + clean text) and an
unchanged page is recognised as a duplicate. Adapter text goes to `raw_documents.text` and
is the source of truth for quote validation. Raw bytes are written to `raw_dir` only when
the source has `keep_raw: true` or the adapter supplied no text (step 2 must parse/OCR them).
Item documents (those with an `item_title`) get `rule_result` from `genesis.rules.classify`.

Queue bookkeeping: done rows get `refresh_after` (from the adapter's `refresh_after_days`
on the QueueItem, or overridden by `HandleResult.refresh_after_days` set by the adapter:
0 = never again). Failures increment `attempts`; after MAX_ATTEMPTS (or an HTTP 404/410)
the row stays `error` for good.
"""
import datetime as dt
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from genesis import db, fetch, rules
from genesis.adapters import REGISTRY, load_all
from genesis.adapters.base import Fetched

MAX_ATTEMPTS = 3
COMMIT_EVERY = 20
MAX_ERRORS_LISTED = 50
REFRESH_KEY = "_refresh_days"     # meta key that remembers a QueueItem's refresh interval


# --- configuration -------------------------------------------------------------------

def load_configs(sources_dir="config/sources"):
    """All enabled source configs (dicts with at least "adapter"), with "_file" set."""
    out = []
    for path in sorted(Path(sources_dir).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for cfg in data if isinstance(data, list) else [data]:
            if isinstance(cfg, dict) and cfg.get("adapter") and cfg.get("enabled", True):
                out.append({**cfg, "_file": path.name})
    return out


def make_adapter(cfg):
    name = cfg["adapter"]
    if name not in REGISTRY:
        load_all()                    # imports every module in genesis/adapters (self-registering)
    if name not in REGISTRY:
        raise KeyError(f"unknown adapter {name!r} in {cfg.get('_file', 'config')}")
    return REGISTRY[name](cfg)


def ensure_source(conn, adapter):
    cfg = adapter.config
    url = cfg.get("source_url") or (adapter.source_url() if hasattr(adapter, "source_url") else None) \
        or f"config:{cfg.get('_file', 'inline')}#{adapter.name}"
    org = cfg.get("org") or adapter.org
    conn.execute("INSERT OR IGNORE INTO sources(org, url, adapter_type) VALUES (?,?,?)", (org, url, adapter.name))
    return conn.execute("SELECT id FROM sources WHERE url=?", (url,)).fetchone()["id"]


# --- queue helpers -------------------------------------------------------------------

def _later(days):
    if not days:
        return None
    t = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=float(days))
    return t.isoformat(timespec="seconds")


def enqueue(conn, adapter, items, parent_url=None):
    """INSERT OR IGNORE QueueItems; returns how many were new."""
    new = 0
    for q in items:
        meta = dict(q.meta or {})
        if q.refresh_after_days:
            meta[REFRESH_KEY] = q.refresh_after_days
        cur = conn.execute(
            "INSERT OR IGNORE INTO crawl_queue(url, org, adapter, kind, parent_url, meta, priority, discovered_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (q.url, adapter.config.get("org") or adapter.org, adapter.name, q.kind, parent_url,
             json.dumps(meta, ensure_ascii=False), q.priority, db.now()))
        new += cur.rowcount
    return new


def requeue(conn, adapters):
    """Refresh-due rows and retryable failures go back to pending. Returns counts."""
    names = list(adapters)
    marks = ",".join("?" * len(names))
    now = db.now()
    refreshed = conn.execute(
        f"UPDATE crawl_queue SET status='pending' WHERE status='done' AND refresh_after IS NOT NULL"
        f" AND refresh_after <= ? AND adapter IN ({marks})", (now, *names)).rowcount
    retried = conn.execute(
        f"UPDATE crawl_queue SET status='pending' WHERE status='error' AND attempts < ? AND adapter IN ({marks})",
        (MAX_ATTEMPTS, *names)).rowcount
    return refreshed, retried


def backlog(conn):
    """Queue counts: {"pending": {kind: n}, "done": {...}, "error": {...}, "total_pending": n}."""
    out = {"pending": {}, "done": {}, "error": {}, "skipped": {}}
    for r in conn.execute("SELECT status, kind, COUNT(*) n FROM crawl_queue GROUP BY status, kind"):
        out.setdefault(r["status"], {})[r["kind"]] = r["n"]
    out["total_pending"] = sum(out["pending"].values())
    return out


def _next_rows(conn, names, k=1):
    marks = ",".join("?" * len(names))
    return conn.execute(
        f"SELECT rowid AS rid, * FROM crawl_queue WHERE status='pending' AND adapter IN ({marks})"
        " ORDER BY priority, discovered_at, rowid LIMIT ?", (*names, max(1, k))).fetchall()


def _next_row(conn, names):
    rows = _next_rows(conn, names, 1)
    return rows[0] if rows else None


def fetch_workers():
    """Concurrent fetches per batch: GENESIS_FETCH_WORKERS (1-8, default 1 = sequential)."""
    try:
        return max(1, min(8, int(os.getenv("GENESIS_FETCH_WORKERS", "1") or 1)))
    except ValueError:
        return 1


# --- storage ---------------------------------------------------------------------------

def content_hash(doc):
    if doc.text is not None and not doc.raw.startswith(b"%PDF"):
        return hashlib.sha256((doc.url + "\n" + doc.text).encode("utf-8")).hexdigest()
    return hashlib.sha256(doc.raw).hexdigest()


def store_document(conn, doc, source_id, raw_dir, keep_raw):
    """Insert a Document; returns (id, is_new)."""
    digest = content_hash(doc)
    row = conn.execute("SELECT id FROM raw_documents WHERE content_hash=?", (digest,)).fetchone()
    if row:
        return row["id"], False
    path = None
    if keep_raw or doc.text is None:
        ext = "pdf" if doc.raw.startswith(b"%PDF") else "html"
        p = Path(raw_dir) / digest[:2] / f"{digest}.{ext}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(doc.raw)
        path = p.as_posix()
    parent_id = None
    if doc.attachment_of_url:
        r = conn.execute("SELECT id FROM raw_documents WHERE url=? ORDER BY id DESC LIMIT 1",
                         (doc.attachment_of_url,)).fetchone()
        parent_id = r["id"] if r else None
    rule = json.dumps(rules.classify(doc.item_title, doc.text or ""), ensure_ascii=False) if doc.item_title else None
    cur = conn.execute(
        """INSERT INTO raw_documents(source_id, url, content_hash, doc_type, title, org, department, published_at,
           retrieved_at, content_type, file_path, text, case_id, meeting_date, body, item_title, case_history,
           attachment_of, rule_result) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (source_id, doc.url, digest, doc.doc_type, doc.title, doc.org, doc.department, doc.published_at,
         db.now(), doc.content_type, path, doc.text, doc.case_id, doc.meeting_date, doc.body, doc.item_title,
         json.dumps(doc.case_history, ensure_ascii=False) if doc.case_history else None, parent_id, rule))
    return cur.lastrowid, True


def _permanent(exc):
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status in (404, 410) or "allowlist" in str(exc)


# --- run ---------------------------------------------------------------------------------

def reprioritise(conn, adapters):
    """Recompute the priority of pending rows using the adapter's current `prio(kind, when)`.

    Keeps a saved queue consistent when the priority scheme changes (e.g. rows queued with
    older fixed priorities). Only adapters that define `prio` take part. Returns rows changed.
    """
    changed = 0
    for name, a in adapters.items():
        if not hasattr(a, "prio"):
            continue
        rows = conn.execute("SELECT url, kind, meta, priority FROM crawl_queue"
                            " WHERE adapter=? AND status='pending'", (name,)).fetchall()
        for r in rows:
            meta = json.loads(r["meta"] or "{}")
            kind = "history" if meta.get("from_history") else r["kind"]
            if kind not in getattr(a, "KIND_RANK", {}):
                continue
            new = a.prio(kind, meta.get("meeting_date") or meta.get("year"))
            if new != r["priority"]:
                conn.execute("UPDATE crawl_queue SET priority=? WHERE url=?", (new, r["url"]))
                changed += 1
    return changed


def run(conn, limit=300, get=None, sources_dir="config/sources", raw_dir=Path("data/raw"),
        time_budget_s=None, configs=None, keep_raw=None, fetch_workers_n=None):
    """Drain up to `limit` queue rows. `get(hosts, url) -> (final_url, content_type, raw)`
    defaults to genesis.fetch.get. `configs` (list of dicts) overrides `sources_dir`;
    `keep_raw` overrides the per-source flag."""
    get = get or fetch.get
    started = time.monotonic()
    configs = load_configs(sources_dir) if configs is None else configs
    load_all()
    adapters, source_ids, config_errors = {}, {}, []
    for cfg in configs:
        try:
            a = make_adapter(cfg)
        except Exception as exc:          # one broken config must not stop the other sources
            config_errors.append({"config": cfg.get("_file") or cfg.get("adapter"), "error": f"{type(exc).__name__}: {exc}"})
            continue
        adapters[a.name] = a
        source_ids[a.name] = ensure_source(conn, a)
    stats = {"fetched": 0, "by_kind": {}, "new_documents": 0, "duplicates": 0, "documents_by_type": {},
             "enqueued": 0, "seeded": 0, "refreshed": 0, "retried": 0, "errors": [], "error_count": 0,
             "parse_failures": 0, "gave_up": 0, "rule_kept": 0, "rule_dropped": 0, "adapters": list(adapters)}
    if config_errors:
        stats["config_errors"] = config_errors
    if not adapters:
        stats["note"] = f"no enabled source configs in {sources_dir}"
        stats["backlog"] = backlog(conn)
        return stats
    for a in adapters.values():
        stats["seeded"] += enqueue(conn, a, a.seeds())
    stats["refreshed"], stats["retried"] = requeue(conn, adapters)
    stats["reprioritised"] = reprioritise(conn, adapters)
    conn.commit()

    names = list(adapters)
    workers = fetch_workers() if fetch_workers_n is None else max(1, int(fetch_workers_n))
    stats["fetch_workers"] = workers

    def fetch_one(row):
        """Network only (may run in a worker thread): ((final, ctype, raw), None) or (None, exc)."""
        try:
            hosts = adapters[row["adapter"]].hosts
            if not fetch.permitted(hosts, row["url"]):
                raise ValueError("outside official source allowlist")
            return get(hosts, row["url"]), None
        except Exception as exc:
            return None, exc

    # The top `workers` pending rows are fetched concurrently; handling and every database
    # write stay on this thread, in priority order. workers=1 is the plain sequential loop.
    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    since_commit = 0
    try:
        while stats["fetched"] < limit:
            if time_budget_s is not None and time.monotonic() - started > time_budget_s:
                stats["note"] = "time budget reached"
                break
            rows = _next_rows(conn, names, min(workers, limit - stats["fetched"]))
            if not rows:
                break
            results = list(pool.map(fetch_one, rows)) if pool else [fetch_one(rows[0])]
            for row, (got, err) in zip(rows, results):
                if _process(conn, stats, adapters[row["adapter"]], source_ids, row, got, err, raw_dir, keep_raw):
                    since_commit += 1
                if since_commit >= COMMIT_EVERY:
                    conn.commit()
                    since_commit = 0
    finally:
        if pool:
            pool.shutdown(wait=True)
    conn.commit()
    elapsed = time.monotonic() - started
    stats["elapsed_s"] = round(elapsed, 1)
    stats["docs_per_second"] = round(stats["new_documents"] / elapsed, 3) if elapsed > 0 else None
    stats["fetches_per_second"] = round(stats["fetched"] / elapsed, 3) if elapsed > 0 else None
    stats["backlog"] = backlog(conn)
    stats["queue_pending"] = stats["backlog"]["pending"]
    return stats


def _process(conn, stats, adapter, source_ids, row, got, err, raw_dir, keep_raw):
    """Handle one fetched queue row on the main thread. True when the row is done."""
    item = dict(row)
    item.pop("rid", None)
    item["meta"] = json.loads(row["meta"] or "{}")
    refresh_days = item["meta"].pop(REFRESH_KEY, None)
    stats["fetched"] += 1
    stats["by_kind"][row["kind"]] = stats["by_kind"].get(row["kind"], 0) + 1
    if err is not None:
        _fail(conn, stats, row, err, give_up=_permanent(err))
        return False
    final, ctype, raw = got
    try:
        result = adapter.handle(item, Fetched(final, ctype or "", raw))
    except Exception as exc:
        stats["parse_failures"] += 1
        _fail(conn, stats, row, exc, give_up=row["attempts"] + 1 >= MAX_ATTEMPTS, prefix="parse: ")
        return False
    keep_raw_src = adapter.config.get("keep_raw", False) if keep_raw is None else keep_raw
    try:
        for doc in result.documents:
            _, is_new = store_document(conn, doc, source_ids[adapter.name], raw_dir, keep_raw_src)
            if is_new:
                stats["new_documents"] += 1
                stats["documents_by_type"][doc.doc_type] = stats["documents_by_type"].get(doc.doc_type, 0) + 1
                if doc.item_title:
                    kept = rules.keep_item(doc.item_title, doc.text or "")[0]
                    stats["rule_kept" if kept else "rule_dropped"] += 1
            else:
                stats["duplicates"] += 1
    except OSError as exc:
        _fail(conn, stats, row, exc, give_up=False, prefix="store: ")
        return False
    stats["enqueued"] += enqueue(conn, adapter, result.enqueue, parent_url=final)
    override = getattr(result, "refresh_after_days", None)
    days = refresh_days if override is None else override
    conn.execute("UPDATE crawl_queue SET status='done', fetched_at=?, refresh_after=?, last_error=NULL"
                 " WHERE url=?", (db.now(), _later(days), row["url"]))
    return True


def _fail(conn, stats, row, exc, give_up, prefix=""):
    attempts = row["attempts"] + 1
    msg = f"{prefix}{type(exc).__name__}: {exc}"[:500] if prefix else (str(exc) or type(exc).__name__)[:500]
    if give_up:
        attempts = max(attempts, MAX_ATTEMPTS)
    if attempts >= MAX_ATTEMPTS:
        stats["gave_up"] += 1
    conn.execute("UPDATE crawl_queue SET status='error', attempts=?, last_error=?, fetched_at=? WHERE url=?",
                 (attempts, msg, db.now(), row["url"]))
    stats["error_count"] += 1
    if len(stats["errors"]) < MAX_ERRORS_LISTED:
        stats["errors"].append({"url": row["url"], "kind": row["kind"], "error": msg})
