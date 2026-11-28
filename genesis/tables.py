"""Table-aware chunking and row parsing for budget / investment-programme PDFs.

Input is the text produced by `fetch.parse` for a PDF: pypdf *layout mode* lines
(columns kept at stable character offsets) with `[page N]` marker lines.

Two public functions:

* `split_investment_tables(text, max_chars=10_000)` -> [{"section_title", "text", "page"}]
  Chunks that follow the document's sections ("Liite 4 Talonrakennushankkeiden
  rakentamisohjelma ...", "3.3.2. 82 Talonrakennusinvestoinnit", ...). Inside a table a
  chunk boundary is only placed between logical rows, and a chunk that starts in the
  middle of a table begins with that table's header + unit lines (and the current row
  group heading), so no row is ever separated from its column headers / units.
  Whitespace-only columns of a table are narrowed (alignment is kept, non-space text
  is untouched), which makes the ~290-char-wide layout lines much cheaper to read.

* `parse_programme_rows(text)` -> [{"name", "total_cost_eur", "years", "unit", "page", ...}]
  A deterministic, precision-first parser for *project* rows of investment /
  construction programmes. Used by the evaluation as the coverage reference.

How tables are recognised
  A header block is a few adjacent short lines whose first cell is a header word
  ("Kohde", "Nimi", "Hankkeen nimi", ...) or which carry >= 2 year columns
  ("TA 2026", "TS 2028", "Alustava 2031", ...). Header cells are clustered by
  horizontal overlap into columns; each column gets a label ("TA 2027 milj. €",
  "Rakentamis- kustannukset milj. €", "Suunnittelun ja rakentamisen ajoitus") and from
  the label a kind (year / total / period_total / timing / location / area / rent /
  start / end / text) and a unit ("milj. €" -> 1e6, "1 000 €" -> 1e3, "€" -> 1).
  Data cells (split on runs of >= 2 spaces) are assigned to columns by overlap.

Known limits of `parse_programme_rows` (precision over recall)
  * Only tables with a project-level column (location, timing, area, content,
    start/end year or rent) or a "Nimi"/"Hankkeen nimi" header count as project
    tables; the aggregate "Investointiohjelma" appendix (Liite 3) and the department
    tables are skipped entirely.
  * Rows that look like subtotals / groupings are dropped: budget-account codes
    ("8 02 01 ..."), ALL-CAPS names, "yhteensä", "käytettäväksi", "suurpiiri",
    names ending in "hankkeet"/"investoinnit", "Muut ..."/"Kohdentamattomat ...".
  * Names wrapped over several lines are joined with simple rules (a fragment that
    starts in lower case or follows a connector "ja", ",", "-" is joined; an
    upper-case fragment directly below a row is joined only if it also continues
    another column, e.g. the second year of "2029-" / "2030"). A name that would still
    start in lower case (lost prefix) is dropped. Some names may therefore lack their
    last wrapped word.
  * If a row's numbers do not line up with the header columns (PDFs set in a
    proportional font drift by tens of characters), the numbers are only used when
    their count equals the number of money columns (order is then unambiguous);
    otherwise the row keeps its name but gets total_cost_eur=None, years={} and
    "uncertain": True.
  * Amounts are converted with the column unit; a cell such as "0" is kept as 0.
    Footnote digits glued to units ("1 000 €2") are ignored.
  * Rent tables (Vuokra- ja osakekohteet) give `annual_rent_eur`, not a total cost; their
    start/end years are the planned lease period, not construction years.
  * Tables whose header is not text-extractable (rotated / image headers, e.g. some 2024
    appendices 10-12) are not recognised and yield no rows.
  * Sections "ilmastobudjetti", "ottolainat", "avustukset", "jäsenmaksut" are never projects.

Measured on the 2027 budget book (415 pages): 827 project rows from Liite 4-12 and the
social/health/rescue appendices, 696 with a total cost; a manual check of 20 random rows
against the PDF text found all amounts and years correct and 1 name missing its last wrapped
line. 2024 budget book: 375 rows (Liite 4 and 6-9).
"""
import re

