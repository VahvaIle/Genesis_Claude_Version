"""Step 4 (Extract): turn relevant chunks into validated sales signals.

Picks chunks whose filter_result says relevant=true and extracted_at IS NULL,
sends the WHOLE chunk text (never truncated) to the `smart` model together with
the case context (decision body, meeting date, item title - for attachments the
parent item's title - case ID and the portal's decision history of the case), so
the model can tell e.g. that this decision is a later stage of a known project.
Every returned signal is validated with genesis.signals.validate_signal and the
valid ones are stored in `signals` (with signals.case_id and signals.lifecycle).

Rules applied after validation (documented constants below):
- CASE ID comes from our document record (raw_documents.case_id, or the parent item
  page's for an attachment), never from the model.
- DOCUMENT DATE = meeting/decision date if known, else published_at.
- AGENDA RULE: if the document is an agenda or is dated in the future (a meeting
  that has not happened yet), the text is only a proposal. A proposal alone cannot
  prove `planning` or `procurement_coming`, so those stages are downgraded to
  `need_identified`. `budgeted` and `tender_open` are kept: money already in a
  budget / investment programme or a published tender is a fact regardless of the
  pending decision.
- LIFECYCLE consistency: signal_stage tender_open with lifecycle pre_tender becomes
  `tendered` (a published tender is no longer pre-tender).
- PRIVACY: e-mail addresses and phone numbers are removed from stakeholders and
  contact_hint (stakeholders emptied of text are dropped).
- Signals with confidence < MIN_CONFIDENCE are dropped (counted in stats).

Attachment chunks of a case are processed like any other chunk (simple); merge
consolidates duplicates via the case ID.

Errors: a fatal LLMError (auth/credits) stops the run (completed calls are saved).
Any other failure stores "attempt N: ..." in extract_error and leaves extracted_at
NULL so the chunk is retried next run; after MAX_ATTEMPTS failures extracted_at is
set and the chunk is given up ("gave up after N attempts: ..."). To retry it
manually, set extracted_at and extract_error back to NULL.

LLM calls run concurrently (genesis/parallel.py); all DB work stays on this thread.
"""
import datetime as dt
import json
import re

from . import catalogue as catmod
from . import db as dbmod
from .filter import PRIORITY_ORDER
from .parallel import run_calls
from .signals import validate_signal

MIN_CONFIDENCE = 0.3
MAX_ATTEMPTS = 3
COMMIT_EVERY = 10
DOWNGRADE_STAGES = {"planning", "procurement_coming"}
MAX_HISTORY = 20   # case-history entries sent to the model (most recent)

_ATTEMPT_RE = re.compile(r"^attempt (\d+):")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE_RE = re.compile(r"(\+|\b0)\d[\d\s()-]{5,}\d")
# contact labels left dangling once the number / address is removed ("puh.", "e-mail", "/")
_LABEL_RE = re.compile(r"(?:[\s,;:/]*\b(?:puh|p|tel|gsm|mob|sähköposti|s-posti|e-mail|email)\b\.?)+[\s,;:/]*$",
                       re.I)


def _today():
    """UTC today, or GENESIS_TODAY (YYYY-MM-DD) - pilots pin it so cached answers replay on later days."""
    import os
    pinned = os.getenv("GENESIS_TODAY", "").strip()
    return dt.date.fromisoformat(pinned) if pinned else dt.datetime.now(dt.timezone.utc).date()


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


def scrub_contacts(text):
    """Remove e-mail addresses and phone numbers (we store roles/units, not contact details)."""
    if not isinstance(text, str):
        return text
    out = _PHONE_RE.sub("", _EMAIL_RE.sub("", text))
    out = " ".join(out.split()).strip(" ,;:-/")
    out = _LABEL_RE.sub("", out).strip(" ,;:-/")
    return out or None


def clean_signal(sig):
    """Privacy scrub + lifecycle consistency (see module docstring). Mutates sig."""
    people = []
    for s in sig.get("stakeholders") or []:
        name = scrub_contacts(s.get("name"))
        if name and {"role": s["role"], "name": name} not in people:
            people.append({"role": s["role"], "name": name})
    sig["stakeholders"] = people
    sig["contact_hint"] = scrub_contacts(sig.get("contact_hint"))
    if sig.get("signal_stage") == "tender_open" and sig.get("lifecycle") == "pre_tender":
        sig["lifecycle"] = "tendered"
    return sig


def format_case_history(value, body=None, meeting_date=None, limit=MAX_HISTORY):
    """Portal decision history JSON -> compact text lines for the prompt (oldest first)."""
    try:
        items = json.loads(value) if isinstance(value, str) else (value or [])
    except ValueError:
        items = []
    items = [h for h in items if isinstance(h, dict)]
    items.sort(key=lambda h: str(h.get("date") or ""))
    lines = []
    for h in items[-limit:]:
        this = (h.get("date") or "")[:10] == (meeting_date or "")[:10] and (h.get("body") or "") == (body or "")
        meeting = f" ({h['meeting']})" if h.get("meeting") else ""
        lines.append(f"- {(h.get('date') or '?')[:10]} {h.get('body') or '?'}{meeting}"
                     + (" <- this document" if this and meeting_date else ""))
    return "\n".join(lines) or "none known"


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


