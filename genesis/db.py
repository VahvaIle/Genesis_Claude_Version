"""SQLite storage for the signal pipeline (tables follow the workflow spec).

Every pipeline step marks the rows it has handled, so each step is idempotent
and can be re-run: a step only picks up rows whose marker column is NULL.
"""
import json
import sqlite3
from pathlib import Path

DEFAULT_DB = Path("data") / "genesis.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    org TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    adapter_type TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

-- Step 1 (collect) inserts; step 2 (read) sets read_at after chunking.
CREATE TABLE IF NOT EXISTS raw_documents (
    id INTEGER PRIMARY KEY,
    source_id INTEGER REFERENCES sources(id),
    url TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,     -- sha256 of raw bytes: never re-process
    doc_type TEXT,                         -- meeting_minutes | decision | agenda | budget | press_release | attachment | other
    title TEXT,
    org TEXT NOT NULL,                     -- e.g. "City of Helsinki"
    department TEXT,                       -- e.g. "Education Division", NULL if unknown
    published_at TEXT,                     -- ISO date if stated by the source, else NULL
    retrieved_at TEXT NOT NULL,            -- ISO datetime UTC
    content_type TEXT,
    file_path TEXT,                        -- raw bytes on disk (relative to repo), may be NULL
    text TEXT,                             -- extracted plain text (step 2 may fill it)
    read_at TEXT,
    read_error TEXT
);
CREATE INDEX IF NOT EXISTS raw_documents_url ON raw_documents(url);

-- Step 2 inserts (one row per agenda item / section); step 3 fills filter_*; step 4 sets extracted_at.
CREATE TABLE IF NOT EXISTS document_chunks (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES raw_documents(id),
    seq INTEGER NOT NULL,
    section_title TEXT,
    text TEXT NOT NULL,
    language TEXT,                         -- fi | sv | en | NULL
    page INTEGER,                          -- first page of the chunk for PDFs, else NULL
    keyword_hit INTEGER,                   -- 1/0 after keyword pre-check, NULL before
    filter_result TEXT,                    -- JSON {"relevant":bool,"category":..,"reason":..,"method":"keyword"|"llm"}
    filter_prompt_version TEXT,
    filtered_at TEXT,
    extracted_at TEXT,
    extract_error TEXT,
    UNIQUE(document_id, seq)
);

-- Step 4 inserts validated signals; step 5 sets merged_at.
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY,
    signal_id TEXT NOT NULL UNIQUE,        -- sig_YYYY_MM_DD_NNNN
    chunk_id INTEGER NOT NULL REFERENCES document_chunks(id),
    signal TEXT NOT NULL,                  -- JSON, see genesis/signals.py
    confidence REAL,
    earliest_date TEXT,                    -- ISO date for sorting (parsed from expected_timeline)
    prompt_version TEXT,
    created_at TEXT NOT NULL,
    merged_at TEXT
);

-- Step 5 creates/updates; step 6 fills relevance_score, sales_note, scored_at.
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    org TEXT NOT NULL,
    department TEXT,
    category TEXT,
    current_stage TEXT,
    earliest_date TEXT,
    timeline TEXT,                         -- JSON expected_timeline of the latest signal
    summary_en TEXT,
    services_needed TEXT,                  -- JSON list (union over signals)
    estimated_budget_eur REAL,
    contact_hint TEXT,
    embedding TEXT,                        -- JSON list of floats (or NULL); see genesis/merge.py
    relevance_score INTEGER,
    sales_note TEXT,
    sales_note_prompt_version TEXT,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','sent','in_progress','dismissed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    scored_at TEXT
);

CREATE TABLE IF NOT EXISTS project_signals (
    project_id INTEGER NOT NULL REFERENCES projects(id),
    signal_id INTEGER NOT NULL REFERENCES signals(id),
    PRIMARY KEY (project_id, signal_id)
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    user TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN ('useful','not_useful','wrong')),
    comment TEXT,
    created_at TEXT NOT NULL
);

-- Every LLM call is logged (spec: monitoring for cost tracking and prompt tuning).
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY,
    step TEXT NOT NULL,                    -- filter | extract | merge | sales_note
    model TEXT NOT NULL,
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    latency_ms INTEGER,
    ok INTEGER NOT NULL,
    error TEXT,
    ref TEXT,                              -- e.g. "chunk:123", "project:7"
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    ok INTEGER,
    stats TEXT                             -- JSON per-step counters
);