PAGE = re.compile(r"^\s*\[page (\d+)\]\s*$")
CELL = re.compile(r"\S+(?: \S+)*")                 # cells are separated by >= 2 spaces
NUM = re.compile(r"^[-−–]?\d{1,3}(?:[  ]\d{3})*(?:[,.]\d+)?$|^[-−–]?\d+(?:[,.]\d+)?$")
YEAR = re.compile(r"(?<![\d,.])(19[89]\d|20\d\d)(?![\d,.])")
YEAR_CELL = re.compile(r"^(?:(?:TA|TS|TAE|TP|Alustava|Alust\.?|Käyttö|Toteutuma|Ennuste|Arvio|Vuosi)\s*)?\d?\s?(19[89]\d|20\d\d)\)?$", re.I)
TIMING = re.compile(r"^((?:19|20)\d\d)\s*[-–]\s*((?:19|20)\d\d)?$|^((?:19|20)\d\d)$")
HEADER_FIRST = re.compile(r"^(Kohde|Kohteet|Nimi|Hankkeen nimi|Hanke|Hankkeet|Investointikohde|Projekti)\b", re.I)
HEADER_WORDS = re.compile(
    r"\b(TA|TS|TAE|TP|Alustava|Käyttö|Ennuste|Laajuus|Rakentamis|Rakenta-|Kokonais|Investointi|Inv\.|"
    r"kustannu|ajoitus|Sijainti|Osoite|Sisältö|Toteutusmuoto|brm2|htm2|milj|€|Yhteensä|aloitus|valmis|"
    r"vuokra|alkaminen|vuodet|Suunnittelun|alv)", re.I)
UNIT_WORDS = re.compile(r"€|milj|brm|htm|m2|ajoitus|alv|vuodet|aloitus|valmis|alkaminen|/ ?v\b|euroa|"
                        r"\b(TA|TS|Alustava|Ennuste)\b|(?<!\d)(19|20)\d\d(?!\d)", re.I)
SECTION = re.compile(r"^\s*(Liite \d+\b.*|\d+(?:\.\d+)+\.?\s+\S.*)$")
UPPER_TITLE = re.compile(r"OHJELMA|VUOSIKSI|VUOSINA|^LIITE")
SKIP_SECTIONS = re.compile(r"ilmastobudjet|ottolain|avustus|jäsenmaks", re.I)
TOC = re.compile(r"\.{5,}|…{3,}")
CONNECTOR = re.compile(r"(?:\b(?:ja|sekä|tai|och|and)|[,\-–/&+])$", re.I)
CODE = re.compile(r"^\d{1,2}(?: \d{2}){1,4}\b")
AGGREGATE = re.compile(
    r"yhteensä|\byht\.?$|käytettäväksi|suurpiiri\b|hankkeet$|investoinnit$|^muut\b|^kohdentamat|"
    r"myyntitulot|^varaus|^(uudis|perus|lisä)rakentaminen$|lautakunnan|toimialan$", re.I)


# ----------------------------------------------------------------------------- helpers

def _cells(line):
    """[(start, end, text)] split on runs of >= 2 spaces."""
    return [(m.start(), m.end(), m.group()) for m in CELL.finditer(line)]


def _is_num(s):
    return bool(NUM.match(s.replace(" ", " ")))


def _num(s):
    s = s.replace(" ", "").replace(" ", "").replace(",", ".").replace("−", "-").replace("–", "-")
    try:
        return float(s)
    except ValueError:
        return None


def unit_factor(label):
    """EUR multiplier of a unit / column label, or None if no monetary unit is stated."""
    l = (label or "").lower().replace(" ", " ")
    if re.search(r"milj|meur|m€|miljoonaa", l):
        return 1_000_000
    if re.search(r"1 ?000 ?(€|eur)|t ?€|teur|tuhatta|1000e", l):
        return 1_000
    if "€" in l or re.search(r"\beur(oa)?\b", l):
        return 1
    return None


def _unit_name(factor):
    return {1_000_000: "milj. €", 1_000: "1 000 €", 1: "€"}.get(factor)


def _split_pages(text):
    """[(page_no or None, [lines])]."""
    pages, cur, no = [], [], None
    for line in (text or "").split("\n"):
        m = PAGE.match(line)
        if m:
            if cur or no is not None:
                pages.append((no, cur))
            no, cur = int(m.group(1)), []
        else:
            cur.append(line.rstrip())
    if cur or no is not None:
        pages.append((no, cur))
    return pages


