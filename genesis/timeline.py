"""Procurement / implementation estimates and the facts-vs-estimates view of a project.

PURE functions only (no database, no LLM, no clock unless `today` is passed) so that
genesis/merge.py, genesis/score.py, genesis/engagement.py, digest and dashboard share them.

Public API
----------
  estimate_procurement(timeline, timeline_basis, stage, lifecycle, last_event_date)
        -> (text, basis) | (None, None)          e.g. ("2027-H2", "system_estimate")
  procurement_range(timeline, timeline_basis, stage, lifecycle, last_event_date)
        -> {"text", "basis", "milestone_basis", "start", "end", "date"} | None
           start/end = ISO first/last day of the period the estimate covers; date = the
           representative date (to_date(text)); milestone_basis in the opportunities
           vocabulary (confirmed | source_estimate | system_estimate)
  estimate_implementation(timeline, timeline_basis, procurement_text)
        -> (text, basis) | (None, None)          completion / implementation estimate
  to_date(text) -> ISO date | None               '2027' -> 2027-07-01, '2027-H2' -> 2027-10-01,
                                                 '2027-08' -> 2027-08-01, '2027-2028' -> 2027-01-01
  period_bounds(text) -> (start_iso, end_iso) | (None, None)
  half_year(date) -> "YYYY-H1|H2";  add_months(date, n) -> date (first of month)
  to_milestone_basis(basis) -> confirmed | source_estimate | system_estimate | None
  basis_label(basis) -> "confirmed" | "est. by source" | "est. by Genesis" | ""
  with_basis(text, basis) -> "2027-H2 (est. by Genesis)" | "-"
  budget_text(amount, confidence) -> "EUR 12.0M (confirmed)" | "EUR 450k (est. by source)" | "-"
  facts_and_estimates(project_dict) -> {"facts": [(label, value)], "estimates": [(label, value, basis)]}

Basis vocabulary (shown to sales next to every date and budget; both vocabularies accepted):
  stated          / confirmed        the source states it explicitly  -> "confirmed"
  estimated       / source_estimate  the source gives an estimate / target ("arviolta",
                                     "alustavasti", "tavoitteena")     -> "est. by source"
  system_estimate                    OUR rule-based guess (below)      -> "est. by Genesis"

Procurement estimate (conventional rules, `estimate_procurement`):
  1. The project timeline has a procurement value -> use it, basis = its timeline_basis
     (stated / estimated; unknown -> estimated).
  2. Lifecycle tendered / in_implementation / completed / cancelled -> no estimate (the
     procurement has happened or will not happen).
  3. Else derive from current_stage + last_event_date (date of the latest decision /
     document in the project's evidence), as a months-after window:
        need_identified      +18..36 months   (needs assessment -> plan -> budget -> tender)
        planning             +6..12  months   (hankesuunnitelma / project plan approved)
        budgeted             the budget year: documents dated Jul-Dec are budget books for
                             the NEXT year, Jan-Jun for the same year -> "YYYY"
        procurement_coming   +0..6   months   (decision to procure taken)
        tender_open          no estimate (already tendering)
     The window's midpoint is reported as a half-year, e.g. "2027-H2",
     basis = system_estimate (procurement_range also returns the full window).
Implementation / completion estimate (`estimate_implementation`):
  1. A completion value in the timeline -> use it (stated / estimated).
  2. Else procurement (any basis) + 12..24 months -> midpoint half-year, system_estimate.
"""
import datetime as dt
import re

from .signals import parse_earliest_date

CLOSED_LIFECYCLES = {"tendered", "in_implementation", "completed", "cancelled"}

# months after the last event: (min, max)
STAGE_WINDOWS = {
    "need_identified": (18, 36),
    "planning": (6, 12),
    "procurement_coming": (0, 6),
}
IMPLEMENTATION_WINDOW = (12, 24)

BASIS_LABELS = {"stated": "confirmed", "confirmed": "confirmed",
                "estimated": "est. by source", "source_estimate": "est. by source",
                "system_estimate": "est. by Genesis"}
MILESTONE_BASIS = {"stated": "confirmed", "confirmed": "confirmed", "estimated": "source_estimate",
                   "source_estimate": "source_estimate", "system_estimate": "system_estimate"}

