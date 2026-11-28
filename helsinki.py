"""Helsinki official source routes and bounded, resumable discovery."""
import datetime as dt
import re
from collections import deque
from urllib.parse import urlsplit, unquote

DECISIONS = "https://paatokset.hel.fi/fi"
CITY = "https://www.hel.fi/fi"
FINANCE = CITY + "/paatoksenteko-ja-hallinto/strategia-ja-talous"
URBAN = CITY + "/kaupunkiymparisto-ja-liikenne/kaupunkisuunnittelu-ja-rakentaminen"
SOURCES = [
    FINANCE + "/talousarvio",
    FINANCE + "/talous/talouden-julkaisut",
    DECISIONS + "/paattajat/lautakunnat-ja-johtokunnat",
    DECISIONS + "/paattajat/kaupunginvaltuusto/asiakirjat",
    DECISIONS + "/paattajat/kaupunginhallitus/asiakirjat",
    DECISIONS + "/paattajat/kaupunginhallituksen-elinkeinojaosto/asiakirjat",
    DECISIONS + "/paattajat/sosiaali-terveys-ja-pelastuslautakunta/asiakirjat",
    DECISIONS + "/kokouskalenteri",
    DECISIONS,
    URBAN + "/suunnitelmat-ja-rakennushankkeet",
]
# Finnish stems deliberately include all sectors; signals are prioritization,
# NOT a hard exclusion for individual decisions or linked documents.
SIGNALS = re.compile(
    r"hank[eik]|projekt|ohjelma|tarveselvity|tarvepäät|esiselvity|"
    r"selvity|suunnitel|suunnitte|investoin|talousarvio|taloussuunnitel|"
    r"rahoitu|määräraha|kustannusarvio|enimmäishin|tavoitehin|"
    r"rakenta|rakennu|korjau|kunnost|saneer|laajennu|uudistu|"
    r"kehittä|kehity|digitalis|tietojärjestelm|palveluverk|"
    r"kaavo|asemakaav|katu|puisto|raiti|metro|energia|vesihuol|"
    r"toteut|valmistu|käyttöönot|aikataulu|kilpailutu|hankin|"
    r"viivästy|siirtä|keskeyt|peru|lakkaut|käynnist|uudis", re.I
)

def route(url, label=""):
    """Classify specific portal routes, not generic navigation."""
    p = urlsplit(url)
    path = unquote(p.path).rstrip("/")
    if p.scheme != "https":
        return None
    if p.hostname == "ahjojulkaisu.hel.fi":
        return "attachment" if path.lower().endswith(".pdf") else None
    if p.hostname == "paatokset.hel.fi" and (path == "/fi" or path.startswith("/fi/")):
        if re.search(r"/asia/|/paatos/|/decision/", path):
            return "decision"
        if path.lower().endswith(".pdf") or re.search(r"/liite/|/attachment/",path):
            return "attachment"
        if path in {"/fi", "/fi/kokouskalenteri"}:
            return "index"
        if path.startswith("/fi/paattajat"):
            if re.search(r"/asiakirjat/[^/]+", path):
                return "meeting"
            if path.endswith("/asiakirjat"):
                return "archive"
            return "index"
        if path.startswith(("/fi/kuulutukset", "/fi/viranhaltijat")):
            return "index"
    if p.hostname in {"www.hel.fi", "hel.fi"}:
        if path.lower().endswith(".pdf"):
            # Exclude old annual accounts and summaries, not old project documents.
            if re.search(r"tilinp[äa][äa]t[oö]s|pks-raportti|yhteisoraportti|talousarvio.*tiivistelma|tae.*tiivistelma",path,re.I):
                return None
            return "attachment"
        if path.startswith("/fi/uutiset/"):
            return "news" if SIGNALS.search(label + " " + path) else None
        finance_prefix=urlsplit(FINANCE).path
        if path.startswith(finance_prefix):
            suffix=path[len(finance_prefix):]
            if re.search(r"talousarvio|talouden-julkaisut|talouden-suunnittelu|investoin|taloussuunnitel",suffix):
                return "finance"
            return None
        if path.startswith(urlsplit(URBAN).path):
            return "project" if SIGNALS.search(label + " " + path) else None
    return None

def lane(url):
    p=urlsplit(url)
    if p.hostname in {"paatokset.hel.fi","ahjojulkaisu.hel.fi"}:
        return "decision"
    if route(url)=="finance" or re.search(r"talousarvio|/kanslia/julkaisut/|investointiohjelma",p.path,re.I):
        return "finance"
    return "project"