def _section_title(line):
    if TOC.search(line):
        return None
    m = SECTION.match(line)
    if not m:
        # 2024-style appendix titles: "TALONRAKENNUSHANKKEIDEN RAKENTAMISOHJELMA VUOSIKSI 2024–2033"
        # (optionally with a right-aligned "Liite 4" on the same line)
        cells = [c[2] for c in _cells(line)]
        tag = [c for c in cells if re.fullmatch(r"Liite \d+\.?", c)]
        rest = [c for c in cells if c not in tag]
        if len(rest) != 1 or len(tag) > 1:
            return None
        t = " ".join(rest[0].split())
        letters = [ch for ch in t if ch.isalpha()]
        upper = sum(ch.isupper() for ch in letters) / len(letters) if letters else 0
        if 12 <= len(t) <= 140 and not CODE.match(t) and upper > 0.8 and UPPER_TITLE.search(t):
            return (tag[0] + " " + t) if tag else t
        return None
    t = " ".join(m.group(1).split())
    if len(t) > 160 or len(t) < 6:
        return None
    if t.startswith("Liite") or re.match(r"\d+(\.\d+)+\.?\s+[A-ZÅÄÖ0-9]", t):
        return t
    return None


def _new_section(title, line, current):
    """True if `title` (found on `line`) starts a new section. Right-aligned running page titles
    count only for appendices ("Liite N ..."), and a title that is a truncated / longer variant
    of the current one is the same section."""
    if not title:
        return False
    if line.startswith(" " * 40) and not title.startswith("Liite"):
        return False
    return not (current and current[:40] == title[:40])


# ----------------------------------------------------------------------------- headers / columns

def _year_cells(cells):
    return [c for c in cells if YEAR_CELL.match(c[2])]


def _headerish(line, below):
    cells = _cells(line)
    if not cells or len(line.strip()) < 2:
        return False
    if any(len(c[2]) > 60 for c in cells):
        return False
    if any(_is_num(c[2]) and not YEAR_CELL.match(c[2]) and not re.fullmatch(r"\d", c[2]) for c in cells):
        return False
    if _section_title(line):
        return False
    if below:
        return bool(UNIT_WORDS.search(line))
    return len(cells) >= 2 and bool(HEADER_WORDS.search(line))


def _find_header(lines, i):
    """If line i anchors a table header, return (first, last) line indexes of the header block."""
    line = lines[i]
    cells = _cells(line)
    if not cells or TOC.search(line):
        return None
    first = HEADER_FIRST.match(cells[0][2]) and len(cells) >= 2 and _headerish(line, False)
    years = _year_cells(cells)
    others_num = [c for c in cells if _is_num(c[2]) and not YEAR_CELL.match(c[2])]
    yearrow = len(years) >= 2 and not others_num and all(len(c[2]) <= 60 for c in cells)
    if yearrow and len(years) < 3:
        # two years only: require TA/TS words nearby (a data row may hold "2025  2027")
        ctx = " ".join(lines[max(0, i - 2):i + 1])
        yearrow = bool(re.search(r"\b(TA|TS|Alustava)\b", ctx))
    if not (first or yearrow):
        return None
    a = i
    while a > 0 and i - a < 3 and lines[a - 1].strip() and _headerish(lines[a - 1], False):
        a -= 1
    b = i
    while b + 1 < len(lines) and b - i < 5 and lines[b + 1].strip() and _headerish(lines[b + 1], True):
        b += 1
    return a, b


def _column_kind(label):
    l = re.sub(r"(\w)-\s+(?=[a-zåäö])", r"\g<1>", label.lower())   # "rakenta- miskustan- nukset"
    if re.search(r"ajoitus|vuodet|toteutusaika", l) and not re.search(r"kustann", l):
        return "timing"
    if re.search(r"aloitus|alkaminen", l):
        return "start"
    if re.search(r"valmis", l):
        return "end"
    if re.search(r"vuokra", l) and re.search(r"€|eur", l):
        return "rent"
    if re.search(r"vuokra-aika", l):
        return "timing"
    if re.search(r"brm|htm|m2|laajuus", l):
        return "area"
    if re.search(r"sijainti|osoite|kaupunginosa", l):
        return "location"
    if re.search(r"sisältö|toteutusmuoto|kuvaus|vaihe", l):
        return "text"
    if re.search(r"kokonais|rakentamis-? ?kustannu|kustannusarvio|kustannusennuste|enimmäishinta|hankkeen kustann", l):
        return "total"
    if re.search(r"yht|yhteensä|kustannukset\s+(19|20)\d\d\s*[-–]", l):
        return "period_total"
    years = YEAR.findall(label)
    if len(years) == 1:
        return "year"
    if unit_factor(label):
        return "money"
    return "text"


