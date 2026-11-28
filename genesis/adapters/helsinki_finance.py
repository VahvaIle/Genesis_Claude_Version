"""City of Helsinki budget books and investment programmes (www.hel.fi).

Investment programmes are the earliest public signal of a building / infrastructure
project: the budget book (talousarvio ja taloussuunnitelma) lists planned projects with
costs and years 3-10 years ahead in its appendices (Liite 3 Investointiohjelma, Liite 4
Talonrakennushankkeiden rakentamisohjelma, Liite 5-9 infra programmes, Liite 10 rental
projects, Liite 11 HKL, Liite 12 Kaupunkiliikenne Oy, and the social/health/rescue
appendices).

Flow
  seeds()  -> the stable listing pages (kind "finance", re-fetched every ~7 days):
              .../strategia-ja-talous/talousarvio              (current budget + proposal)
              .../strategia-ja-talous/talous/talouden-julkaisut (all budget books, financial statements)
  handle() on a listing page -> enqueue the relevant PDFs (budget books for the configured
              years, budget proposals, financial statements); skip summaries, instructions,
              slides, community reports, other publications.
  handle() on a PDF -> one Document (doc_type "budget", or "investment_programme" for a
              standalone programme PDF) with `[page N]`-marked text from fetch.pdf_pages.
              genesis/read.py chunks these with genesis.tables.split_investment_tables.

PDF URLs seen live (2026-11-28), all on www.hel.fi (one 2020 summary on hel.fi):
  2027 https://www.hel.fi/static/helsinki/talousarvio/helsinki-talousarvio-2027.pdf
  2026 https://www.hel.fi/static/helsinki/talousarvio/helsinki-talousarvio-2026.pdf
  2025 https://www.hel.fi/static/helsinki/talousarvio/helsingin-kaupungin-talousarvio-2025.pdf
  2024 https://www.hel.fi/static/helsinki/talousarvio/helsinki-talousarvio-2024.pdf
  2023 https://www.hel.fi/static/kanslia/Julkaisut/2022/helsinki-talousarvio-2023.pdf
"""
import re
from urllib.parse import urlsplit, unquote

from genesis import fetch
from genesis.adapters import register
from genesis.adapters.base import Adapter, Document, HandleResult, QueueItem

ORG = "City of Helsinki"
DEFAULT_SEEDS = [
    "https://www.hel.fi/fi/paatoksenteko-ja-hallinto/strategia-ja-talous/talousarvio",
    "https://www.hel.fi/fi/paatoksenteko-ja-hallinto/strategia-ja-talous/talous/talouden-julkaisut",
]
HOSTS = {"www.hel.fi", "hel.fi"}

SKIP = re.compile(r"tiivistel|raami|laatimisohje|noudattamisohje|aloittei|esitysaineisto|tiedotustilaisuu|"
                  r"yhteisöraportti|yhteisoraportti|pks-|vuosikertomus|summary|sammandrag|english|svenska|"
                  r"budget-in-brief|in brief|visualisoin", re.I)
PROPOSAL = re.compile(r"talousarvioehdotu|budjettiehdotu|\bTAE[_ -]?20\d\d", re.I)
BUDGET = re.compile(r"talousarvio|\bTA[_ -]20\d\d|HKI[_-]TA", re.I)
STATEMENTS = re.compile(r"tilinpäätö|tilinpaato|tilinp%C3%A4%C3%A4t", re.I)
PROGRAMME = re.compile(r"investointiohjelm|rakentamisohjelm|talonrakennushankkei", re.I)
YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
COUNCIL_DATE = re.compile(r"Kaupungin\s*valtuusto\s+(\d{1,2})\.(\d{1,2})\.(20\d\d)")
BOARD_DATE = re.compile(r"Kaupungin\s*hallitus\s+(\d{1,2})\.(\d{1,2})\.(20\d\d)")


def _fetch(url):
    """fetch.get through a wrapper: works with get(city, url) and with a host-set signature."""
    try:
        return fetch.get(HOSTS, url)
    except (KeyError, TypeError):
        return fetch.get("Helsinki", url)


def _filename(url):
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def classify(url, label=""):
    """Return (category, year) for a finance PDF link, or None to skip it.

    category: "budget" | "budget_proposal" | "financial_statements" | "investment_programme".
    The year is taken from the link label first, then from the file name (never from the
    /Julkaisut/2022/ folder, which is the publication year)."""
    p = urlsplit(url)
    if p.scheme != "https" or p.hostname not in HOSTS or not p.path.lower().endswith(".pdf"):
        return None
    name = _filename(url)
    hay = f"{label} {name}"
    if SKIP.search(hay) or SKIP.search(unquote(p.path)):
        return None
    if PROGRAMME.search(hay):
        cat = "investment_programme"
    elif PROPOSAL.search(hay):
        cat = "budget_proposal"
    elif STATEMENTS.search(hay) or STATEMENTS.search(url):
        cat = "financial_statements"
    elif BUDGET.search(hay):
        cat = "budget"
    else:
        return None
    years = [int(y) for y in YEAR.findall(label)] or [int(y) for y in YEAR.findall(name)]
    if not years:
        return None
    return cat, years[0]


