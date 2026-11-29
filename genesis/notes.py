"""Next step and sales note, written AFTER engage from the same dates and class.

The table, the next step and the sales note must never disagree, so:
- `next_step(...)` is deterministic: built from the project's best opportunity (the one its
  class comes from) and the people named in the source.
- the LLM only writes the "why" (2 sentences). It is given the allowed dates; any other date in
  its text (a year, month, quarter or half-year) makes us replace the note with a template.
- `dates_consistent(text, allowed)` is the same check, reused by the pilot report.

Only shown projects (project_class act_now / monitor) get a note; hidden projects keep none.
projects.sales_note = JSON {"note", "action", "dates", "source": "llm" | "template"}.
"""
import json
import re

from . import db as dbmod
from .llm import BudgetExceeded, LLMError

PROMPT = "sales_note_engaged"
CLASS_LABELS = {"act_now": "Act now", "act_now_urgent": "Act now - urgent", "monitor": "Monitor"}
ROLE_ORDER = ("contact", "responsible_unit", "presenter", "user_unit", "decision_body")
# generic labels and elected members are not people to contact for a sale
_NOT_A_CONTACT = re.compile(r"^(esittelijä|presenter|föredragande)$|valtuutettu|ledamot|councillor|kaupunginjohtaja$", re.I)

_DATE_TOKEN = re.compile(r"\b(?:Q[1-4]\s*/?\s*)?(?:19|20)\d{2}(?:\s*-\s*(?:H[12]|Q[1-4]|0[1-9]|1[0-2]))?\b"
                         r"|\bH[12]\s*(?:19|20)\d{2}\b", re.I)
MONTHS = ("january|february|march|april|may|june|july|august|september|october|november|december")
_MONTH_WORD = re.compile(rf"\b({MONTHS})\b", re.I)


def _j(v, default):
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def _month(iso):
    return (iso or "")[:7]


def who_to_contact(stakeholders, org=None):
    """Best named contact: presenter / contact person, else the responsible unit, else the
    decision body, else the organisation."""
    people = [s for s in stakeholders or [] if isinstance(s, dict) and s.get("name")
              and not _NOT_A_CONTACT.search(s["name"].strip())]
    for role in ROLE_ORDER:
        for s in people:
            if s.get("role") == role:
                return s["name"]
    return org or "the responsible unit"


def allowed_dates(best):
    """The only date strings a note may contain for this opportunity."""
    vals = set()
    for k in ("window_start", "window_end", "milestone_date"):
        if best.get(k):
            vals.update({best[k][:7], best[k][:4], best[k][:10]})
    t = best.get("milestone_date_text")
    if t:
        vals.add(t)
        vals.update(re.findall(r"(?:19|20)\d{2}", t))
    return sorted(vals)


def next_step(best, project_class, urgent, stakeholders, org, service_name):
    """'Contact <who> now ...' / 'Contact <who> from YYYY-MM ...' from the best opportunity."""
    who = who_to_contact(stakeholders, org)
    if project_class == "act_now":
        tag = "now (urgent)" if urgent and best.get("classification") == "act_now_urgent" else "now"
        return (f"Contact {who} {tag} about {service_name}: the contact window closes "
                f"{_month(best['window_end'])}, before the estimated tender {best.get('milestone_date_text') or _month(best.get('milestone_date'))}.")
    if project_class == "monitor" and best.get("classification") in ("act_now", "act_now_urgent"):
        return (f"Monitor: {service_name} is not a core service; its contact window with {who} is open until "
                f"{_month(best['window_end'])} (estimated tender {best.get('milestone_date_text') or _month(best.get('milestone_date'))}).")
    if project_class == "monitor":
        return (f"Contact {who} from {_month(best['window_start'])} about {service_name} "
                f"(estimated tender {best.get('milestone_date_text') or _month(best.get('milestone_date'))}).")
    return None


