"""Service catalogue (config/services.json) used by extract, score and sales note."""
import json
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "services.json"


def load(path=DEFAULT_PATH):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def service_ids(cat):
    return {s["id"] for s in cat["services"]}


def for_prompt(cat):
    """Compact, stably ordered text form of the catalogue for prompts."""
    lines = []
    for s in cat["services"]:
        refs = f" (references: {', '.join(s['references'])})" if s.get("references") else ""
        lines.append(f"- {s['id']}: {s['name']}{refs}")
    return "\n".join(lines)
