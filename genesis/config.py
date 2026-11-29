"""Owner-editable YAML config (config/*.yaml): timing, services, company profile."""
from functools import lru_cache
from pathlib import Path

import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@lru_cache(maxsize=None)
def _load(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load(name, path=None):
    """config/<name>.yaml as a dict (cached; callers must not mutate it - deep-copy first)."""
    return _load(str(Path(path) if path else CONFIG_DIR / f"{name}.yaml"))


def timing(path=None):
    return load("timing", path)
