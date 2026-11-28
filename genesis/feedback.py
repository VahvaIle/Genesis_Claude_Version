"""Sales feedback and project status - all DB logic of the dashboard lives here so it is
testable without Streamlit.

Feedback is read by step 6 scoring (wrong/not_useful penalise, useful gives a bonus) and
exported monthly for prompt tuning (`export_feedback`).
"""
import json

from . import db as dbmod
from .merge import project_history, stage_label
from .score import parse_sales_note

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


# ---------------------------------------------------------------- dashboard queries

def list_projects(conn, stages=None, categories=None, min_score=None, statuses=None, limit=500):
    """Projects sorted by score desc (unscored last), as dicts with parsed note/action."""
    sql, params = "SELECT * FROM projects WHERE 1=1", []
    for col, vals in (("current_stage", stages), ("category", categories), ("status", statuses)):
        if vals:
            sql += f" AND {col} IN ({','.join('?' * len(vals))})"
            params += list(vals)
    if min_score:
        sql += " AND COALESCE(relevance_score, 0) >= ?"
        params.append(int(min_score))
    sql += " ORDER BY relevance_score IS NULL, relevance_score DESC, updated_at DESC, id LIMIT ?"
    params.append(int(limit))
    out = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d.pop("embedding", None)
        d["note"], d["action"] = parse_sales_note(d.get("sales_note"))
        d["stage_label"] = stage_label(d.get("current_stage"))
        d["year"] = (d.get("earliest_date") or "")[:4] or None
        out.append(d)
    return out


def get_project(conn, project_id):
    """Project dict + history + feedback list, or None."""
    r = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d.pop("embedding", None)
    d["note"], d["action"] = parse_sales_note(d.get("sales_note"))
    d["stage_label"] = stage_label(d.get("current_stage"))
    d["timeline"] = json.loads(d["timeline"]) if d.get("timeline") else None
    d["services_needed"] = json.loads(d["services_needed"]) if d.get("services_needed") else []
    d["history"] = project_history(conn, project_id)
    d["feedback"] = [dict(f) for f in conn.execute(
        "SELECT * FROM feedback WHERE project_id=? ORDER BY created_at DESC, id DESC", (project_id,))]
    return d


def filter_options(conn):
    """Distinct stages/categories present, for dashboard filters."""
    return {
        "stages": [r[0] for r in conn.execute(
            "SELECT DISTINCT current_stage FROM projects WHERE current_stage IS NOT NULL ORDER BY 1")],
        "categories": [r[0] for r in conn.execute(
            "SELECT DISTINCT category FROM projects WHERE category IS NOT NULL ORDER BY 1")],
        "statuses": list(STATUSES),
    }