def _columns(lines, a, b):
    """Cluster header cells of lines[a..b] into columns: [{start, end, label, kind, factor, year, actual}]."""
    spans = []
    for k in range(a, b + 1):
        for s, e, t in _cells(lines[k]):
            spans.append([s, e, [(k, s, t)]])
    spans.sort(key=lambda x: x[0])
    cols = []
    for s, e, parts in spans:
        hit = None
        for c in cols:
            if s < c[1] and e > c[0]:
                hit = c
                break
        if hit:
            hit[0], hit[1] = min(hit[0], s), max(hit[1], e)
            hit[2].extend(parts)
        else:
            cols.append([s, e, parts])
    # merging can create new overlaps; repeat until stable
    changed = True
    while changed:
        changed = False
        cols.sort(key=lambda c: c[0])
        for j in range(len(cols) - 1):
            if cols[j][1] > cols[j + 1][0]:
                cols[j][1] = max(cols[j][1], cols[j + 1][1])
                cols[j][2].extend(cols[j + 1][2])
                del cols[j + 1]
                changed = True
                break
    # a lone unit cell ("milj.   €" printed with a wide gap) belongs to the column on its left
    j = 1
    while j < len(cols):
        texts = " ".join(t for _, _, t in cols[j][2])
        if re.fullmatch(r"[€%]|e|eur", texts.strip(), re.I) and cols[j][0] - cols[j - 1][1] <= 5:
            cols[j - 1][1] = cols[j][1]
            cols[j - 1][2].extend(cols[j][2])
            del cols[j]
        else:
            j += 1
    out = []
    for s, e, parts in cols:
        parts.sort()
        label = " ".join(t for _, _, t in parts)
        kind = _column_kind(label)
        year = None
        if kind == "year":
            year = int(YEAR.findall(label)[0])
        out.append({"start": s, "end": e, "label": label, "kind": kind, "factor": unit_factor(label),
                    "year": year, "actual": bool(re.search(r"käyttö|toteut|ennuste|tp\b", label, re.I))})
    if out:
        out[0]["kind"] = "name"
    return out


MONEY = {"year", "total", "period_total", "rent", "money"}


def _assign(cells, cols):
    """Map data cells to column indexes. Returns ({col: [text]}, name_parts, misfit)."""
    by_col, name, misfit = {}, [], False
    name_end = cols[1]["start"] - 1 if len(cols) > 1 else 10 ** 6
    for s, e, t in cells:
        if s < name_end and (len(cols) < 2 or not _is_num(t) or e < cols[1]["start"]):
            name.append(t)
            continue
        if _is_num(t):
            # numbers are (mostly) right-aligned: nearest column by right edge
            ds = sorted((abs(e - cols[j]["end"]), j) for j in range(1, len(cols)))
            best = ds[0][1]
            if ds[0][0] > 8 or (len(ds) > 1 and ds[1][0] - ds[0][0] < 2):
                misfit = True
        else:
            best, ov = None, 0
            for j, c in enumerate(cols[1:], 1):
                o = min(e, c["end"] + 2) - max(s, c["start"] - 2)
                if o > ov:
                    best, ov = j, o
            if best is None:
                best = min(range(1, len(cols)), key=lambda j: abs(s - cols[j]["start"]))
        by_col.setdefault(best, []).append(t)
    return by_col, name, misfit


# ----------------------------------------------------------------------------- page model

def _page_tables(lines):
    """Find tables on one page. Returns [(a, b, end, cols)]: header lines a..b, rows b+1..end-1."""
    tables, i = [], 0
    while i < len(lines):
        h = _find_header(lines, i)
        if not h:
            i += 1
            continue
        a, b = h
        cols = _columns(lines, a, b)
        if len(cols) < 3 or not any(c["kind"] in MONEY or c["kind"] in {"start", "end", "timing"} for c in cols):
            i = b + 1
            continue
        end = b + 1
        while end < len(lines):
            ln = lines[end]
            if end > b + 1 and _find_header(lines, end):
                break
            if ln.strip() and _section_title(ln) and not ln.startswith(" " * 40):
                # a (left-aligned) section heading ends the table; right-aligned running titles do not
                if end > b + 2:
                    break
            cs = _cells(ln)
            if len(cs) == 1 and len(cs[0][2].split()) >= 9 and len(cols) > 1 and cs[0][1] > cols[1]["start"] + 5:
                break                                  # prose paragraph line
            end += 1
        tables.append((a, b, end, cols))
        i = end
    return tables