SQL = (
    "SELECT c.id, c.text, c.section_title, c.page, c.extract_error,"
    " d.org, d.department, d.doc_type, d.published_at, d.url, d.case_id, d.meeting_date,"
    " d.body, d.item_title, d.case_history, d.attachment_of,"
    " p.item_title AS parent_item_title, p.case_id AS parent_case_id, p.body AS parent_body,"
    " p.meeting_date AS parent_meeting_date, p.case_history AS parent_case_history"
    " FROM document_chunks c JOIN raw_documents d ON d.id = c.document_id"
    " LEFT JOIN raw_documents p ON p.id = d.attachment_of"
    " WHERE c.filtered_at IS NOT NULL AND c.extracted_at IS NULL"
    " AND json_extract(c.filter_result, '$.relevant') = 1 ORDER BY " + PRIORITY_ORDER
)


def case_context(row):
    """Case metadata of a chunk's document (attachments inherit from their item page)."""
    case_id = row["case_id"] or row["parent_case_id"]
    body = row["body"] or row["parent_body"]
    meeting = row["meeting_date"] or row["parent_meeting_date"]
    history = row["case_history"] or row["parent_case_history"]
    item_title = row["item_title"] or row["parent_item_title"]
    return {
        "case_id": case_id.strip().upper() if isinstance(case_id, str) and case_id.strip() else None,
        "body": body, "meeting_date": meeting, "item_title": item_title,
        "parent_title": row["parent_item_title"] if row["attachment_of"] else None,
        "doc_date": meeting or row["published_at"],
        "history_text": format_case_history(history, body, meeting),
    }


def run(conn, llm, catalogue, limit=None, workers=None):
    """Extract signals from relevant, not yet extracted chunks. `limit` caps chunks (= LLM calls)."""
    stats = {"chunks": 0, "llm_calls": 0, "signals_stored": 0, "rejected": {},
             "low_confidence": 0, "stage_downgraded": 0, "errors": 0, "gave_up": 0}
    version = llm.prompt("extract").version
    service_ids = catmod.service_ids(catalogue)
    service_text = catmod.for_prompt(catalogue)
    sql, params = SQL.replace(" ORDER BY ", dbmod.scope_sql(conn) + " ORDER BY ", 1), ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    today = _today()
    pending = [0]

    def jobs():
        for row in conn.execute(sql, params).fetchall():
            stats["chunks"] += 1
            stats["llm_calls"] += 1
            ctx = case_context(row)
            values = dict(
                service_catalogue=service_text, today=today.isoformat(),
                org=row["org"] or "unknown", department=row["department"] or "unknown",
                doc_type=row["doc_type"] or "unknown", date=ctx["doc_date"] or "unknown",
                url=row["url"] or "", title=row["section_title"] or "",
                body=ctx["body"] or "unknown", item_title=ctx["item_title"] or "unknown",
                parent_title=ctx["parent_title"] or "-", case_id=ctx["case_id"] or "none",
                case_history=ctx["history_text"], text=row["text"] or "",
            )
            yield ((row, ctx),
                   lambda cid=row["id"], v=values: llm.call_json("extract", "extract", ref=f"chunk:{cid}", **v))

    def handle(item, data, error):
        row, ctx = item
        if error is not None:
            _record_failure(conn, row, str(error), stats)
            return
        raw_signals = data.get("signals") if isinstance(data, dict) else None
        if not isinstance(raw_signals, list):
            _record_failure(conn, row, "response has no 'signals' list", stats)
            return
        text = row["text"] or ""
        for raw in raw_signals:
            sig, reason = validate_signal(
                raw, text, source_url=row["url"], document_type=row["doc_type"],
                document_date=ctx["doc_date"], page=row["page"], service_ids=service_ids,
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
            sig["case_id"] = ctx["case_id"]
            clean_signal(sig)
            if apply_agenda_rule(sig, row["doc_type"], ctx["doc_date"], today):
                stats["stage_downgraded"] += 1
            sig["signal_id"] = next_signal_id(conn, today)
            conn.execute(
                "INSERT INTO signals(signal_id, chunk_id, signal, confidence, earliest_date,"
                " prompt_version, created_at, case_id, lifecycle) VALUES (?,?,?,?,?,?,?,?,?)",
                (sig["signal_id"], row["id"], json.dumps(sig, ensure_ascii=False),
                 sig["confidence"], sig["earliest_date"], version, dbmod.now(),
                 sig["case_id"], sig["lifecycle"]),
            )
            stats["signals_stored"] += 1
        conn.execute("UPDATE document_chunks SET extracted_at=?, extract_error=NULL WHERE id=?",
                     (dbmod.now(), row["id"]))
        pending[0] += 1
        if pending[0] >= COMMIT_EVERY:
            conn.commit()
            pending[0] = 0

    try:
        run_calls(llm, jobs(), handle, workers=workers)
    finally:
        conn.commit()
    return stats
