"""Record / replay cache for LLM calls, and the per-run cost budget.

Cache key = sha256 of (model, prompt name, prompt version, rendered system, rendered user,
max_tokens). The same prompt on the same input gives the same answer (temperature 0), so a
pilot rerun with unchanged prompts replays every answer for $0, and offline tests can replay
recorded answers without a network or an API key (`ReplayLLM` in genesis/llm.py).

The cache is a small SQLite file of its own (default data/llm_cache.sqlite), separate from the
pipeline database, so it can be shared between pilot databases and kept as a CI artifact.

CostBudget enforces --max-cost-usd: before each paid call `reserve(estimate)` checks that the
money already spent plus the calls in flight plus this estimate stays within the cap; after the
call `settle(reserved, actual)` books the real cost. Thread-safe (calls run concurrently).
"""
import hashlib
import json
import sqlite3
import threading
from pathlib import Path

DEFAULT_CACHE = Path("data") / "llm_cache.sqlite"

# USD per 1M tokens (input, output) for the cost ESTIMATE before a call (the real cost comes
# from OpenRouter's usage.cost). Unknown models use "default" (deliberately pessimistic).
PRICES = {
    "openai/gpt-4.1-nano": (0.10, 0.40),
    "openai/gpt-4.1-mini": (0.40, 1.60),
    "openai/gpt-4.1": (2.00, 8.00),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "openai/gpt-4o": (2.50, 10.00),
    "default": (3.00, 15.00),
}
CHARS_PER_TOKEN = 3.0     # Finnish text tokenises densely; err on the high side


def cache_key(model, prompt_name, prompt_version, system, user, max_tokens):
    blob = json.dumps([model, prompt_name, prompt_version, system, user, max_tokens], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def estimate_cost(model, system, user, max_tokens, expected_out=None):
    """Upper-end USD estimate of one call: input tokens from the text length, output tokens
    = expected_out (default: a quarter of max_tokens, at least 300)."""
    pin, pout = PRICES.get(model, PRICES["default"])
    tin = (len(system) + len(user)) / CHARS_PER_TOKEN
    tout = expected_out if expected_out is not None else max(300, max_tokens // 4)
    return (tin * pin + tout * pout) / 1e6


class LLMCache:
    """Thread-safe key -> JSON response store. Use ':memory:' in tests."""

    def __init__(self, path=DEFAULT_CACHE):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS llm_cache (key TEXT PRIMARY KEY, model TEXT, prompt_name TEXT,"
            " prompt_version TEXT, response TEXT NOT NULL, cost_usd REAL, input_tokens INTEGER,"
            " output_tokens INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        self._conn.commit()

    def get(self, key):
        """(response dict, original cost_usd, input_tokens, output_tokens) or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT response, cost_usd, input_tokens, output_tokens FROM llm_cache WHERE key=?",
                (key,)).fetchone()
        if not row:
            return None
        return json.loads(row[0]), row[1], row[2], row[3]

    def put(self, key, model, prompt_name, prompt_version, response, cost_usd=None,
            input_tokens=None, output_tokens=None):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO llm_cache(key, model, prompt_name, prompt_version, response,"
                " cost_usd, input_tokens, output_tokens) VALUES (?,?,?,?,?,?,?,?)",
                (key, model, prompt_name, prompt_version, json.dumps(response, ensure_ascii=False),
                 cost_usd, input_tokens, output_tokens))
            self._conn.commit()

    def __len__(self):
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0]

    def close(self):
        with self._lock:
            self._conn.close()


class CostBudget:
    """Per-run spending cap in USD (None = no cap)."""

    def __init__(self, max_usd=None, spent=0.0):
        self.max_usd = None if max_usd is None else float(max_usd)
        self.spent = float(spent)
        self.reserved = 0.0
        self.exhausted = False
        self._lock = threading.Lock()

    def reserve(self, estimate):
        """True and the estimate is held if it fits under the cap; False (and exhausted) if not."""
        with self._lock:
            if self.max_usd is not None and self.spent + self.reserved + estimate > self.max_usd:
                self.exhausted = True
                return False
            self.reserved += estimate
            return True

    def settle(self, reserved, actual):
        with self._lock:
            self.reserved = max(0.0, self.reserved - reserved)
            self.spent += float(actual or 0.0)

    def remaining(self):
        if self.max_usd is None:
            return None
        return max(0.0, self.max_usd - self.spent - self.reserved)
