"""Customer-engagement calculation: WHEN should the client talk to the buyer?

Deterministic (no LLM), recomputed on every run because the class depends on today's date.
Method: docs/ENGAGEMENT.md. Priors: config/cycles.json (milestone chains, Finnish keyword
rules). Windows, lead times, confidence, classes: config/timing.yaml.

Public API
----------
  load_cycles(path=None) -> dict                      read config/cycles.json
  calibrate(conn, cycles=None, today=None) -> dict    chains with empirical medians where n >= min_n
  reconstruct_timeline(conn, project_id, today=None, cycles=None) -> [event]
  window(est, lead, first_evidence, min_prep) -> (start, end, clamped)
  classify(today, start, end, clamped) -> act_now | act_now_urgent | monitor | expired
  project_class(opportunities, lifecycle) -> {"class", "urgent", "hidden_reason", "best"}
  run(conn, catalogue, today=None, cycles=None, timing=None) -> stats
        writes `opportunities` (one row per project, service, milestone; stale rows deleted),
        projects.project_class and projects.engagement JSON.

Per service opportunity (timing.yaml has the formulas):
  est_procurement = the date stated in the source for that milestone (newest document wins),
                    else a Genesis estimate along the category's milestone chain;
  first_evidence  = date of the earliest document about the project (never after today);
  window_start    = max(est_procurement - lead_time, first_evidence)
  window_end      = est_procurement - min_prep_months
  class           = act_now | act_now_urgent (window clamped) | monitor | expired (window over,
                    even with no sign of a tender) | too_late (milestone confirmed in the past) |
                    tendered | in_implementation (from the lifecycle).
Project class: act_now if any service is act_now / urgent, else monitor if any is monitor, else
hidden (with the reason). Hidden projects keep their rows, so lead time and recall stay measurable.
"""
import copy
import datetime as dt
import json
import re
import statistics
from pathlib import Path

from . import config as cfgmod
from . import dates as dmod
from . import db as dbmod
from .signals import ACTIVE_LIFECYCLES, CATEGORIES

CYCLES_PATH = Path(__file__).resolve().parent.parent / "config" / "cycles.json"
DAYS_PER_MONTH = 30.4375
DONE = {"occurred", "decided", "started", "concluded"}
SHOWN = ("act_now_urgent", "act_now", "monitor")
HIDDEN = ("expired", "too_late", "tendered", "in_implementation")
CLASS_ORDER = SHOWN + HIDDEN
LIFECYCLE_CLASS = {"tendered": "tendered", "in_implementation": "in_implementation",
                   "completed": "in_implementation"}
STATUS_WORDS = {"started": "started (tender published)", "concluded": "concluded",
                "occurred": "taken place", "decided": "decided"}


# ---------------------------------------------------------------- small helpers

def load_cycles(path=None):
    return json.loads(Path(path or CYCLES_PATH).read_text(encoding="utf-8"))


def _date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return dt.date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def _plus(d, months):
    return d + dt.timedelta(days=round(months * DAYS_PER_MONTH))


def _months_between(a, b):
    return (b - a).days / DAYS_PER_MONTH


def _json(v, default):
    if isinstance(v, (list, dict)):
        return v
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default


def _norm(s):
    return " ".join(str(s or "").lower().split())


def _ym(d):
    return d.isoformat()[:7]


# ---------------------------------------------------------------- cycles model

def resolve(cycles):
    """Deep copy of cycles with every category's chain materialised (same_as / aliases applied) and
    every step annotated {"n": 0, "source": "prior"} unless already calibrated."""
    if cycles.get("_resolved"):
        return cycles
    out = copy.deepcopy(cycles)
    raw = {k: v for k, v in cycles.get("categories", {}).items() if not k.startswith("_")}
    aliases = {k: v for k, v in cycles.get("category_aliases", {}).items() if not k.startswith("_")}

    def get(cat, depth=0):
        if depth > 5:
            return None
        spec = raw.get(cat)
        if spec is None:
            return get(aliases[cat], depth + 1) if cat in aliases else None
        if "same_as" in spec:
            base = copy.deepcopy(get(spec["same_as"], depth + 1))
            base.update({k: v for k, v in spec.items() if k != "same_as"})
            return base
        return copy.deepcopy(spec)

    resolved = {}
    for cat in dict.fromkeys(list(CATEGORIES) + list(raw)):
        chain = get(cat) or get("other_building") or get("other")
        for step in chain["steps"].values():
            step.setdefault("n", 0)
            step.setdefault("source", "prior")
        resolved[cat] = chain
    out["categories"] = resolved
    out["_resolved"] = True
    return out


