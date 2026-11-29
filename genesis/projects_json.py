"""output/projects.json: everything the sales dashboard shows (schema: schemas/projects.schema.json).

Only SHOWN projects (projects.project_class act_now / monitor) and, inside them, only service
rows whose class is shown (act_now, act_now_urgent, monitor) are exported, so no hidden class can
reach the dashboard. Every service row carries its supplier profile (config/services.yaml) and
the action text built from the same window dates as the table and the next step.
"""
import datetime as dt
import json
from pathlib import Path

from . import catalogue as catmod
from .merge import decision_timeline, project_history, stage_label
from .services import project_type, services_for

SHOWN_SERVICE = ("act_now_urgent", "act_now", "monitor")
CONTACT_ROLES = ("contact", "responsible_unit", "presenter", "decision_body")


def _j(v, default):
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def action(o):
    cls = o["classification"]
    if cls == "act_now_urgent":
        return f"Contact now - urgent (window closes {o['window_end'][:7]})"
    if cls == "act_now":
        return f"Contact now (window closes {o['window_end'][:7]})"
    if cls == "monitor":
        return f"Contact from {o['window_start'][:7]}"
    return ""


def _basis(b):
    return "stated in source" if b in ("confirmed", "source_estimate") else "Genesis estimate"


def project_entry(conn, p, cat, today):
    by_id = catmod.by_id(cat)
    svcs = {s["id"]: s for s in services_for(p, cat)}
    eng = _j(p["engagement"], {}) or {}
    stakeholders = _j(p["stakeholders"], [])
    from .notes import _NOT_A_CONTACT
    contacts = [{"role": s["role"], "name": s["name"]} for s in stakeholders
                if isinstance(s, dict) and s.get("role") in CONTACT_ROLES and s.get("name")
                and not _NOT_A_CONTACT.search(s["name"].strip())]
    contacts.sort(key=lambda s: CONTACT_ROLES.index(s["role"]))
    contacts = contacts[:6]
    rows = []
    for o in conn.execute("SELECT * FROM opportunities WHERE project_id=? ORDER BY COALESCE(milestone_date,'9999')",
                          (p["id"],)):
        if o["classification"] not in SHOWN_SERVICE:
            continue
        s = svcs.get(o["service_id"]) or by_id.get(o["service_id"]) or {"name": o["service_id"], "core": False}
        rows.append({
            "service_id": o["service_id"], "service": s.get("name", o["service_id"]), "core": bool(s.get("core")),
            "tender_date": o["milestone_date"], "tender_date_text": o["milestone_date_text"],
            "basis": _basis(o["milestone_basis"]), "precision": o["precision"],
            "window_start": o["window_start"], "window_end": o["window_end"], "class": o["classification"],
            "action": action(o), "supplier_profile": s.get("supplier_profile") or "",
            "contacts": contacts, "confidence": float(o["confidence"] or 0), "reasoning": o["reasoning"]})
    history = project_history(conn, p["id"])
    timeline = [{"date": (e["date"] or "")[:10], "body": e.get("body"), "label": e.get("label") or "",
                 "quote": e.get("quote"), "url": e.get("url")} for e in decision_timeline(conn, p["id"], history)]
    sources = list(dict.fromkeys([h["url"] for h in history if h.get("url")]
                                 + [e["url"] for e in timeline if e.get("url")]))
    best = eng.get("best") or {}
    tender_dates = [r["tender_date"] for r in rows if r["tender_date"]]
    first_tender = min(rows, key=lambda r: r["tender_date"] or "9999") if rows else None
    note = _j(p["sales_note"], {}) or {}
    budget = p["estimated_budget_eur"]
    core = [r["service_id"] for r in rows if r["core"]]
    return {
        "id": p["id"], "score": int(p["relevance_score"] or 0), "name": p["name"],
        "main_source_url": sources[0] if sources else None, "org": p["org"], "unit": p["department"],
        "stage": p["current_stage"] or "need_identified", "stage_label": stage_label(p["current_stage"]) or "",
        "project_type": project_type(p), "class": p["project_class"], "urgent": bool(eng.get("urgent")),
        "core_services": list(dict.fromkeys(core)),
        "services_label": list(dict.fromkeys(r["service"] for r in rows if r["core"])),
        "earliest_tender_date": min(tender_dates) if tender_dates else None,
        "earliest_tender_text": first_tender["tender_date_text"] if first_tender else None,
        "contact_window": {"start": best.get("window_start"), "end": best.get("window_end")},
        "budget": {"amount_eur": budget, "basis": ("confirmed" if p["budget_confidence"] == "stated" else "estimated")
                   if budget else None, "flagged": False, "flag_reason": None},
        "description": p["summary_en"], "next_step": eng.get("next_step") or note.get("action"),
        "sales_note": note.get("note"), "services": rows, "timeline": timeline, "sources": sources,
    }


def build(conn, cat=None, today=None, documents_covered=None):
    cat = cat or catmod.load()
    today = today or dt.date.today().isoformat()
    projects = [project_entry(conn, p, cat, today) for p in conn.execute(
        "SELECT * FROM projects WHERE project_class IN ('act_now','monitor') AND status != 'dismissed'"
        " ORDER BY COALESCE(relevance_score, 0) DESC, id")]
    projects = [p for p in projects if p["services"]]
    by_type = {t: 0 for t in ("new_build", "renovation", "infrastructure", "other")}
    for p in projects:
        by_type[p["project_type"]] += 1
    if documents_covered is None:
        documents_covered = conn.execute("SELECT COUNT(*) FROM raw_documents WHERE read_at IS NOT NULL").fetchone()[0]
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "run_date": str(today)[:10], "documents_covered": int(documents_covered),
        "summary": {"active": len(projects), "act_now": sum(p["class"] == "act_now" for p in projects),
                    "urgent": sum(p["class"] == "act_now" and p["urgent"] for p in projects),
                    "monitor": sum(p["class"] == "monitor" for p in projects), "by_type": by_type,
                    "confirmed_budget_eur": float(sum(p["budget"]["amount_eur"] or 0 for p in projects
                                                      if p["budget"]["basis"] == "confirmed"
                                                      and not p["budget"]["flagged"]))},
        "projects": projects,
    }


def write(data, out_dir="output"):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "projects.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
