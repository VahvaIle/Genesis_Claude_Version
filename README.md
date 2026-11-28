# Genesis AI — Helsinki future project intelligence

Discover identifiable municipal projects from official city portals, across all sectors and budgets, before or during implementation. No HILMA, TED, external procurement feeds or web search providers. Helsinki is the default MVP; the older city adapters remain available via an explicit --city option.

## Source routes
- Helsinki decision portal, board and council document archives, committee/board directory and meeting calendar.
- Helsinki budget and financial publication archives (including investment programmes).
- City plans, construction/project pages and linked municipal news.
- Individual case histories and official linked PDFs.

The crawler prioritizes Finnish project/planning signals but does not reject individual decisions or financial attachments merely because a keyword is missing. The allowlist rejects third-party hosts and non-HTTPS URLs.

## Run locally
Python 3.11+:
```sh
pip install -r requirements.txt
python -m unittest -v
python agent.py --discover-only --limit 120
# Set OPENROUTER_API_KEY in your environment, then:
python agent.py --limit 120
```

Use --reset-crawl to start the discovery frontier again. The default limit is 120 URLs per run; there is no project-budget or project-category filter. OPENROUTER_MODEL defaults to openai/gpt-4.1-mini (OpenRouter model ID). All inference is billed through OpenRouter, not a direct OpenAI account. Set OPENROUTER_MODEL as a repository Actions variable to change models. No API key is needed for discovery-only runs. Authentication, credit and model-access failures are surfaced without printing credentials.

## Output
- output/Helsinki-discovery.json: candidate document URLs without AI calls.
- output/projects.json: append-only extracted evidence grouped by normalized city/project name in the report.
- output/report.md: project histories, budget types, dates, source links, quotes and source health.
- output/processed.json: document content hashes (new extraction version uses a v2 prefix).
- output/helsinki_frontier.json: continuation queue and last checked dates. Roots are refreshed every run; discovered URLs are eligible for refresh after 14 days when linked again. Discovery-only does not advance this extraction checkpoint.
- output/health.json: source types, visited and pending URLs, errors and empty documents.

## GitHub Actions
Run the workflow manually in discovery-only mode first. Set OPENROUTER_API_KEY in repository Actions secrets for extraction. Scheduled runs are daily in discovery-only validation mode; changes to source code on main also trigger a free discovery run. AI extraction is opt-in via manual workflow dispatch with discovery_only=false and requires the API key. Scheduled extraction should be enabled only after validation. Tests run on pull requests without AI credentials. A successful main-branch extraction persists evidence and the crawl checkpoint. Reports are available as workflow artifacts.

## Evidence and known limitations
Quotes must occur in the supplied document text; this does not prove that the interpretation or numeric conversion is correct. Missing values remain null. Annual allocations, preliminary estimates and approved ceilings are distinct. Proposed future meeting decisions are not treated as actual approvals. Check the original source before use.

This is a bounded Helsinki MVP, not proof of complete coverage or a three-year backfill. The city project catalogue has JavaScript-only components; this version follows server-rendered links and official attachments and does not render JavaScript, query map layers, or OCR scanned PDFs. Project-specific investigation uses linked case histories; independent free-text search and alias matching are not yet implemented. Project grouping remains conservative exact normalized names, so aliases may split records. Large budget PDF extraction can incur model costs. Use official public sources only and avoid unnecessary personal information. Tests are synthetic; run live discovery and review coverage before relying on the output.
