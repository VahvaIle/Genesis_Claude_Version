"""Step 2 — Read: extract text from stored raw documents and split it into chunks.

Spec: "one part per agenda item". Helsinki minutes are organised as numbered
items (`§ 831` / `831 §` / `Asia 5` / `Ärende 5` alone on a line); a decision
page holds one item plus its earlier treatments by other bodies
(`Kasvatus- ja koulutuslautakunta 20.10.2026 § 436`). We split on those
boundaries; budgets and other long unstructured text are split by page /
heading into chunks of at most MAX_CHARS with a small overlap. Text is never
dropped: only whitespace is normalised and empty chunks are skipped.

Documents collected by an adapter already carry clean text (raw_documents.text):
it is used as is. An item page (doc_type decision/agenda with item_title) is one
agenda item: one chunk if it fits MAX_CHARS, else split at its section headings
(`split_item`). Budgets / investment programmes use genesis.tables when present.
Documents dropped by the title rules (rule_result keep=false) are marked read
without chunks, so they never reach the AI steps.
No AI is used here.
"""
import json
import re
import shutil
from pathlib import Path

from genesis import db, fetch

MAX_CHARS = 12_000
OVERLAP = 600
MIN_ITEM_CHARS = 120          # shorter "items" (e.g. table-of-contents lines) merge into the previous chunk
NO_ITEM_TYPES = {"budget", "investment_programme"}

PAGE = re.compile(r"^\[page (\d+)\]$")
# Agenda item marker at the start of a line (layout-mode PDFs indent body text,
# so an indented "§ 89" is a wrapped reference, not a new item).
PRIMARY = re.compile(r"^ {0,2}(?:§ ?\d{1,4}|\d{1,4} ?§|(?:Asia|Ärende) \d{1,4}\.?)(?:\s+(?P<rest>\S.*))?$")
# An earlier treatment of the same matter: "<decision body> dd.mm.yyyy § N".
BODY_WORDS = (r"lautakun|hallitu|valtuust|jaost|johtokun|toimikun|johtaja|päällikkö|"
              r"nämnd|styrelse|fullmäktige|sektion|direktion|direktör|chef")
SECONDARY = re.compile(r"^\s*(?P<body>[A-ZÅÄÖ][^,()\n]{2,110}?)\s+\d{1,2}\.\d{1,2}\.(?:19|20)\d{2},?\s*§\s*\d{1,4}\s*$")
SECONDARY_BODY = re.compile(BODY_WORDS, re.I)
HEADING_WORDS = (r"Päätös|Päätösehdotus|Esitys|Esittelijän perustelut|Käsittely|Lausunto|"
                 r"Beslut|Beslutsförslag|Förslag|Föredragandens motiveringar|Behandling|Utlåtande")
HEADINGS = re.compile(rf"^\s*(?:{HEADING_WORDS})\s*$")
# Preferred split points for long text, best first: page marker, sub-heading, blank line, any line.
BREAKS = (r"\n(?=\[page \d+\]\n)", rf"\n(?=[ \t]*(?:{HEADING_WORDS})[ \t]*\n)", r"\n[ \t]*\n", r"\n")

# paatokset.hel.fi page chrome that carries no content (exact lines only).
CHROME = {
    "Selaimesi on vanhentunut Sulje huomio", "Selaimesi on vanhentunut", "- Huomio",
    "Käyttämäsi selain on vanhentunut ja se saattaa aiheuttaa tietoturvariskin, kun vierailet muilla verkkosivuilla. Päivitä selain uusimpaan saatavilla olevaan versioon.",
    "Virhe päätöstä ladattaessa", "Something went wrong loading decision. Try again.",
    "Jaa", "Jaa Facebook-palvelussa", "Jaa LinkedIn-palvelussa", "Jaa X-palvelussa",
    "Lähetä sivu sähköpostitse", "(Linkki johtaa ulkoiseen palveluun)",
    "(Linkki avaa oletussähköpostiohjelman)", "(Linkki aloittaa puhelun)",
}

