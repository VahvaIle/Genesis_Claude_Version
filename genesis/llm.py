"""OpenRouter JSON calls with per-call logging, plus a fake client for tests.

Prompts live in prompts/<name>.md (version-controlled, not in code):

    version: filter-v1
    model: fast            # fast | smart  (see MODELS)
    === system ===
    ...system text...
    === user ===
    ...user text with {{placeholders}}...

Placeholders use {{name}} so JSON braces in prompts need no escaping.

Concurrency: call_json may run in worker threads (genesis/parallel.py) once
`buffer_logs(True)` is on - llm_calls rows are then kept in an in-memory list
(lock-protected) and written by the main thread with `flush_logs()`, because a
sqlite connection must only be used from the thread that owns it.
"""
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import db as dbmod

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# Cheap model first, smart model only where needed (spec: cost control).
MODELS = {
    "fast": lambda: os.getenv("OPENROUTER_FAST_MODEL", "").strip() or "openai/gpt-4.1-nano",
    "smart": lambda: os.getenv("OPENROUTER_MODEL", "").strip() or "openai/gpt-4.1-mini",
    # Evaluation only (stronger, more expensive; used on small random samples).
    "judge": lambda: os.getenv("OPENROUTER_JUDGE_MODEL", "").strip() or "openai/gpt-4.1",
}


class LLMError(Exception):
    """Raised when a call fails or returns unusable JSON. `fatal` = stop the run (auth/credits)."""

    def __init__(self, message, fatal=False, status_code=None):
        super().__init__(message)
        self.fatal = fatal
        self.status_code = status_code


@dataclass
class Prompt:
    name: str
    version: str
    model_role: str
    system: str
    user: str

    def render(self, **values):
        def fill(template):
            def sub(m):
                key = m.group(1)
                if key not in values:
                    raise KeyError(f"prompt {self.name} needs {{{{{key}}}}}")
                v = values[key]
                return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            return re.sub(r"\{\{(\w+)\}\}", sub, template)
        return fill(self.system), fill(self.user)


def load_prompt(name, prompt_dir=PROMPT_DIR):
    text = (Path(prompt_dir) / f"{name}.md").read_text(encoding="utf-8")
    head, _, rest = text.partition("=== system ===")
    system, _, user = rest.partition("=== user ===")
    meta = dict(re.findall(r"^(\w+):\s*(\S+)", head, re.M))
    if not system.strip() or not user.strip() or "version" not in meta:
        raise ValueError(f"prompts/{name}.md is missing version, system or user section")
    return Prompt(name, meta["version"], meta.get("model", "smart"), system.strip(), user.strip())


class LLM:
    """Usage: data = llm.call_json("filter", "filter", ref="chunk:12", org=..., text=...)

    Returns the parsed JSON object (dict). Raises LLMError. Logs every call to llm_calls.
    """

    def __init__(self, conn, client=None, prompt_dir=PROMPT_DIR):
        self.conn = conn
        self.prompt_dir = prompt_dir
        self._client = client
        self._lock = threading.Lock()
        self._log_buffer = None   # list of pending llm_calls rows while buffering

    def buffer_logs(self, on=True):
        """Thread-safe mode: on=True buffers llm_calls rows in memory (call flush_logs()
        from the connection's thread); on=False flushes and returns to direct writes."""
        if on:
            with self._lock:
                if self._log_buffer is None:
                    self._log_buffer = []
        else:
            self.flush_logs()
            with self._lock:
                self._log_buffer = None

    def flush_logs(self):
        """Write buffered llm_calls rows (main thread only). Returns the number written."""
        with self._lock:
            rows, self._log_buffer = (self._log_buffer, []) if self._log_buffer else (None, self._log_buffer)
        if rows:
            self.conn.executemany(_LOG_SQL, rows)
        return len(rows or ())

    @property
    def client(self):
        with self._lock:
            return self._make_client()

    def _make_client(self):
        if self._client is None:
            from openai import OpenAI
            key = os.getenv("OPENROUTER_API_KEY", "").strip()
            if not key:
                raise LLMError("OPENROUTER_API_KEY is required for AI steps", fatal=True)
            self._client = OpenAI(api_key=key, base_url=OPENROUTER_BASE_URL, timeout=120.0, max_retries=2)
        return self._client

    def prompt(self, name):
        return load_prompt(name, self.prompt_dir)

    def call_json(self, step, prompt_name, *, ref=None, max_tokens=4000, **values):
        prompt = self.prompt(prompt_name)
        system, user = prompt.render(**values)
        model = MODELS[prompt.model_role]()
        started = time.monotonic()
        usage = None
        try:
            for attempt in range(2):  # one retry on invalid JSON
                resp = self.client.chat.completions.create(
                    model=model, temperature=0, max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    extra_body={"usage": {"include": True}},
                )
                usage = getattr(resp, "usage", None)
                content = resp.choices[0].message.content or ""
                try:
                    data = json.loads(content)
                except json.JSONDecodeError:
                    if attempt:
                        raise LLMError("model returned invalid JSON twice")
                    continue
                if not isinstance(data, dict):
                    raise LLMError("model returned JSON that is not an object")
                self._log(step, model, prompt, usage, started, ok=True, ref=ref)
                return data
        except LLMError as e:
            self._log(step, model, prompt, usage, started, ok=False, error=str(e), ref=ref)
            raise
        except Exception as e:  # openai.APIStatusError etc. — never log credentials
            code = getattr(e, "status_code", None)
            msg = f"{type(e).__name__} (HTTP {code or 'n/a'})"
            self._log(step, model, prompt, usage, started, ok=False, error=msg, ref=ref)
            raise LLMError(msg, fatal=code in {401, 402, 403, 404}, status_code=code) from e

    def _log(self, step, model, prompt, usage, started, ok, error=None, ref=None):
        row = (step, model, prompt.name, prompt.version,
               getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None),
               getattr(usage, "cost", None), int((time.monotonic() - started) * 1000),
               int(ok), error, ref, dbmod.now())
        with self._lock:
            if self._log_buffer is not None:
                self._log_buffer.append(row)
                return
        self.conn.execute(_LOG_SQL, row)


_LOG_SQL = ("INSERT INTO llm_calls(step, model, prompt_name, prompt_version, input_tokens, output_tokens,"
            " cost_usd, latency_ms, ok, error, ref, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)")


class FakeLLM(LLM):
    """Test double. `responder(prompt_name, values) -> dict` (or raise LLMError).

    Renders the real prompt (so missing placeholders fail tests) and logs calls like LLM.
    """

    def __init__(self, conn, responder, prompt_dir=PROMPT_DIR):
        super().__init__(conn, client=object(), prompt_dir=prompt_dir)
        self.responder = responder
        self.calls = []

    def call_json(self, step, prompt_name, *, ref=None, max_tokens=4000, **values):
        prompt = self.prompt(prompt_name)
        prompt.render(**values)
        with self._lock:
            self.calls.append((prompt_name, values))
        started = time.monotonic()
        try:
            data = self.responder(prompt_name, values)
        except LLMError as e:
            self._log(step, "fake", prompt, None, started, ok=False, error=str(e), ref=ref)
            raise
        self._log(step, "fake", prompt, None, started, ok=True, ref=ref)
        return data