def cover_date(pages):
    """ISO date of the council approval ("Kaupunginvaltuusto 18.11.2026") on the cover pages,
    else the City Board date (proposals), else None."""
    head = "\n".join(pages[:4])
    for rx in (COUNCIL_DATE, BOARD_DATE):
        m = rx.search(head)
        if m:
            d, mth, y = (int(x) for x in m.groups())
            if 1 <= d <= 31 and 1 <= mth <= 12:
                return f"{y:04d}-{mth:02d}-{d:02d}"
    return None


TITLES = {
    "budget": "Helsingin kaupungin talousarvio {y} ja taloussuunnitelma",
    "budget_proposal": "Helsingin kaupungin talousarvioehdotus {y}",
    "financial_statements": "Helsingin kaupungin tilinpäätös {y}",
    "investment_programme": "Helsingin kaupungin investointiohjelma {y}",
}
BODIES = {
    "budget": "Kaupunginvaltuusto (talousarvio)",
    "budget_proposal": "Kaupunginhallitus (talousarvioehdotus)",
    "financial_statements": "Kaupunginvaltuusto (tilinpäätös)",
    "investment_programme": "Kaupunginvaltuusto (talousarvio)",
}


@register
class HelsinkiFinance(Adapter):
    name = "helsinki_finance"
    org = ORG
    hosts = HOSTS

    def _wanted(self, cat, year):
        cfg = self.config
        years = set(cfg.get("years") or range(2023, 2028))
        if cat == "financial_statements":
            if not cfg.get("include_financial_statements", True):
                return False
            return year in set(cfg.get("financial_statement_years") or [y - 1 for y in years])
        if cat == "budget_proposal" and not cfg.get("include_proposals", True):
            return False
        return year in years

    def seeds(self):
        days = self.config.get("refresh_after_days", 7)
        return [QueueItem(url=u, kind="finance", meta={"role": "listing"}, priority=35, refresh_after_days=days)
                for u in self.config.get("seed_pages") or DEFAULT_SEEDS]

    def handle(self, item, fetched):
        meta = item.get("meta") or {}
        is_pdf = "pdf" in (fetched.content_type or "").lower() or fetched.raw[:5] == b"%PDF-"
        if not is_pdf:
            return self._listing(fetched)
        return self._pdf(fetched, meta)

    def _listing(self, fetched):
        _, links = fetch.parse(fetched.url, fetched.content_type or "text/html", fetched.raw)
        seen, enqueue = set(), []
        for url, label in links:
            if url in seen:
                continue
            hit = classify(url, label)
            if not hit or not self._wanted(*hit):
                continue
            seen.add(url)
            cat, year = hit
            enqueue.append(QueueItem(url=url, kind="finance", priority=36 if cat != "financial_statements" else 45,
                                     meta={"role": "pdf", "category": cat, "year": year, "label": label}))
        return HandleResult(enqueue=enqueue, note=f"{len(enqueue)} finance PDFs")

    def _pdf(self, fetched, meta):
        cat, year = meta.get("category"), meta.get("year")
        if not cat:
            hit = classify(fetched.url, meta.get("label", ""))
            if not hit:
                return HandleResult(note="not a budget / investment programme PDF")
            cat, year = hit
        pages = fetch.pdf_pages(fetched.raw)
        text = "\n".join(f"[page {i + 1}]\n{c}" for i, c in enumerate(pages))
        doc = Document(
            url=fetched.url,
            doc_type="investment_programme" if cat == "investment_programme" else "budget",
            org=self.org,
            raw=fetched.raw,
            content_type=fetched.content_type or "application/pdf",
            title=TITLES[cat].format(y=year),
            body=BODIES[cat],
            department="Kaupunginkanslia",
            published_at=cover_date(pages),
            meeting_date=None,
            text=text,
        )
        return HandleResult(documents=[doc], note=f"{cat} {year}: {len(pages)} pages")


if __name__ == "__main__":                       # manual discovery: list the PDFs the seeds lead to
    from genesis.adapters.base import Fetched
    a = HelsinkiFinance({})
    for q in a.seeds():
        u, ct, raw = _fetch(q.url)
        for e in a.handle({"url": u, "meta": q.meta}, Fetched(u, ct, raw)).enqueue:
            print(e.meta["category"], e.meta["year"], e.url)