STOPWORDS = {
    "fi": set("ja on että ei se ovat sekä tai mukaan myös kanssa joka jotka ole oli vuonna tämä kuin "
              "osalta mukaisesti kaupungin kaupunki päätti hyväksyi esittää lautakunta asia vuoden "
              "jälkeen noin ennen sen hankkeen tulee voidaan kaupunginhallitus".split()),
    "sv": set("och att det som är av för med till den på inte har stadens samt enligt ett om "
              "eller även skall ska efter vid staden beslut nämnden detta från".split()),
    "en": set("the and of to in is for that with are by this be as from at which city council "
              "was were will has have not or decision".split()),
}


def detect_language(text):
    """Cheap stopword heuristic: 'fi' | 'sv' | 'en' | None."""
    words = re.findall(r"[a-zåäöé]+", (text or "").casefold())
    scores = {lang: sum(w in stop for w in words) for lang, stop in STOPWORDS.items()}
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    (best, top), (_, second) = ranked[0], ranked[1]
    if top < 2 or top < 1.3 * second:
        return None
    return best


def clean_text(text):
    """Drop portal chrome lines (exact matches) from HTML-derived text."""
    return "\n".join(l for l in text.split("\n") if l.strip() not in CHROME)


def _normalise(line):
    line = line.rstrip()
    # Layout-mode PDFs indent body text by ~30 spaces; keep a hint of the indent only.
    return re.sub(r"^[ \t]{5,}", "    ", line)


def _squash(s):
    return re.sub(r"\n{3,}", "\n\n", s).strip("\n")


def _content_len(s):
    return len(re.sub(r"\s", "", re.sub(r"(?m)^[ \t]*\[page \d+\][ \t]*$", "", s)))


def _item_title(lines, i, limit=200):
    first = lines[i].strip()
    parts = [first]
    m = PRIMARY.match(lines[i])
    if m and not m.group("rest"):
        # Bare "§ 831": the item heading follows on the next non-empty lines.
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        # Headings wrap over at most three short lines; a long or sentence-ending line is body text.
        while j < len(lines) and lines[j].strip() and len(parts) <= 3:
            nxt = lines[j].strip()
            if (re.match(r"^(HEL|DNR) \d{4}-\d+", nxt) or HEADINGS.match(nxt) or PAGE.match(nxt)
                    or len(nxt) > 130 or (len(parts) > 1 and parts[-1].endswith("."))):
                break
            if parts[-1].endswith("-") and len(parts) > 1 and not re.match(r"(ja|tai|och|eller) ", nxt):
                parts[-1] = parts[-1][:-1] + nxt
            else:
                parts.append(nxt)
            j += 1
    title = " ".join(parts)
    return title[:limit].rstrip()