def _records(lines, b, end, cols):
    """Group table lines b+1..end-1 into logical rows.

    Returns [{"lines": [idx], "name": str, "cells": {col: [text]}, "numeric": bool, "misfit": bool, "heading": bool}]."""
    info = []
    for k in range(b + 1, end):
        cs = _cells(lines[k])
        if not cs:
            info.append(None)
            continue
        by_col, name, misfit = _assign(cs, cols)
        numeric = any(cols[j]["kind"] in MONEY and any(_is_num(t) for t in ts) for j, ts in by_col.items())
        if not numeric and any(cols[j]["kind"] in {"start", "end"} for j in by_col) and name:
            numeric = True                      # start/end-year tables (no money in the row itself)
        if not numeric and misfit and any(_is_num(t) and not YEAR.fullmatch(t) for ts in by_col.values() for t in ts):
            numeric = True                      # drifting layout: numbers exist but do not line up
        opened = any(cols[j]["kind"] in {"timing", "start"} and re.fullmatch(r"(19|20)\d\d\s*[-–]", " ".join(ts))
                     for j, ts in by_col.items())
        info.append({"k": k, "name": " ".join(name), "cells": by_col, "numeric": numeric, "misfit": misfit,
                     "open": opened, "raw": cs})

    recs, cur, pending = [], None, []

    def flush_pending_as_headings():
        for p in pending:
            recs.append({"lines": [p["k"]], "name": p["name"], "cells": p["cells"], "numeric": False,
                         "misfit": False, "heading": True})
        pending.clear()

    for idx, it in enumerate(info):
        if it is None:
            cur = None
            continue
        nxt = info[idx + 1] if idx + 1 < len(info) else None
        if it["numeric"]:
            if pending and pending[-1]["k"] == it["k"] - 1 and (
                    CONNECTOR.search(pending[-1]["name"]) or it["name"][:1].islower() or not it["name"]
                    or any(p["open"] for p in pending)):
                parts = [p for p in pending]
                rec = {"lines": [p["k"] for p in parts] + [it["k"]],
                       "name": " ".join([p["name"] for p in parts] + [it["name"]]).strip(),
                       "cells": {}, "numeric": True, "misfit": it["misfit"], "heading": False, "raw": it["raw"]}
                for p in parts:
                    for j, ts in p["cells"].items():
                        rec["cells"].setdefault(j, []).extend(ts)
                pending.clear()
            else:
                flush_pending_as_headings()
                rec = {"lines": [it["k"]], "name": it["name"], "cells": {}, "numeric": True,
                       "misfit": it["misfit"], "heading": False, "raw": it["raw"]}
            for j, ts in it["cells"].items():
                rec["cells"].setdefault(j, []).extend(ts)
            recs.append(rec)
            cur = rec
            continue
        # text-only line
        nxt_adjacent = nxt is not None and nxt["k"] == it["k"] + 1
        if it["open"] and nxt_adjacent:
            # "2028-" in the timing column: the row's numbers follow on the next line(s)
            if pending and not any(p["open"] for p in pending):
                flush_pending_as_headings()
            cur = None
            pending.append(it)
            continue
        adjacent = cur is not None and cur["lines"][-1] == it["k"] - 1
        lower = it["name"][:1].islower() or it["name"][:1] in "()/&+"
        other_cols = bool(it["cells"])
        if adjacent and (lower or other_cols or (CONNECTOR.search(cur["name"]) and not
                                                (nxt and nxt["numeric"] and CONNECTOR.search(it["name"])))):
            if not (nxt and nxt["numeric"] and CONNECTOR.search(it["name"]) and not lower and not other_cols):
                cur["lines"].append(it["k"])
                cur["name"] = (cur["name"] + " " + it["name"]).strip()
                for j, ts in it["cells"].items():
                    cur["cells"].setdefault(j, []).extend(ts)
                continue
        cur = None
        if nxt_adjacent and (CONNECTOR.search(it["name"]) or (nxt["numeric"] and nxt["name"][:1].islower())
                             or (not nxt["numeric"] and pending)):
            pending.append(it)
            continue
        if pending:
            flush_pending_as_headings()
        if nxt_adjacent and nxt["name"][:1].islower() and not nxt["numeric"]:
            pending.append(it)
            continue
        recs.append({"lines": [it["k"]], "name": it["name"], "cells": it["cells"], "numeric": False,
                     "misfit": False, "heading": True})
    flush_pending_as_headings()
    recs.sort(key=lambda r: r["lines"][0])
    return recs