def dates_consistent(text, allowed):
    """True when every date-like token in `text` is one of the allowed values (or a part of one)."""
    if not text:
        return True
    if _MONTH_WORD.search(text):
        return False
    allowed = set(allowed or ())
    for tok in _DATE_TOKEN.findall(text):
        t = re.sub(r"\s+", "", tok)
        if t not in allowed and not any(t in a for a in allowed):
            return False
    return True


def template_note(p, best, project_class, service_name):
    what = p["name"]
    when = {"act_now": "The contact window is open now",
            "monitor": "The contact window has not opened yet"}.get(project_class, "")
    budget = ""
    if p["estimated_budget_eur"] and not p["budget_flag"]:
        budget = f" with a budget of EUR {p['estimated_budget_eur'] / 1e6:.1f}M"
    return (f"{what}{budget} needs {service_name}, which the company provides. "
            f"{when}, so early dialogue can still shape the tender.").strip()


def run(conn, llm=None, catalogue=None, today=None, service_names=None):
    """Write next step + sales note for every shown project; clear them for hidden ones."""
    stats = {"projects": 0, "llm_notes": 0, "template_notes": 0, "rejected_dates": 0, "llm_errors": 0,
             "stopped_at_cap": False, "cleared": 0}
    names = service_names or {s["id"]: s.get("name", s["id"]) for s in (catalogue or {}).get("services", [])}
    rows = conn.execute("SELECT * FROM projects WHERE status != 'dismissed' ORDER BY id").fetchall()
    for p in rows:
        eng = _j(p["engagement"], {}) or {}
        cls = p["project_class"]
        if cls not in ("act_now", "monitor") or not eng.get("best"):
            if p["sales_note"]:
                conn.execute("UPDATE projects SET sales_note=NULL WHERE id=?", (p["id"],))
                stats["cleared"] += 1
            continue
        stats["projects"] += 1
        best = eng["best"]
        svc = names.get(best["service_id"], best["service_id"].replace("_", " "))
        stakeholders = _j(p["stakeholders"], [])
        step = next_step(best, cls, eng.get("urgent"), stakeholders, p["org"], svc)
        allowed = allowed_dates(best)
        note, source = None, "template"
        if llm is not None and not stats["stopped_at_cap"]:
            values = dict(
                project_json={"name": p["name"], "organization": p["org"], "department": p["department"],
                              "category": p["category"], "stage": p["current_stage"], "summary_en": p["summary_en"],
                              "services_needed": _j(p["services_needed"], []),
                              "budget_eur": None if p["budget_flag"] else p["estimated_budget_eur"]},
                class_label=CLASS_LABELS.get(best.get("classification"), cls), service=svc,
                tender_text=best.get("milestone_date_text") or best.get("milestone_date") or "unknown",
                tender_basis={"confirmed": "stated in the source", "source_estimate": "estimate stated in the source",
                              "system_estimate": "Genesis estimate"}.get(best.get("milestone_basis"), "estimate"),
                window_start=best.get("window_start") or "-", window_end=best.get("window_end") or "-",
                next_step=step, allowed_dates=", ".join(allowed) or "none")
            try:
                ans = llm.call_json("sales_note", PROMPT, ref=f"project:{p['id']}", max_tokens=400, **values)
                text = ans.get("sales_note") if isinstance(ans, dict) else None
                if isinstance(text, str) and text.strip():
                    if dates_consistent(text, allowed):
                        note, source = text.strip(), "llm"
                    else:
                        stats["rejected_dates"] += 1
            except BudgetExceeded:
                stats["stopped_at_cap"] = True
            except LLMError as e:
                stats["llm_errors"] += 1
                if e.fatal:
                    stats["stopped_at_cap"] = True
        if note is None:
            note = template_note(p, best, cls, svc)
        stats["llm_notes" if source == "llm" else "template_notes"] += 1
        eng["next_step"] = step
        conn.execute("UPDATE projects SET sales_note=?, engagement=?, sales_note_prompt_version=? WHERE id=?",
                     (json.dumps({"note": note, "action": step, "dates": allowed, "source": source},
                                 ensure_ascii=False), json.dumps(eng, ensure_ascii=False),
                      PROMPT if source == "llm" else "template", p["id"]))
    conn.commit()
    return stats
