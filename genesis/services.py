"""Which services a project needs, and how much they matter to the company.

  project_type(project, signals=()) -> new_build | renovation | infrastructure | other
  services_for(project, catalogue) -> [service dict + "reason", "quote"]   (used by engage)
  best_weight(project, catalogue) -> float                                   (used by score)
  has_core(project, catalogue) -> bool

Services = the defaults for the project type (config/services.yaml project_types, reason
"typical for a <type> project") UNION the services the extraction model assigned with a
verbatim quote (signals' service_evidence / services_needed). Only catalogue ids count.
"""
import json
import re

TYPES = ("new_build", "renovation", "infrastructure", "other")
INFRA_CATEGORIES = {"infrastructure", "transport", "energy_environment"}
BUILDING_CATEGORIES = {"education_building", "health_social_building", "other_building", "housing"}
_RENOVATION = re.compile(r"peruskorja|perusparan|korjaus|saneera|renovat|refurbish|ombyggn|renover", re.I)
_INFRA = re.compile(r"\bkatu|kadun|katujen|puisto|raitio|silta|tunneli|street|tram|bridge|park\b|kunnallistekn", re.I)


def _j(v, default):
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def _get(p, k, default=None):
    try:
        v = p[k]
    except (KeyError, IndexError, TypeError):
        return default
    return default if v is None else v


def project_type(project, text=""):
    """Stored type if set (extraction), else from category and the project's name/summary."""
    t = _get(project, "project_type")
    if t in TYPES:
        return t
    cat = _get(project, "category", "other")
    blob = " ".join(str(x) for x in (_get(project, "name", ""), _get(project, "summary_en", ""), text or ""))
    if cat in INFRA_CATEGORIES:
        return "infrastructure"
    if cat in BUILDING_CATEGORIES:
        return "renovation" if _RENOVATION.search(blob) else "new_build"
    if _INFRA.search(blob):
        return "infrastructure"
    return "other"


def assigned(project):
    """[(id, quote or None)] the extraction assigned (project.services_needed: ids or dicts)."""
    out = []
    for s in _j(_get(project, "services_needed"), []):
        if isinstance(s, dict) and s.get("id"):
            out.append((s["id"], s.get("quote")))
        elif isinstance(s, str):
            out.append((s, None))
    return out


def services_for(project, catalogue):
    by_id = {s["id"]: s for s in catalogue["services"]}
    types = catalogue.get("project_types") or {}
    if not types:   # legacy catalogue: old behaviour
        from .engagement import _services_for
        return _services_for(project, catalogue)
    ptype = project_type(project)
    chosen, seen = [], set()
    for sid, quote in assigned(project):
        if sid in by_id and sid not in seen:
            seen.add(sid)
            chosen.append(dict(by_id[sid], reason="named in the source", quote=quote))
    for sid in types.get(ptype, []):
        if sid in by_id and sid not in seen:
            seen.add(sid)
            chosen.append(dict(by_id[sid], reason=f"typical for a {ptype.replace('_', ' ')} project", quote=None))
    # a construction project never also gets the catch-all "other" from its own defaults
    if any(s.get("core") for s in chosen):
        chosen = [s for s in chosen if s["id"] != "other" or s.get("quote")]
    return chosen


def best_weight(project, catalogue):
    svcs = services_for(project, catalogue)
    return max((float(s.get("weight", 1.0)) for s in svcs), default=float(
        (catalogue.get("company") or {}).get("other_weight", 0.2)))


def has_core(project, catalogue):
    return any(s.get("core") for s in services_for(project, catalogue))