_HALF = re.compile(r"^\s*((?:19|20)\d{2})-H([12])\s*$", re.I)
_YEAR = re.compile(r"^\s*((?:19|20)\d{2})\s*$")


def to_date(value):
    """Representative ISO date for a timeline value, for comparisons/sorting:
    '2027' -> mid-year 2027-07-01; '2027-H1' -> 2027-04-01; '2027-H2' -> 2027-10-01;
    other formats via signals.parse_earliest_date. None if unparseable."""
    if not isinstance(value, str):
        return None
    m = _HALF.match(value)
    if m:
        return f"{m.group(1)}-{'04' if m.group(2) == '1' else '10'}-01"
    m = _YEAR.match(value)
    if m:
        return f"{m.group(1)}-07-01"
    return parse_earliest_date(value)


def half_year(date):
    return f"{date.year}-H{1 if date.month <= 6 else 2}"


def add_months(date, months):
    y, m = divmod(date.month - 1 + months, 12)
    return dt.date(date.year + y, m + 1, 1)


def _iso(d):
    if isinstance(d, dt.date):
        return d
    if isinstance(d, str) and len(d) >= 10:
        try:
            return dt.date.fromisoformat(d[:10])
        except ValueError:
            return None
    return None


def _window_mid(start, window):
    lo, hi = window
    return half_year(add_months(start, (lo + hi) // 2))


def estimate_procurement(timeline, timeline_basis, stage, lifecycle, last_event_date):
    """Returns (value, basis) or (None, None). See module docstring."""
    timeline = timeline or {}
    timeline_basis = timeline_basis or {}
    proc = timeline.get("procurement")
    if isinstance(proc, str) and proc.strip():
        basis = timeline_basis.get("procurement")
        return proc.strip(), basis if basis in ("stated", "estimated") else "estimated"
    if lifecycle in CLOSED_LIFECYCLES:
        return None, None
    last = _iso(last_event_date)
    if last is None:
        return None, None
    if stage == "budgeted":
        return str(last.year + 1 if last.month >= 7 else last.year), "system_estimate"
    if stage in STAGE_WINDOWS:
        return _window_mid(last, STAGE_WINDOWS[stage]), "system_estimate"
    return None, None


def estimate_implementation(timeline, timeline_basis, procurement_value):
    """Completion / implementation estimate: (value, basis) or (None, None)."""
    timeline = timeline or {}
    timeline_basis = timeline_basis or {}
    comp = timeline.get("completion")
    if isinstance(comp, str) and comp.strip():
        basis = timeline_basis.get("completion")
        return comp.strip(), basis if basis in ("stated", "estimated") else "estimated"
    start = _iso(to_date(procurement_value))
    if start is None:
        return None, None
    return _window_mid(start, IMPLEMENTATION_WINDOW), "system_estimate"


def to_milestone_basis(basis):
    return MILESTONE_BASIS.get(basis)


def basis_label(basis):
    return BASIS_LABELS.get(basis, "")


def with_basis(value, basis):
    """'2027 (confirmed)', '2027-H2 (est. by Genesis)', '-' when no value."""
    if value in (None, ""):
        return "-"
    label = BASIS_LABELS.get(basis)
    return f"{value} ({label})" if label else str(value)


_MONTH = re.compile(r"^\s*((?:19|20)\d{2})-(0[1-9]|1[0-2])(?:-\d{2})?\s*$")
_RANGE = re.compile(r"^\s*((?:19|20)\d{2})\s*[-–]\s*((?:19|20)\d{2})\s*$")
_QUARTER = re.compile(r"^\s*[Qq]([1-4])\s*/?\s*((?:19|20)\d{2})\s*$")


def _month_end(year, month):
    return (add_months(dt.date(year, month, 1), 1) - dt.timedelta(days=1)).isoformat()


def period_bounds(value):
    """(first_day, last_day) ISO of the period a timeline value covers, or (None, None):
    '2027' -> whole year, '2027-H2' -> Jul-Dec, 'Q3 2027', '2027-08', '2027-2028'."""
    if not isinstance(value, str):
        return None, None
    m = _HALF.match(value)
    if m:
        y, h = int(m.group(1)), int(m.group(2))
        return dt.date(y, 1 if h == 1 else 7, 1).isoformat(), _month_end(y, 6 if h == 1 else 12)
    m = _YEAR.match(value)
    if m:
        y = int(m.group(1))
        return f"{y}-01-01", f"{y}-12-31"
    m = _RANGE.match(value)
    if m:
        return f"{m.group(1)}-01-01", f"{m.group(2)}-12-31"
    m = _QUARTER.match(value)
    if m:
        q, y = int(m.group(1)), int(m.group(2))
        return dt.date(y, 3 * q - 2, 1).isoformat(), _month_end(y, 3 * q)
    m = _MONTH.match(value)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        return dt.date(y, mo, 1).isoformat(), _month_end(y, mo)
    d = to_date(value)
    return (d, d) if d else (None, None)


def procurement_range(timeline, timeline_basis, stage, lifecycle, last_event_date):
    """Procurement estimate with its period (see module docstring), or None."""
    text, basis = estimate_procurement(timeline, timeline_basis, stage, lifecycle, last_event_date)
    if not text:
        return None
    start, end = period_bounds(text)
    if basis == "system_estimate" and stage in STAGE_WINDOWS:
        last = _iso(last_event_date)
        lo, hi = STAGE_WINDOWS[stage]
        start = add_months(last, lo).isoformat()
        end = (add_months(last, hi + 1) - dt.timedelta(days=1)).isoformat()
    return {"text": text, "basis": basis, "milestone_basis": to_milestone_basis(basis),
            "start": start, "end": end, "date": to_date(text)}


def budget_text(amount, confidence):
    """'EUR 12.0M (confirmed)', 'EUR 450k (est. by source)', '-'."""
    if not amount:
        return "-"
    amount = float(amount)
    if amount >= 1e6:
        txt = f"EUR {amount / 1e6:.1f}M"
    elif amount >= 1e3:
        txt = f"EUR {amount / 1e3:.0f}k"
    else:
        txt = f"EUR {amount:.0f}"
    return f"{txt} ({'confirmed' if confidence == 'stated' else 'est. by source'})"


def facts_and_estimates(p):
    """Split a project's dated/money fields into confirmed facts and estimates.

    `p` is a dict with parsed JSON fields: timeline, timeline_basis, estimated_budget_eur,
    budget_confidence, procurement_estimate, procurement_basis, case_ids, current_stage,
    lifecycle, last_event_date. Returns {"facts": [(label, value)], "estimates": [(label, value, basis)]}.
    """
    facts, estimates = [], []
    timeline = p.get("timeline") or {}
    basis = p.get("timeline_basis") or {}
    labels = {"planning_start": "Planning start", "procurement": "Procurement", "completion": "Completion"}
    for key, label in labels.items():
        v = timeline.get(key)
        if not v:
            continue
        if basis.get(key) == "stated":
            facts.append((label, v))
        else:
            estimates.append((label, v, "estimated"))
    if p.get("estimated_budget_eur"):
        b = budget_text(p["estimated_budget_eur"], p.get("budget_confidence"))
        if p.get("budget_confidence") == "stated":
            facts.append(("Budget", b.replace(" (confirmed)", "")))
        else:
            estimates.append(("Budget", b.replace(" (est. by source)", ""), "estimated"))
    if p.get("procurement_basis") == "system_estimate" and p.get("procurement_estimate"):
        estimates.append(("Procurement", p["procurement_estimate"], "system_estimate"))
    impl, impl_basis = estimate_implementation(timeline, basis, p.get("procurement_estimate"))
    if impl and impl_basis == "system_estimate":
        estimates.append(("Completion", impl, "system_estimate"))
    if p.get("case_ids"):
        facts.append(("Case IDs", ", ".join(p["case_ids"])))
    if p.get("lifecycle"):
        facts.append(("Status (latest document)", p["lifecycle"].replace("_", " ").capitalize()))
    if p.get("last_event_date"):
        facts.append(("Last decision / document", p["last_event_date"]))
    return {"facts": facts, "estimates": estimates}
