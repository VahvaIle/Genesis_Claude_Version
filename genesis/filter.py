"""Step 3 (Filter): decide which document chunks are worth sending to extract.

Cost control (spec): a free keyword gate first, the cheap `fast` model second;
only chunks the model marks relevant reach the expensive extract step.

The keyword gate must be BROAD (acceptance: a spot-check of 50 filtered-out
chunks may contain at most 2 missed projects). It only discards text with no
project / money / building / procurement vocabulary at all. Stems are matched
as substrings (no word boundaries) because Finnish and Swedish build long
compounds ("koulurakennushanke", "lisämääräraha", "skolbyggnad").

Rows handled are marked with `filtered_at`; a run only picks rows where it is
NULL, so the step is idempotent. Transient LLM errors leave the row NULL so it
is retried next run.
"""
import json
import re

from . import db as dbmod
from .llm import LLMError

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


# --- LLM filter -------------------------------------------------------------
FILTER_CATEGORIES = {"building", "infrastructure", "IT", "health_social", "services", "other"}
HEAD_CHARS = 6000   # long chunks are truncated for the filter call only
TAIL_CHARS = 1500   # (the decision part of an agenda item is usually at the end)
COMMIT_EVERY = 25


def truncate_for_filter(text):
    if len(text) <= HEAD_CHARS + TAIL_CHARS + 200:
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


def run(conn, llm, limit=None):
    """Filter unfiltered chunks. `limit` caps the number of LLM calls in this run
    (keyword-gate rows cost nothing and are always processed)."""
    stats = {"chunks": 0, "keyword_skipped": 0, "llm_calls": 0, "relevant": 0,
             "irrelevant": 0, "invalid_json": 0, "errors": 0, "deferred_by_limit": 0}
    version = llm.prompt("filter").version
    rows = conn.execute(
        "SELECT c.id, c.text, c.section_title, d.org, d.doc_type, d.published_at"
        " FROM document_chunks c JOIN raw_documents d ON d.id = c.document_id"
        " WHERE c.filtered_at IS NULL ORDER BY c.id"
    ).fetchall()
    pending = 0
    for row in rows:
        text = row["text"] or ""
        hit = keyword_hit(text) or keyword_hit(row["section_title"] or "")
        if not hit:
            conn.execute(
                "UPDATE document_chunks SET keyword_hit=0, filter_result=?, filter_prompt_version=NULL,"
                " filtered_at=? WHERE id=?",
                (json.dumps({"relevant": False, "method": "keyword"}), dbmod.now(), row["id"]),
            )
            stats["chunks"] += 1
            stats["keyword_skipped"] += 1
        else:
            if limit is not None and stats["llm_calls"] >= limit:
                stats["deferred_by_limit"] += 1
                continue
            stats["llm_calls"] += 1
            try:
                data = llm.call_json(
                    "filter", "filter", ref=f"chunk:{row['id']}",
                    org=row["org"] or "unknown", doc_type=row["doc_type"] or "unknown",
                    date=row["published_at"] or "unknown",
                    title=row["section_title"] or "", text=truncate_for_filter(text),
                )
            except LLMError as e:
                if e.fatal:
                    conn.commit()
                    raise
                stats["errors"] += 1
                # keyword_hit is recorded, filtered_at stays NULL -> retried next run
                conn.execute("UPDATE document_chunks SET keyword_hit=1 WHERE id=?", (row["id"],))
                continue
            result, note = parse_result(data)
            if note:
                stats["invalid_json"] += 1
            stats["relevant" if result["relevant"] else "irrelevant"] += 1
            stats["chunks"] += 1
            conn.execute(
                "UPDATE document_chunks SET keyword_hit=1, filter_result=?, filter_prompt_version=?,"
                " filtered_at=? WHERE id=?",
                (json.dumps(result, ensure_ascii=False), version, dbmod.now(), row["id"]),
            )
        pending += 1
        if pending >= COMMIT_EVERY:
            conn.commit()
            pending = 0
    conn.commit()
    return stats
