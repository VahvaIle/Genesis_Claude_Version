"""One parser for every date the documents state, with its precision.

    parse("2027")            -> 2027-07-01  start 2027-01-01  end 2027-12-31  precision "year"
    parse("2027-H1")         -> 2027-04-01  (middle of the half)              precision "half"
    parse("Q3 2027")         -> 2027-08-15  (middle of the quarter)           precision "quarter"
    parse("2027-08")         -> 2027-08-15                                     precision "month"
    parse("2027-08-20")      -> 2027-08-20                                     precision "day"
    parse("2027-2028")       -> middle of 2027-01-01..2028-12-31               precision "range"
    parse("2026-06..2026-09"), "2026-06 - 2026-09", "2026-06–2026-09"          precision "range"

Rules (config/timing.yaml documents them for the owner):
- year only -> 1 July; half-year -> 1 April / 1 October; quarter -> the 15th of its middle
  month; month -> the 15th; a range -> the middle day of the whole period.
- `start` / `end` are the first / last day of the stated period. A milestone is "past" only
  when its END is before today (a stated year is not over until 31 December).

Also accepted: "H2 2027", "2027 H2", "2027-Q3", "Q3/2027", "3Q 2027", and an ISO datetime.
Unparseable text -> None.
"""
import datetime as dt
import re
from dataclasses import dataclass

PRECISIONS = ("day", "month", "quarter", "half", "year", "range")

_Y = r"((?:19|20)\d{2})"
_PATTERNS = [
    ("day", re.compile(rf"^{_Y}-(\d{{2}})-(\d{{2}})(?:[T ].*)?$")),
    ("month", re.compile(rf"^{_Y}-(0[1-9]|1[0-2])$")),
    ("half", re.compile(rf"^{_Y}\s*[-/ ]?\s*H([12])$", re.I)),
    ("half_r", re.compile(rf"^H([12])\s*[-/ ]?\s*{_Y}$", re.I)),
    ("quarter", re.compile(rf"^{_Y}\s*[-/ ]?\s*Q([1-4])$", re.I)),
    ("quarter_r", re.compile(rf"^(?:Q([1-4])|([1-4])Q)\s*[-/ ]?\s*{_Y}$", re.I)),
    ("year", re.compile(rf"^{_Y}$")),
]
_RANGE_SPLIT = re.compile(r"\s*(?:\.\.|–|—|\s-\s|/(?=(?:19|20)\d{2}\b)|-(?=(?:19|20)\d{2}\b))\s*")


@dataclass(frozen=True)
class DateValue:
    date: dt.date          # representative day (used for windows and sorting)
    start: dt.date         # first day of the stated period
    end: dt.date           # last day of the stated period
    precision: str         # day | month | quarter | half | year | range
    text: str              # the text as stated

    @property
    def iso(self):
        return self.date.isoformat()


def _month_end(y, m):
    nxt = dt.date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    return nxt - dt.timedelta(days=1)


def _single(text):
    """Parse one period (no range). -> (start, end, rep, precision) or None."""
    t = text.strip()
    for kind, pat in _PATTERNS:
        m = pat.match(t)
        if not m:
            continue
        if kind == "day":
            try:
                d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
            return d, d, d, "day"
        if kind == "month":
            y, mo = int(m.group(1)), int(m.group(2))
            return dt.date(y, mo, 1), _month_end(y, mo), dt.date(y, mo, 15), "month"
        if kind in ("half", "half_r"):
            y, h = (int(m.group(1)), int(m.group(2))) if kind == "half" else (int(m.group(2)), int(m.group(1)))
            return (dt.date(y, 1 if h == 1 else 7, 1), _month_end(y, 6 if h == 1 else 12),
                    dt.date(y, 4 if h == 1 else 10, 1), "half")
        if kind in ("quarter", "quarter_r"):
            if kind == "quarter":
                y, q = int(m.group(1)), int(m.group(2))
            else:
                q, y = int(m.group(1) or m.group(2)), int(m.group(3))
            first = 3 * q - 2
            return dt.date(y, first, 1), _month_end(y, first + 2), dt.date(y, first + 1, 15), "quarter"
        if kind == "year":
            y = int(m.group(1))
            return dt.date(y, 1, 1), dt.date(y, 12, 31), dt.date(y, 7, 1), "year"
    return None


def parse(value):
    """DateValue for a stated date / period, or None. See module docstring."""
    if isinstance(value, DateValue):
        return value
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return DateValue(value, value, value, "day", value.isoformat())
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(value.split())
    one = _single(text)
    if one:
        start, end, rep, prec = one
        return DateValue(rep, start, end, prec, text)
    parts = [p for p in _RANGE_SPLIT.split(text) if p]
    if len(parts) == 2:
        a, b = _single(parts[0]), _single(parts[1])
        if a and b and a[0] <= b[1]:
            start, end = a[0], b[1]
            mid = start + (end - start) // 2
            return DateValue(mid, start, end, "range", text)
    return None


def to_iso(value):
    """Representative ISO date of a stated date, or None."""
    d = parse(value)
    return d.iso if d else None


def bounds(value):
    """(start_iso, end_iso) of a stated period, or (None, None)."""
    d = parse(value)
    return (d.start.isoformat(), d.end.isoformat()) if d else (None, None)


def precision(value):
    d = parse(value)
    return d.precision if d else None
