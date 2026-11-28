# Genesis AI — Municipal Project Radar

Find future municipal investments before tenders are published. Reads official decision portals for Helsinki, Espoo, Tampere, Vantaa and Oulu, including board/council/committee minutes and accessible PDF attachments.

## Setup
Python 3.11+. Run:
```sh
pip install -r requirements.txt
python -m unittest -v
python agent.py --discover-only --limit 80
```
For AI extraction set OPENAI_API_KEY in your environment (never commit it). Optional OPENAI_MODEL defaults to gpt-4.1-mini.
```sh
python agent.py --city Helsinki --limit 120
python agent.py --limit 120
```

## Outputs
- output/projects.json: historical evidence records, including project name, city, scope, status, budget and budget type, planned start/end, explicitly announced tender timing, decision/publication dates, source links and quotations.
- output/report.md: project timelines and source health.
- output/health.json: per-city crawl coverage, errors and truncation.
- output/processed.json: incremental document hashes.

## GitHub Actions
Set repository Settings > Secrets and variables > Actions > New repository secret: OPENAI_API_KEY. Run the workflow manually in discovery mode before enabling full extraction. Weekly scheduled runs use extraction. Reports are uploaded as artifacts; previous evidence is retained in the private repository under output/ when the workflow has write access.

## Limits
This is an MVP, not verified production coverage. Portal link structures and JavaScript rendering may require city-specific adapters. Discovery is bounded and does not guarantee historical completeness. Scanned PDFs require OCR (not implemented). Dates remain unknown unless explicitly documented. Budget is not tender value; planned dates are not actual dates. Matching uses conservative exact normalized project names within each city, so aliases may split timelines. Extraction sends public document text to the configured AI API; use only public non-confidential records and avoid processing personal data unnecessarily. The tool does not contact officials or place bids. Verify quotes, budgets and timing before commercial decisions. Tests use synthetic data, not live portals.
