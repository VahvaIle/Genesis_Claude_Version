# Engagement windows (genesis/engagement.py)

Answers "when should we talk to the buyer?" per project, per service and per milestone. Deterministic
(no LLM), recomputed on every pipeline run (`engage` step) because the class depends on today's date.
Output: table `opportunities` (one row per project, service, milestone) and `projects.engagement`
= `{"best", "next_window_start", "opportunities"}`; best = act_now > late > monitor > too_late.

## Method
1. **Timeline** (`reconstruct_timeline`): events from the signals' documents, the portal case history
   (`raw_documents.case_history`, all documents of the project's case IDs) and stated future dates
   (`expected_timeline`). Each event has `date`, `date_basis` (confirmed | source_estimate |
   system_estimate), `milestone`, `status`, body, quote, url. Past decisions are `confirmed`; a future
   date stated by a source is `source_estimate` (or `confirmed` when the source says it is stated /
   a binding deadline); our own derived dates are `system_estimate`.
   Milestone of an event: first matching rule in `cycles.json -> keyword_rules` (title, then quotes and
   summary), else `stage_milestones` from the signal stage.
2. **Milestones per opportunity**: for each service in `services_needed` (fallback: services whose
   `categories` contain the project category) one opportunity per milestone in the service's
   `milestones` (services.json) that exists in the category's chain (fallback: the category's
   `default_procurement`). Several services/milestones in one project = several windows.
3. **Milestone date**: (a) a date stated for that milestone; else (b) an anchor plus typical months along
   the category's milestone tree (`cycles.json -> categories.*.steps`, each step "after" its parent):
   `date = anchor_date + depth(milestone) - depth(anchor)` where depth = cumulative typical months.
   Anchor preference: stated date of a milestone at or before the target, last confirmed milestone,
   stated date of a later milestone (backwards), unanchored (first seen + chain depth). Always
   `system_estimate`, and the reasoning names the anchor.
4. **Lead time** = service `lead_time_months.typical` x size factor x complexity factor, clamped to the
   service min..max and then to 3..24 months.
   size: budget < 1 MEUR 0.75, < 20 MEUR 1.0, < 100 MEUR 1.25, else 1.5 (unknown 1.0).
   complexity = category complexity (1.0 education/other, 1.15 health/social, 0.9 housing/services,
   1.1 infrastructure, 1.25 transport) + 0.05 per decision body beyond 2 (max +0.2) + 0.1 if the case
   has run > 24 months.
5. **Window** = `[date - lead, date - min(3, lead/3) months]` (dialogue must precede frozen tender documents).
6. **Class** (per opportunity, today = run date):
   - `too_late`: that milestone's procurement started/concluded (explicit event), a later milestone that
     presupposes it is confirmed (`implies_earlier`), lifecycle tendered / in_implementation / completed
     passed it (`lifecycle_passed`), or the project is cancelled (reason "cancelled"). A design
     opportunity can be too_late while an IT one is still open.
   - `act_now`: window_start <= today <= window_end. `monitor`: today < window_start.
   - `late`: today > window_end and no evidence the procurement started.
7. **Confidence** (0.05..0.95) = base by date quality (confirmed 0.85, source estimate 0.7, calibrated
   estimate 0.55, estimate from a stated anchor 0.5, uncalibrated prior 0.35, unanchored 0.2)
   + 0.03 per extra signal (max 0.09) + 0.05 if newest evidence <= 6 months old
   - 0.2 if > 18 months old - 0.1 postponed - 0.1 if an estimated date is already in the past.
   too_late: 0.9 (explicit event) / 0.8 (lifecycle, cancelled).

## Priors and calibration
`config/cycles.json` holds documented priors (Helsinki practice): tarveselvitys -> hankesuunnitelma
12-24 months (needs assessment + design procurement + plan), hankesuunnitelma -> construction tender
6-12 months, design procured soon after the needs assessment, IT need -> procurement 6-18 months.
`calibrate()` collects, per project with >= 2 dated confirmed milestones (rule-matched events only), the
months between milestone pairs on the chain (multi-step gaps are split in proportion to the prior) and
replaces a step's typical (and widens min/max) with the empirical median when n >= `calibration.min_n`
(5). Each step records `n` and `source`; the run reports `calibrated_steps`.

## Tuning with sales feedback
Use the feedback verdicts and won/lost outcomes: if windows open too early/late, change the service's
`lead_time_months` or the size/complexity factors; if estimated dates are systematically off, edit the
step months (or wait for calibration); add Finnish phrases to `keyword_rules` when evidence is missed.
Everything is config; rerun `engage` to see the effect.

## Limitations
Keyword rules are regexes (misses paraphrases); the stage fallback is coarse; calibration is per
category and needs rule-matched dated events; estimates assume a linear chain; window dates use period
start for year/half-year dates.
