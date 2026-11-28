# Evaluation — is Genesis AI finding real projects, early, cheaply?

"Do not consider the system complete merely because the code executes. Validate the actual
results, measure accuracy, project discovery coverage, operating costs and processing speed."

`genesis/evaluate.py` turns that into numbers. It reads the pipeline database, re-checks
everything that can be checked deterministically, and asks a stronger **judge model** to audit
random samples of what the pipeline kept, what it threw away and how it merged.

## How to run

```
PYTHONPATH=. .venv/Scripts/python -m genesis.evaluate --db data/genesis.sqlite            # full, with judge
PYTHONPATH=. .venv/Scripts/python -m genesis.evaluate --db data/genesis.sqlite --no-judge # free, no API key
    [--sample 50]   sample size per judged section (and per filter method)
    [--seed 1]      random seed: same seed + same data = same sample
    [--out output/evaluation]
```

Output: `output/evaluation/report.md` (read this) and `report.json` (everything, for diffs and
dashboards). The CLI also prints the acceptance table.

Judge model: prompts `prompts/judge_signal.md`, `judge_missed.md`, `judge_merge.md` declare
`model: judge` → `OPENROUTER_JUDGE_MODEL` (default `openai/gpt-4.1`). Judge calls are logged in
`llm_calls` with `step = "evaluate"`, so their cost appears separately from pipeline cost. A full
run with `--sample 50` makes at most ~50 (precision) + 3×50 (filter methods) + 2×50 (merge) = 300
judge calls with ≤4k characters of source text each. A fatal API error (no key, no credits)
stops judging; the deterministic sections are still written.

Re-run with a **new seed** to get a fresh sample; keep the **same seed** to compare prompt
versions on the same items.

## Acceptance thresholds (original spec)

| Criterion | Metric in report | Threshold |
|---|---|---|
| ≥70% of a 50-signal sample are real future projects | `precision.precision.rate` | ≥ 0.70 |
| A spot-check of 50 filtered-out chunks finds ≤2 missed projects | `filter_recall.expected_misses_per_50` | ≤ 2 (miss rate ≤ 4%) |
| The same project across documents shows as one project with history | `integrity.duplicate_project_names`, `merge.over_merge.rate`, `merge.under_merge.rate` | 0 duplicates; rates low (no fixed spec number — suggested ≤ 10%) |
| Every signal has a source URL and an exact quote that exists in the source | `integrity.pct_with_source_url`, `integrity.pct_all_quotes_verbatim` | 100% |

`PASS/FAIL` is decided on the **point estimate**. With n = 50 the 95% interval is wide
(e.g. 35/50 = 70% → 56–81%), so treat a result near the threshold as "not yet proven" and
increase `--sample` (or re-run with another seed and pool) before declaring victory.

## Metrics

### 1. Integrity (deterministic, every row)
- **pct_with_source_url** — signals whose every evidence item has a non-empty `source_url`.
- **pct_all_quotes_verbatim** — signals whose every evidence quote is found again, with
  `signals.quote_in_source` (whitespace-tolerant exact substring), in the stored chunk text or the
  document text. Anything below 100% means a quote was altered after validation or the stored
  text changed (re-read) — each failing signal is listed.
- **pct_schema_valid** — stored JSON still satisfies the signal contract (stage/category/lifecycle
  enums, budget a positive number or null, budget_confidence consistent, confidence in [0,1],
  timeline keys, non-empty evidence).
- **projects_without_signals**, **signals_not_merged**, **duplicate_project_names** (same
  normalised name within the same organisation = a missed merge or a duplicate insert).

### 2. Precision (judge, stage-stratified random sample of signals)
The sample is stratified by `signal_stage` (proportional allocation, every stage gets ≥1), so
rare stages (tender_open) are always audited. The judge sees the source text (≤4k chars centred
on the first quote) and the signal, and answers:
- **real_project** yes/no/unclear → **precision** = yes / judged (unclear counts as *not* real:
  conservative); `precision_excl_unclear` is also given.
