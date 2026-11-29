# Decisions (for owner review)

**Scope:** the owner's MVP prompt replaced the v2 prompt on 2026-11-29. Out of scope now: merge fixes, paragraph-level links, feedback buttons, filter recall, full crawl. Entries below about those (15, 17, 18) are kept for later and are not built. MVP decisions start at 19.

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

## MVP additions

19. **Passed stated dates.** A date the source states as fact (timeline basis "stated", not hedged) whose whole period is over counts as a confirmed past date: hidden (Apollonkatu).
20. **Backward estimates are not floored.** When the best anchor is a stated LATER milestone (e.g. completion 2027), earlier milestones are dated backwards from it; a result in the past means the window has passed (Mellinintie: already being built).
21. **Anchor order** for a Genesis estimate: a keyword-matched confirmed milestone, then a date stated in a document, then a milestone guessed from the signal stage. Within each, the newest evidence wins.
22. **first_evidence** includes the portal's decision history of the case (it is a document about the project).
23. **Next step is deterministic** (best opportunity + the presenter / contact / responsible unit named in the source). The LLM writes only the 2-sentence "why"; a note that mentions any date other than the opportunity's own is replaced by a template note.
24. **Per-run cap raised to $5** by the owner on 2026-11-29 (was $1). The $10 total stays; each run is capped at min($5, what is left of $10).
