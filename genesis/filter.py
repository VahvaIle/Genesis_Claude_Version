"""Step 3 (Filter): decide which document chunks are worth sending to extract.

Cost control (spec): rules first, a free keyword gate second, the cheap `fast` model
third; only chunks the model marks relevant reach the expensive extract step.

Order of checks per chunk (cheapest first):
1. RULE: the deterministic title pre-filter (genesis/rules.py, stored in
   raw_documents.rule_result; an attachment inherits its item page's result) said
   keep=false -> filtered with method "rule", never sent to an LLM.
2. KEYWORD gate over chunk text, section title and the item title. A document the rules
   marked as project-like (keep=true plus a positive marker, see `rule_says_project`)
   bypasses the gate, so the gate never drops what the rules kept as projecty.
3. The `fast` model on at most ~6k chars of text (MAX_LLM_CHARS) plus case context
   (decision body, item title, case ID, meeting date).

The keyword gate must be BROAD (acceptance: a spot-check of 50 filtered-out
chunks may contain at most 2 missed projects). It only discards text with no
project / money / building / procurement vocabulary at all. Stems are matched
as substrings (no word boundaries) because Finnish and Swedish build long
compounds ("koulurakennushanke", "lisämääräraha", "skolbyggnad").

Rows handled are marked with `filtered_at`; a run only picks rows where it is
NULL, so the step is idempotent. When the filter prompt version changes, chunks the
model rejected under the old version are screened again (accepted ones are kept). Transient LLM errors leave the row NULL so it
is retried next run. LLM calls run concurrently (genesis/parallel.py,
GENESIS_LLM_WORKERS); all database work stays on the calling thread.
"""
import json
import re

from . import db as dbmod
from .parallel import run_calls

# --- processing order -------------------------------------------------------
# When the AI budget per run is capped (--ai-limit), the richest documents go first:
# investment programmes and budget books (project rows with costs and years), then
# decisions and agendas, then attachments; newest first within each group. Shared with
# genesis/extract.py. `d` is the chunk's document, `p` its parent item page (attachments).
PRIORITY_ORDER = (
    "CASE COALESCE(d.doc_type, '') WHEN 'investment_programme' THEN 0 WHEN 'budget' THEN 1"
    " WHEN 'decision' THEN 2 WHEN 'agenda' THEN 2 WHEN 'meeting_minutes' THEN 2 ELSE 3 END,"
    " COALESCE(d.meeting_date, p.meeting_date, d.published_at, '') DESC, c.id")

# --- keyword gate -----------------------------------------------------------
# Lower-case stems, matched case-insensitively anywhere in the text.
KEYWORDS = [
    # Finnish: projects, plans, investment, money
    "hank", "projekt", "ohjelm", "investoin", "talousarvio", "taloussuunnitel",
    "määräraha", "rahoitu", "kustannus", "enimmäishin", "tavoitehin", "budjet",
    "euroa", "milj", "€",
    "tarveselvity", "tarvepäät", "esiselvity", "selvity", "suunnitel", "suunnitte",
    "kehittä", "kehity", "uudist", "käynnist", "toteut", "valmistu", "käyttöönot",
    "aikataulu", "viivästy", "keskeyt", "lakkaut",
    # Finnish: procurement and contracts
    "hankin", "kilpailut", "tarjou", "urakk", "puitejärjestel", "sopimu", "palveluntuottaj",
    "ostopalvel", "konsult",
    # Finnish: building and construction
    "rakenn", "rakent", "uudisrak", "peruskorja", "perusparan", "korjau", "kunnost",
    "saneer", "laajenn", "laajennu", "purka", "väistötil", "tilahanke", "tilatarve",
    "tilaratkais", "kiinteist", "toimitil", "vuokra",
    "koulu", "päiväko", "lukio", "kampus", "sairaal", "terveysase", "hyvinvointikeskus",
    "palvelukeskus", "palvelutalo", "asunto", "kirjasto", "uimahal", "liikuntapaik",
    "urheilu", "kenttä", "areena",
    # Finnish: infrastructure, transport, environment, urban planning
    "kaav", "katu", "kadu", "puisto", "silta", "tunnel", "raitio", "metro", "pyörä",
    "liikentee", "liikenne", "satama", "energia", "lämpö", "vesihuol", "viemär",
    "jätevesi", "aurinko", "sähkö", "latau", "infra",
    # Finnish: IT and services
    "tietojärjestel", "järjestelmä", "digitali", "ohjelmisto", "tietoverk", "sähköinen",
    "ict", "tekoäly", "palveluverk", "palvelumall",
    # Swedish
    "projekt", "investering", "upphandl", "anskaff", "bygg", "ombyggn", "nybygg",
    "tillbyggn", "utbyggn", "renover", "sanering", "reparation", "planer",
    "budget", "anslag", "kostnad", "finansier", "entrepren", "avtal", "anbud",
    "utredning", "behovsutred", "utveckl", "skola", "skolan", "daghem", "sjukhus",
    "hälsostation", "bibliotek", "fastighet", "lokal", "gata", "gator", "park",
    "spårväg", "hamn", "energi", "datasystem", "informationssystem",
    "digitaliser", "system",
    # English (some agenda items / attachments are in English)
    "project", "procure", "tender", "invest", "construct", "renovat", "budget",
]

