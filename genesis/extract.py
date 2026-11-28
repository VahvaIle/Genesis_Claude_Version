"""Step 4 (Extract): turn relevant chunks into validated sales signals.

Picks chunks whose filter_result says relevant=true and extracted_at IS NULL,
sends the WHOLE chunk text (never truncated) to the `smart` model, validates
every returned signal with genesis.signals.validate_signal and stores the valid
ones in `signals`.

Rules applied after validation (documented constants below):
- AGENDA RULE: if the document is an agenda or is dated in the future (a meeting
  that has not happened yet), the text is only a proposal. A proposal alone cannot
  prove `planning` or `procurement_coming`, so those stages are downgraded to
  `need_identified`. `budgeted` and `tender_open` are kept: money already in a
  budget / investment programme or a published tender is a fact regardless of the
  pending decision.
- Signals with confidence < MIN_CONFIDENCE are dropped (counted in stats).

Errors: a fatal LLMError (auth/credits) stops the run. Any other failure stores
"attempt N: ..." in extract_error and leaves extracted_at NULL so the chunk is
retried next run; after MAX_ATTEMPTS failures extracted_at is set and the chunk
is given up ("gave up after N attempts: ..."). To retry it manually, set
extracted_at and extract_error back to NULL.
"""
import datetime as dt
import json
import re

from . import catalogue as catmod
from . import db as dbmod
from .llm import LLMError
from .signals import validate_signal

MIN_CONFIDENCE = 0.3
MAX_ATTEMPTS = 3
COMMIT_EVERY = 10
DOWNGRADE_STAGES = {"planning", "procurement_coming"}

_ATTEMPT_RE = re.compile(r"^attempt (\d+):")


def _today():
    return dt.datetime.now(dt.timezone.utc).date()


def is_proposal_document(doc_type, published_at, today=None):
    """True for agendas and documents dated after today (future meetings)."""
    if doc_type == "agenda":
        return True
    if isinstance(published_at, str) and len(published_at) >= 10:
        try:
            return dt.date.fromisoformat(published_at[:10]) > (today or _today())
        except ValueError:
            return False
    return False


def apply_agenda_rule(signal, doc_type, published_at, today=None):
    """Downgrade planning/procurement_coming to need_identified for proposal documents.
    Returns True if the signal was changed."""
    if signal["signal_stage"] in DOWNGRADE_STAGES and is_proposal_document(doc_type, published_at, today):
        signal["signal_stage"] = "need_identified"
        return True
    return False


def next_signal_id(conn, day=None):
    """sig_YYYY_MM_DD_NNNN with a running counter per (UTC) day."""
    prefix = f"sig_{(day or _today()).strftime('%Y_%m_%d')}_"
    row = conn.execute(
        "SELECT MAX(CAST(substr(signal_id, ?) AS INTEGER)) FROM signals WHERE signal_id LIKE ?",
        (len(prefix) + 1, prefix + "%"),
    ).fetchone()
    return f"{prefix}{(row[0] or 0) + 1:04d}"


def _reason_key(reason):
    # "invalid signal_stage 'foo'" -> "invalid signal_stage" so stats group nicely
    return re.sub(r"\s+[\"'].*$", "", reason)


def _attempts(extract_error):
    m = _ATTEMPT_RE.match(extract_error or "")
    return int(m.group(1)) if m else 0


def _record_failure(conn, row, message, stats):
    attempt = _attempts(row["extract_error"]) + 1
    if attempt >= MAX_ATTEMPTS:
        conn.execute("UPDATE document_chunks SET extract_error=?, extracted_at=? WHERE id=?",
                     (f"gave up after {attempt} attempts: {message}"[:500], dbmod.now(), row["id"]))
        stats["gave_up"] += 1
    else:
        conn.execute("UPDATE document_chunks SET extract_error=?, extracted_at=NULL WHERE id=?",
                     (f"attempt {attempt}: {message}"[:500], row["id"]))
    stats["errors"] += 1


def run(conn, llm, catalogue, limit=None):
    """Extract signals from relevant, not yet extracted chunks. `limit` caps chunks (= LLM calls)."""
    stats = {"chunks": 0, "llm_calls": 0, "signals_stored": 0, "rejected": {},
             "low_confidence": 0, "stage_downgraded": 0, "errors": 0, "gave_up": 0}
    version = llm.prompt("extract").version
    service_ids = catmod.service_ids(catalogue)
    service_text = catmod.for_prompt(catalogue)
    sql = (
        "SELECT c.id, c.text, c.section_title, c.page, c.extract_error,"
        " d.org, d.department, d.doc_type, d.published_at, d.url"
        " FROM document_chunks c JOIN raw_documents d ON d.id = c.document_id"
        " WHERE c.filtered_at IS NOT NULL AND c.extracted_at IS NULL"
        " AND json_extract(c.filter_result, '$.relevant') = 1 ORDER BY c.id"
    )
    params = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    today = _today()
    pending = 0
    for row in conn.execute(sql, params).fetchall():
        stats["chunks"] += 1
        stats["llm_calls"] += 1
        text = row["text"] or ""
        try:
            data = llm.call_json(
                "extract", "extract", ref=f"chunk:{row['id']}",
                service_catalogue=service_text, today=today.isoformat(),
                org=row["org"] or "unknown", department=row["department"] or "unknown",
                doc_type=row["doc_type"] or "unknown", date=row["published_at"] or "unknown",
                url=row["url"] or "", title=row["section_title"] or "", text=text,
            )
        except LLMError as e:
            if e.fatal:
                conn.commit()
                raise
            _record_failure(conn, row, str(e), stats)
            continue
        raw_signals = data.get("signals") if isinstance(data, dict) else None
        if not isinstance(raw_signals, list):
            _record_failure(conn, row, "response has no 'signals' list", stats)
            continue

        for raw in raw_signals:
            sig, reason = validate_signal(
                raw, text, source_url=row["url"], document_type=row["doc_type"],
                document_date=row["published_at"], page=row["page"], service_ids=service_ids,
            )
            if sig is None:
                key = _reason_key(reason)
                stats["rejected"][key] = stats["rejected"].get(key, 0) + 1
                continue
            if sig["confidence"] < MIN_CONFIDENCE:
                stats["low_confidence"] += 1
                continue
            sig["organization"] = sig["organization"] or row["org"]
            sig["department"] = sig["department"] or row["department"]
            if apply_agenda_rule(sig, row["doc_type"], row["published_at"], today):
                stats["stage_downgraded"] += 1
            sig["signal_id"] = next_signal_id(conn, today)
            conn.execute(
                "INSERT INTO signals(signal_id, chunk_id, signal, confidence, earliest_date,"
                " prompt_version, created_at) VALUES (?,?,?,?,?,?,?)",
                (sig["signal_id"], row["id"], json.dumps(sig, ensure_ascii=False),
                 sig["confidence"], sig["earliest_date"], version, dbmod.now()),
            )
            stats["signals_stored"] += 1
        conn.execute("UPDATE document_chunks SET extracted_at=?, extract_error=NULL WHERE id=?",
                     (dbmod.now(), row["id"]))
        pending += 1
        if pending >= COMMIT_EVERY:
            conn.commit()
            pending = 0
    conn.commit()
    return stats