- Per-field accuracy (true / (true+false), "not applicable" excluded): `stage_correct`
  (judge's `correct_stage` is listed when it disagrees), `lifecycle_correct`, `budget_correct`
  (incl. correctly null), `timeline_supported`, `basis_correct` (facts vs estimates).
- `by_stage` precision and the list of false positives with the judge's reason — use it to tune
  `prompts/extract.md`.

All rates come with a **95% Wilson score interval** (`wilson(k, n)`), which behaves well at small
n and near 0%/100%.

### 3. Filter recall (judge, random sample of discarded text, per method)
What was thrown away, grouped by how:
- **keyword** — the free keyword gate in `genesis/filter.py`;
- **fast_model** — the cheap LLM screen (`filter_result.method = "llm"`);
- **rule** — the title rules in `genesis/rules.py` (chunks with `method = "rule"`, plus documents
  whose `rule_result` says `keep: false` and have no rule-filtered chunks).

Up to `--sample` units per method are judged ("does this text contain an identifiable future
project?"). Reported: **miss rate** per method with interval, and every **miss** (title, URL,
judge's project title and reason, the filter's own reason) — these are the concrete cases to
fix rules / keywords / the filter prompt. The **population-weighted miss rate** (each method's
miss rate × its share of all discarded units) estimates the miss rate of a uniform 50-chunk
spot check: `expected_misses_per_50 = 50 × weighted rate`, compared with the spec's ≤2.

The miss judge also sees the five most similar projects the system already holds and says
whether the missed project is one of them. Such a miss is listed as **CAPTURED** (e.g. a
council initiative dropped from a routing list but extracted from its own agenda item later):
it costs no coverage, so the acceptance criterion counts only uncaptured misses; the rate
including captured misses is reported next to it.

### 4. Merge quality (judge)
- **Over-merge** — random projects with ≥2 signals: "do all these records describe the same
  real project?" Rate = projects judged *not* same / judged; offending record ids are listed.
- **Under-merge** — pairs of *distinct* projects in the same organisation with high similarity
  (`merge.embed`/`merge.cosine`, stored embedding when present, cosine ≥ 0.30 = the merge step's
  candidate threshold; pairs are blocked on a shared name word so this scales). Rate = pairs
  judged the same project / judged. Note this is a rate **among similar pairs**, not over all
  projects; `estimated_missed_merges_in_candidates` scales it to the candidate set.

### 5. Coverage and lead time
- **Reference coverage** — when `genesis.tables.parse_programme_rows(text)` exists and there are
  `investment_programme` documents, their project rows form a reference list the pipeline should
  have found. A row is **covered** if its match score with some project is ≥ **0.70**:
  `score = max(stem containment, char-3-gram Jaccard)`, where
  *stem containment* = share of the row's normalised name stems (lower case, ä/ö kept, other
  diacritics stripped, stopwords and ≤2-letter words dropped, each word cut to 5 characters so
  "Pasilan peruskoulun" ≈ "Pasila peruskoulu") that occur among the stems of the project's
  name, its signals' names and evidence quotes; *Jaccard* compares character trigrams of the row
  name with each project/signal name. Unmatched rows are listed, largest budget first.
  Because project names are English, matching relies mostly on the Finnish evidence quotes.
- **first_seen_by_year** — projects by `projects.first_seen_date` (else the earliest signal
  document date). Shows whether the 2023→today backfill is actually reconstructing history.
