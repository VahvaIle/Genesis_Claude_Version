"""Polite, allowlisted HTTP fetching and HTML/PDF parsing (moved from agent.py).

`get` only follows https URLs on the official source allowlist (checked again on
every redirect hop) and caps responses at 25 MB.
"""
import io
import re
import time
from urllib.parse import urljoin, urlsplit, urldefrag

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

# The ONLY sites the system may fetch from (owner's decision, 2026-11-28): the City of
# Helsinki's official decisions portal, its main site and its document publication host.
# Every request is checked against this set regardless of what an adapter or config asks
# for. To add a new organisation, the owner must first approve its official sites here.
OFFICIAL_HOSTS = frozenset({"paatokset.hel.fi", "www.hel.fi", "hel.fi", "ahjojulkaisu.hel.fi"})

HOSTS = {
    "Helsinki": set(OFFICIAL_HOSTS),
}
SESSION = requests.Session()
SESSION.headers.update({"User-Agent":"GenesisAI/0.1 (public municipal decision research)"})
MAX_BYTES = 25_000_000


def allowed_hosts(scope):
    """`scope` is a city name from HOSTS (legacy API) or an iterable of host names (adapters)."""
    hosts = HOSTS.get(scope, set()) if isinstance(scope, str) else set(scope)
    return hosts & OFFICIAL_HOSTS


def permitted(scope, url):
    """True for https URLs (no credentials) whose host is on the allowlist of `scope`
    (a city name such as "Helsinki", or an adapter's host set)."""
    p = urlsplit(url)
    return p.scheme == "https" and p.hostname in allowed_hosts(scope) and not p.username and not p.password


def get(scope, url):
    """Return (final_url, content_type, raw_bytes). Raises ValueError outside the allowlist.
    `scope` is a city name (legacy) or a host set; every redirect hop is re-checked."""
    hosts = allowed_hosts(scope)
    for _ in range(5):
        if not permitted(hosts, url): raise ValueError("outside official source allowlist")
        time.sleep(.4)
        with SESSION.get(url, timeout=(10,40), stream=True, allow_redirects=False) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers["Location"]); continue
            r.raise_for_status()
            chunks = []; size = 0
            for chunk in r.iter_content(65536):
                size += len(chunk)
                if size > MAX_BYTES: raise ValueError("document exceeds 25 MB")
                chunks.append(chunk)
            return url, r.headers.get("Content-Type",""), b"".join(chunks)
    raise ValueError("too many redirects")


def pdf_pages(raw):
    """Text of each PDF page. Layout mode preserves columns in investment programme tables."""
    reader = PdfReader(io.BytesIO(raw))
    pages = []
    for p in reader.pages:
        try:
            content = p.extract_text(extraction_mode="layout", layout_mode_strip_rotated=False) or ""
            if len(content.strip()) < 30:
                content = p.extract_text() or content
        except Exception:
            content = p.extract_text() or ""
        pages.append(content)
    return pages


def parse(url, ctype, raw):
    """Return (text, links). PDF text carries `[page N]` markers; links are (url, label)."""
    if "pdf" in ctype or raw.startswith(b"%PDF"):
        return "\n".join(f"[page {i+1}]\n{c}" for i, c in enumerate(pdf_pages(raw))), []
    # Tweb pages may use legacy encodings, relative URLs and frames.
    if not raw.strip() or ("html" not in ctype.lower() and not raw.lstrip().startswith(b"<")):
        return "", []
    match = re.search(r"charset\s*=\s*['\"]?([\w-]+)", ctype, re.I)
    encoding = match.group(1) if match else None
    soup = BeautifulSoup(raw, "html.parser", from_encoding=encoding)
    base = soup.find("base", href=True)
    base_url = urljoin(url, base["href"]) if base else url
    links = []
    for a in soup.select("a[href], area[href], frame[src], iframe[src]"):
        target = a.get("href") or a.get("src")
        if not target or target.startswith(("#","javascript:","mailto:")): continue
        label = a.get_text(" ", strip=True) or a.get("title","") or a.get("name","")
        links.append((urldefrag(urljoin(base_url, target))[0], label))
    for e in soup(["script","style","noscript","footer"]): e.decompose()
    main = soup.find("main") or soup.find("article") or soup
    # Keep whole table rows together instead of flattening cells into separate lines.
    for tr in main.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th","td"])]
        if cells:
            tr.replace_with(" | ".join(cells)+"\n")
    return main.get_text("\n", strip=True), links