_KEYWORD_RE = re.compile("|".join(re.escape(k) for k in dict.fromkeys(KEYWORDS)), re.I)


def keyword_hit(text):
    """True if the text contains any project-related stem (broad on purpose)."""
    return bool(text) and _KEYWORD_RE.search(text) is not None


# --- rules ------------------------------------------------------------------

def parse_rule(value):
    """raw_documents.rule_result JSON -> dict (or None)."""
    if not value:
        return None
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def rule_says_drop(rule):
    return isinstance(rule, dict) and rule.get("keep") is False


def rule_says_project(rule):
    """keep=true AND a positive marker: any of "project", "projecty", "positive",
    "project_hint" truthy, or "match"/"class" == "project". A plain keep=true (no
    exclusion rule matched) only means "not excluded" and still goes through the gate."""
    if not isinstance(rule, dict) or rule.get("keep") is not True:
        return False
    if any(rule.get(k) for k in ("project", "projecty", "positive", "project_hint")):
        return True
    return rule.get("match") == "project" or rule.get("class") == "project"


# --- LLM filter -------------------------------------------------------------
FILTER_CATEGORIES = {"building", "infrastructure", "IT", "health_social", "services", "other"}
MAX_LLM_CHARS = 6000  # cost cap for the fast model: at most ~6k chars of chunk text
HEAD_CHARS = 4400     # long chunks are truncated for the filter call only
TAIL_CHARS = 1500     # (the decision part of an agenda item is usually at the end)
COMMIT_EVERY = 25


def truncate_for_filter(text):
    if len(text) <= MAX_LLM_CHARS:
        return text
    return text[:HEAD_CHARS] + "\n[... text shortened for screening ...]\n" + text[-TAIL_CHARS:]


def parse_result(data):
    """Validate the model JSON. Returns (result_dict, note_or_None)."""
    note = None
    relevant = data.get("relevant") if isinstance(data, dict) else None
    if not isinstance(relevant, bool):
        relevant = True  # unsure -> keep it; extract can still return no signals
        note = "model returned non-boolean 'relevant'; treated as true"
    category = data.get("category") if isinstance(data, dict) else None
    if category not in FILTER_CATEGORIES:
        category = None
    reason = data.get("reason") if isinstance(data, dict) else None
    reason = " ".join(reason.split())[:200] if isinstance(reason, str) else None
    result = {"relevant": relevant, "category": category, "reason": reason, "method": "llm"}
    if note:
        result["note"] = note
    return result, note


