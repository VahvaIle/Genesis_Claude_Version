"""Sales feedback and project status - all DB logic of the dashboard lives here so it is
testable without Streamlit.

Feedback is read by step 6 scoring (wrong/not_useful penalise, useful gives a bonus) and
exported monthly for prompt tuning (`export_feedback`).
"""
import json
import sqlite3

from . import catalogue as catmod
from . import db as dbmod
from . import timeline as tl
from .merge import decision_timeline, project_history, stage_label
from .score import parse_sales_note, procurement_of, project_opportunities
from .signals import ACTIVE_LIFECYCLES

VERDICTS = ("useful", "not_useful", "wrong")
STATUSES = ("new", "sent", "in_progress", "dismissed")
MAX_COMMENT = 2000


def _project_exists(conn, project_id):
    return conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is not None


def add_feedback(conn, project_id, user, verdict, comment=None):
    """Insert one verdict. Raises ValueError on an unknown verdict or project. Returns the id."""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    if not _project_exists(conn, project_id):
        raise ValueError(f"unknown project {project_id!r}")
    user = (user or "").strip()[:100] or None
    comment = (comment or "").strip()[:MAX_COMMENT] or None
    cur = conn.execute(
        "INSERT INTO feedback(project_id, user, verdict, comment, created_at) VALUES (?,?,?,?,?)",
        (project_id, user, verdict, comment, dbmod.now()))
    conn.commit()
    return cur.lastrowid