def _clean_name(name):
    name = " ".join(name.split())
    return name.strip(" ,;")


def _is_aggregate(name):
    n = name.strip()
    letters = [ch for ch in n if ch.isalpha()]
    if not letters or len(letters) < 3:
        return True
    if CODE.match(n):
        return True
    upper = sum(ch.isupper() for ch in letters) / len(letters)
    if upper > 0.6 and len(letters) > 4:
        return True
    return bool(AGGREGATE.search(n))


def _project_table(cols):
    kinds = {c["kind"] for c in cols}
    return bool(kinds & {"location", "timing", "area", "start", "end", "rent"}) or \
        bool(re.match(r"(Nimi|Hankkeen nimi|Hanke)\b", cols[0]["label"], re.I))


# ----------------------------------------------------------------------------- row parser

def _realign(rec, cols):
    """Drifting layout (proportional fonts): map the numeric line's cells by order around the
    timing cell ("2024-2026"). Cells left of it fill the columns left of the timing column
    right-to-left; cells right of it are used only if their count equals the number of
    columns right of the timing column. Returns {col: value}, or None if not possible.
    Also fixes rec["name"] / rec["cells"] (name = first cell only)."""
    tcol = next((j for j, c in enumerate(cols) if c["kind"] == "timing"), None)
    raw = rec.get("raw") or []
    ti = next((i for i, (_, _, t) in enumerate(raw) if re.fullmatch(r"(19|20)\d\d\s*[-–]\s*((19|20)\d\d)?", t)), None)
    if tcol is None or ti is None or ti == 0:
        return None
    before, after = raw[1:ti], raw[ti + 1:]
    left = list(range(1, tcol))
    right = list(range(tcol + 1, len(cols)))
    vals, cells = {}, {tcol: [raw[ti][2]]}
    for j, (_, _, t) in zip(reversed(left), reversed(before)):
        cells[j] = [t]
        if cols[j]["kind"] in MONEY:
            if not _is_num(t):
                return None
            vals[j] = _num(t)
    extra = before[:max(0, len(before) - len(left))]
    if len(after) == len(right):
        for j, (_, _, t) in zip(right, after):
            if not _is_num(t):
                return None
            cells[j] = [t]
            if cols[j]["kind"] in MONEY:
                vals[j] = _num(t)
    rec["cells"] = cells
    rec["name"] = " ".join([raw[0][2]] + [t for _, _, t in extra])
    rec["years_uncertain"] = len(after) != len(right)
    return vals


def _row_values(rec, cols, table_factor):
    """Convert a record's cells into amounts. Returns dict or None if numbers are unusable."""
    vals = {}
    for j, ts in rec["cells"].items():
        nums = [t for t in ts if _is_num(t)]
        if cols[j]["kind"] in MONEY and nums:
            if len(nums) > 1:
                rec["misfit"] = True              # two numbers in one column: alignment lost
                break
            vals[j] = _num(nums[0])
    if rec["misfit"]:
        realigned = _realign(rec, cols)
        if realigned is None:
            return None
        vals = realigned
    out = {"years": {}, "actuals": {}, "total": None, "period_total": None, "rent": None}
    for j, v in vals.items():
        c = cols[j]
        f = c["factor"] or table_factor
        if v is None or f is None:
            continue
        eur = round(v * f)
        if c["kind"] == "year":
            (out["actuals"] if c["actual"] else out["years"]).setdefault(c["year"], eur)
        elif c["kind"] in ("total", "period_total", "rent"):
            out[c["kind"]] = eur
    return out


