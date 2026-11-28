# Genesis — public-sector project intelligence

Finds future Finnish public-sector projects **before they are tendered**, so clients can engage
early (pre-procurement market dialogue). Helsinki is the MVP; the architecture is built to add
Espoo, Vantaa, all municipalities, wellbeing services counties and the wider public sector.

The system reads official decision documents (minutes, agendas, decisions, project plans, budget
books and investment programmes), extracts project signals with evidence quotes, consolidates them
into one record per real project with its decision history, and computes per-opportunity
**engagement windows** (Act now / Monitor / Late opportunity / Too late).

## How it works

```
collect ─► read ─► filter ─► extract ─► merge ─► score ─► engage ─► digest / dashboard
 (code)   (code)  rules →    smart     case ID   rules    rules      weekly email,
                  keyword →  model     first,    + note   (no AI)    Streamlit,
                  fast model           then AI                       evaluation
```

| Step | What | AI? |
|---|---|---|
| collect | Queue-driven crawl of source adapters (`config/sources/*.json`). Helsinki decisions portal: every meeting of the configured bodies, 2023 → now; budget books with investment programmes. Never re-fetches identical content. | no |
| read | Text extraction, one chunk per agenda item; table-aware chunks for investment programmes. | no |
| filter | Title rules → keyword gate → cheap model. Most text stops here. | cheap |
| extract | Project card per future project: stage, lifecycle, timeline (stated vs estimated), budget, stakeholders, exact evidence quotes (verified against the source). | smart |
| merge | Same case ID (diaarinumero) → same project, no AI; otherwise similarity + cheap-model check. Full decision timeline per project. | cheap, rarely |
| score | Deterministic relevance score; short sales note for active projects. | smart, few |
| engage | Milestones, lead time, engagement window and classification per opportunity, with reasoning, evidence and confidence. | no |

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/EVALUATION.md](docs/EVALUATION.md),
[docs/ENGAGEMENT.md](docs/ENGAGEMENT.md).

## Run locally

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt   # Windows: .venv\Scripts\...
python -m unittest discover -s tests -t .
python -m genesis.pipeline --no-ai --limit 200        # collect + read only, free
export OPENROUTER_API_KEY=...                         # then the full pipeline:
python -m genesis.pipeline --limit 200 --digest
python -m genesis.evaluate --db data/genesis.sqlite    # add --no-judge to skip AI judging
streamlit run dashboard.py                             # pip install -r requirements-dashboard.txt
```

Models (OpenRouter): `OPENROUTER_FAST_MODEL` (default `openai/gpt-4.1-nano`),
`OPENROUTER_MODEL` (default `openai/gpt-4.1-mini`), `OPENROUTER_JUDGE_MODEL` (evaluation,
default `openai/gpt-4.1`). Concurrency: `GENESIS_LLM_WORKERS` (default 8).

## GitHub Actions

`.github/workflows/radar.yml` runs daily at ~06:00 Helsinki time and on demand.
- Collection runs every day for free; AI steps run when dispatched with `ai=true`, or daily once the
  repository variable `AI_ENABLED=true` is set. Requires the `OPENROUTER_API_KEY` secret.
- The SQLite database is kept as a release asset (`data-<branch>`), restored at the start and saved
  at the end of every run; each step resumes where it stopped.
- Weekly digest on Mondays (email via `DIGEST_TO`/`SMTP_*`, Slack via `SLACK_WEBHOOK_URL`).
- Every run writes a deterministic evaluation report; `evaluate=true` adds judged samples.

## Adding a new organisation

Same portal system → add a JSON file in `config/sources/` for the existing adapter.
New portal system → add one module in `genesis/adapters/` implementing `Adapter.seeds()` and
`Adapter.handle()` (see `genesis/adapters/base.py`); it registers itself automatically.

## Configuration to fill in

`config/services.json` is a **placeholder** service catalogue. Scoring, sales notes and engagement
windows depend on it: replace it with the real services, keywords, references and lead times.

## Status (measured)

First real AI run on Helsinki data, 2026-11-28 (details in `docs/EVALUATION.md`): 88 % of
extracted projects judged real (CI 76–94 %), 100 % of evidence quotes verbatim in the source,
LLM cost $0.0002 per document. The multi-year backfill is still running; filter recall
(target ≤ 2 missed projects per 50 discarded chunks) is being tuned.

## Known limitations

See the evaluation report (`output/evaluation/report.md`) for measured accuracy, coverage, cost and
speed, and the limitation sections in the docs. Officials' individual decisions
(viranhaltijapäätökset), JavaScript-only project catalogue pages and OCR of scanned PDFs are not
yet covered.