- **Lead time** (the core business metric: how early we caught them) — for projects that reached
  `procurement_coming` / `tender_open` or lifecycle `tendered`: months from first seen to the
  first such event (date of that signal's document; else `projects.last_event_date`). Median,
  IQR, mean, buckets, and how many were caught only at procurement (< 1 month lead).

### 6. Cost and speed
- From `llm_calls`: calls, failures, tokens, cost and average latency **per step** and **per
  model**. Cost is OpenRouter's logged `cost_usd`; when NULL it is estimated from `PRICES` in
  `genesis/evaluate.py` (USD per 1M input/output tokens — edit when prices change;
  `estimated_cost_calls` says how many calls were estimated).
- **pipeline_cost_usd** (all steps except `evaluate`), cost per document read, per project and
  per active project; **evaluation_cost_usd** separately (total and this run).
- From `runs`: wall time per run, docs/hour (`collect.new_documents` / total wall hours), and per-step
  wall time if the step stats contain a duration key (`seconds`, `elapsed_s`, `duration_s`, ...).
- **Crawl backlog** from `crawl_queue`: counts by kind × status, pending total, oldest pending —
  a growing backlog means the backfill is not keeping up.

### 7. Lifecycle split
Projects by `lifecycle`; **active** = `pre_tender` / `postponed` (NULL lifecycle counted as active
and reported) vs tendered / in_implementation / completed / cancelled. Score distribution
(20-point buckets) of active projects — the sales-facing pipeline.

### 8. Sales feedback (`feedback_metrics`, only when feedback exists)
useful / not_useful / wrong rates overall (with interval) and by stage, category, extract prompt
version (latest signal of the project) and sales-note prompt version.

## From sales feedback to a ground-truth set

The judge is an estimate; sales verdicts are ground truth. Over time:
1. Every verdict in the dashboard lands in `feedback` (project, verdict, comment). `wrong` =
   not a real project / wrong facts; `not_useful` = real but not for us; `useful` = real and relevant.
2. **Precision ground truth:** `wrong` vs (`useful` + `not_useful`) on judged projects gives a
   human precision. Compare it with the judge's precision on the same projects; if they
   disagree by more than the interval, fix the judge prompt before trusting judge numbers.
3. **Relevance ground truth:** `useful` vs `not_useful` measures scoring (`score.py`) and the
   service catalogue, separate from extraction accuracy.
4. **Regression set:** export feedback monthly (`feedback.export_feedback`) and freeze the
   labelled projects (and their chunks) as a fixed evaluation set. When a prompt version changes,
   re-run extraction on that set and compare `by_extract_prompt_version` rates — a new version
   must not increase the `wrong` rate.
5. Missed projects reported by sales (a tender we never saw) are the best recall ground truth:
   add them as reference rows (like investment-programme rows) and track coverage.

## Measured results

### Run 1 — 2026-11-28 (CI run 46184653329, first real AI sample)
1 578 documents (Helsinki, 2026 decisions first), 5 280 chunks; AI capped at 200 chunks.
Judge: openai/gpt-4.1, 50-unit samples.

| Metric | Result | Target |
|---|---|---|
| Evidence quotes verbatim in source | 100 % (169/169) | 100 % |
| Precision (real future project) | 88 % (44/50, CI 76–94 %) | ≥ 70 % |
| Stage / lifecycle / budget correct | 94 % / 96 % / 100 % | — |
| Filter misses per 50 discarded | 4.8 (fast model 18 %, rules 8 %, keyword 3 %) | ≤ 2 |
| Over-merge / under-merge | 7 % / 8 % | — |
| Coverage of budget-book programme rows | 9 % (72/804) — backfill of earlier years not done yet | — |
| Pipeline LLM cost | $0.29 total, $0.0002 per document, $0.005 per project | — |
| Collect speed | ~1 600 documents / hour (polite 0.4 s delay, PDFs) | — |

Fixed after run 1:
- Most "misses" from rules were projects already captured from another document
  (initiatives routed in lists, implementation notices of council decisions); the
  evaluation now separates captured from uncaptured misses.
- The fast model dropped zoning changes and initiative answers announcing planned work:
  filter prompt v4 names both; chunks rejected under v3 are re-screened.
- The precision and miss judges disagreed on bare council initiatives; both now count an
  initiative only when it names a specific procurable piece of work.
- Engagement anchored estimates on dates that were already past when stated ("planning
  started in 2019" in a 2026 decision), making windows look "late": such dates are now
  history, and system estimates never precede the latest evidence of an active project.

## Limitations
- Judge ≠ truth: a stronger model can still be wrong, and it only sees ≤4k characters around the
  quote. Calibrate it against sales feedback (above).
- Samples of 50 give ±10–15 point intervals; the miss rate of a method with few discarded items is
  barely measurable.
- Reference coverage depends on `genesis.tables.parse_programme_rows` (report says when it is
  missing) and on a lexical match; English-only project names with no Finnish quote can be
  missed (false "unmatched") and generic rows ("Koulut, peruskorjaukset") can over-match.
- Lead time uses document dates as event dates and is only defined for projects that have
  already reached procurement; it is biased toward fast projects until the backfill is complete.
- Per-step wall time needs the pipeline to record durations in `runs.stats`.
