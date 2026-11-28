"""Step 1 — Collect: discover new Helsinki documents and store their raw bytes.

Discovery reuses `helsinki.collect` (bounded, resumable crawl). Every fetched
response is captured by a thin wrapper around `get`, so the raw bytes are
stored exactly as served. One `raw_documents` row per distinct sha256 of the
raw bytes: identical bytes are never stored or processed twice.
No AI is used here.
"""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

import helsinki
from genesis import db, fetch

ORG = "City of Helsinki"
ADAPTER = "helsinki_portal"
STATE_KEY = "helsinki_frontier"
LEGACY_FRONTIER = Path("output") / "helsinki_frontier.json"
TITLE_SUFFIX = re.compile(r"\s*\|\s*(Päätökset|Beslut|Decisions)?\s*\|?\s*(Helsingin kaupunki|Helsingfors stad|City of Helsinki)\s*$", re.I)


def is_pdf(ctype, raw):
    return "pdf" in (ctype or "").lower() or raw[:5] == b"%PDF-"


def html_meta(raw, ctype):
    """Title, decision body and explicitly stated publication date of an HTML page."""
    match = re.search(r"charset\s*=\s*['\"]?([\w-]+)", ctype or "", re.I)
    soup = BeautifulSoup(raw, "html.parser", from_encoding=match.group(1) if match else None)
    title = department = published = None
    tag = soup.find("title")
    full = " ".join(tag.get_text(" ", strip=True).split()) if tag else ""
    if not full:
        h1 = soup.find("h1")
        full = h1.get_text(" ", strip=True) if h1 else ""
    full = TITLE_SUFFIX.sub("", full).strip(" |")
    # paatokset.hel.fi: "<item title> – <decision body>"
    parts = re.split(r"\s+[–—]\s+", full)
    if len(parts) >= 2 and len(parts[-1]) <= 120:
        title, department = " – ".join(parts[:-1]), parts[-1]
    else:
        title = full or None
        # Meeting pages: "Kaupunginhallitus 42/2026"
        m = re.match(r"^(.+?)\s+\d{1,3}/(19|20)\d{2}$", full)
        if m:
            department = m.group(1)
    for prop in ("article:published_time", "og:published_time"):
        meta = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if meta and re.match(r"\d{4}-\d{2}-\d{2}", meta.get("content") or ""):
            published = meta["content"][:10]
            break
    return title, department, published


def pdf_title(raw):
    try:
        from pypdf import PdfReader
        import io
        t = (PdfReader(io.BytesIO(raw)).metadata or {}).get("/Title")
        return str(t).strip() or None if t else None
    except Exception:
        return None


def doc_type(source_type, url, title, text, label=""):
    """Map a helsinki.route lane to the spec's document types."""
    hay = " ".join([unquote(urlsplit(url).path), title or "", label or "", (text or "")[:600]]).casefold()
    if re.search(r"investointiohjelm|investointisuunnitelm|investeringsprogram", hay):
        return "investment_programme"
    if re.search(r"talousarvi|taloussuunnitelm|budget", hay) and source_type in {"attachment", "finance"}:
        return "budget"
    if source_type == "decision":
        return "decision"
    if source_type == "news":
        return "press_release"
    if source_type in {"meeting", "attachment"}:
        head = " ".join([title or "", label or "", (text or "")[:600]]).casefold()
        if re.search(r"esityslista|föredragningslista", head):
            return "agenda"
        if re.search(r"pöytäkirja|protokoll", head):
            return "meeting_minutes"
        return "meeting_minutes" if source_type == "meeting" else "attachment"
    return "other"


def ensure_sources(conn, seeds):
    ids = {}
    for url in seeds:
        conn.execute("INSERT OR IGNORE INTO sources(org, url, adapter_type) VALUES (?,?,?)", (ORG, url, ADAPTER))
        ids[url] = conn.execute("SELECT id FROM sources WHERE url=?", (url,)).fetchone()["id"]
    return ids


