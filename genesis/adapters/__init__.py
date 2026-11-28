"""Source adapters. REGISTRY maps adapter names (used in config/sources/*.json) to classes."""
REGISTRY = {}


def register(cls):
    REGISTRY[cls.name] = cls
    return cls
