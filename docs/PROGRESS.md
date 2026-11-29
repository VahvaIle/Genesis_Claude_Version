# Progress (read this first after a reset)

Task: owner's MVP prompt (`genesis-build-prompt (1).md`, 2026-11-29), which replaced the larger v2 prompt.
Branch `genesis-mvp` (worktree `.claude/worktrees/genesis-v2`), draft PR #2 into `main` (PR #1 closed as superseded).
Decisions: `docs/DECISIONS.md`.
Local tests: `C:\Users\ilija\projects\Genesis_AI\.venv\Scripts\python.exe -m unittest discover -s tests -t .`
Pilots run in GitHub Actions (`.github/workflows/pilot.yml`; the OpenRouter key is only a repo secret).

## Steps

| Step | Status | Notes |
|---|---|---|
| Infra: LLM replay cache, --allow-paid, --max-cost-usd, --max-docs | done | tests/test_llm_cache.py, test_pipeline_caps.py |
| 1 Contact window | done | genesis/dates.py, engagement.py, config/timing.yaml, notes.py (next step + note after engage), tests/test_regression_timing.py |
| 2 Services, company profile, not-a-project exclusion | in progress | |
| 3 Dashboard | built, not wired | genesis/dashboard_html.py + schema + snapshot test; needs the output/projects.json exporter |
| Pilot tooling | built, not wired | genesis/pilot_sample.py, run_report.py, runs/pilot_sample.json, pilot.yml; needs genesis/pilot.py |
| 4 Pilot until done | pending | |

## Latest pilot

None yet.

## Cost so far

$0.00 of $10.00 (ledger: `runs/cost_ledger.csv`).

## Next action

Step 2: config/services.yaml + company_profile.yaml, exclusion of non-projects.