def priority(url, label=""):
    kind=route(url,label)
    if kind=="decision":
        return 0 if SIGNALS.search(label) else 1
    if kind=="meeting": return 2
    if kind=="archive": return 3
    if kind=="attachment" and lane(url)=="decision": return 2
    if kind=="attachment":
        year=re.search(r"20\d{2}",urlsplit(url).path)
        # Newer budgets first; retain older documents for later work.
        return 4 if year and int(year.group())>=dt.date.today().year-1 else 7
    if kind=="finance": return 5
    if kind in {"project","news"}: return 5
    return 6

def relevant_links(links):
    unique={}
    for url,label in links:
        if route(url,label):
            unique[url]=min(unique.get(url,99),priority(url,label))
    return sorted(unique,key=unique.get)

def collect(get, parse, permitted, limit, state=None, seeds=None, refresh_days=14):
    """Refresh source roots, resume the saved frontier, and rotate stale pages.
    State is saved only by the caller after document extraction has succeeded.
    """
    city = "Helsinki"
    seeds = list(SOURCES if seeds is None else seeds)
    state = state or {}
    today = dt.date.today()
    checked = dict(state.get("checked", {}))
    pending = dict.fromkeys(state.get("pending", []))
    ranks = dict(state.get("ranks", {}))
    queued = set(pending)
    seen, docs, errors, empty = set(), [], [], []
    source_hits = {}
    def due(url):
        try:
            return (today - dt.date.fromisoformat(checked[url])).days >= refresh_days
        except (KeyError, ValueError, TypeError):
            return True
    def add(url, rank=None):
        if url not in seen and permitted(city,url) and due(url) and route(url):
            score=priority(url) if rank is None else rank
            ranks[url]=min(ranks.get(url,99),score)
            if url not in queued:
                queued.add(url)
                pending[url]=None
    roots=deque(seeds)
    # Reserve most visits for decisions, but always give budgets and project
    # pages a turn if present. Global priority avoids first-seed starvation.
    schedule=("decision","decision","decision","finance","decision","decision","project")
    processed=0
    while (roots or pending) and len(seen)<limit:
        if roots:
            url=roots.popleft()
        else:
            preferred=schedule[processed % len(schedule)]
            candidates=[u for u in pending if lane(u)==preferred] or list(pending)
            url=min(candidates,key=lambda u:ranks.get(u,priority(u)))
            pending.pop(url,None)
            queued.discard(url)
            ranks.pop(url,None)
        if url in seen or not permitted(city, url):
            continue
        seen.add(url)
        processed += 1
        kind = route(url)
        try:
            final, ctype, raw = get(city, url)
            kind = route(final) or kind or "attachment"
            text, links = parse(final, ctype, raw)
            source_hits[kind] = source_hits.get(kind, 0) + 1
            if kind in {"decision", "attachment", "project", "news", "meeting"}:
                if text and len(text.strip()) >= 40 and re.search(r"\w{3}", re.sub(r"\[page \d+\]", "", text)):
                    docs.append({"city": city, "url": final, "text": text,
                                 "source_type": kind,
                                 "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat()})
                else:
                    empty.append(final)
            checked[url] = today.isoformat()
            checked[final] = today.isoformat()
            for target,label in links:
                if route(target,label):
                    add(target,priority(target,label))
            # A case overview links the same matter's older decisions.
            case = re.match(r"(https://paatokset\.hel\.fi/fi/asia/hel-\d{4}-\d+)", final, re.I)
            if case:
                add(case.group(1))
        except Exception as exc:
            errors.append({"url": url, "error": str(exc)})
            checked.pop(url, None)
    for url in roots:
        if url not in queued:
            pending[url]=None
            queued.add(url)
    for entry in errors:
        if entry["url"] not in queued:
            pending[entry["url"]]=None
            queued.add(entry["url"])
    new_state={"checked":checked,"pending":list(pending),"ranks":{u:ranks.get(u,priority(u)) for u in pending}}
    health = {"city": city, "visited": len(seen), "candidate_documents": len(docs),
              "errors": errors, "truncated": bool(pending),
              "coverage_status": "partial", "visited_urls": sorted(seen),
              "source_types": source_hits, "pending_urls": len(pending),
              "empty_documents": empty,
              "decision_documents": sum(d["source_type"]=="decision" for d in docs),
              "meeting_documents": sum(d["source_type"]=="meeting" for d in docs),
              "note": "Bounded crawl; JavaScript-only and scanned content may be missing."}
    return docs, health, new_state