class Model:
    """Resolved cycles + timing config + precompiled keyword rules + per-category tree info."""

    def __init__(self, cycles, timing=None):
        self.cycles = resolve(cycles)
        self.timing = timing or cfgmod.timing()
        self.rules = [(r.get("milestone"), r["status"],
                       [re.compile(p, re.I) for p in r.get("title", [])],
                       [re.compile(p, re.I) for p in r.get("text", [])])
                      for r in self.cycles["keyword_rules"]["rules"]]
        self.deadline = [re.compile(p, re.I) for p in self.cycles["decided_deadline_patterns"]["patterns"]]
        self._chains = {}

    def chain(self, category):
        key = category if category in self.cycles["categories"] else "other"
        if key not in self._chains:
            c = self.cycles["categories"].get(key) or next(iter(self.cycles["categories"].values()))
            steps = c["steps"]
            parent = {m: s["after"] for m, s in steps.items()}
            depth = {"need_identified": 0}

            def dep(m, seen=()):
                if m not in depth:
                    depth[m] = (dep(parent[m], seen + (m,)) if m not in seen and m in parent else 0) \
                        + steps[m]["months"]["typical"]
                return depth[m]
            for m in steps:
                dep(m)
            self._chains[key] = {"key": key, "steps": steps, "parent": parent, "depth": depth,
                                 "default": c["default_procurement"], "complexity": c.get("complexity", 1.0)}
        return self._chains[key]

    def has(self, chain, m):
        return m == "need_identified" or m in chain["steps"]

    def ancestors(self, chain, m):
        out, seen = [], set()
        while m in chain["parent"] and m not in seen:
            seen.add(m)
            m = chain["parent"][m]
            out.append(m)
        return out

    def path_edges(self, chain, a, b):
        """Child milestones of the edges from ancestor a down to b (empty if a is not an ancestor)."""
        edges, m = [], b
        while m != a:
            if m not in chain["parent"]:
                return []
            edges.append(m)
            m = chain["parent"][m]
        return edges[::-1]

    def match(self, chain, title, text):
        """First keyword rule that matches -> (milestone or None, status) | None."""
        for milestone, status, tpats, xpats in self.rules:
            hit = (title and any(p.search(title) for p in tpats + xpats)) or \
                  (text and any(p.search(text) for p in xpats))
            if hit:
                m = chain["default"] if milestone in (None, "@procurement") else milestone
                return (m if self.has(chain, m) else None), status
        return None

    def at(self, chain, name):
        return chain["default"] if name == "@procurement" else name


# ---------------------------------------------------------------- loading (bulk)

def _load(conn, project_id=None):
    if project_id is None:
        projects = conn.execute("SELECT * FROM projects WHERE status != 'dismissed' ORDER BY id").fetchall()
    else:
        projects = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchall()
    where, params = ("", ()) if project_id is None else ("WHERE ps.project_id = ?", (project_id,))
    sigs = {}
    for r in conn.execute(
            "SELECT ps.project_id, s.id, s.signal_id, s.signal, s.created_at, s.lifecycle AS lc, s.case_id AS cid,"
            " d.id AS doc_id, d.url AS doc_url, d.body AS doc_body, d.meeting_date, d.published_at,"
            " d.item_title, d.title AS doc_title, d.case_history"
            " FROM project_signals ps JOIN signals s ON s.id = ps.signal_id"
            " LEFT JOIN document_chunks c ON c.id = s.chunk_id LEFT JOIN raw_documents d ON d.id = c.document_id "
            + where, params):
        sig = _json(r["signal"], {})
        sigs.setdefault(r["project_id"], []).append({"row": r, "sig": sig})
    wanted = set()
    for p in projects:
        wanted.update(_json(p["case_ids"], []))
    for lst in sigs.values():
        for x in lst:
            if x["row"]["cid"] or x["sig"].get("case_id"):
                wanted.add(x["row"]["cid"] or x["sig"].get("case_id"))
    docs = {}
    if wanted:
        for r in conn.execute("SELECT id, url, body, meeting_date, case_id, case_history, item_title, title"
                              " FROM raw_documents WHERE case_id IS NOT NULL"):
            if r["case_id"] in wanted:
                docs.setdefault(r["case_id"], []).append(r)
    return projects, sigs, docs


# ---------------------------------------------------------------- timeline reconstruction

def _sig_date(x):
    r, s = x["row"], x["sig"]
    ev_dates = [e.get("document_date") for e in s.get("evidence") or [] if e.get("document_date")]
    for cand in (r["meeting_date"], max(ev_dates) if ev_dates else None, r["published_at"], r["created_at"]):
        d = _date(cand)
        if d:
            return d
    return None


def build_events(model, p, sig_rows, docs_by_case, today):
    """Chronological events of one project: our signals, the portal's decision history and the
    future dates the documents state (`planned`, with stated_on = the stating document's date)."""
    chain = model.chain(p["category"])
    events, seen_keys, seen_urls = [], set(), set()

    def add(ev):
        events.append(ev)
        seen_keys.add((ev["date"], _norm(ev["body"])))
        if ev["url"]:
            seen_urls.add(ev["url"])

    sigs = sorted(sig_rows, key=lambda x: (_sig_date(x) or dt.date.min, x["row"]["id"]))
    for x in sigs:
        r, s = x["row"], x["sig"]
        d = _sig_date(x)
        if not d:
            continue
        quotes = [e.get("quote_original") for e in s.get("evidence") or [] if e.get("quote_original")]
        text = " ".join(quotes + [s.get("summary_en") or ""])
        title = r["item_title"] or r["doc_title"] or ""
        hit = model.match(chain, title, text)
        source = "rule"
        if hit is None:
            fb = model.cycles["stage_milestones"].get(s.get("signal_stage"))
            hit, source = None, "none"
            if fb:
                m = model.at(chain, fb["milestone"])
                hit, source = ((m if model.has(chain, m) else None), fb["status"]), "stage"
        milestone, status = hit if hit else (None, "occurred")
        future = d > today
        first = (s.get("evidence") or [{}])[0]
        add({"date": d.isoformat(), "date_basis": "source_estimate" if future else "confirmed",
             "milestone": milestone, "milestone_source": source,
             "status": "planned" if future else status, "kind": "signal", "body": r["doc_body"],
             "description": s.get("summary_en") or title or None,
             "quote": first.get("quote_original"), "url": first.get("source_url") or r["doc_url"],
             "stage": s.get("signal_stage"), "lifecycle": s.get("lifecycle") or r["lc"],
             "case_id": r["cid"] or s.get("case_id"), "signal_id": r["signal_id"]})

    # portal decision history: every document of the project's case ids + its case_history
    portal, doc_rows = {}, []
    cases = set(_json(p["case_ids"], [])) | {x["row"]["cid"] or x["sig"].get("case_id") for x in sigs}
    for cid in cases:
        doc_rows += docs_by_case.get(cid, [])
    for x in sigs:
        r = x["row"]
        if r["doc_id"] is not None:
            doc_rows.append({"url": r["doc_url"], "body": r["doc_body"], "meeting_date": r["meeting_date"],
                             "case_history": r["case_history"], "item_title": r["item_title"],
                             "title": r["doc_title"], "case_id": r["cid"]})
    for r in doc_rows:
        items = [h for h in _json(r["case_history"], []) if isinstance(h, dict)]
        if r["meeting_date"]:
            items.append({"date": r["meeting_date"], "body": r["body"], "url": r["url"],
                          "title": r["item_title"] or r["title"]})
        for h in items:
            d = _date(h.get("date"))
            if not d:
                continue
            key = (d.isoformat(), _norm(h.get("body")))
            if key in seen_keys or h.get("url") in seen_urls or key in portal:
                continue
            title = h.get("title") or h.get("meeting") or ""
            hit = model.match(chain, title, None) if h.get("title") else None
            milestone, status = hit if hit else (None, "occurred")
            future = d > today
            portal[key] = {"date": key[0], "date_basis": "source_estimate" if future else "confirmed",
                           "milestone": milestone, "milestone_source": "rule" if hit else "none",
                           "status": "planned" if future else status, "kind": "portal", "body": h.get("body"),
                           "description": h.get("meeting") or title or "Decision / handling",
                           "quote": None, "url": h.get("url"), "stage": None, "lifecycle": None,
                           "case_id": r["case_id"], "signal_id": None}
    events += portal.values()

    # Stated future dates (expected_timeline). Every signal that states a field gives one planned
    # event; analyse() keeps, per milestone, the one from the NEWEST document (date precedence).
    for field, targets in model.cycles["timeline_fields"].items():
        if field.startswith("_"):
            continue
        cands = [model.at(chain, t) for t in targets]
        milestone = next((m for m in cands if model.has(chain, m)), None)
        for x in sigs:
            s = x["sig"]
            text = ((s.get("expected_timeline") or {}).get(field) or "").strip()
            dv = dmod.parse(text)
            if not dv:
                continue
            stated_on = _sig_date(x)
            # A period that was already over when the document stated it ("planning started in
            # 2019" in a 2026 decision) is history, not an upcoming milestone.
            if stated_on and dv.end < stated_on:
                continue
            # The source says it has not happened yet on the day it wrote this: a period that
            # contains the document date starts no earlier than that date.
            rep = max(dv.date, stated_on) if stated_on and dv.start <= stated_on <= dv.end else dv.date
            basis = "confirmed" if ((s.get("timeline_basis") or {}).get(field) == "stated"
                                    and _deadline(model, s)) else "source_estimate"
            first = (s.get("evidence") or [{}])[0]
            stated = (s.get("timeline_basis") or {}).get(field) == "stated"
            events.append({"date": rep.isoformat(), "date_end": dv.end.isoformat(), "date_start": dv.start.isoformat(),
                           "date_text": text, "precision": dv.precision, "date_basis": basis, "stated": stated,
                           "stated_on": stated_on.isoformat() if stated_on else None, "field": field,
                           "milestone": milestone, "milestone_source": "timeline", "status": "planned",
                           "kind": "planned", "body": x["row"]["doc_body"],
                           "description": f"Stated {field.replace('_', ' ')}: {text}",
                           "quote": first.get("quote_original"),
                           "url": first.get("source_url") or x["row"]["doc_url"],
                           "stage": None, "lifecycle": None, "case_id": x["row"]["cid"],
                           "signal_id": x["row"]["signal_id"]})
    events.sort(key=lambda e: (e["date"], {"portal": 0, "signal": 1, "planned": 2}[e["kind"]]))
    return events


def _deadline(model, sig):
    """A stated date counts as CONFIRMED only when the quote shows a decided schedule
    (cycles.json decided_deadline_patterns); otherwise it is the source's plan."""
    qtext = " ".join(e.get("quote_original") or "" for e in sig.get("evidence") or [])
    return any(pt.search(qtext) for pt in model.deadline)


def reconstruct_timeline(conn, project_id, today=None, cycles=None):
    """Chronological events (decisions, signals, stated future dates) of one project."""
    model = Model(cycles or load_cycles())
    today = _date(today) or dt.date.today()
    projects, sigs, docs = _load(conn, project_id)
    if not projects:
        return []
    return build_events(model, projects[0], sigs.get(project_id, []), docs, today)


# ---------------------------------------------------------------- calibration

def _dated_milestones(model, chain, events, today):
    """{milestone: earliest date} of rule-matched, confirmed, already-happened events."""
    out = {}
    for e in events:
        if (e["milestone"] and e["milestone_source"] == "rule" and e["status"] in DONE
                and e["date_basis"] == "confirmed" and model.has(chain, e["milestone"])):
            d = _date(e["date"])
            if d and d <= today and (e["milestone"] not in out or d < out[e["milestone"]]):
                out[e["milestone"]] = d
    return out


def _calibrate(model, per_project):
    """per_project: [(category, {milestone: date})] -> new cycles with empirical steps."""
    cycles = copy.deepcopy(model.cycles)
    min_n = cycles.get("calibration", {}).get("min_n", 5)
    samples = {}
    for cat, dates in per_project:
        if len(dates) < 2:
            continue
        chain = model.chain(cat)
        for a, da in dates.items():
            for b, db_ in dates.items():
                edges = model.path_edges(chain, a, b) if a != b else []
                if not edges or db_ < da:
                    continue
                total = sum(chain["steps"][e]["months"]["typical"] for e in edges) or len(edges)
                diff = _months_between(da, db_)
                for e in edges:
                    share = (chain["steps"][e]["months"]["typical"] or 1) / total if total else 1 / len(edges)
                    samples.setdefault((chain["key"], e), []).append(diff * share if len(edges) > 1 else diff)
    changed = 0
    for (cat, edge), vals in samples.items():
        step = cycles["categories"][cat]["steps"][edge]
        step["n"] = len(vals)
        if len(vals) >= min_n:
            med = round(statistics.median(vals), 1)
            m = step["months"]
            m["typical"], m["min"], m["max"] = med, min(m["min"], med), max(m["max"], med)
            step["source"] = "empirical"
            changed += 1
    return cycles, changed


def calibrate(conn, cycles=None, today=None):
    """Resolved cycles where each step with >= min_n comparable projects uses the empirical median
    months (source "empirical", n = sample size); other steps keep the prior (source "prior")."""
    model = Model(cycles or load_cycles())
    today = _date(today) or dt.date.today()
    projects, sigs, docs = _load(conn)
    per_project = []
    for p in projects:
        ev = build_events(model, p, sigs.get(p["id"], []), docs, today)
        per_project.append((p["category"], _dated_milestones(model, model.chain(p["category"]), ev, today)))
    return _calibrate(model, per_project)[0]


# ---------------------------------------------------------------- window and class (pure)

def window(est, lead_months, first_evidence, min_prep_months):
    """(window_start, window_end, clamped): start = max(est - lead, first_evidence),
    end = est - min_prep. clamped = the lead-time start lay before the first evidence."""
    raw_start = _plus(est, -lead_months)
    start = max(raw_start, first_evidence) if first_evidence else raw_start
    end = _plus(est, -min_prep_months)
    return start, end, bool(first_evidence and raw_start < first_evidence)


def classify(today, start, end, clamped):
    if today > end:
        return "expired"
    if today < start:
        return "monitor"
    return "act_now_urgent" if clamped else "act_now"


def project_class(opps, lifecycle=None):
    """Project-level class from its service opportunities (see module docstring).
    -> {"class": act_now | monitor | hidden, "urgent": bool, "hidden_reason": class | None,
        "best": the opportunity dict the class comes from (or None)}"""
    if lifecycle in LIFECYCLE_CLASS:
        return {"class": "hidden", "urgent": False, "hidden_reason": LIFECYCLE_CLASS[lifecycle], "best": None}
    present = [o for o in opps if o.get("classification") in CLASS_ORDER]

    def first(classes):
        cands = [o for o in present if o["classification"] in classes]
        # earliest closing window first: the most time-critical action leads
        cands.sort(key=lambda o: (o.get("window_end") or "9999", -(o.get("weight") or 0), o.get("service_id") or ""))
        return cands[0] if cands else None

    best = first(("act_now_urgent", "act_now"))
    if best:
        return {"class": "act_now", "urgent": any(o["classification"] == "act_now_urgent" for o in present),
                "hidden_reason": None, "best": best}
    best = first(("monitor",))
    if best:
        best = min((o for o in present if o["classification"] == "monitor"),
                   key=lambda o: (o.get("window_start") or "9999", o.get("service_id") or ""))
        return {"class": "monitor", "urgent": False, "hidden_reason": None, "best": best}
    reason = next((c for c in HIDDEN if any(o["classification"] == c for o in present)), "no_opportunity")
    return {"class": "hidden", "urgent": False, "hidden_reason": reason, "best": None}


# ---------------------------------------------------------------- per-project analysis

def _offset(chain, a, b):
    return chain["depth"].get(b, 0) - chain["depth"].get(a, 0)


def _lead(cfg, svc, chain, p, events, today):
    """(lead_months, details). lead = typical x size x complexity, clamped to service min/max, then clamp."""
    lt = svc.get("lead_time_months") or {"min": 3, "typical": 9, "max": 18}
    budget = p["estimated_budget_eur"] if not _budget_flagged(p) else None
    size = 1.0
    if budget:
        size = next((b["factor"] for b in cfg["size_bands"] if b["below"] is None or budget < b["below"]), 1.0)
    bodies = len({_norm(e["body"]) for e in events if e["body"] and _date(e["date"]) and _date(e["date"]) <= today})
    dates = [_date(e["date"]) for e in events if e["kind"] != "planned" and _date(e["date"]) and _date(e["date"]) <= today]
    case_months = _months_between(min(dates), max(dates)) if dates else 0
    cx = chain["complexity"] + min(cfg["bodies_cap"], cfg["bodies_step"] * max(0, bodies - cfg["bodies_free"]))
    if case_months > cfg["long_case_months"]:
        cx += cfg["long_case_add"]
    raw = lt["typical"] * size * cx
    lead = min(max(raw, lt["min"]), lt["max"])
    lead = min(max(lead, cfg["clamp"]["min"]), cfg["clamp"]["max"])
    return round(lead, 1), {"service_typical": lt["typical"], "size_factor": size, "complexity": round(cx, 2),
                            "bodies": bodies, "case_months": round(case_months, 1), "budget": budget, "raw": round(raw, 1)}


def _budget_flagged(p):
    try:
        return bool(p["budget_flag"])
    except (IndexError, KeyError):
        return False


def _anchor_candidates(model, chain, m, planned, done):
    """Anchors for estimating milestone m, best first:
    0 a rule-matched confirmed milestone at or before m (forward along the chain);
    1 a stated (planned) date of a milestone before m;  2 a stated date of a later milestone
    (backwards); 3 a stage-derived confirmed milestone before m; 4 one after m.
    Within a rank the newest evidence wins (stated_on for plans, the event date otherwise)."""
    out = []
    for a, e in planned.items():
        off = _offset(chain, a, m)
        out.append((1 if off >= 0 else 2, e.get("stated_on") or e["date"], e["date"],
                    {"e": e, "a": a, "kind": "planned_anchor", "off": off}))
    for a, e in done.items():
        off = _offset(chain, a, m)
        strong = e.get("milestone_source") == "rule"
        rank = (0 if off >= 0 else 2) if strong else (3 if off >= 0 else 4)
        out.append((rank, e["date"], e["date"], {"e": e, "a": a, "kind": "confirmed_anchor", "off": off}))
    out.sort(key=lambda c: (c[0], -_date(c[1]).toordinal(), -_date(c[2]).toordinal()))
    return [c[3] for c in out]


def _estimate_date(model, chain, m, planned, done, p, today, last_event=None, active=True):
    """Milestone date for m: dict(date, end, text, basis, precision, anchor, off, kind, path, floored)."""
    if m in planned:
        e = planned[m]
        return {"date": _date(e["date"]), "end": _date(e.get("date_end")), "text": e["date_text"],
                "basis": e["date_basis"], "precision": e.get("precision") or "day", "anchor": e, "off": 0,
                "kind": "planned", "path": [], "floored": False}
    gap = model.timing["estimate"]["min_months_after_last_event"]
    cands = _anchor_candidates(model, chain, m, planned, done)
    if cands:
        c = cands[0]
        e, a, off = c["e"], c["a"], c["off"]
        d = _plus(_date(e["date"]), off)
        floored = False
        # Forward estimate of an active project: never before its latest evidence + gap (the
        # project was demonstrably still before m then). A backward estimate from a stated
        # later milestone is not floored: a past result means the window has expired.
        if off >= 0 and active and last_event and d < _plus(last_event, gap):
            d, floored = _plus(last_event, gap), True
        edges = model.path_edges(chain, a, m) or model.path_edges(chain, m, a)
        return {"date": d, "end": None, "text": _ym(d), "basis": "system_estimate",
                "precision": e.get("precision") or "month", "anchor": e, "anchor_m": a, "off": off,
                "kind": c["kind"], "path": edges, "floored": floored}
    base = _date(p["first_seen_date"]) or _date(p["created_at"]) or today
    d = _plus(base, chain["depth"].get(m, 0))
    floored = False
    if active and last_event and d < _plus(last_event, gap):
        d, floored = _plus(last_event, gap), True
    return {"date": d, "end": None, "text": _ym(d), "basis": "system_estimate", "precision": "month",
            "anchor": None, "anchor_m": "need_identified", "off": chain["depth"].get(m, 0), "kind": "unanchored",
            "path": [], "floored": floored}


def _confidence(cfg, est, cls, reason_kind, n_signals, last_event, lifecycle, today, model_chain):
    if cls in ("too_late", "tendered", "in_implementation"):
        return cfg["too_late_explicit"] if reason_kind == "event" else cfg["too_late_lifecycle"]
    b = cfg["base"]
    if est["basis"] == "confirmed":
        c = b["confirmed"]
    elif est["basis"] == "source_estimate":
        c = b["source_estimate"]
    elif est["kind"] == "unanchored":
        c = b["unanchored"]
    elif est["kind"] == "planned_anchor":
        c = b["system_estimate_planned_anchor"]
    elif est["path"] and all(model_chain["steps"][e]["source"] == "empirical" for e in est["path"] if e in model_chain["steps"]):
        c = b["system_estimate_calibrated"]
    else:
        c = b["system_estimate_prior"]
    c *= cfg["precision_factor"].get(est.get("precision") or "day", 1.0)
    c += min(cfg["max_signal_bonus"], cfg["per_extra_signal"] * max(0, n_signals - 1))
    if last_event:
        age = _months_between(last_event, today)
        if age <= cfg["recent_months"]:
            c += cfg["recent_bonus"]
        elif age > cfg["stale_months"]:
            c -= cfg["stale_penalty"]
    if lifecycle == "postponed":
        c -= cfg["postponed_penalty"]
    if est["date"] and est["date"] < today and est["basis"] != "confirmed":
        c -= cfg["passed_estimate_penalty"]
    return round(min(max(c, 0.05), 0.95), 2)


def _label(model, m):
    return model.cycles["milestones"].get(m, {}).get("label", m.replace("_", " ")).lower()


def _ev(e):
    return {"date": e["date"], "body": e["body"], "quote": e["quote"], "url": e["url"], "kind": e["kind"],
            "milestone": e["milestone"], "date_basis": e["date_basis"]}


def _money(x):
    return "unknown" if not x else (f"EUR {x / 1e6:.1f}M" if x >= 1e6 else f"EUR {x / 1e3:.0f}k")


def first_evidence(p, events, today):
    """Date of the earliest document about the project (signals, portal history), never after today."""
    ds = [_date(e["date"]) for e in events if e["kind"] != "planned"]
    ds.append(_date(p["first_seen_date"]))
    ds = [d for d in ds if d]
    return min(min(ds), today) if ds else today


def service_milestones(model, chain, svc):
    """[(milestone, offset_months)] the service sells into. Services with an `anchor`
    (config/services.yaml) are dated relative to one cycle milestone; older catalogue entries
    list `milestones` (offset 0)."""
    if svc.get("anchor"):
        a = model.at(chain, svc["anchor"])
        if model.has(chain, a):
            return [(a, float(svc.get("offset_months") or 0))]
        return [(chain["default"], float(svc.get("offset_months") or 0))]
    ms = [m for m in svc.get("milestones") or [] if model.has(chain, m)] or [chain["default"]]
    return [(m, 0.0) for m in dict.fromkeys(ms)]


def analyse(model, p, events, services, today, catalogue_services=None):
    """-> [opportunity dict] for one project."""
    chain = model.chain(p["category"])
    timing = model.timing
    lifecycle = p["lifecycle"] or next((e["lifecycle"] for e in reversed(events) if e["lifecycle"]), None) or "pre_tender"
    past = [e for e in events if e["kind"] != "planned" and _date(e["date"]) <= today]
    past_sigs = [e for e in past if e["kind"] == "signal"]
    last_event = max((_date(e["date"]) for e in past), default=None)
    fe = first_evidence(p, events, today)
    min_prep = timing["min_prep_months"]

    # milestones certainly passed
    done, implied = {}, {}
    for e in past:
        m = e["milestone"]
        if m and e["status"] in DONE and model.has(chain, m):
            if m not in done or e["date"] > done[m]["date"]:
                done[m] = e
    for m, e in done.items():
        if model.cycles["milestones"].get(m, {}).get("implies_earlier"):
            for a in model.ancestors(chain, m):
                implied.setdefault(a, (m, e))
    life_passed = set()
    lp = model.cycles["lifecycle_passed"].get(lifecycle)
    if lp:
        lm = model.at(chain, lp)
        life_passed = {lm, *model.ancestors(chain, lm)}
    # Date precedence: per milestone the stated date from the NEWEST document wins.
    planned = {}
    for e in events:
        if e["kind"] == "planned" and e["milestone"]:
            cur = planned.get(e["milestone"])
            if cur is None or (e.get("stated_on") or "") >= (cur.get("stated_on") or ""):
                planned[e["milestone"]] = e

    out = []
    for svc in services:
        for m, offset in service_milestones(model, chain, svc):
            opp = {"service_id": svc["id"], "milestone": m, "weight": svc.get("weight"),
                   "window_start": None, "window_end": None, "clamped": False, "precision": None,
                   "first_evidence": fe.isoformat()}
            lead, ld = _lead(timing["lead_time"], svc, chain, p, events, today)
            opp["lead_time_months"] = lead
            label = _label(model, m)
            svc_name = svc.get("name", svc["id"])
            used, reason, kind = [], None, "estimate"
            est = {"basis": None, "kind": "none", "date": None, "text": None, "path": [], "precision": None}
            if lifecycle == "cancelled":
                cls, kind, reason = "too_late", "lifecycle", "cancelled"
                first = (f"The project is marked cancelled in its latest documents, so there is no procurement of "
                         f"{label} to engage in (reason: cancelled).")
            elif m in life_passed and lifecycle in LIFECYCLE_CLASS:
                cls, kind = LIFECYCLE_CLASS[lifecycle], "lifecycle"
                reason = f"project lifecycle is {lifecycle}"
                first = f"The project is already '{lifecycle.replace('_', ' ')}', so {label} has passed."
            elif m in done or m in implied:
                if m in done:
                    e = done[m]
                    cls, kind, used = "too_late", "event", [e]
                    word = STATUS_WORDS.get(e["status"], e["status"])
                    reason = "procurement started or concluded" if model.cycles["milestones"].get(m, {}).get("procurement") \
                        else "milestone already happened"
                    first = (f"{label.capitalize()} is confirmed {word} on {e['date']}"
                             f"{' by ' + e['body'] if e['body'] else ''}, so it is too late to shape it.")
                    est = {"basis": "confirmed", "kind": "event", "date": _date(e["date"]), "text": e["date"],
                           "path": [], "precision": "day"}
                else:
                    later, e = implied[m]
                    cls, kind, used = "too_late", "event", [e]
                    reason = "later milestone already confirmed"
                    first = (f"A later step, {_label(model, later)}, is confirmed on {e['date']}"
                             f"{' by ' + e['body'] if e['body'] else ''}, which presupposes that {label} has already passed.")
                    est = {"basis": "confirmed", "kind": "event", "date": _date(e["date"]),
                           "text": f"before {e['date']}", "path": [], "precision": "day"}
            else:
                est = _estimate_date(model, chain, m, planned, done, p, today, last_event,
                                     lifecycle in ACTIVE_LIFECYCLES)
                if offset:
                    est = dict(est, date=_plus(est["date"], offset), text=_ym(_plus(est["date"], offset)),
                               basis="system_estimate" if est["basis"] != "system_estimate" else est["basis"],
                               offset=offset)
                if est["anchor"]:
                    used.append(est["anchor"])
                first = _date_sentence(model, est, label, chain)
                end = est.get("end") or est["date"]
                # A date the source states as fact (not hedged) whose whole period is over: the
                # milestone has a confirmed past date -> too late.
                stated_fact = est["kind"] == "planned" and (est["basis"] == "confirmed" or est["anchor"].get("stated"))
                if stated_fact and not offset and end < today:
                    cls, kind = "too_late", "event"
                    reason = "stated date has passed"
                    first += f" That stated period ended on {end.isoformat()}, before today."
                else:
                    ws, we, clamped = window(est["date"], lead, fe, min_prep)
                    opp.update(window_start=ws.isoformat(), window_end=we.isoformat(), clamped=clamped)
                    cls = classify(today, ws, we, clamped)
            has_date = bool(est.get("date")) and not str(est.get("text")).startswith("before")
            opp.update({"milestone_date": est["date"].isoformat() if has_date else None,
                        "milestone_date_text": est.get("text"), "milestone_basis": est.get("basis"),
                        "classification": cls, "precision": est.get("precision"), "offset_months": offset})
            opp["confidence"] = _confidence(timing["confidence"], est, cls, kind, len(past_sigs), last_event,
                                            lifecycle, today, chain)
            opp["reasoning"] = _reasoning(first, cls, reason, opp, ld, lead, svc_name, today, est, last_event,
                                          timing, fe)
            ev_list = [_ev(e) for e in used]
            for e in past_sigs[-3:]:
                if not any(u["date"] == e["date"] and u["url"] == e["url"] for u in ev_list):
                    ev_list.append(_ev(e))
            opp["evidence"] = ev_list[:6]
            opp["reason"] = reason if cls in HIDDEN and cls != "expired" else None
            out.append(opp)
    return out


def _reasoning(first, cls, reason, opp, ld, lead, svc_name, today, est, last_event, timing, fe):
    second = ""
    if opp["window_start"]:
        clamp = (f" The lead-time start lay before the first evidence ({fe.isoformat()}), so the window starts"
                 f" there and time is short." if opp["clamped"] else "")
        second = (f" Lead time for {svc_name} is {lead:g} months (service typical {ld['service_typical']:g}, "
                  f"budget {_money(ld['budget'])} x{ld['size_factor']:g}, complexity x{ld['complexity']:g} "
                  f"from category and {ld['bodies']} decision bodies) and contact stops being useful "
                  f"{timing['min_prep_months']:g} months before procurement, so the contact window is "
                  f"{opp['window_start']} to {opp['window_end']}.{clamp}")
    third = {"act_now": f" Today ({today}) is inside that window: act now.",
             "act_now_urgent": f" Today ({today}) is inside that window: act now - urgent, the window closes "
                               f"{opp['window_end']}.",
             "monitor": f" The window opens {opp['window_start']}: monitor until then.",
             "expired": f" The window ended {opp['window_end']}: expired (hidden), even though no tender is known.",
             "too_late": f" Classified too late ({reason}).",
             "tendered": " The project is already tendered.",
             "in_implementation": " The project is already being implemented."}[cls]
    tail = ""
    if cls in SHOWN:
        tail = " Estimated dates are Genesis's own and should be treated as indicative." \
            if est["basis"] == "system_estimate" else ""
        if last_event and _months_between(last_event, today) > timing["confidence"]["stale_months"]:
            tail += f" The newest evidence is from {last_event}, so confidence is reduced."
    return (first + second + third + tail).strip()


def _date_sentence(model, est, label, chain):
    s = _date_sentence_base(model, est, label, chain)
    if est.get("offset"):
        s += f" This service is procured {abs(est['offset']):g} months {'after' if est['offset'] > 0 else 'before'} that step."
    if est.get("floored"):
        s += (" The cycle alone would put it earlier, but the project was still active in more recent documents,"
              " so the estimate is moved to just after the latest evidence.")
    return s


def _date_sentence_base(model, est, label, chain):
    if est["kind"] == "planned":
        e = est["anchor"]
        src = f" ({e['body']})" if e.get("body") else ""
        how = "confirmed" if est["basis"] == "confirmed" else "an estimate by the source"
        prec = f", {est['precision']} precision" if est.get("precision") not in (None, "day") else ""
        return f"{label.capitalize()} is stated for {e['date_text']}{src}; this is {how}{prec}, not a Genesis estimate."
    if est["kind"] == "unanchored":
        return (f"{label.capitalize()} is estimated at about {_ym(est['date'])} (estimate by Genesis) from the project's first "
                f"appearance plus the category's typical cycle; no dated decisions were found.")
    a = est["anchor"]
    am = _label(model, est["anchor_m"])
    cal = "calibrated from comparable projects" if est["path"] and all(
        chain["steps"][e]["source"] == "empirical" for e in est["path"] if e in chain["steps"]) \
        else "category prior"
    base_d = _plus(est["date"], -(est.get("offset") or 0))
    if est["kind"] == "planned_anchor":
        return (f"{label.capitalize()} is estimated at about {_ym(base_d)} (estimate by Genesis), derived from the "
                f"{'confirmed' if a['date_basis'] == 'confirmed' else 'source-estimated'} {am} date {a.get('date_text') or a['date']} "
                f"shifted {est['off']:+.0f} months along the typical project cycle ({cal}).")
    return (f"{label.capitalize()} is estimated at about {_ym(base_d)} (estimate by Genesis): the last confirmed step, {am}, "
            f"was on {a['date']}{' (' + a['body'] + ')' if a.get('body') else ''}, plus {est['off']:.0f} typical months ({cal}).")


# ---------------------------------------------------------------- run

def _services_for(project, catalogue):
    """Catalogue service dicts the project needs: services_needed (ids or {"id", ...}), else the
    services whose categories include the project category."""
    wanted = []
    for s in _json(project["services_needed"], []):
        sid = s.get("id") if isinstance(s, dict) else s
        if sid:
            wanted.append(sid)
    svcs = catalogue["services"]
    chosen = [s for s in svcs if s["id"] in wanted]
    if not chosen:
        chosen = [s for s in svcs if project["category"] in s.get("categories", [])]
    return chosen


_UPSERT = (
    "INSERT INTO opportunities(project_id, service_id, milestone, milestone_date, milestone_date_text,"
    " milestone_basis, lead_time_months, window_start, window_end, classification, confidence,"
    " reasoning, evidence, computed_at, precision, clamped, first_evidence) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    " ON CONFLICT(project_id, service_id, milestone) DO UPDATE SET milestone_date=excluded.milestone_date,"
    " milestone_date_text=excluded.milestone_date_text, milestone_basis=excluded.milestone_basis,"
    " lead_time_months=excluded.lead_time_months, window_start=excluded.window_start,"
    " window_end=excluded.window_end, classification=excluded.classification,"
    " confidence=excluded.confidence, reasoning=excluded.reasoning, evidence=excluded.evidence,"
    " computed_at=excluded.computed_at, precision=excluded.precision, clamped=excluded.clamped,"
    " first_evidence=excluded.first_evidence")


def run(conn, catalogue, today=None, cycles=None, timing=None, services_for=None, cap=None):
    """Recompute every project's opportunities and class.

    services_for(project, catalogue) -> [service dict] (default: _services_for);
    cap(project, class_info, opps) -> class_info, a hook for business rules that may lower a
    project's class (early signals and non-core projects never show as Act now)."""
    today = _date(today) or dt.date.today()
    model = Model(cycles or load_cycles(), timing)
    projects, sigs, docs = _load(conn)
    events = {p["id"]: build_events(model, p, sigs.get(p["id"], []), docs, today) for p in projects}
    cal, changed = _calibrate(model, [(p["category"], _dated_milestones(model, model.chain(p["category"]),
                                                                       events[p["id"]], today)) for p in projects])
    model = Model(cal, model.timing)
    stats = {"projects": 0, "opportunities": 0, "calibrated_steps": changed, "deleted": 0,
             **{c: 0 for c in CLASS_ORDER}, "project_act_now": 0, "project_monitor": 0, "project_hidden": 0}
    ts, keep = dbmod.now(), set()
    for p in projects:
        stats["projects"] += 1
        if services_for is None:
            from .services import services_for as default_services
            svc_list = default_services(p, catalogue)
        else:
            svc_list = services_for(p, catalogue)
        opps = analyse(model, p, events[p["id"]], svc_list, today)
        for o in opps:
            keep.add((p["id"], o["service_id"], o["milestone"]))
            stats[o["classification"]] += 1
            conn.execute(_UPSERT, (
                p["id"], o["service_id"], o["milestone"], o["milestone_date"], o["milestone_date_text"],
                o["milestone_basis"], o["lead_time_months"], o["window_start"], o["window_end"],
                o["classification"], o["confidence"], o["reasoning"],
                json.dumps(o["evidence"], ensure_ascii=False), ts, o["precision"], int(o["clamped"]),
                o["first_evidence"]))
        info = project_class(opps, p["lifecycle"])
        if cap:
            info = cap(p, info, opps)
        best = info["best"]
        nxt = min((o["window_start"] for o in opps if o["classification"] == "monitor" and o["window_start"]),
                  default=None)
        eng = {"class": info["class"], "urgent": info["urgent"], "hidden_reason": info["hidden_reason"],
               "best": ({k: best.get(k) for k in ("service_id", "milestone", "milestone_date", "milestone_date_text",
                                                   "milestone_basis", "window_start", "window_end", "classification",
                                                   "precision", "confidence")} if best else None),
               "next_window_start": nxt, "opportunities": len(opps),
               "classes": {c: sum(o["classification"] == c for o in opps) for c in CLASS_ORDER
                           if any(o["classification"] == c for o in opps)},
               "first_evidence": first_evidence(p, events[p["id"]], today).isoformat(),
               "computed_for": today.isoformat()}
        if info.get("cap_reason"):
            eng["cap_reason"] = info["cap_reason"]
        conn.execute("UPDATE projects SET engagement=?, project_class=? WHERE id=?",
                     (json.dumps(eng, ensure_ascii=False), info["class"], p["id"]))
        stats["project_" + info["class"]] += 1
        stats["opportunities"] += len(opps)
    for r in conn.execute("SELECT id, project_id, service_id, milestone FROM opportunities").fetchall():
        if (r["project_id"], r["service_id"], r["milestone"]) not in keep:
            conn.execute("DELETE FROM opportunities WHERE id=?", (r["id"],))
            stats["deleted"] += 1
    conn.commit()
    return stats