-- Small key/value store for adapter state (e.g. the Helsinki crawl frontier).
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Work queue for source adapters (backfill + incremental). One row per URL to fetch.
-- Adapters enqueue archive/meeting/item/attachment URLs; the collector drains the queue
-- by priority, so a multi-year backfill spreads over many bounded runs.
CREATE TABLE IF NOT EXISTS crawl_queue (
    url TEXT PRIMARY KEY,
    org TEXT NOT NULL,
    adapter TEXT NOT NULL,                 -- e.g. "helsinki_ahjo"
    kind TEXT NOT NULL,                    -- archive | meeting | item | attachment | finance | other
    parent_url TEXT,
    meta TEXT,                             -- JSON passed from parent (body, meeting date, case_id, label...)
    priority INTEGER NOT NULL DEFAULT 50,  -- lower = sooner
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done','error','skipped')),
    attempts INTEGER NOT NULL DEFAULT 0,
    discovered_at TEXT NOT NULL,
    fetched_at TEXT,
    refresh_after TEXT,                    -- ISO datetime: re-fetch pages that change (e.g. agendas, open archives)
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS crawl_queue_pending ON crawl_queue(status, priority, discovered_at);

-- Commercial opportunities inside a project, each with its own engagement window
-- (genesis/engagement.py). One row per (project, service, milestone). Recomputed daily:
-- the classification depends on today's date.
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    service_id TEXT NOT NULL,              -- config/services.json id
    milestone TEXT NOT NULL,               -- e.g. design_procurement, construction_procurement (config/cycles.json)
    milestone_date TEXT,                   -- ISO date (start of the estimated period)
    milestone_date_text TEXT,              -- human form, e.g. "2027-H2"
    milestone_basis TEXT,                  -- confirmed | source_estimate | system_estimate
    lead_time_months REAL,                 -- 3..24
    window_start TEXT,                     -- ISO date
    window_end TEXT,                       -- ISO date
    classification TEXT NOT NULL,          -- act_now | act_now_urgent | monitor | expired | too_late | tendered | in_implementation
    confidence REAL,                       -- 0..1
    reasoning TEXT,                        -- plain-language explanation
    evidence TEXT,                         -- JSON [{"date","body","quote","url","kind"}]
    computed_at TEXT NOT NULL,
    UNIQUE(project_id, service_id, milestone)
);
"""

# Columns added after the first schema version. connect() adds any that are missing,
# so existing databases upgrade in place (SQLite has no ADD COLUMN IF NOT EXISTS).
MIGRATIONS = {
    "raw_documents": {
        "case_id": "TEXT",            # diaarinumero, e.g. "HEL 2026-006394" (normalised upper case)
        "meeting_date": "TEXT",       # ISO date of the meeting / decision
        "body": "TEXT",               # decision-making body or official, e.g. "Kaupunginhallitus"
        "item_title": "TEXT",         # agenda item heading
        "case_history": "TEXT",       # JSON [{"body","meeting","date","url"}] from the portal's decision history
        "attachment_of": "INTEGER",   # raw_documents.id of the item page this attachment belongs to
        "rule_result": "TEXT",        # JSON from the deterministic pre-filter on titles (genesis/rules.py)
    },
    "llm_calls": {
        "cached": "INTEGER",          # 1 = answer replayed from the LLM cache (cost_usd 0)
        "list_cost_usd": "REAL",      # what the call cost (for a replay: when it was recorded)
    },
    "signals": {
        "case_id": "TEXT",
        "lifecycle": "TEXT",
    },
    "projects": {
        "case_ids": "TEXT",           # JSON list of diaarinumero linked to the project
        "lifecycle": "TEXT",          # pre_tender | tendered | in_implementation | completed | cancelled | postponed
        "stakeholders": "TEXT",       # JSON [{"role","name"}]
        "timeline_basis": "TEXT",     # JSON {"planning_start": "stated"|"estimated"|null, ...}
        "procurement_estimate": "TEXT",   # text date; see procurement_basis
        "procurement_basis": "TEXT",      # stated | estimated (by source) | system_estimate (by our rules) | NULL
        "budget_confidence": "TEXT",
        "engagement": "TEXT",         # JSON {"level": "high|medium|low|none", "reason": "..."}
        "first_seen_date": "TEXT",    # earliest document date in the project's evidence
        "last_event_date": "TEXT",
        "project_class": "TEXT",      # act_now | monitor | hidden (genesis/engagement.py)
        "budget_flag": "TEXT",        # JSON {"reasons": [...], "note": ...} when the amount is not one project's budget
        "relevance_class": "TEXT",    # procurement_relevant | early_signal | not_relevant (genesis/relevance.py)
        "project_type": "TEXT",       # new_build | renovation | infrastructure | other
    },
    "opportunities": {
        "precision": "TEXT",          # day | month | quarter | half | year | range of the tender date
        "clamped": "INTEGER",         # 1 = window start moved to the first evidence (urgent)
        "first_evidence": "TEXT",
    },
}


def _rebuild_opportunities(conn):
    """Old databases have a CHECK limiting classification to act_now/monitor/late/too_late.
    Rebuild the table without it, copying every row ('late' becomes 'expired')."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='opportunities'").fetchone()
    if not row or "CHECK (classification IN" not in (row[0] or ""):
        return
    cols = [r[1] for r in conn.execute("PRAGMA table_info(opportunities)")]
    conn.execute("ALTER TABLE opportunities RENAME TO opportunities_old")
    conn.executescript(SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS opportunities"):])
    keep = [c for c in cols if c in {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}]
    sel = ", ".join("CASE classification WHEN 'late' THEN 'expired' ELSE classification END" if c == "classification"
                    else c for c in keep)
    conn.execute(f"INSERT INTO opportunities({', '.join(keep)}) SELECT {sel} FROM opportunities_old")
    conn.execute("DROP TABLE opportunities_old")


def migrate(conn):
    _rebuild_opportunities(conn)
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    conn.execute("CREATE INDEX IF NOT EXISTS raw_documents_case ON raw_documents(case_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS signals_case ON signals(case_id)")


def connect(path=DEFAULT_DB):
    """Open (and create if needed) the database. Use ':memory:' in tests."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.commit()
    return conn


def set_run_scope(conn, doc_ids):
    """Limit this connection's AI steps (filter, extract) to the given documents (--max-docs).
    None clears the limit. Stored in a TEMP table, so it never touches the saved database."""
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS run_docs (doc_id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM temp.run_docs")
    if doc_ids is None:
        conn.execute("DROP TABLE temp.run_docs")
        return
    conn.executemany("INSERT OR IGNORE INTO temp.run_docs(doc_id) VALUES (?)", [(int(i),) for i in doc_ids])


def scope_sql(conn, alias="d"):
    """' AND d.id IN (...)' when set_run_scope is active on this connection, else ''."""
    row = conn.execute("SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='run_docs'").fetchone()
    return f" AND {alias}.id IN (SELECT doc_id FROM temp.run_docs)" if row else ""


def now():
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def get_state(conn, key, default=None):
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_state(conn, key, value):
    conn.execute(
        "INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )
