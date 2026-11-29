"""Service catalogue used by extract, engage, score and the dashboard.

Default: config/services.yaml (services, project_types) merged with config/company_profile.yaml
(core services and weights). Each service dict gets "weight" and "core". A path to an older
JSON catalogue (tests/fixtures/legacy_services.json) still loads as is.
"""
import copy
import json
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config"
DEFAULT_PATH = CONFIG / "services.yaml"
PROFILE_PATH = CONFIG / "company_profile.yaml"


def load(path=DEFAULT_PATH, profile_path=PROFILE_PATH):
    path = Path(path)
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    cat = yaml.safe_load(path.read_text(encoding="utf-8"))
    prof = yaml.safe_load(Path(profile_path).read_text(encoding="utf-8")) if profile_path else {}
    cat = copy.deepcopy(cat)
    core = set(prof.get("core_services") or [])
    for s in cat["services"]:
        s["core"] = s["id"] in core
        s["weight"] = float(prof.get("core_weight", 1.0) if s["core"] else prof.get("other_weight", 0.2))
        s["supplier_profile"] = " ".join(str(s.get("supplier_profile") or "").split())
    cat["company"] = prof
    return cat


def service_ids(cat):
    return {s["id"] for s in cat["services"]}


def by_id(cat):
    return {s["id"]: s for s in cat["services"]}


def for_prompt(cat):
    """Compact, stably ordered text form of the catalogue for prompts."""
    lines = []
    for s in cat["services"]:
        refs = f" (references: {', '.join(s['references'])})" if s.get("references") else ""
        kw = f" [e.g. {', '.join(s['keywords'][:6])}]" if s.get("keywords") else ""
        lines.append(f"- {s['id']}: {s['name']}{refs}{kw}")
    return "\n".join(lines)