def set_status(conn, project_id, status):
    """Change status (new/sent/in_progress/dismissed). Does not touch updated_at, so a
    status change doesn't make the project look 'updated' in the digest."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got {status!r}")
    if not _project_exists(conn, project_id):
        raise ValueError(f"unknown project {project_id!r}")
    conn.execute("UPDATE projects SET status=? WHERE id=?", (status, project_id))
    conn.commit()


def feedback_summary(conn):
    """{"total": n, "by_verdict": {...}, "by_category": {cat: {verdict: n}},
    "by_note_prompt_version": {version: {verdict: n}}}"""
    out = {"total": 0, "by_verdict": {v: 0 for v in VERDICTS}, "by_category": {},
           "by_note_prompt_version": {}}
    rows = conn.execute(
        "SELECT f.verdict, p.category, p.sales_note_prompt_version AS v, COUNT(*) AS n"
        " FROM feedback f JOIN projects p ON p.id = f.project_id"
        " GROUP BY f.verdict, p.category, p.sales_note_prompt_version").fetchall()
    for r in rows:
        out["total"] += r["n"]
        out["by_verdict"][r["verdict"]] += r["n"]
        for key, val in (("by_category", r["category"] or "unknown"),
                         ("by_note_prompt_version", r["v"] or "none")):
            bucket = out[key].setdefault(val, {v: 0 for v in VERDICTS})
            bucket[r["verdict"]] += r["n"]
    return out


def export_feedback(conn, since=None):
    """Monthly prompt-tuning input: one dict per verdict with the project, its signals
    (evidence, extract prompt version, filter prompt version) and the prompt versions of
    the merge / sales-note calls."""
    sql = ("SELECT f.*, p.name, p.org, p.department, p.category, p.current_stage, p.relevance_score,"
           " p.sales_note, p.sales_note_prompt_version, p.status FROM feedback f"
           " JOIN projects p ON p.id = f.project_id")
    params = ()
    if since:
        sql += " WHERE f.created_at >= ?"
        params = (since,)
    out = []
    for r in conn.execute(sql + " ORDER BY f.created_at, f.id", params).fetchall():
        sigs = conn.execute(
            "SELECT s.id, s.signal_id, s.signal, s.prompt_version, c.filter_prompt_version"
            " FROM signals s JOIN project_signals ps ON ps.signal_id = s.id"
            " LEFT JOIN document_chunks c ON c.id = s.chunk_id WHERE ps.project_id = ? ORDER BY s.id",
            (r["project_id"],)).fetchall()
        refs = [f"signal:{s['id']}" for s in sigs] + [f"project:{r['project_id']}"]
        versions = conn.execute(
            f"SELECT DISTINCT step, prompt_version FROM llm_calls WHERE ref IN ({','.join('?' * len(refs))})",
            refs).fetchall()
        note, action = parse_sales_note(r["sales_note"])
        out.append({
            "feedback_id": r["id"], "verdict": r["verdict"], "comment": r["comment"], "user": r["user"],
            "created_at": r["created_at"],
            "project": {"id": r["project_id"], "name": r["name"], "org": r["org"],
                        "department": r["department"], "category": r["category"],
                        "current_stage": r["current_stage"], "relevance_score": r["relevance_score"],
                        "status": r["status"], "sales_note": note, "suggested_action": action,
                        "sales_note_prompt_version": r["sales_note_prompt_version"]},
            "signals": [dict(json.loads(s["signal"]), _signal_row_id=s["id"],
                             _extract_prompt_version=s["prompt_version"],
                             _filter_prompt_version=s["filter_prompt_version"]) for s in sigs],
            "prompt_versions": sorted({f"{v['step']}:{v['prompt_version']}" for v in versions}),
        })
    return out


# ---------------------------------------------------------------- project view (dashboard + digest)

LIFECYCLE_LABELS = {
    "pre_tender": "Pre-tender", "postponed": "Postponed", "tendered": "Tendered",
    "in_implementation": "In implementation", "completed": "Completed", "cancelled": "Cancelled",
}
STAKEHOLDER_LABELS = {
    "decision_body": "Decision body", "responsible_unit": "Responsible unit", "presenter": "Presenter",
    "contact": "Contact", "user_unit": "User unit", "contractor": "Contractor", "partner": "Partner",
    "other": "Other",
}
# genesis/engagement.py classifications, best first (digest + dashboard group by this)
CLASSIFICATIONS = ["act_now_urgent", "act_now", "monitor", "expired", "too_late", "tendered", "in_implementation"]
CLASSIFICATION_LABELS = {"act_now_urgent": "Act now - urgent", "act_now": "Act now", "monitor": "Monitor",
                         "expired": "Expired", "too_late": "Too late", "tendered": "Tendered",
                         "in_implementation": "In implementation"}


def _service_names():
    try:
        return {s["id"]: s["name"] for s in catmod.load()["services"]}
    except (OSError, ValueError, KeyError):
        return {}


def _month(iso):
    return (iso or "")[:7] or "?"


def window_text(start, end):
    if not start and not end:
        return "-"
    return f"{_month(start)} - {_month(end)}"


def opportunity_rows(conn, project_id, service_names=None):
    """Display dicts of the project's `opportunities` rows (best first), [] if none."""
    rows = project_opportunities(conn, project_id)
    if not rows:
        return []
    names = _service_names() if service_names is None else service_names
    out = []
    for o in rows:
        date_text = o.get("milestone_date_text") or (o.get("milestone_date") or "")[:10] or None
        out.append(dict(
            o, service=names.get(o["service_id"], o["service_id"]),
            milestone_label=(o.get("milestone") or "").replace("_", " ").capitalize(),
            date_text=tl.with_basis(date_text, o.get("milestone_basis")),
            basis_label=tl.basis_label(o.get("milestone_basis")),
            window=window_text(o.get("window_start"), o.get("window_end")),
            classification_label=CLASSIFICATION_LABELS.get(o["classification"], o["classification"]),
            confidence_text="-" if o.get("confidence") is None else f"{float(o['confidence']):.2f}",
            evidence=_j(o.get("evidence"), []) or []))
    return out


