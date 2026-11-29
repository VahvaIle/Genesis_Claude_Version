# Genesis v2 build plan (Phases 1-3)

Source of the task: `genesis-build-prompt.md` (owner, 2026-11-29). Branch `genesis-v2`, draft PR into `main`.
Progress and current state: `docs/PROGRESS.md`. Assumptions and choices: `docs/DECISIONS.md`.

## Infrastructure first (needed by every step)

| Piece | Files | What |
|---|---|---|
| Replay / record LLM cache | `genesis/llm.py`, `genesis/llm_cache.py` | Cache key = sha256(model, prompt version, system, user). `ReplayLLM` (offline tests: cache or fixtures only, never the network). Pilot reruns with unchanged prompts cost $0. |
| Paid-call gate and cost cap | `genesis/llm.py`, `genesis/pipeline.py` | Real API client only with `--allow-paid`; `--max-cost-usd` (default 1.00) stops cleanly at the cap (outputs still written); `--max-docs` (default 200). |
| Cost ledger | `runs/cost_ledger.csv` | Running total; pilot refuses a run that would pass $10. |

## Phase 1

| Step | Files | Change |
|---|---|---|
| 1 Contact windows | new `genesis/dates.py`; `genesis/engagement.py`; `genesis/timeline.py`; `genesis/signals.py`; new `config/timing.yaml`; `genesis/db.py` (opportunities migration); new `genesis/notes.py` (sales note after engage); `genesis/pipeline.py` (step order) | Dates parsed with precision (year -> 1 Jul, half -> middle, quarter -> middle). Newer document wins per milestone. `window_start = max(est - lead, first_evidence)`, `window_end = est - min_prep`. Classes act_now, act_now_urgent, monitor, expired, too_late, tendered, in_implementation; "late" removed. Project class from service classes. Next step and sales note built from the same opportunity dates; LLM note validated against them (fallback: deterministic template). |
| 2 Show only actionable | `genesis/digest.py`, `genesis/feedback.py` (project_view), `dashboard.py` | Only Act now / Monitor shown; everything else stored with class and dates. |
| 3 Company profile + services | new `config/company_profile.yaml`, `config/services.yaml` (replaces `services.json`); `genesis/catalogue.py`; `genesis/engagement.py`; `genesis/score.py`; `prompts/extract.md` | Detailed construction taxonomy with cycle timing (anchor milestone + offset), lead time and supplier profile per service. Services from extraction (reason + quote) plus deterministic defaults per project type. Score x best company weight; no core service -> never Act now. |
| 4 Non-procurement items | new `genesis/relevance.py`; `prompts/extract.md`; `genesis/merge.py` | procurement_relevant / early_signal / not_relevant per signal (rules + model field); project inherits; early signals only under a filter, never Act now; not relevant excluded. |
| 5 Data hygiene | `genesis/signals.py` (deep links), new `genesis/budget.py`, `genesis/merge.py`, `prompts/same_project.md` | Exact source links (`#:~:text=` for item pages, `#page=N` for PDFs). Budget flags (company-wide, < EUR 50k, not one project) kept out of totals. Same case ID merges only with shared scope (site/deliverable); otherwise split. |

Then the first capped pilot (`genesis/pilot.py`, `.github/workflows/pilot.yml`, `runs/pilot_sample.json`).

## Phase 2

| Step | Files | Change |
|---|---|---|
| 6 Dashboard | new `genesis/dashboard_html.py`, `genesis/projects_json.py`, `schemas/projects.schema.json` | `output/projects.json` + self-contained `output/dashboard.html` (no external requests, works at 400 px). |
| 7 Feedback | `genesis/feedback.py`, `genesis/db.py`, dashboard | relevant / not relevant / already known. Static HTML stores clicks locally and exports a JSON file; `python -m genesis.feedback import` loads it; Streamlit writes directly. `feedback_metrics` in reports. |

## Phase 3

| Step | Files | Change |
|---|---|---|
| 8 Pilot loop | `genesis/pilot.py`, `genesis/run_report.py` | Same sample, <= $1/run, until KPIs 1, 2, 5 and all run-report checks pass. `runs/<ts>/report.md`, `runs/history.csv`. |

Phase 4 (filter recall, full crawl, weekly monitoring) is not started without the owner's approval.
