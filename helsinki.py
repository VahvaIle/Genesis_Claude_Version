"""Helsinki official source routes and bounded, resumable discovery."""
import datetime as dt
import re
from collections import deque
from urllib.parse import urlsplit, parse_qs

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
    """Return a known municipal source type, or None for unrelated navigation."""
    p = urlsplit(url)
    path = p.path.rstrip("/")
    if p.scheme != "https":
        return None
    if p.hostname == "ahjojulkaisu.hel.fi":
        return "attachment"
    if p.hostname == "paatokset.hel.fi" and path.startswith("/fi"):
        if re.search(r"/asia/|/paatos/|/decision/", path):
            return "decision"
        if path == "/fi" or path == "/fi/kokouskalenteri":
            return "index"
        if path.startswith("/fi/paattajat"):
            if re.search(r"/asiakirjat/[^/]+", path):
                return "meeting"
            return "index"
        if path.startswith(("/fi/kuulutukset", "/fi/viranhaltijat")):
            return "index"
        if re.search(r"\.pdf$|/liite/|/attachment/", path, re.I):
            return "attachment"
    if p.hostname in {"www.hel.fi", "hel.fi"}:
        if path.lower().endswith(".pdf") or path.startswith("/static/"):
            return "attachment" if re.search(r"\.pdf$", path, re.I) else None
        if path.startswith("/fi/uutiset/"):
            return "news" if SIGNALS.search(label + " " + path) else None
        if path.startswith(urlsplit(FINANCE).path) and re.search(
            r"talousarvio|talouden-julkaisut|investoin|strategia|suunnitel", path
        ):
            return "finance"
        if path.startswith(urlsplit(URBAN).path):
            return "project" if SIGNALS.search(label + " " + path) else None
    return None

def relevant_links(links):
    unique = {}
    for url, label in links:
        kind = route(url, label)
        if not kind:
            continue
        priority = (0 if kind == "attachment" else
                    1 if kind == "decision" and SIGNALS.search(label) else
                    2 if kind in {"decision", "meeting", "finance", "project"} else 3)
        unique.setdefault(url, priority)
    return sorted(unique, key=lambda u: unique[u])

def collect(get, parse, permitted, limit, state=None, seeds=None, refresh_days=14):
    """Refresh source roots, resume the saved frontier, and rotate stale pages.
    State is saved only by the caller after document extraction has succeeded.
    """
    city = "Helsinki"
    seeds = list(SOURCES if seeds is None else seeds)
    state = state or {}
    today = dt.date.today()
    checked = dict(state.get("checked", {}))
    pending = deque(dict.fromkeys(state.get("pending", [])))
    queued = set(pending)
    seen, docs, errors, empty = set(), [], [], []
    source_hits = {}
    def due(url):
        try:
            return (today - dt.date.fromisoformat(checked[url])).days >= refresh_days
        except (KeyError, ValueError, TypeError):
            return True
    def add(url):
        if url not in queued and url not in seen and permitted(city, url) and due(url):
            queued.add(url)
            pending.append(url)
    roots = deque(seeds)
    # First visit the roots, then alternate fresh links with historical work.
    fresh = deque()
    fresh_set = set()
    processed = 0
    while (roots or pending or fresh) and len(seen) < limit:
        if roots:
            url = roots.popleft()
        elif fresh and (not pending or processed % 3 != 0):
            url = fresh.popleft()
            fresh_set.discard(url)
        else:
            url = pending.popleft()
            queued.discard(url)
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
            if kind in {"decision", "attachment", "finance", "project", "news"}:
                if text and len(text.strip()) >= 40 and re.search(r"\w{3}", re.sub(r"\[page \d+\]", "", text)):
                    docs.append({"city": city, "url": final, "text": text,
                                 "source_type": kind,
                                 "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat()})
                else:
                    empty.append(final)
            checked[url] = today.isoformat()
            checked[final] = today.isoformat()
            for target in relevant_links(links):
                if target not in seen and target not in fresh_set and due(target) and permitted(city, target):
                    if target in queued:
                        continue
                    fresh.append(target)
                    fresh_set.add(target)
            # A case overview links the same matter's older decisions.
            case = re.match(r"(https://paatokset\.hel\.fi/fi/asia/hel-\d{4}-\d+)", final, re.I)
            if case:
                add(case.group(1))
        except Exception as exc:
            errors.append({"url": url, "error": str(exc)})
            checked.pop(url, None)
    for url in list(roots) + list(fresh):
        if url not in queued:
            pending.append(url)
            queued.add(url)
    for entry in errors:
        if entry["url"] not in queued:
            pending.append(entry["url"])
            queued.add(entry["url"])
    # Persist a bounded crawl frontier without treating unknown coverage as complete.
    new_state = {"checked": checked, "pending": list(dict.fromkeys(pending))}
    health = {"city": city, "visited": len(seen), "candidate_documents": len(docs),
              "errors": errors, "truncated": bool(pending),
              "coverage_status": "partial", "visited_urls": sorted(seen),
              "source_types": source_hits, "pending_urls": len(pending),
              "empty_documents": empty,
              "note": "Bounded crawl; JavaScript-only and scanned content may be missing."}
    return docs, health, new_state
