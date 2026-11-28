"""Step 6a - Score: a simple, deterministic 0-100 relevance score per project, plus a
2-sentence sales note (LLM) for projects above the note threshold.

Scoring rules (spec: "Simple rules for the score"); maximum points per part:

  category    25  catalogue["weights"][category] (0-1) x 25
  services    15  services_needed that are in our catalogue: 1 -> 10, 2+ -> 15;
                  none named but the category is one our services cover -> 5
  stage       25  EARLY is better - the point is to be there before the tender:
                  need_identified 25, planning 25, budgeted 18, procurement_coming 10, tender_open 3
  timeline    15  months from today to procurement (else earliest timeline date):
                  6-24 -> 15, 24-48 -> 10, 0-6 -> 8, >48 -> 5, unknown -> 6, in the past -> 0
                  (a year-only procurement value "2027" counts as mid-year, 2027-07-01)
  budget      10  estimated_budget_eur: >=10M 10, >=1M 8, >=100k 5, smaller 2, unknown 0
  evidence    10  number of signals (1 -> 2, 2 -> 4, 3+ -> 5) + mean confidence x 5
  feedback        the most recent sales verdict: wrong -50, not_useful -30, useful +5

The total is clamped to 0-100. `score_breakdown()` returns the parts (shown in the dashboard).
"""
import datetime as dt
import json
import re

from . import catalogue as catmod
from . import db as dbmod
from .llm import LLMError
from .merge import project_history
from .signals import parse_earliest_date

STAGE_POINTS = {"need_identified": 25, "planning": 25, "budgeted": 18,
                "procurement_coming": 10, "tender_open": 3}
FEEDBACK_POINTS = {"wrong": -50, "not_useful": -30, "useful": 5}
NOTE_THRESHOLD = 50