def _timing(rec, cols):
    start = end = None
    for j, ts in rec["cells"].items():
        kind = cols[j]["kind"]
        joined = re.sub(r"(?<!\d)((?:19|20)\d\d)\d(?!\d)", r"\g<1>", " ".join(ts))   # "20364": year + footnote 4
        ys = [int(y) for y in YEAR.findall(joined)]
        if not ys:
            continue
        if kind == "timing":
            start, end = ys[0], ys[-1]
        elif kind == "start":
            start = ys[0]
        elif kind == "end":
            end = ys[-1]
    return start, end


def parse_programme_rows(text, include_aggregates=False):
    """Best-effort deterministic parser of investment-programme project rows.

    Returns [{"name", "total_cost_eur", "years": {year: eur}, "unit", "page", "section",
    "group", "location", "start_year", "end_year", "annual_rent_eur", "uncertain"}].
    See the module docstring for the rules and their limits."""
    rows = []
    section = None
    for page, lines in _split_pages(text):
        for ln in lines:
            t = _section_title(ln)
            if _new_section(t, ln, section):
                section = t
                break
        for a, b, end, cols in _page_tables(lines):
            for k in range(0, a):
                t = _section_title(lines[k])
                if t:
                    section = t
            project = _project_table(cols)
            factors = [c["factor"] for c in cols if c["factor"]]
            table_factor = max(set(factors), key=factors.count) if factors else None
            group = None
            for rec in _records(lines, b, end, cols):
                name = _clean_name(rec["name"])
                if rec["heading"]:
                    if name:
                        group = name
                    continue
                aggregate = (not project) or _is_aggregate(name) or bool(section and SKIP_SECTIONS.search(section))
                if aggregate and not include_aggregates:
                    continue
                if not name or name[:1].islower() or len(name) < 4:
                    continue
                if not rec["misfit"] and len(cols) > 1 and cols[1]["kind"] == "location" and \
                        not rec["cells"].get(1) and sum(c[0] < cols[1]["start"] for c in rec.get("raw") or []) > 1:
                    rec["misfit"] = True      # the location drifted into the name column
                v = _row_values(rec, cols, table_factor)
                if rec["misfit"]:
                    name = _clean_name(rec["name"])
                start, end_y = _timing(rec, cols)
                if v and not aggregate:
                    amounts = list(v["years"].values()) + [v["total"] or 0, v["period_total"] or 0]
                    kinds = {c["kind"] for c in cols}
                    if any(a < 0 for a in amounts):
                        aggregate = True          # subsidy / funding rows ("MAL-avustukset")
                    elif {"timing", "total"} <= kinds and v["total"] is None and start is None:
                        aggregate = True          # "Investoinnit avustusten jälkeen" and other sums
                    if aggregate and not include_aggregates:
                        continue
                loc = None
                for j, ts in rec["cells"].items():
                    if cols[j]["kind"] == "location":
                        loc = " ".join(ts)
                rows.append({
                    "name": name,
                    "total_cost_eur": v["total"] if v else None,
                    "years": dict(sorted(v["years"].items())) if v and not rec.get("years_uncertain") else {},
                    "unit": _unit_name(table_factor),
                    "page": page,
                    "section": section,
                    "group": group,
                    "location": loc,
                    "start_year": start,
                    "end_year": end_y,
                    "annual_rent_eur": v["rent"] if v else None,
                    "period_total_eur": v["period_total"] if v else None,
                    "actuals": dict(sorted(v["actuals"].items())) if v else {},
                    "uncertain": v is None or bool(rec.get("years_uncertain")),
                    "aggregate": aggregate,
                })
    return rows


# ----------------------------------------------------------------------------- chunker

def _compress(block):
    """Narrow whitespace-only columns of a block of lines to 2 spaces; keep alignment."""
    if not block:
        return block
    width = max(len(l) for l in block)
    blank = [all(i >= len(l) or l[i] == " " for l in block) for i in range(width)]
    keep, run = [], 0
    for i in range(width):
        if blank[i]:
            run += 1
            keep.append(run <= 2)
        else:
            run = 0
            keep.append(True)
    # drop the leading gutter entirely
    i = 0
    while i < width and blank[i]:
        keep[i] = False
        i += 1
    return ["".join(ch for i, ch in enumerate(l) if keep[i]).rstrip() for l in block]


def _prose(line):
    return re.sub(r"^[ \t]{5,}", "    ", line.rstrip())