def load_frontier(conn, legacy_frontier):
    state = db.get_state(conn, STATE_KEY)
    if state is None and legacy_frontier and Path(legacy_frontier).exists():
        try:
            state = json.loads(Path(legacy_frontier).read_text(encoding="utf-8"))
            db.set_state(conn, STATE_KEY, state)
            conn.commit()
        except (OSError, ValueError):
            state = None
    return state


def run(conn, limit=120, get=None, raw_dir=Path("data/raw"), seeds=None, legacy_frontier=LEGACY_FRONTIER):
    get = get or fetch.get
    seeds = list(helsinki.SOURCES if seeds is None else seeds)
    raw_dir = Path(raw_dir)
    source_ids = ensure_sources(conn, seeds)
    state = load_frontier(conn, legacy_frontier)

    fetched = {}   # final url -> (content_type, raw)
    labels = {}    # link target -> label seen on the linking page
    parents = {}   # link target -> page that linked to it

    def capture_get(city, url):
        final, ctype, raw = get(city, url)
        fetched[final] = (ctype, raw)
        return final, ctype, raw

    def capture_parse(url, ctype, raw):
        text, links = fetch.parse(url, ctype, raw)
        for target, label in links:
            if label and target not in labels:
                labels[target] = " ".join(label.split())
            parents.setdefault(target, url)
        return text, links

    docs, health, new_state = helsinki.collect(capture_get, capture_parse, fetch.permitted, limit, state, seeds=seeds)
    # Scanned PDFs have no text layer; keep them so step 2 can mark them needs_ocr.
    by_url = {d["url"]: d for d in docs}
    for url in health.get("empty_documents", []):
        if url not in by_url and url in fetched and is_pdf(*fetched[url]):
            by_url[url] = {"url": url, "text": "", "source_type": helsinki.route(url) or "attachment"}

    meta_cache = {}
    def page_meta(url):
        if url not in meta_cache:
            ctype, raw = fetched.get(url, ("", b""))
            meta_cache[url] = html_meta(raw, ctype) if raw and not is_pdf(ctype, raw) else (None, None, None)
        return meta_cache[url]

    def source_for(url):
        seen = set()
        while url and url not in seen:
            if url in source_ids:
                return source_ids[url]
            seen.add(url); url = parents.get(url)
        return None

    new = dup = 0
    errors = list(health.get("errors", []))
    for url, d in by_url.items():
        if url not in fetched:
            continue
        ctype, raw = fetched[url]
        digest = hashlib.sha256(raw).hexdigest()
        if conn.execute("SELECT 1 FROM raw_documents WHERE content_hash=?", (digest,)).fetchone():
            dup += 1
            continue
        pdf = is_pdf(ctype, raw)
        if pdf:
            label = re.sub(r"^\d+\.\s*", "", labels.get(url, "")).strip()
            if re.fullmatch(r"(lataa )?tulostusversio.*|.*\(pdf\)", label, re.I):
                label = ""
            title = label or pdf_title(raw) or unquote(urlsplit(url).path.rsplit("/", 1)[-1])
            department = page_meta(parents[url])[1] if url in parents else None
            published = None
        else:
            title, department, published = page_meta(url)
        try:
            path = raw_dir / digest[:2] / f"{digest}.{'pdf' if pdf else 'html'}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            conn.execute(
                """INSERT INTO raw_documents(source_id, url, content_hash, doc_type, title, org, department,
                   published_at, retrieved_at, content_type, file_path) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (source_for(url), url, digest, doc_type(d.get("source_type"), url, title, d.get("text"), labels.get(url, "")),
                 title, ORG, department, published, db.now(), ctype, path.as_posix()))
            new += 1
        except OSError as exc:
            errors.append({"url": url, "error": f"could not store raw document: {exc}"})
    db.set_state(conn, STATE_KEY, new_state)
    conn.commit()
    stats = {"visited": health["visited"], "new_documents": new, "duplicates": dup, "errors": errors}
    for k in ("candidate_documents", "truncated", "coverage_status", "source_types", "pending_urls",
              "decision_documents", "meeting_documents", "note"):
        stats[k] = health.get(k)
    stats["empty_documents"] = len(health.get("empty_documents", []))
    return stats