def run(conn, llm, limit=None, workers=None):
    """Filter unfiltered chunks. `limit` caps the number of LLM calls in this run
    (rule- and keyword-gate rows cost nothing and are always processed)."""
    stats = {"chunks": 0, "rule_skipped": 0, "keyword_skipped": 0, "llm_calls": 0, "relevant": 0,
             "irrelevant": 0, "invalid_json": 0, "errors": 0, "deferred_by_limit": 0}
    version = llm.prompt("filter").version
    # Chunks the fast model REJECTED under an older prompt version are screened again: a
    # prompt change usually widens what counts (e.g. filter-v4 added zoning changes), and
    # re-checking only the rejected ones is cheap. Accepted chunks are never re-screened.
    stats["rescreened"] = conn.execute(
        "UPDATE document_chunks SET filtered_at = NULL WHERE filtered_at IS NOT NULL"
        " AND filter_prompt_version IS NOT NULL AND filter_prompt_version != ?"
        " AND json_extract(filter_result, '$.relevant') = 0", (version,)).rowcount
    rows = conn.execute(
        "SELECT c.id, c.text, c.section_title, d.org, d.doc_type, d.published_at, d.meeting_date,"
        " d.body, d.item_title, d.case_id, d.rule_result, p.item_title AS parent_item_title,"
        " p.case_id AS parent_case_id, p.body AS parent_body, p.rule_result AS parent_rule_result"
        " FROM document_chunks c JOIN raw_documents d ON d.id = c.document_id"
        " LEFT JOIN raw_documents p ON p.id = d.attachment_of"
        " WHERE c.filtered_at IS NULL" + dbmod.scope_sql(conn) + " ORDER BY " + PRIORITY_ORDER
    ).fetchall()
    pending = [0]

    def tick():
        pending[0] += 1
        if pending[0] >= COMMIT_EVERY:
            conn.commit()
            pending[0] = 0

    def mark(cid, hit, result, prompt_version=None):
        conn.execute(
            "UPDATE document_chunks SET keyword_hit=?, filter_result=?, filter_prompt_version=?,"
            " filtered_at=? WHERE id=?",
            (int(hit), json.dumps(result, ensure_ascii=False), prompt_version, dbmod.now(), cid))
        stats["chunks"] += 1
        tick()

    def jobs():  # consumed on the main thread by run_calls
        for row in rows:
            text = row["text"] or ""
            rule = parse_rule(row["rule_result"]) or parse_rule(row["parent_rule_result"])
            item_title = row["item_title"] or row["parent_item_title"] or ""
            hit = (keyword_hit(text) or keyword_hit(row["section_title"] or "")
                   or keyword_hit(item_title))
            if rule_says_drop(rule):
                result = {"relevant": False, "method": "rule"}
                if isinstance(rule.get("reason"), str):
                    result["reason"] = rule["reason"][:200]
                mark(row["id"], hit, result)
                stats["rule_skipped"] += 1
                continue
            if not hit and not rule_says_project(rule):
                mark(row["id"], 0, {"relevant": False, "method": "keyword"})
                stats["keyword_skipped"] += 1
                continue
            if limit is not None and stats["llm_calls"] >= limit:
                stats["deferred_by_limit"] += 1
                continue
            stats["llm_calls"] += 1
            values = dict(
                org=row["org"] or "unknown", doc_type=row["doc_type"] or "unknown",
                date=row["meeting_date"] or row["published_at"] or "unknown",
                body=row["body"] or row["parent_body"] or "unknown",
                item_title=item_title or "unknown",
                case_id=row["case_id"] or row["parent_case_id"] or "none",
                title=row["section_title"] or "", text=truncate_for_filter(text),
            )
            yield ((row["id"], int(hit)),
                   lambda cid=row["id"], v=values: llm.call_json("filter", "filter", ref=f"chunk:{cid}", **v))

    def handle(item, data, error):
        cid, hit = item
        if error is not None:
            stats["errors"] += 1
            # keyword_hit is recorded, filtered_at stays NULL -> retried next run
            conn.execute("UPDATE document_chunks SET keyword_hit=? WHERE id=?", (hit, cid))
            return
        result, note = parse_result(data)
        if note:
            stats["invalid_json"] += 1
        stats["relevant" if result["relevant"] else "irrelevant"] += 1
        mark(cid, hit, result, version)

    try:
        run_calls(llm, jobs(), handle, workers=workers)
    finally:
        conn.commit()
    return stats