def opportunities_available(conn):
    """True when genesis/engagement.py has written any opportunity rows."""
    try:
        return conn.execute("SELECT 1 FROM opportunities LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError:
        return False


def _j(v, default):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default if v is None else v


def project_view(conn, row, detail=False):
    """Display dict of a project row (sqlite Row or dict): parsed JSON fields, labels and
    the 'confirmed / est. by source / est. by Genesis' texts, and the project's opportunity
    rows (genesis/engagement.py) best first. detail=True adds history, the decision
    timeline (signals + portal case history), facts vs estimates and all source links."""
    d = dict(row)
    d.pop("embedding", None)
    for key, default in (("timeline", None), ("timeline_basis", None), ("services_needed", []),
                         ("stakeholders", []), ("case_ids", []), ("engagement", None)):  # engagement: written by engagement.py
        d[key] = _j(d.get(key), default)
    d["timeline"] = d["timeline"] or None
    d["note"], d["action"] = parse_sales_note(d.get("sales_note"))
    d["stage_label"] = stage_label(d.get("current_stage"))
    d["lifecycle"] = d.get("lifecycle") or "pre_tender"
    d["lifecycle_label"] = LIFECYCLE_LABELS.get(d["lifecycle"], d["lifecycle"])
    d["active"] = d["lifecycle"] in ACTIVE_LIFECYCLES
    d["year"] = (d.get("earliest_date") or "")[:4] or None
    d["opportunities"] = opportunity_rows(conn, d["id"]) if d.get("id") is not None else []
    best = d["opportunities"][0] if d["opportunities"] else None
    # the project's class (genesis/engagement.py) wins over its best single opportunity
    pc = d.get("project_class")
    d["best_classification"] = (pc if pc in ("act_now", "monitor") else ("hidden" if pc else
                                (best["classification"] if best else None)))
    d["best_classification_label"] = {"act_now": "Act now", "monitor": "Monitor", "hidden": "Hidden"}.get(
        d["best_classification"], best["classification_label"] if best else None)
    # When = engagement window of the best opportunity; fallback: year of the earliest date
    d["when"] = best["window"] if best else (d["year"] or "-")
    d["budget_text"] = tl.budget_text(d.get("estimated_budget_eur"), d.get("budget_confidence"))
    proc, basis, _ = procurement_of(d)
    d["procurement"], d["procurement_basis_effective"] = proc, basis
    d["procurement_text"] = tl.with_basis(proc, basis)
    impl, impl_basis = tl.estimate_implementation(d["timeline"], d["timeline_basis"], proc)
    d["implementation_text"] = tl.with_basis(impl, impl_basis)
    d["stakeholder_lines"] = [f"{STAKEHOLDER_LABELS.get(s.get('role'), 'Other')}: {s.get('name')}"
                              for s in d["stakeholders"] if isinstance(s, dict) and s.get("name")]
    if detail:
        d["history"] = project_history(conn, d["id"])
        d["decision_timeline"] = decision_timeline(conn, d["id"], d["history"])
        d["facts"] = tl.facts_and_estimates(d)
        urls = [h["url"] for h in d["history"]] + [ev.get("source_url") for h in d["history"]
                                                    for ev in h["evidence"]]
        urls += [e["url"] for e in d["decision_timeline"]]
        d["sources"] = [u for u in dict.fromkeys(urls) if u]
    return d


# ---------------------------------------------------------------- dashboard queries

def list_projects(conn, stages=None, categories=None, min_score=None, statuses=None, lifecycles=None,
                  active=None, limit=500):
    """Projects sorted by score desc (unscored last), as display dicts (project_view).
    active=True -> only pre_tender/postponed; active=False -> only the others."""
    sql, params = "SELECT * FROM projects WHERE 1=1", []
    for col, vals in (("current_stage", stages), ("category", categories), ("status", statuses),
                      ("COALESCE(lifecycle, 'pre_tender')", lifecycles)):
        if vals:
            sql += f" AND {col} IN ({','.join('?' * len(vals))})"
            params += list(vals)
    if active is not None:
        act = sorted(ACTIVE_LIFECYCLES)
        sql += (f" AND COALESCE(lifecycle, 'pre_tender') {'IN' if active else 'NOT IN'}"
                f" ({','.join('?' * len(act))})")
        params += act
    if min_score:
        sql += " AND COALESCE(relevance_score, 0) >= ?"
        params.append(int(min_score))
    sql += " ORDER BY relevance_score IS NULL, relevance_score DESC, updated_at DESC, id LIMIT ?"
    params.append(int(limit))
    return [project_view(conn, r) for r in conn.execute(sql, params).fetchall()]


def get_project(conn, project_id):
    """Project display dict + history, decision timeline, facts/estimates, sources and
    feedback list, or None."""
    r = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if r is None:
        return None
    d = project_view(conn, r, detail=True)
    d["feedback"] = [dict(f) for f in conn.execute(
        "SELECT * FROM feedback WHERE project_id=? ORDER BY created_at DESC, id DESC", (project_id,))]
    return d


def filter_options(conn):
    """Distinct stages/categories/lifecycles present, for dashboard filters."""
    return {
        "stages": [r[0] for r in conn.execute(
            "SELECT DISTINCT current_stage FROM projects WHERE current_stage IS NOT NULL ORDER BY 1")],
        "categories": [r[0] for r in conn.execute(
            "SELECT DISTINCT category FROM projects WHERE category IS NOT NULL ORDER BY 1")],
        "lifecycles": [r[0] for r in conn.execute(
            "SELECT DISTINCT COALESCE(lifecycle, 'pre_tender') FROM projects ORDER BY 1")],
        "statuses": list(STATUSES),
    }
