# Decisions (for owner review)

Each entry: the question, what was chosen and why. The owner can change any of these; most are config.

## Process

1. **Where paid pilots run.** The OpenRouter key exists only as a GitHub secret, not on the dev machine. Pilots run in GitHub Actions (`.github/workflows/pilot.yml`) on branch `genesis-v2`; offline tests run locally and in CI.
2. **Pilot reruns cost.** An LLM response cache (key = model + prompt version + rendered prompt) is persisted between pilots. A rerun with unchanged prompts replays cached answers at $0; only changed prompts or new documents cost money. Cached calls are logged with cost 0 and `cached=1`, and the report shows both "spent" and "would have cost".
3. **Pilot database.** Every pilot builds a fresh SQLite database from the fixed sample, copying documents from the main crawl database (release `data-main`). The main database is never written by a pilot, so stored data is not at risk.
4. **Missing bodies in the cache.** The main DB has no documents yet from Liikenneliikelaitos and the social committee. The sample names a few of their already-queued item URLs; the pilot fetches only those (free, cached), never the backlog.
5. **Old config.** `config/cycles.json` keeps the milestone chains and Finnish keyword rules. Lead times, windows, confidence and thresholds move to `config/timing.yaml`; services to `config/services.yaml` (replacing `services.json`).

## Timing (Step 1)

6. **Date precision.** Year -> 1 July (precision year); half-year -> 1 April / 1 October; quarter -> the 15th of its middle month; month -> the 15th (precision month); exact date -> itself. Ranges "2027-2028" -> middle of the range, precision range.
7. **min_prep** default 2 months (config). The old rule (end = min(3, lead/3) before) is replaced.
8. **Confidence** multiplier by precision: day/month 1.0, quarter 0.95, half 0.9, year 0.85, range 0.8; Genesis estimates use their existing lower base.
9. **Expired vs too late.** Too late only when the milestone has a confirmed past date (or lifecycle says it passed). A window that simply ended is Expired. Both hidden.
10. **Initiatives** (valtuustoaloite, a councillor's motion) are early signals: their opportunities are capped at Monitor and the project is shown only under "Early signals".

## Services and scoring (Step 3)

11. **Service timing** is expressed as an anchor milestone of the project cycle plus an offset in months (e.g. furniture = completion - 4 months, project management = design procurement - 1 month). Values in `config/services.yaml` are written-down Helsinki practice, to be tuned with sales.
12. **Default services per project type.** Extraction may miss obvious services, so each project type (new build, renovation, infrastructure) also gets a default construction set from `services.yaml` (reason "typical for this project type"). Model-assigned services carry their own reason and quote.
13. **Non-core projects.** A project whose best service has weight < 0.5 (not core) is capped at Monitor and hidden by the default "core services" filter.

## Relevance (Step 4)

14. Zoning plans: a zoning change that the city will implement with its own street/park/building works is procurement-relevant; a zoning base map or a private plot change without city works is an early signal.

## Data hygiene (Step 5)

15. **Exact links** use URL text fragments (`#:~:text=`) built from the verbatim quote on item pages, and `#page=N` for PDFs. Browsers without text-fragment support still open the right page.
16. **Budget flags:** company-wide / group totals, amounts under EUR 50k, and amounts the model marks as not one project's (programme totals, annual allocations to many projects) are flagged and excluded from totals; the dashboard shows "flagged".

## Dashboard and feedback (Steps 6-7)

17. The static `dashboard.html` cannot write to the database. Feedback clicks are kept in the browser and exported as a JSON file that `python -m genesis.feedback import <file>` loads into the `feedback` table. The Streamlit dashboard writes directly.
18. New feedback verdicts `relevant`, `not_relevant`, `already_known` are added next to the old ones (table rebuilt by a migration that copies existing rows).