def _size_split(s, base_title, pages_of):
    """Split s into <= MAX_CHARS pieces at page markers / headings / blank lines, with overlap."""
    if len(s) <= MAX_CHARS:
        return [(0, len(s), base_title)]
    pieces, start = [], 0
    while start < len(s):
        end = min(start + MAX_CHARS, len(s))
        if end < len(s):
            window = s[start + MAX_CHARS // 2:end]
            off = start + MAX_CHARS // 2
            best = None
            for pattern in BREAKS:
                found = [m.end() for m in re.finditer(pattern, window, re.M)]
                if found:
                    best = off + found[-1]
                    break
            if best and best > start:
                end = best
        pieces.append([start, end])
        if end >= len(s):
            break
        nxt = max(start + 1, end - OVERLAP)
        nl = s.find("\n", nxt)
        start = nl + 1 if 0 <= nl < end else nxt
    n = len(pieces)
    out = []
    for k, (a, b) in enumerate(pieces, 1):
        first, last = pages_of(a), pages_of(b - 1)
        if first is not None and last is not None:
            suffix = f" (p. {first})" if first == last else f" (p. {first}–{last})"
        else:
            suffix = f" (part {k}/{n})"
        out.append((a, b, f"{base_title}{suffix}" if base_title else suffix.strip(" ()")))
    return out


def split_chunks(text, doc_type=None, title=None):
    """Split document text into chunks: list of dict(seq, section_title, text, page, language)."""
    raw_lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [_normalise(l) for l in raw_lines]
    offsets, pos = [], 0
    for l in lines:
        offsets.append(pos); pos += len(l) + 1
    full = "\n".join(lines)
    page_marks = [(offsets[i], int(m.group(1))) for i, l in enumerate(lines) if (m := PAGE.match(l.strip()))]

    def page_at(offset):
        page = None
        for o, n in page_marks:
            if o <= offset:
                page = n
            else:
                break
        if page is None and page_marks and offset >= 0:
            # Text before the first marker (rare): attribute it to the first page.
            return page_marks[0][1]
        return page

    primary = [i for i, l in enumerate(raw_lines) if PRIMARY.match(l)] if doc_type not in NO_ITEM_TYPES else []
    secondary = [i for i, l in enumerate(raw_lines)
                 if (m := SECONDARY.match(l)) and SECONDARY_BODY.search(m.group("body"))
                 and len(m.group("body").split()) <= 9] if doc_type not in NO_ITEM_TYPES else []

    def start_of_item(i):
        # Pull a running page header ("[page 7]" / "Helsingin kaupunki  Pöytäkirja ...") into the new item.
        j = i - 1; nonempty = 0
        while j >= 0 and nonempty <= 6:
            s = lines[j].strip()
            if PAGE.match(s):
                k = j + 1
                while k < i and not lines[k].strip():
                    k += 1
                if k < i and re.match(r"(Helsingin kaupunki|Helsingfors stad)\b", lines[k].strip()):
                    return j
                return i
            if s:
                nonempty += 1
            j -= 1
        return i

    def segments(bounds, base, kind_title):
        segs = []
        first = bounds[0][0] if bounds else len(lines)
        segs.append([0, first, base])
        for idx, (start, heading_line) in enumerate(bounds):
            end = bounds[idx + 1][0] if idx + 1 < len(bounds) else len(lines)
            segs.append([start, end, kind_title(heading_line)])
        return segs

    base_title = (title or "").strip() or next((l.strip()[:200] for l in lines if l.strip() and not PAGE.match(l.strip())), None)
    if primary:
        bounds = [(start_of_item(i), i) for i in primary]
        segs = segments(bounds, base_title, lambda i: _item_title(raw_lines, i))
    elif secondary:
        bounds = [(i, i) for i in secondary]
        segs = segments(bounds, base_title, lambda i: _item_title(raw_lines, i))
    else:
        segs = [[0, len(lines), base_title]]

    def seg_text(a, b):
        return full[offsets[a]:(offsets[b] - 1 if b < len(lines) else len(full))] if a < len(lines) else ""

    # Merge too-short items (table-of-contents lines, empty preambles) into a neighbour.
    merged = []
    for seg in segs:
        if seg[0] >= seg[1]:
            continue
        if merged and _content_len(seg_text(seg[0], seg[1])) < MIN_ITEM_CHARS:
            merged[-1][1] = seg[1]
        else:
            merged.append(seg)
    if len(merged) > 1 and _content_len(seg_text(merged[0][0], merged[0][1])) < MIN_ITEM_CHARS:
        merged[1][0] = merged[0][0]
        merged.pop(0)

    chunks = []
    for a, b, seg_title in merged:
        start_off = offsets[a]
        body = seg_text(a, b)
        pieces = []
        # Long agenda items: first split at earlier treatments by other bodies.
        sub = [i for i in secondary if a < i < b] if primary and len(body) > MAX_CHARS else []
        if sub:
            cut = [a] + sub + [b]
            for x, y in zip(cut, cut[1:]):
                t = seg_title if x == a else f"{seg_title} / {raw_lines[x].strip()}"
                pieces.append((offsets[x], seg_text(x, y), t))
        else:
            pieces.append((start_off, body, seg_title))
        for off, s, t in pieces:
            for pa, pb, pt in _size_split(s, t, lambda o, off=off: page_at(off + o)):
                piece = _squash(s[pa:pb])
                if not _content_len(piece):
                    continue
                chunks.append({"section_title": pt, "text": piece, "page": page_at(off + pa) if page_marks else None,
                               "language": detect_language(piece)})
    for seq, c in enumerate(chunks):
        c["seq"] = seq
    return [{k: c[k] for k in ("seq", "section_title", "text", "page", "language")} for c in chunks]


def ocr_available():
    try:
        import pytesseract
    except ImportError:
        return False
    if shutil.which("tesseract"):
        return True
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def ocr_pdf(raw):
    """OCR the page images of a scanned PDF (only called when tesseract is available)."""
    import io
    import pytesseract
    from pypdf import PdfReader
    pages = []
    for i, page in enumerate(PdfReader(io.BytesIO(raw)).pages):
        texts = []
        for img in page.images:
            try:
                texts.append(pytesseract.image_to_string(img.image, lang="fin+swe+eng"))
            except pytesseract.TesseractError:
                texts.append(pytesseract.image_to_string(img.image))
        pages.append(f"[page {i+1}]\n" + "\n".join(texts))
    return "\n".join(pages)


def extract_text(raw, content_type, url=""):
    """Return (text, error). error is 'needs_ocr' for PDFs without a text layer."""
    if "pdf" in (content_type or "").lower() or raw[:5] == b"%PDF-":
        text, _ = fetch.parse(url, "application/pdf", raw)
        if _content_len(text) >= 40:
            return text, None
        if ocr_available():
            try:
                text = ocr_pdf(raw)
                if _content_len(text) >= 40:
                    return text, None
            except Exception:
                pass
        return text, "needs_ocr"
    text, _ = fetch.parse(url, content_type or "text/html", raw)
    text = clean_text(text)
    return text, None if text.strip() else "empty_text"


# --- item pages (paatokset.hel.fi via genesis/adapters/helsinki_ahjo.py) ------------------

ITEM_TYPES = {"decision", "agenda"}
# Top-level sections of an item page, as the adapter writes them (one heading per line).
ITEM_SECTIONS = (r"Päätös|Päätösehdotus|Esitys|Esittelijän perustelut|Käsittely|Toimivalta|Lausunto|"
                 r"Päätöshistoria|Esittelijä|Lisätietojen antaja|Liitteet|"
                 r"Beslut|Beslutsförslag|Framställning|Föredragandens motiveringar|Behandling|Beslutshistoria")
ITEM_SECTION = re.compile(rf"^(?:{ITEM_SECTIONS})$")
HISTORY_HEADINGS = {"Päätöshistoria", "Beslutshistoria"}


def split_item(text, item_title):
    """One chunk per item page if it fits MAX_CHARS; else split at the section headings
    (and, inside "Päätöshistoria", at each earlier handling "<body> dd.mm.yyyy § N"), packing
    adjacent sections up to MAX_CHARS. section_title = "<item title> / <first heading>"."""
    text = _squash((text or "").replace("\r\n", "\n"))
    title = (item_title or "").strip() or next((l.strip()[:200] for l in text.split("\n") if l.strip()), None)
    if not _content_len(text):
        return []
    if len(text) <= MAX_CHARS:
        return [{"seq": 0, "section_title": title, "text": text, "page": None, "language": detect_language(text)}]
    lines = text.split("\n")
    cuts, in_history = [0], False
    for i, l in enumerate(lines[1:], 1):
        s = l.strip()
        if ITEM_SECTION.match(s) and not in_history:
            cuts.append(i)
            in_history = s in HISTORY_HEADINGS
        elif in_history and (m := SECONDARY.match(l)) and SECONDARY_BODY.search(m.group("body")):
            cuts.append(i)
    cuts.append(len(lines))
    segs = [("\n".join(lines[a:b]), lines[a].strip() if a else None) for a, b in zip(cuts, cuts[1:]) if a < b]
    packed = []
    for seg, head in segs:
        if packed and len(packed[-1][0]) + len(seg) + 1 <= MAX_CHARS:
            packed[-1][0] += "\n" + seg
        else:
            packed.append([seg, head])
    chunks = []
    for seg, head in packed:
        st = f"{title} / {head}" if head and title else (title or head)
        for a, b, t in _size_split(seg, st, lambda o: None):
            piece = _squash(seg[a:b])
            if _content_len(piece):
                chunks.append({"section_title": t, "text": piece, "page": None, "language": detect_language(piece)})
    for seq, c in enumerate(chunks):
        c["seq"] = seq
    return chunks


def split_tables(text, doc_type, title):
    """Budget / investment programme books: genesis.tables.split_investment_tables if available
    (owned by another step), else the generic size-based split."""
    try:
        from genesis import tables
        fn = getattr(tables, "split_investment_tables", None)
    except ImportError:
        fn = None
    if fn is not None:
        try:
            parts = fn(text) or []
        except Exception:
            parts = []
        chunks = []
        for p in parts:
            t = _squash(p.get("text") or "")
            if _content_len(t):
                chunks.append({"seq": len(chunks), "section_title": p.get("section_title") or title, "text": t,
                               "page": p.get("page"), "language": detect_language(t)})
        if chunks:
            return chunks
    return split_chunks(text, doc_type, title)


def chunk_document(text, doc_type, title=None, item_title=None):
    """Pick the chunking strategy for a document's text."""
    if doc_type in ITEM_TYPES and item_title:
        return split_item(text, item_title)
    if doc_type in NO_ITEM_TYPES:
        return split_tables(text, doc_type, title)
    return split_chunks(text, doc_type, title)


def rule_dropped(rule_result):
    try:
        r = json.loads(rule_result) if isinstance(rule_result, str) else rule_result
    except ValueError:
        return False
    return isinstance(r, dict) and r.get("keep") is False


def run(conn, limit=None):
    """Chunk unread documents. Text the collector already stored is used as is (no re-parse);
    otherwise the raw file is parsed (PDF / HTML / OCR). Documents the title rules dropped
    (rule_result keep=false) get read_at but no chunks: they never reach the AI steps."""
    sql = ("SELECT id, url, file_path, content_type, doc_type, title, text, item_title, rule_result"
           " FROM raw_documents WHERE read_at IS NULL ORDER BY id")
    rows = conn.execute(sql + (" LIMIT ?" if limit else ""), ((limit,) if limit else ())).fetchall()
    stats = {"documents": 0, "chunks": 0, "needs_ocr": 0, "skipped_by_rule": 0, "pre_extracted": 0, "errors": []}
    for row in rows:
        error, text, chunks = None, row["text"], []
        if rule_dropped(row["rule_result"]):
            stats["skipped_by_rule"] += 1
        elif text and text.strip():
            stats["pre_extracted"] += 1
            try:
                chunks = chunk_document(text, row["doc_type"], row["title"], row["item_title"])
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
        else:
            text = None
            try:
                raw = Path(row["file_path"]).read_bytes() if row["file_path"] else None
                if raw is None:
                    error = "missing file: no file_path"
            except OSError as exc:
                raw, error = None, f"missing file: {exc}"
            if raw is not None:
                try:
                    text, error = extract_text(raw, row["content_type"], row["url"])
                    if error is None:
                        chunks = chunk_document(text, row["doc_type"], row["title"], row["item_title"])
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
        if error == "needs_ocr":
            stats["needs_ocr"] += 1
        elif error:
            stats["errors"].append({"id": row["id"], "url": row["url"], "error": error})
        with conn:
            conn.execute("DELETE FROM document_chunks WHERE document_id=?", (row["id"],))
            conn.executemany(
                "INSERT INTO document_chunks(document_id, seq, section_title, text, language, page) VALUES (?,?,?,?,?,?)",
                [(row["id"], c["seq"], c["section_title"], c["text"], c["language"], c["page"]) for c in chunks])
            # read_at is set on errors too, so a broken document is not retried forever.
            conn.execute("UPDATE raw_documents SET text=?, read_at=?, read_error=? WHERE id=?",
                         (text if text and text.strip() else None, db.now(), error, row["id"]))
        stats["documents"] += 1
        stats["chunks"] += len(chunks)
    return stats
