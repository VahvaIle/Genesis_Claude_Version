"""Source adapters. REGISTRY maps adapter names (used in config/sources/*.json) to classes.

Each adapter module registers itself with @register when imported; `load_all()` imports
every module in this package, so a new adapter only needs a new file here.
"""
import importlib
import pkgutil

REGISTRY = {}


def register(cls):
    REGISTRY[cls.name] = cls
    return cls


def load_all():
    for mod in pkgutil.iter_modules(__path__):
        if mod.name != "base":
            importlib.import_module(f"{__name__}.{mod.name}")
    return REGISTRY
