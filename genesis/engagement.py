"""Customer-engagement calculation: WHEN should the client talk to the buyer?

Deterministic (no LLM), recomputed on every run because the class depends on today's date.
Method, formulas and tuning: docs/ENGAGEMENT.md. Priors: config/cycles.json.

Public API
----------
  load_cycles(path=None) -> dict                      read config/cycles.json
  calibrate(conn, cycles=None, today=None) -> dict    cycles with every category chain resolved; a step's
        typical/min/max months replaced by the empirical median when >= calibration.min_n comparable
        projects give a sample; each step carries "n" and "source" ("prior" | "empirical")
  reconstruct_timeline(conn, project_id, today=None, cycles=None) -> [event]
        event = {date, date_basis (confirmed|source_estimate|system_estimate), milestone|None, status,
                 kind (signal|portal|planned), body, description, quote, url, ...}
  run(conn, catalogue, today=None, cycles=None) -> stats
        writes `opportunities` (upsert on project, service, milestone; stale rows deleted) and
        projects.engagement = {"best", "next_window_start", "opportunities"}

Per project and per service (services_needed, else services whose categories include the project
category) and per milestone of that service:
  1. milestone date: planned date from the documents (confirmed / source_estimate), else
     anchor + typical months along the category's milestone tree (system_estimate);
  2. lead time (3-24 months) = service typical x budget factor x complexity factor, clamped;
  3. window = [date - lead, date - min(3, lead/3) months];
  4. class: too_late (that milestone's procurement started/concluded, lifecycle says passed, or
     cancelled) | act_now (today in window) | monitor (window ahead) | late (window passed, nothing
     started);
  5. confidence 0..1, reasoning (2-4 sentences) and evidence (events with urls).
"""
import copy
import datetime as dt
import json
import re
import statistics
from pathlib import Path

from . import catalogue as catalogue_mod
from . import db as dbmod
from . import timeline as tl
from .signals import ACTIVE_LIFECYCLES, CATEGORIES

CYCLES_PATH = Path(__file__).resolve().parent.parent / "config" / "cycles.json"
DAYS_PER_MONTH = 30.4375
DONE = {"occurred", "decided", "started", "concluded"}
BEST_ORDER = ["act_now", "late", "monitor", "too_late"]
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
    """Resolved cycles + precompiled keyword rules + per-category tree info."""

    def __init__(self, cycles):
        self.cycles = resolve(cycles)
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
    """Chronological events of one project (see module docstring)."""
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

    # stated future dates (expected_timeline), the latest signal that states each field wins
    for field, targets in model.cycles["timeline_fields"].items():
        if field.startswith("_"):
            continue
        best = None
        for x in sigs:
            t = (x["sig"].get("expected_timeline") or {})
            if t.get(field):
                best = x
        if best is None:
            continue
        s = best["sig"]
        text = s["expected_timeline"][field].strip()
        start, end = tl.period_bounds(text)
        if not start:
            continue
        # A date that was already past when the document stated it ("planning started in
        # 2019" in a 2026 decision) is history, not an upcoming milestone: using it as one
        # would anchor every estimate years in the past.
        stated_on = _sig_date(best)
        if stated_on and (_date(end) or _date(start)) < stated_on:
            continue
        cands = [model.at(chain, t) for t in targets]
        milestone = next((m for m in cands if model.has(chain, m)), None)
        # A planned date is the source's plan, not a confirmed fact (e.g. a budget-programme
        # year can still slip): planned dates are always "source_estimate", and only an
        # explicitly decided deadline below is treated as confirmed.
        basis = "source_estimate"
        first = (s.get("evidence") or [{}])[0]
        qtext = " ".join(e.get("quote_original") or "" for e in s.get("evidence") or [])
        if basis == "source_estimate" and any(pt.search(qtext) for pt in model.deadline):
            basis = "confirmed"
        events.append({"date": start, "date_end": end, "date_text": text, "date_basis": basis,
                       "milestone": milestone, "milestone_source": "timeline", "status": "planned",
                       "kind": "planned", "body": best["row"]["doc_body"],
                       "description": f"Stated {field.replace('_', ' ')}: {text}",
                       "quote": first.get("quote_original"), "url": first.get("source_url") or best["row"]["doc_url"],
                       "stage": None, "lifecycle": None, "case_id": best["row"]["cid"], "signal_id": best["row"]["signal_id"]})
    events.sort(key=lambda e: (e["date"], {"portal": 0, "signal": 1, "planned": 2}[e["kind"]]))
    return events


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


# ---------------------------------------------------------------- per-project analysis

def _offset(chain, a, b):
    return chain["depth"].get(b, 0) - chain["depth"].get(a, 0)


def _lead(cfg, svc, chain, p, events, today):
    """(lead_months, details). lead = typical x size x complexity, clamped to service min/max, then 3..24."""
    lt = svc.get("lead_time_months") or {"min": 3, "typical": 9, "max": 18}
    budget = p["estimated_budget_eur"]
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


def _estimate_date(model, chain, m, planned, last_done, p, today, last_event=None, active=True):
    """Milestone date for m: dict(date, end, text, basis, anchor, off, kind, path).

    Anchors: a planned date of the project (source's plan) or the latest confirmed
    milestone. Among anchors that lie before m on the cycle, the most recent one wins
    (newer evidence describes the project's current pace better). A system estimate of an
    active project never falls before its latest dated evidence + min_months_after_last_event:
    the project was demonstrably still before that milestone then."""
    if m in planned:
        e = planned[m]
        return {"date": _date(e["date"]), "end": _date(e.get("date_end")), "text": e["date_text"],
                "basis": e["date_basis"], "anchor": e, "off": 0, "kind": "planned", "path": []}
    cands = []
    for a, e in planned.items():
        off = _offset(chain, a, m)
        cands.append((0 if off >= 0 else 2, abs(off), {"e": e, "a": a, "kind": "planned_anchor"}))
    if last_done:
        a, e = last_done
        off = _offset(chain, a, m)
        cands.append((1 if off >= 0 else 3, abs(off), {"e": e, "a": a, "kind": "confirmed_anchor"}))
    gap = model.cycles["window"].get("min_months_after_last_event", 3)

    def floor(d):
        if active and last_event and d < _plus(last_event, gap):
            return _plus(last_event, gap), True
        return d, False

    if cands:
        # before-m anchors first (rank 0/1 -> 0, rank 2/3 -> 1), then the newest anchor date
        cands.sort(key=lambda c: (c[0] >= 2, -_date(c[2]["e"]["date"]).toordinal(), c[1]))
        c = cands[0][2]
        e, a = c["e"], c["a"]
        off = _offset(chain, a, m)
        base = _date(e["date"])
        d, floored = floor(_plus(base, off))
        edges = model.path_edges(chain, a, m) or model.path_edges(chain, m, a)
        return {"date": d, "end": None, "text": _ym(d), "basis": "system_estimate", "anchor": e, "anchor_m": a,
                "off": off, "kind": c["kind"], "path": edges, "floored": floored}
    base = _date(p["first_seen_date"]) or _date(p["created_at"]) or today
    d, floored = floor(_plus(base, chain["depth"].get(m, 0)))
    return {"date": d, "end": None, "text": _ym(d), "basis": "system_estimate", "anchor": None, "anchor_m": "need_identified",
            "off": chain["depth"].get(m, 0), "kind": "unanchored", "path": [], "floored": floored}


def _confidence(cfg, est, cls, reason_kind, n_signals, last_event, lifecycle, today, model_chain):
    if cls == "too_late":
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


def analyse(model, p, events, services, today, catalogue_services):
    """-> [opportunity dict] for one project."""
    chain = model.chain(p["category"])
    cfg = model.cycles
    lifecycle = p["lifecycle"] or next((e["lifecycle"] for e in reversed(events) if e["lifecycle"]), None) or "pre_tender"
    past = [e for e in events if e["kind"] != "planned" and _date(e["date"]) <= today]
    past_sigs = [e for e in past if e["kind"] == "signal"]
    last_event = max((_date(e["date"]) for e in past), default=None)

    # milestones certainly passed
    done, implied = {}, {}
    for e in past:
        m = e["milestone"]
        if m and e["status"] in DONE and model.has(chain, m):
            if m not in done or e["date"] > done[m]["date"]:
                done[m] = e
    for m, e in done.items():
        if cfg["milestones"].get(m, {}).get("implies_earlier"):
            for a in model.ancestors(chain, m):
                implied.setdefault(a, (m, e))
    life_passed = set()
    lp = cfg["lifecycle_passed"].get(lifecycle)
    if lp:
        lm = model.at(chain, lp)
        life_passed = {lm, *model.ancestors(chain, lm)}
    planned = {}
    for e in events:
        if e["kind"] == "planned" and e["milestone"]:
            planned.setdefault(e["milestone"], e)
    last_done = max(done.items(), key=lambda t: (t[1]["date"], chain["depth"].get(t[0], 0)), default=None)

    out = []
    for svc in services:
        ms = [m for m in svc.get("milestones") or [] if model.has(chain, m)] or [chain["default"]]
        for m in dict.fromkeys(ms):
            opp = {"service_id": svc["id"], "milestone": m}
            lead, ld = _lead(cfg["lead_time"], svc, chain, p, events, today)
            opp["lead_time_months"] = lead
            label = _label(model, m)
            svc_name = svc.get("name", svc["id"])
            used = []
            reason = None
            if lifecycle == "cancelled":
                cls, kind = "too_late", "lifecycle"
                reason = "cancelled"
                first = (f"The project is marked cancelled in its latest documents, so there is no procurement of "
                         f"{label} to engage in (reason: cancelled).")
                est = {"basis": None, "kind": "none", "date": None, "text": None, "path": []}
            elif m in done or m in implied:
                if m in done:
                    e = done[m]
                    cls, kind, used = "too_late", "event", [e]
                    word = STATUS_WORDS.get(e["status"], e["status"])
                    reason = "procurement started or concluded" if cfg["milestones"].get(m, {}).get("procurement") \
                        else "milestone already happened"
                    first = (f"{label.capitalize()} is confirmed {word} on {e['date']}"
                             f"{' by ' + e['body'] if e['body'] else ''}, so it is too late to shape it.")
                    est = {"basis": "confirmed", "kind": "event", "date": _date(e["date"]), "text": e["date"], "path": []}
                else:
                    later, e = implied[m]
                    cls, kind, used = "too_late", "event", [e]
                    reason = "later milestone already confirmed"
                    first = (f"A later step, {_label(model, later)}, is confirmed on {e['date']}"
                             f"{' by ' + e['body'] if e['body'] else ''}, which presupposes that {label} has already passed.")
                    est = {"basis": "confirmed", "kind": "event", "date": _date(e["date"]),
                           "text": f"before {e['date']}", "path": []}
            elif m in life_passed:
                cls, kind = "too_late", "lifecycle"
                reason = f"project lifecycle is {lifecycle}"
                first = f"The project is already '{lifecycle.replace('_', ' ')}', so {label} has passed."
                est = {"basis": None, "kind": "lifecycle", "date": None, "text": None, "path": []}
            else:
                est = _estimate_date(model, chain, m, planned, last_done, p, today, last_event,
                                     lifecycle in ACTIVE_LIFECYCLES)
                d = est["date"]
                ws = _plus(d, -lead)
                we = _plus(d, -min(cfg["window"]["end_offset_max_months"], lead * cfg["window"]["end_offset_fraction"]))
                opp["window_start"], opp["window_end"] = ws.isoformat(), we.isoformat()
                cls = "monitor" if today < ws else "act_now" if today <= we else "late"
                kind = "estimate"
                if est["anchor"]:
                    used.append(est["anchor"])
                first = _date_sentence(model, est, label, chain)
            if cls == "too_late":
                opp["window_start"] = opp["window_end"] = None
            has_date = bool(est.get("date")) and not str(est["text"]).startswith("before")
            opp.update({"milestone_date": est["date"].isoformat() if has_date else None,
                        "milestone_date_text": est["text"], "milestone_basis": est["basis"], "classification": cls})
            opp["confidence"] = _confidence(cfg["confidence"], est, cls, kind, len(past_sigs), last_event,
                                            lifecycle, today, chain)
            second = ""
            if cls != "too_late":
                second = (f" Lead time for {svc_name} is {lead:g} months (service typical {ld['service_typical']:g}, "
                          f"budget {_money(ld['budget'])} x{ld['size_factor']:g}, complexity x{ld['complexity']:g} "
                          f"from category and {ld['bodies']} decision bodies), so engagement is recommended "
                          f"{opp['window_start']} to {opp['window_end']}.")
            third = {"act_now": f" Today ({today}) is inside that window: act now.",
                     "monitor": f" The window opens in {max(1, round(_months_between(today, _date(opp.get('window_start'))))) if opp.get('window_start') else 0} months: monitor.",
                     "late": " The optimal window has passed but no evidence shows the procurement has started: late opportunity.",
                     "too_late": f" Classified too late ({reason})."}[cls]
            tail = ""
            if cls != "too_late":
                tail = " Estimated dates are Genesis's own and should be treated as indicative." \
                    if est["basis"] == "system_estimate" else ""
                if last_event and _months_between(last_event, today) > cfg["confidence"]["stale_months"]:
                    tail += f" The newest evidence is from {last_event}, so confidence is reduced."
            opp["reasoning"] = (first + second + third + tail).strip()
            ev_list = [_ev(e) for e in used]
            for e in past_sigs[-3:]:
                if not any(u["date"] == e["date"] and u["url"] == e["url"] for u in ev_list):
                    ev_list.append(_ev(e))
            opp["evidence"] = ev_list[:6]
            opp["reason"] = reason if cls == "too_late" else None
            out.append(opp)
    return out


def _date_sentence(model, est, label, chain):
    s = _date_sentence_base(model, est, label, chain)
    if est.get("floored"):
        s += (" The cycle alone would put it earlier, but the project was still active in more recent documents,"
              " so the estimate is moved to just after the latest evidence.")
    return s


def _date_sentence_base(model, est, label, chain):
    if est["kind"] == "planned":
        e = est["anchor"]
        src = f" ({e['body']})" if e.get("body") else ""
        how = "confirmed" if est["basis"] == "confirmed" else "an estimate by the source"
        return f"{label.capitalize()} is stated for {est['text']}{src}; this is {how}, not a Genesis estimate."
    if est["kind"] == "unanchored":
        return (f"{label.capitalize()} is estimated at about {est['text']} (estimate by Genesis) from the project's first "
                f"appearance plus the category's typical cycle; no dated decisions were found.")
    a = est["anchor"]
    am = _label(model, est["anchor_m"])
    cal = "calibrated from comparable projects" if est["path"] and all(
        chain["steps"][e]["source"] == "empirical" for e in est["path"] if e in chain["steps"]) \
        else "category prior"
    if est["kind"] == "planned_anchor":
        return (f"{label.capitalize()} is estimated at about {est['text']} (estimate by Genesis), derived from the "
                f"{'confirmed' if a['date_basis'] == 'confirmed' else 'source-estimated'} {am} date {a.get('date_text') or a['date']} "
                f"shifted {est['off']:+.0f} months along the typical project cycle ({cal}).")
    return (f"{label.capitalize()} is estimated at about {est['text']} (estimate by Genesis): the last confirmed step, {am}, "
            f"was on {a['date']}{' (' + a['body'] + ')' if a.get('body') else ''}, plus {est['off']:.0f} typical months ({cal}).")


# ---------------------------------------------------------------- run

def _services_for(project, catalogue):
    wanted = _json(project["services_needed"], [])
    svcs = catalogue["services"]
    chosen = [s for s in svcs if s["id"] in wanted]
    if not chosen:
        chosen = [s for s in svcs if project["category"] in s.get("categories", [])]
    return chosen


def run(conn, catalogue, today=None, cycles=None):
    today = _date(today) or dt.date.today()
    model = Model(cycles or load_cycles())
    projects, sigs, docs = _load(conn)
    events = {p["id"]: build_events(model, p, sigs.get(p["id"], []), docs, today) for p in projects}
    cal, changed = _calibrate(model, [(p["category"], _dated_milestones(model, model.chain(p["category"]),
                                                                       events[p["id"]], today)) for p in projects])
    model = Model(cal)
    stats = {"projects": len(projects), "opportunities": 0, "act_now": 0, "monitor": 0, "late": 0, "too_late": 0,
             "calibrated_steps": changed, "deleted": 0}
    ts, keep = dbmod.now(), set()
    for p in projects:
        opps = analyse(model, p, events[p["id"]], _services_for(p, catalogue), today, catalogue["services"])
        for o in opps:
            keep.add((p["id"], o["service_id"], o["milestone"]))
            stats[o["classification"]] += 1
            conn.execute(
                "INSERT INTO opportunities(project_id, service_id, milestone, milestone_date, milestone_date_text,"
                " milestone_basis, lead_time_months, window_start, window_end, classification, confidence,"
                " reasoning, evidence, computed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(project_id, service_id, milestone) DO UPDATE SET milestone_date=excluded.milestone_date,"
                " milestone_date_text=excluded.milestone_date_text, milestone_basis=excluded.milestone_basis,"
                " lead_time_months=excluded.lead_time_months, window_start=excluded.window_start,"
                " window_end=excluded.window_end, classification=excluded.classification,"
                " confidence=excluded.confidence, reasoning=excluded.reasoning, evidence=excluded.evidence,"
                " computed_at=excluded.computed_at",
                (p["id"], o["service_id"], o["milestone"], o["milestone_date"], o["milestone_date_text"],
                 o["milestone_basis"], o["lead_time_months"], o["window_start"], o["window_end"], o["classification"],
                 o["confidence"], o["reasoning"], json.dumps(o["evidence"], ensure_ascii=False), ts))
        classes = [o["classification"] for o in opps]
        best = next((c for c in BEST_ORDER if c in classes), None)
        nxt = min((o["window_start"] for o in opps if o["classification"] == "monitor" and o["window_start"]), default=None)
        conn.execute("UPDATE projects SET engagement=? WHERE id=?",
                     (json.dumps({"best": best, "next_window_start": nxt, "opportunities": len(opps)}), p["id"]))
        stats["opportunities"] += len(opps)
    for r in conn.execute("SELECT id, project_id, service_id, milestone FROM opportunities").fetchall():
        if (r["project_id"], r["service_id"], r["milestone"]) not in keep:
            conn.execute("DELETE FROM opportunities WHERE id=?", (r["id"],))
            stats["deleted"] += 1
    conn.commit()
    return stats