def split_investment_tables(text, max_chars=10_000, min_chars=1_500):
    """Chunk budget / investment-programme text into coherent table sections.

    Returns [{"section_title", "text", "page"}]. Never splits a table row from its
    column headers and units: a chunk starting inside a table repeats the header block."""
    # 1. atoms: (page, section, kind, lines, header_lines, group_line)
    atoms = []
    section = None
    for page, lines in _split_pages(text):
        tables = _page_tables(lines)
        spans = {}
        for a, b, end, cols in tables:
            spans[a] = (b, end, cols)
        i = 0
        para = []

        def flush_para():
            if any(l.strip() for l in para):
                atoms.append({"page": page, "section": section, "kind": "text",
                              "lines": [_prose(l) for l in para], "header": None, "group": None})
            para.clear()

        while i < len(lines):
            if i in spans:
                flush_para()
                b, end, cols = spans[i]
                block = _compress(lines[i:end])
                header = block[:b - i + 1]
                recs = _records(lines, b, end, cols)
                atoms.append({"page": page, "section": section, "kind": "header", "lines": header,
                              "header": header, "group": None})
                group = None
                for rec in recs:
                    ls = [block[k - i] for k in range(rec["lines"][0], rec["lines"][-1] + 1)]
                    if rec["heading"]:
                        group = block[rec["lines"][0] - i].strip()
                    atoms.append({"page": page, "section": section, "kind": "row", "lines": ls,
                                  "header": header, "group": None if rec["heading"] else group})
                i = end
                continue
            ln = lines[i]
            t = _section_title(ln)
            if _new_section(t, ln, section):
                flush_para()
                section = t
            if not ln.strip():
                para.append("")
                flush_para()
            else:
                para.append(ln)
            i += 1
        flush_para()

    # 2. assemble chunks
    chunks = []
    cur = {"lines": [], "page": None, "section": None, "size": 0, "table": False, "last_page": None,
           "header": None}

    def close():
        body = "\n".join(cur["lines"]).strip("\n")
        body = re.sub(r"\n{3,}", "\n\n", body)
        if body.strip():
            chunks.append({"section_title": cur["section"], "text": body, "page": cur["page"]})
        cur.update(lines=[], page=None, size=0, table=False, last_page=None, header=None)

    def add(lines, page, section):
        if cur["page"] is None:
            cur["page"], cur["section"] = page, section
        elif page != cur["last_page"] and page is not None:
            cur["lines"].append(f"[page {page}]")
            cur["size"] += 12
        cur["last_page"] = page
        cur["lines"].extend(lines)
        cur["size"] += sum(len(l) + 1 for l in lines)

    for at in atoms:
        size = sum(len(l) + 1 for l in at["lines"])
        new_section = at["section"] != cur["section"] and cur["lines"]
        if new_section and (cur["table"] or cur["size"] >= min_chars or at["kind"] == "header"):
            close()
        if at["kind"] == "header" and cur["lines"] and cur["header"] == at["lines"]:
            # same table continues on the next page with an identical header: add page marker only
            if cur["size"] + size <= max_chars:
                add([], at["page"], at["section"])
                continue
        if cur["lines"] and cur["size"] + size > max_chars:
            close()
        if at["kind"] == "header":
            if cur["lines"] and not cur["table"] and cur["size"] >= min_chars:
                close()
            add(at["lines"], at["page"], at["section"])
            cur["table"], cur["header"] = True, at["lines"]
            continue
        if at["kind"] == "row" and not cur["lines"]:
            prefix = list(at["header"])
            if at["group"]:
                prefix.append(at["group"] + "  (jatkuu)")
            add(prefix, at["page"], at["section"])
            cur["table"], cur["header"] = True, at["header"]
        if size > max_chars:                       # a single oversized paragraph / row: split by lines
            for ln in at["lines"]:
                if cur["size"] + len(ln) + 1 > max_chars and cur["lines"]:
                    close()
                    if at["kind"] == "row":
                        add(list(at["header"]), at["page"], at["section"])
                add([ln], at["page"], at["section"])
            continue
        add(at["lines"], at["page"], at["section"])
        if at["kind"] == "row":
            cur["table"] = True
    close()
    for c in chunks:
        if c["section_title"] is None:
            c["section_title"] = ""
    return chunks
