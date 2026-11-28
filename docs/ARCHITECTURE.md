# Genesis AI — signal pipeline architecture (v1)

Implements `Public Sector Signal Agent – Workflow Spec` (2026-11-28) with these v1 decisions:
**OpenRouter** for all AI calls, **no Hilma**, **SQLite** storage (`data/genesis.sqlite`), **Helsinki only**.

## v2 goals (business brief, 2026-11-28)

Find future public-sector projects **before tendering**, Helsinki first, then Espoo, Vantaa, all
municipalities, wellbeing services counties, the whole public sector. Backfill **3–4 years**
(2023 → today) to reconstruct project timelines. Per project: name, description, budget,
responsible organisation + stakeholders, decision history/timeline, current stage, estimated
procurement and implementation dates, early-engagement potential, source links. Consolidate
across documents; separate **facts from estimates**; separate **active pre-tender** projects from
completed / cancelled / already-tendered ones. Cheap (rules before AI), fast, incremental,
scalable (new organisation = config or one adapter), measured (accuracy, coverage, cost, speed).

Key design choices:
- **Queue-driven collection** (`crawl_queue`): adapters enqueue archive → meeting → item → attachment
  URLs. Each run drains a bounded number by priority, so a multi-year backfill spreads over runs.
- **Source adapters** (`genesis/adapters/`): one per portal *system*; organisations are config
  (`config/sources/*.json`). Helsinki decisions portal = `helsinki_ahjo`; budget/investment books = `helsinki_finance`.
- **Case ID (diaarinumero) first**: Helsinki item pages carry the case ID and the full decision
  history across bodies. Documents/signals with the same case ID are linked deterministically;
  the AI merge check is only for cross-case matches.
- **Deterministic pre-filter on item titles** (`genesis/rules.py`) before any AI: elections,
  meeting formalities, appeals, personnel, statements… are dropped by rule.
- **Lifecycle** (`signals.LIFECYCLES`) separates active pre-tender opportunities from the rest.
  **Basis** fields mark each date/budget as stated by the source, estimated by the source, or
  `system_estimate` (our rule-based guess, e.g. procurement ≈ N months after planning approval).
- **Evaluation** (`genesis/evaluate.py`): cost/speed from `llm_calls`/`runs`; precision and
  missed-project audits with a stronger judge model on random samples; coverage against the
  project rows of the city's own investment programme.

## Steps and modules

| # | Step | Module | Entry point | Reads rows where | Writes |
|---|------|--------|-------------|------------------|--------|
| 1 | Collect | `genesis/collect.py` (+ `helsinki.py`, `genesis/fetch.py`) | `run(conn, limit=120, get=None) -> dict` | — | `raw_documents` (dedupe on `content_hash`), raw bytes in `data/raw/` (gitignored), crawl frontier in `state['helsinki_frontier']` |
| 2 | Read | `genesis/read.py` | `run(conn, limit=None) -> dict` | `raw_documents.read_at IS NULL` | `raw_documents.text/read_at/read_error`, `document_chunks` (one per agenda item / section) |
| 3 | Filter | `genesis/filter.py` | `run(conn, llm, limit=None) -> dict` | `document_chunks.filtered_at IS NULL` | `keyword_hit`, `filter_result` JSON, `filter_prompt_version`, `filtered_at` |
| 4 | Extract | `genesis/extract.py` | `run(conn, llm, catalogue, limit=None) -> dict` | relevant chunks with `extracted_at IS NULL` | `signals` (validated with `genesis.signals.validate_signal`), `extracted_at` / `extract_error` |
| 5 | Merge | `genesis/merge.py` | `run(conn, llm, limit=None) -> dict` | `signals.merged_at IS NULL` | `projects`, `project_signals`, `merged_at` |
| 6 | Score & send | `genesis/score.py`, `genesis/digest.py`, `dashboard.py` | `score.run(conn, llm, catalogue) -> dict`, `digest.build(conn, ...)` | projects with `scored_at IS NULL OR updated_at > scored_at` | `relevance_score`, `sales_note`, `scored_at`; digest files; `feedback` |

`genesis/pipeline.py` runs the steps in order for the daily job; every step is idempotent and re-runnable.
Each `run` returns a small JSON-serialisable stats dict (counts, errors) that the pipeline stores in `runs.stats`.

## Shared foundation (do not change without coordinating)

- `genesis/db.py` — schema, `connect(path)`, `now()`, `get_state/set_state`. Use `db.connect(":memory:")` in tests.
- `genesis/signals.py` — the signal contract: `STAGES`, `CATEGORIES`, `validate_signal(...)`, `quote_in_source`, `parse_earliest_date`, `earliest_date`.
- `genesis/llm.py` — `LLM(conn).call_json(step, prompt_name, ref=..., **placeholders) -> dict`, raises `LLMError` (`.fatal` means stop the run: auth/credits). `FakeLLM(conn, responder)` for tests. Every call is logged to `llm_calls`.
- `genesis/catalogue.py` + `config/services.json` — service catalogue (PLACEHOLDER content until the business fills it in).
- `prompts/*.md` — versioned prompts (`version:` line). Bump the version when changing a prompt.

Models: prompt `model: fast` → `OPENROUTER_FAST_MODEL` (default `openai/gpt-4.1-nano`); `model: smart` → `OPENROUTER_MODEL` (default `openai/gpt-4.1-mini`).

## Conventions

- Python 3.11+ (CI) / 3.15 (local). Tests use `unittest` under `tests/`, run with
  `python -m unittest discover -s tests -t .` (plus legacy `python -m unittest test_agent`).
- Tests never hit the network or a real LLM: use `FakeLLM` and fake `get` functions.
- Prefer stdlib / pure-Python dependencies (the dev machine blocks some compiled extensions).
- Never store or print API keys. Avoid storing personal contact details beyond role/unit.