def _get(obj, key, default=None):
    try:
        v = obj[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if v is None else v


def _json(v, default):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default if v is None else v


def _as_date(today):
    if today is None:
        return dt.date.today()
    if isinstance(today, dt.datetime):
        return today.date()
    if isinstance(today, dt.date):
        return today
    return dt.date.fromisoformat(str(today)[:10])


def _months_until(iso, today):
    d = dt.date.fromisoformat(iso)
    return (d.year - today.year) * 12 + (d.month - today.month)


def _verdict(fb):
    if isinstance(fb, str):
        return fb
    return _get(fb, "verdict")


def score_breakdown(project, signals, catalogue, feedback=(), today=None):
    """Points per rule (see module docstring). `project` is a sqlite Row or dict (projects
    columns), `signals` a list of signal dicts, `feedback` a list of verdict strings or
    feedback rows ordered oldest -> newest."""
    today = _as_date(today)
    parts = {}

    category = _get(project, "category", "other")
    weights = catalogue.get("weights", {})
    w = weights.get(category, weights.get("other", 0))
    parts["category"] = round(25 * max(0.0, min(float(w), 1.0)))

    ids = catmod.service_ids(catalogue)
    services = [s for s in _json(_get(project, "services_needed"), []) if s in ids]
    for sig in signals:
        services += [s for s in sig.get("services_needed") or [] if s in ids and s not in services]
    if len(services) >= 2:
        parts["services"] = 15
    elif services:
        parts["services"] = 10
    elif any(category in s.get("categories", []) for s in catalogue["services"]):
        parts["services"] = 5
    else:
        parts["services"] = 0

    parts["stage"] = STAGE_POINTS.get(_get(project, "current_stage"), 0)

    timeline = _json(_get(project, "timeline"), {}) or {}
    proc = timeline.get("procurement")
    if isinstance(proc, str) and re.fullmatch(r"\s*(19|20)\d{2}\s*", proc):
        when = proc.strip() + "-07-01"
    else:
        when = parse_earliest_date(proc) or _get(project, "earliest_date")
    if not when:
        parts["timeline"] = 6
    else:
        m = _months_until(when[:10], today)
        parts["timeline"] = 0 if m < 0 else 8 if m < 6 else 15 if m <= 24 else 10 if m <= 48 else 5

    budget = _get(project, "estimated_budget_eur")
    parts["budget"] = (0 if not budget else 10 if budget >= 10e6 else 8 if budget >= 1e6
                       else 5 if budget >= 1e5 else 2)

    n = len(signals)
    confs = [float(s.get("confidence") or 0) for s in signals]
    parts["evidence"] = (0 if n == 0 else 2 if n == 1 else 4 if n == 2 else 5) + \
        (round(5 * sum(confs) / len(confs)) if confs else 0)

    verdicts = [_verdict(f) for f in feedback or []]
    parts["feedback"] = FEEDBACK_POINTS.get(verdicts[-1], 0) if verdicts else 0
    return parts


def score_project(project, signals, catalogue, feedback=(), today=None):
    """Deterministic relevance score 0-100 (see module docstring)."""
    return max(0, min(100, sum(score_breakdown(project, signals, catalogue, feedback, today).values())))


def parse_sales_note(text):
    """projects.sales_note is JSON {"note": ..., "action": ...}; plain text is accepted
    as a note without action. Returns (note, action), either may be None."""
    if not text:
        return None, None
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return str(text), None
    if isinstance(data, dict):
        return data.get("note") or None, data.get("action") or None
    return str(text), None


def _project_signals(conn, project_id):
    rows = conn.execute(
        "SELECT s.signal FROM signals s JOIN project_signals ps ON ps.signal_id = s.id"
        " WHERE ps.project_id = ? ORDER BY s.id", (project_id,)).fetchall()
    return [json.loads(r["signal"]) for r in rows]


def _feedback(conn, project_id):
    return [r["verdict"] for r in conn.execute(
        "SELECT verdict FROM feedback WHERE project_id=? ORDER BY created_at, id", (project_id,))]


def project_for_prompt(conn, p):
    return {
        "name": p["name"], "organization": p["org"], "department": p["department"],
        "category": p["category"], "current_stage": p["current_stage"],
        "summary_en": p["summary_en"], "expected_timeline": _json(p["timeline"], None),
        "estimated_budget_eur": p["estimated_budget_eur"],
        "services_needed": _json(p["services_needed"], []), "contact_hint": p["contact_hint"],
        "history": [{"date": h["date"], "stage": h["stage"], "summary_en": h["summary_en"],
                     "quote": (h["quote"] or "")[:400], "quote_en": h["quote_en"],
                     "source_url": h["url"]} for h in project_history(conn, p["id"])],
    }


def run(conn, llm, catalogue, note_threshold=NOTE_THRESHOLD, today=None):
    """Score projects with scored_at IS NULL, updated_at > scored_at, or feedback newer
    than scored_at. The sales note is (re)generated when the score >= note_threshold and
    the project content changed (or no note / an older prompt version) - feedback-only
    rescoring keeps the note. Dismissed projects never get an LLM call."""
    today_d = _as_date(today)
    stats = {"projects": 0, "notes": 0, "llm_errors": 0}
    note_version = llm.prompt("sales_note").version
    rows = conn.execute(
        "SELECT * FROM projects p WHERE p.scored_at IS NULL OR p.updated_at > p.scored_at"
        " OR EXISTS (SELECT 1 FROM feedback f WHERE f.project_id = p.id AND f.created_at > p.scored_at)"
        " ORDER BY p.id").fetchall()
    for p in rows:
        stats["projects"] += 1
        score = score_project(p, _project_signals(conn, p["id"]), catalogue,
                              _feedback(conn, p["id"]), today_d)
        conn.execute("UPDATE projects SET relevance_score=? WHERE id=?", (score, p["id"]))
        content_changed = p["scored_at"] is None or p["updated_at"] > p["scored_at"]
        need_note = (score >= note_threshold and p["status"] != "dismissed"
                     and (content_changed or not p["sales_note"]
                          or p["sales_note_prompt_version"] != note_version))
        if need_note:
            try:
                ans = llm.call_json("sales_note", "sales_note", ref=f"project:{p['id']}",
                                    project_json=project_for_prompt(conn, p),
                                    service_catalogue=catmod.for_prompt(catalogue),
                                    today=today_d.isoformat())
                note = ans.get("sales_note")
                if not isinstance(note, str) or not note.strip():
                    raise LLMError("sales_note missing in model output")
            except LLMError as e:
                if e.fatal:
                    raise
                stats["llm_errors"] += 1
                conn.commit()
                continue  # score kept, scored_at untouched -> note retried next run
            action = ans.get("suggested_action")
            conn.execute(
                "UPDATE projects SET sales_note=?, sales_note_prompt_version=? WHERE id=?",
                (json.dumps({"note": note.strip(),
                             "action": action.strip() if isinstance(action, str) and action.strip() else None},
                            ensure_ascii=False), note_version, p["id"]))
            stats["notes"] += 1
        conn.execute("UPDATE projects SET scored_at=? WHERE id=?", (dbmod.now(), p["id"]))
        conn.commit()
    return stats
