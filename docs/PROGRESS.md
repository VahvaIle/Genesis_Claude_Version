# Progress (read this first after a reset)

Task: owner's MVP prompt (`genesis-build-prompt (1).md`, 2026-11-29), which replaced the larger v2 prompt.
Branch `genesis-mvp` (worktree `.claude/worktrees/genesis-v2`), PR #2 into `main` (PR #1 closed as superseded).
Decisions: `docs/DECISIONS.md`.
Local tests: `C:\Users\ilija\projects\Genesis_AI\.venv\Scripts\python.exe -m unittest discover -s tests -t .`
Pilots run in GitHub Actions (`.github/workflows/pilot.yml`; push a commit with "[pilot]" in the message).

## Status: DONE (all "Done means" items pass on pilot 5)

| Step | Status | Notes |
|---|---|---|
| Infra: LLM replay cache, --allow-paid, --max-cost-usd, --max-docs | done | tests/test_llm_cache.py, test_pipeline_caps.py |
| 1 Contact window | done | genesis/dates.py, engagement.py, config/timing.yaml, notes.py, tests/test_regression_timing.py |
| 2 Services, company profile, not-a-project exclusion | done | config/services.yaml, company_profile.yaml, genesis/services.py, relevance.py, extract prompt v4 |
| 3 Dashboard | done | genesis/projects_json.py -> output/projects.json -> genesis/dashboard_html.py (snapshot test) |
| 4 Pilot until done | done | 5 pilots; pilot 5 passes every check |

## Pilots

| Pilot | Cost | Result |
|---|---|---|
| 1 20261129T091222Z | $0.97 | stopped at the $1 cap in extract (budget tables overflowed the output) |
| 2 20261129T093109Z | $1.00 (booked at cap) | extract + merge + notes done; crashed in the digest on the new class |
| 3 (cancelled) | $0.50 (conservative) | cancelled: same crash |
| 4 20261129T095212Z | $0.24 | all checks pass; precision 80%, timing 83% |
| 5 20261129T103439Z | $0.23 | all checks pass; precision 96.7%, timing 90.0% (n=30 each) |

Latest report: `runs/latest/report.md` (= runs/20261129T103439Z). Dashboard: `output/dashboard.html`.

## Cost so far

$2.94 of $10.00 (ledger: `runs/cost_ledger.csv`; pilots 2 and 3 booked at upper bounds).

## Next action

None: owner review of PR #2. Phase "later" items are listed in the PR summary.
