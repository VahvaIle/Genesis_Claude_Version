"""Evaluation harness: is the pipeline actually finding real future projects, early,
cheaply and fast? (Owner: "do not consider the system complete merely because the code
executes".) See docs/EVALUATION.md for metric definitions and acceptance thresholds.

    python -m genesis.evaluate --db data/genesis.sqlite [--sample 50] [--seed 1]
                               [--no-judge] [--out output/evaluation]

Writes <out>/report.json and <out>/report.md. Sections:

1. integrity      deterministic, all rows: source URLs, verbatim quotes (re-checked with
                  signals.quote_in_source), schema validity, orphan projects, duplicate names
2. precision      judge model on a stage-stratified random sample of signals
3. filter_recall  judge model on random samples of filtered-out chunks, per filter method
4. merge          judge model on multi-signal projects (over-merge) and on high-similarity
                  pairs of distinct projects in the same org (under-merge)
5. coverage       investment-programme rows (genesis.tables.parse_programme_rows) matched
                  against projects/signals; projects first seen by year; lead time
6. cost_speed     llm_calls tokens/cost per step/doc/project; run wall time; crawl backlog
7. lifecycle      active pre-tender vs the rest; score distribution of active projects
8. feedback       sales verdict rates by stage / category / prompt version

Judge calls go through LLM.call_json("evaluate", "judge_*") so they are logged in llm_calls
(step = "evaluate") and reported separately as evaluation cost. --no-judge runs only the
deterministic sections (no API key needed).
"""
import argparse
import datetime as dt
import json
import math
import os
import random
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from . import db as dbmod
from .llm import LLMError
from .signals import (ACTIVE_LIFECYCLES, BUDGET_CONFIDENCE, CATEGORIES, LIFECYCLES, STAGES,
                      TIMELINE_KEYS, normalise_ws, quote_in_source)

EVAL_STEP = "evaluate"
JUDGE_CHARS = 4000          # source text sent to the judge, centred on the quote
QUOTE_CHARS = 400           # per evidence quote in judge input
ACCEPT_PRECISION = 0.70     # spec: >= 70% of a 50-signal sample are real future projects
ACCEPT_MISSES_PER_50 = 2    # spec: <= 2 missed projects in 50 filtered-out chunks
COVERAGE_THRESHOLD = 0.70   # fuzzy-match score needed to count a reference row as covered
MERGE_PAIR_MIN_COSINE = 0.30  # = merge.CANDIDATE_THRESHOLD: pairs the merge step would look at
PROCUREMENT_STAGES = {"procurement_coming", "tender_open"}
PROCUREMENT_LIFECYCLES = {"tendered"}

# USD per 1M tokens (input, output), used only when llm_calls.cost_usd is NULL.
# Edit when prices change; unknown models fall back to "default".
PRICES = {
    "openai/gpt-4.1-nano": (0.10, 0.40),
    "openai/gpt-4.1-mini": (0.40, 1.60),
    "openai/gpt-4.1": (2.00, 8.00),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "openai/gpt-4o": (2.50, 10.00),
    "fake": (0.0, 0.0),
    "default": (1.00, 4.00),
}


# ============================================================== statistics

def wilson(k, n, z=1.96):
    """Wilson score interval for k successes in n trials -> {"k","n","rate","lo","hi"}.
    n == 0 -> rate/lo/hi None."""
    if n <= 0:
        return {"k": k, "n": n, "rate": None, "lo": None, "hi": None}
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"k": k, "n": n, "rate": round(p, 4), "lo": round(max(0.0, centre - half), 4),
            "hi": round(min(1.0, centre + half), 4)}


def stratified_sample(items, key, n, rng):
    """Proportional stratified random sample (largest-remainder allocation; every stratum
    gets >= 1 when n >= number of strata). Deterministic for a given rng seed."""
    if n >= len(items):
        out = list(items)
        rng.shuffle(out)
        return out
    groups = defaultdict(list)
    for it in items:
        groups[key(it)].append(it)
    strata = sorted(groups, key=str)
    total = len(items)
    quota = {s: n * len(groups[s]) / total for s in strata}
    alloc = {s: int(quota[s]) for s in strata}
    if n >= len(strata):
        for s in strata:
            alloc[s] = max(alloc[s], 1)
    while sum(alloc.values()) > n:  # minimum-1 may overshoot: take back from the largest
        s = max((s for s in strata if alloc[s] > 1), key=lambda s: (alloc[s] - quota[s], alloc[s]))
        alloc[s] -= 1
    for s in sorted(strata, key=lambda s: -(quota[s] - int(quota[s]))):
        if sum(alloc.values()) >= n:
            break
        if alloc[s] < len(groups[s]):
            alloc[s] += 1
    while sum(alloc.values()) < n:  # still short (tiny strata): fill from any with room
        s = next(s for s in strata if alloc[s] < len(groups[s]))
        alloc[s] += 1
    out = []
    for s in strata:
        out += rng.sample(groups[s], min(alloc[s], len(groups[s])))
    return out


# ============================================================== helpers

def _json(v, default=None):
    if v is None or v == "":
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def _has_column(conn, table, col):
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def _date(v):
    if not isinstance(v, str) or len(v) < 4:
        return None
    try:
        if len(v) >= 10:
            return dt.date.fromisoformat(v[:10])
        if len(v) >= 7:
            return dt.date.fromisoformat(v[:7] + "-01")
        return dt.date(int(v[:4]), 1, 1)
    except ValueError:
        return None


def window(text, quote, chars=JUDGE_CHARS):
    """~`chars` characters of `text` centred on `quote` (whitespace-normalised)."""
    t = normalise_ws(text or "")
    if len(t) <= chars:
        return t
    pos = t.find(normalise_ws(quote or "")) if quote else -1
    if pos < 0:
        return t[:chars] + " [...]"
    start = max(0, pos - chars // 2 + len(normalise_ws(quote)) // 2)
    start = min(start, len(t) - chars)
    return ("[...] " if start else "") + t[start:start + chars] + (" [...]" if start + chars < len(t) else "")


def load_signals(conn):
    """All signals with their source chunk/document. Returns list of dicts."""
    lifecycle_col = "s.lifecycle" if _has_column(conn, "signals", "lifecycle") else "NULL"
    rows = conn.execute(
        "SELECT s.id, s.signal_id, s.chunk_id, s.signal, s.prompt_version, s.created_at,"
        f" {lifecycle_col} AS lifecycle_col, c.text AS chunk_text, c.section_title,"
        " d.id AS doc_id, d.url AS doc_url, d.text AS doc_text, d.org, d.doc_type, d.published_at,"
        " d.title AS doc_title"
        " FROM signals s LEFT JOIN document_chunks c ON c.id = s.chunk_id"
        " LEFT JOIN raw_documents d ON d.id = c.document_id ORDER BY s.id").fetchall()
    out = []
    for r in rows:
        sig = _json(r["signal"])
        out.append({"id": r["id"], "signal_id": r["signal_id"], "chunk_id": r["chunk_id"],
                    "sig": sig if isinstance(sig, dict) else None, "raw": r["signal"],
                    "prompt_version": r["prompt_version"], "created_at": r["created_at"],
                    "lifecycle": r["lifecycle_col"] or (sig.get("lifecycle") if isinstance(sig, dict) else None),
                    "chunk_text": r["chunk_text"], "doc_text": r["doc_text"], "doc_id": r["doc_id"],
                    "doc_url": r["doc_url"], "org": r["org"], "doc_type": r["doc_type"],
                    "published_at": r["published_at"], "title": r["section_title"] or r["doc_title"]})
    return out


def signal_date(s):
    """Best date of a signal: latest evidence document_date, else document published_at."""
    sig = s["sig"] or {}
    dates = [ev.get("document_date") for ev in sig.get("evidence") or [] if isinstance(ev, dict)
             and ev.get("document_date")]
    return max(dates) if dates else s.get("published_at")


# ============================================================== 1. integrity

def schema_problems(sig):
    """Structural check of a stored signal JSON (the validate_signal contract)."""
    if not isinstance(sig, dict):
        return ["not a JSON object"]
    p = []
    if not isinstance(sig.get("project_name"), str) or not sig["project_name"].strip():
        p.append("project_name missing")
    if sig.get("signal_stage") not in STAGES:
        p.append(f"signal_stage {sig.get('signal_stage')!r}")
    if sig.get("category") not in CATEGORIES:
        p.append(f"category {sig.get('category')!r}")
    if "lifecycle" in sig and sig["lifecycle"] not in LIFECYCLES:
        p.append(f"lifecycle {sig.get('lifecycle')!r}")
    b = sig.get("estimated_budget_eur")
    if b is not None and (isinstance(b, bool) or not isinstance(b, (int, float)) or b <= 0):
        p.append("estimated_budget_eur not a positive number")
    if sig.get("budget_confidence") not in BUDGET_CONFIDENCE:
        p.append(f"budget_confidence {sig.get('budget_confidence')!r}")
    if b is None and sig.get("budget_confidence") not in (None, "not_stated"):
        p.append("budget_confidence set without budget")
    c = sig.get("confidence")
    if not isinstance(c, (int, float)) or isinstance(c, bool) or not 0 <= c <= 1:
        p.append("confidence not in [0,1]")
    tl = sig.get("expected_timeline")
    if not isinstance(tl, dict) or any(k not in tl for k in TIMELINE_KEYS):
        p.append("expected_timeline keys")
    ev = sig.get("evidence")
    if not isinstance(ev, list) or not ev:
        p.append("no evidence")
    return p


def integrity(conn, signals=None):
    signals = load_signals(conn) if signals is None else signals
    n = len(signals)
    with_url, quotes_ok, schema_ok = 0, 0, 0
    bad_quotes, bad_url, bad_schema = [], [], []
    quote_total, quote_found = 0, 0
    for s in signals:
        sig = s["sig"] or {}
        evidence = [ev for ev in sig.get("evidence") or [] if isinstance(ev, dict)]
        if evidence and all((ev.get("source_url") or "").strip() for ev in evidence):
            with_url += 1
        else:
            bad_url.append(s["signal_id"])
        all_found = bool(evidence)
        for ev in evidence:
            quote_total += 1
            q = ev.get("quote_original")
            found = quote_in_source(q, s["chunk_text"] or "") or quote_in_source(q, s["doc_text"] or "")
            quote_found += found
            all_found = all_found and found
        if all_found:
            quotes_ok += 1
        else:
            bad_quotes.append({"signal_id": s["signal_id"], "url": s["doc_url"],
                               "quote": next((ev.get("quote_original") for ev in evidence
                                              if not (quote_in_source(ev.get("quote_original"), s["chunk_text"] or "")
                                                      or quote_in_source(ev.get("quote_original"), s["doc_text"] or ""))),
                                             None)})
        probs = schema_problems(s["sig"])
        if probs:
            bad_schema.append({"signal_id": s["signal_id"], "problems": probs})
        else:
            schema_ok += 1

    orphans = [dict(r) for r in conn.execute(
        "SELECT p.id, p.name, p.org FROM projects p WHERE NOT EXISTS"
        " (SELECT 1 FROM project_signals ps WHERE ps.project_id = p.id) ORDER BY p.id")]
    unmerged = conn.execute("SELECT COUNT(*) FROM signals WHERE merged_at IS NULL").fetchone()[0]
    groups = defaultdict(list)
    for r in conn.execute("SELECT id, name, org FROM projects"):
        groups[(_norm_simple(r["org"]), _norm_simple(r["name"]))].append(r["id"])
    dups = [{"org": k[0], "name": k[1], "project_ids": v} for k, v in groups.items() if len(v) > 1]
    pct = lambda k: round(100 * k / n, 2) if n else None
    return {
        "signals": n,
        "pct_with_source_url": pct(with_url),
        "pct_all_quotes_verbatim": pct(quotes_ok),
        "quotes_checked": quote_total, "quotes_found": quote_found,
        "pct_schema_valid": pct(schema_ok),
        "signals_missing_url": bad_url[:50],
        "signals_with_unverified_quote": bad_quotes[:50],
        "signals_schema_invalid": bad_schema[:50],
        "projects": conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
        "projects_without_signals": len(orphans), "orphan_projects": orphans[:50],
        "signals_not_merged": unmerged,
        "duplicate_project_names": len(dups), "duplicates": dups[:50],
        "pass": bool(n) and with_url == n and quotes_ok == n and schema_ok == n,
    }


def _norm_simple(s):
    return " ".join(re.findall(r"[^\W_]+", (s or "").lower()))


# ============================================================== judge plumbing

class Judge:
    """Wraps llm.call_json; collects errors; stops judging after a fatal error."""

    def __init__(self, llm):
        self.llm = llm
        self.errors = 0
        self.fatal = None

    @property
    def available(self):
        return self.llm is not None and self.fatal is None

    def __call__(self, prompt, ref, **values):
        if not self.available:
            return None
        try:
            return self.llm.call_json(EVAL_STEP, prompt, ref=ref, max_tokens=800, **values)
        except LLMError as e:
            if e.fatal:
                self.fatal = str(e)
            else:
                self.errors += 1
            return None


def _yes(v):
    """Judge answers -> True/False/None. Accepts bools and yes/no/unclear strings."""
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        v = v.strip().lower()
        if v in ("yes", "true", "correct"):
            return True
        if v in ("no", "false", "incorrect", "wrong"):
            return False
    return None


# ============================================================== 2. precision

PRECISION_FIELDS = ["stage_correct", "lifecycle_correct", "budget_correct", "timeline_supported",
                    "basis_correct"]


def compact_signal(s):
    sig = s["sig"] or {}
    return {
        "project_name": sig.get("project_name"), "organization": sig.get("organization"),
        "category": sig.get("category"), "signal_stage": sig.get("signal_stage"),
        "lifecycle": s.get("lifecycle"), "summary_en": sig.get("summary_en"),
        "expected_timeline": sig.get("expected_timeline"), "timeline_basis": sig.get("timeline_basis"),
        "estimated_budget_eur": sig.get("estimated_budget_eur"),
        "budget_confidence": sig.get("budget_confidence"),
        "evidence_quotes": [(ev.get("quote_original") or "")[:QUOTE_CHARS]
                            for ev in sig.get("evidence") or [] if isinstance(ev, dict)][:3],
    }


def precision(conn, judge, n, rng, signals=None, today=None):
    signals = [s for s in (load_signals(conn) if signals is None else signals) if s["sig"]]
    sample = stratified_sample(signals, lambda s: s["sig"].get("signal_stage"), n, rng)
    out = {"population": len(signals), "sample": len(sample), "judged": 0, "items": []}
    if not judge.available:
        out["skipped"] = judge.fatal or "no judge"
        return out
    real = Counter()
    fields = {f: Counter() for f in PRECISION_FIELDS}
    by_stage = defaultdict(Counter)
    for s in sample:
        sig = s["sig"]
        quote = next((ev.get("quote_original") for ev in sig.get("evidence") or []), "")
        ans = judge("judge_signal", f"signal:{s['id']}", today=today or dt.date.today().isoformat(),
                    org=s["org"] or "unknown", doc_type=s["doc_type"] or "unknown",
                    date=s["published_at"] or "unknown", url=s["doc_url"] or "",
                    title=s["title"] or "", text=window(s["chunk_text"] or s["doc_text"], quote),
                    signal=compact_signal(s))
        if not isinstance(ans, dict):
            continue
        out["judged"] += 1
        verdict = str(ans.get("real_project", "unclear")).strip().lower()
        verdict = verdict if verdict in ("yes", "no", "unclear") else "unclear"
        real[verdict] += 1
        by_stage[sig.get("signal_stage")][verdict] += 1
        item = {"signal_id": s["signal_id"], "project_name": sig.get("project_name"),
                "stage": sig.get("signal_stage"), "url": s["doc_url"], "real_project": verdict,
                "reason": ans.get("reason")}
        for f in PRECISION_FIELDS:
            v = _yes(ans.get(f))
            item[f] = v
            if v is not None:
                fields[f][v] += 1
        if ans.get("correct_stage") and ans.get("correct_stage") != sig.get("signal_stage"):
            item["judge_stage"] = ans.get("correct_stage")
        out["items"].append(item)
    j = out["judged"]
    out["real_counts"] = dict(real)
    out["precision"] = wilson(real["yes"], j)                      # unclear counts as not real
    out["precision_excl_unclear"] = wilson(real["yes"], real["yes"] + real["no"])
    out["field_accuracy"] = {f: wilson(c[True], c[True] + c[False]) for f, c in fields.items()}
    out["by_stage"] = {st: {"judged": sum(c.values()), "real": c["yes"],
                            "precision": wilson(c["yes"], sum(c.values()))["rate"]}
                       for st, c in sorted(by_stage.items(), key=lambda kv: str(kv[0]))}
    out["false_positives"] = [i for i in out["items"] if i["real_project"] != "yes"]
    rate = out["precision"]["rate"]
    out["pass"] = None if rate is None else rate >= ACCEPT_PRECISION
    return out


# ============================================================== 3. filter recall

def _rule_dropped(rule):
    """True if a raw_documents.rule_result JSON says the document was dropped by rule."""
    if not isinstance(rule, dict):
        return False
    if rule.get("drop") is True or rule.get("skip") is True:
        return True
    if rule.get("keep") is False or rule.get("relevant") is False:
        return True
    return str(rule.get("action") or rule.get("decision") or "").lower() in ("drop", "skip", "reject")


def filter_method(result):
    m = str((result or {}).get("method") or "llm").lower()
    if m in ("llm", "fast", "fast_model", "model"):
        return "fast_model"
    if m in ("rule", "rules", "title_rule"):
        return "rule"
    return m  # keyword, or any future method


def filtered_out_units(conn):
    """Everything the pipeline decided NOT to extract, grouped by method:
    {"keyword": [...], "fast_model": [...], "rule": [...]} - each unit a dict with
    ref/title/url/text/org/doc_type/date/reason."""
    out = defaultdict(list)
    seen_docs = set()
    for r in conn.execute(
            "SELECT c.id, c.text, c.section_title, c.filter_result, d.id AS doc_id, d.url, d.org,"
            " d.doc_type, d.published_at, d.title FROM document_chunks c"
            " JOIN raw_documents d ON d.id = c.document_id WHERE c.filtered_at IS NOT NULL"
            " ORDER BY c.id"):
        res = _json(r["filter_result"], {})
        if not isinstance(res, dict) or res.get("relevant") is not False:
            continue
        method = filter_method(res)
        if method == "rule":
            seen_docs.add(r["doc_id"])
        out[method].append({"ref": f"chunk:{r['id']}", "title": r["section_title"] or r["title"] or "",
                            "url": r["url"], "text": r["text"] or "", "org": r["org"],
                            "doc_type": r["doc_type"], "date": r["published_at"],
                            "reason": res.get("reason")})
    if _has_column(conn, "raw_documents", "rule_result"):
        for r in conn.execute(
                "SELECT id, url, org, doc_type, published_at, title, item_title, text, rule_result"
                " FROM raw_documents WHERE rule_result IS NOT NULL ORDER BY id"):
            rule = _json(r["rule_result"], {})
            if r["id"] in seen_docs or not _rule_dropped(rule):
                continue
            out["rule"].append({"ref": f"doc:{r['id']}", "title": r["item_title"] or r["title"] or "",
                                "url": r["url"], "text": r["text"] or r["item_title"] or r["title"] or "",
                                "org": r["org"], "doc_type": r["doc_type"], "date": r["published_at"],
                                "reason": rule.get("reason") or rule.get("rule")})
    return dict(out)


CAPTURE_CANDIDATES = 5     # existing projects shown to the miss judge ("already captured?")
CAPTURE_MIN_COSINE = 0.15


def _project_index(conn):
    from .merge import embed
    out = []
    for r in conn.execute("SELECT id, name, summary_en, embedding FROM projects ORDER BY id"):
        vec = _json(r["embedding"], None) or embed(f"{r['name']}\n{r['summary_en'] or ''}")
        out.append((r["id"], r["name"], r["summary_en"] or "", vec))
    return out


def capture_candidates(index, title, text, k=CAPTURE_CANDIDATES):
    """[(project_id, name, summary)] most similar to a filtered-out unit (hashed embeddings)."""
    from .merge import cosine, embed
    vec = embed(f"{title}\n{(text or '')[:2000]}")
    scored = sorted(((cosine(vec, v), pid, name, summ) for pid, name, summ, v in index), reverse=True)
    return [(pid, name, summ) for sim, pid, name, summ in scored[:k] if sim >= CAPTURE_MIN_COSINE]


def _format_candidates(cands):
    if not cands:
        return "(none)"
    return "\n".join(f"{i}. {name} - {' '.join(summ.split())[:220]}" for i, (_, name, summ) in enumerate(cands, 1))


def filter_recall(conn, judge, n, rng):
    """Miss rate per filter method. A judged miss whose project the system already holds
    from another document (e.g. a council initiative listed in a routing item and handled
    later as its own item) is counted as `captured`: it loses no coverage. The acceptance
    criterion uses uncaptured misses; both rates are reported."""
    units = filtered_out_units(conn)
    index = _project_index(conn) if judge.available else []
    total = sum(len(v) for v in units.values())
    out = {"population": {m: len(v) for m, v in units.items()}, "methods": {}}
    if not judge.available:
        out["skipped"] = judge.fatal or "no judge"
    weighted, weighted_all, any_judged = 0.0, 0.0, False
    for method in sorted(units):
        pop = units[method]
        sample = rng.sample(pop, min(n, len(pop)))
        res = {"population": len(pop), "sample": len(sample), "judged": 0, "misses": [],
               "sampled_refs": [u["ref"] for u in sample]}
        if judge.available:
            counts = Counter()
            for u in sample:
                cands = capture_candidates(index, u["title"], u["text"])
                ans = judge("judge_missed", u["ref"], method=method, org=u["org"] or "unknown",
                            doc_type=u["doc_type"] or "unknown", date=u["date"] or "unknown",
                            title=u["title"], text=window(u["text"], None),
                            candidates=_format_candidates(cands))
                if not isinstance(ans, dict):
                    continue
                res["judged"] += 1
                v = str(ans.get("contains_project", "unclear")).strip().lower()
                v = v if v in ("yes", "no", "unclear") else "unclear"
                captured = None
                if v == "yes":
                    try:
                        i = int(ans.get("already_captured"))
                    except (TypeError, ValueError):
                        i = 0
                    if 1 <= i <= len(cands):
                        captured = {"project_id": cands[i - 1][0], "name": cands[i - 1][1]}
                        v = "captured"
                counts[v] += 1
                if v in ("yes", "captured"):
                    res["misses"].append({"ref": u["ref"], "title": u["title"], "url": u["url"],
                                          "project": ans.get("project_title"),
                                          "judge_reason": ans.get("reason"),
                                          "filter_reason": u.get("reason"), "captured_as": captured})
            res["counts"] = dict(counts)
            res["miss_rate"] = wilson(counts["yes"], res["judged"])
            res["miss_rate_incl_captured"] = wilson(counts["yes"] + counts["captured"], res["judged"])
            if res["judged"]:
                any_judged = True
                weighted += (len(pop) / total) * res["miss_rate"]["rate"]
                weighted_all += (len(pop) / total) * res["miss_rate_incl_captured"]["rate"]
        out["methods"][method] = res
    if any_judged:
        out["weighted_miss_rate"] = round(weighted, 4)
        out["expected_misses_per_50"] = round(50 * weighted, 2)
        out["weighted_miss_rate_incl_captured"] = round(weighted_all, 4)
        out["expected_misses_per_50_incl_captured"] = round(50 * weighted_all, 2)
        out["pass"] = 50 * weighted <= ACCEPT_MISSES_PER_50
    return out


# ============================================================== 4. merge quality

def _project_signal_map(signals, conn):
    by_id = {s["id"]: s for s in signals}
    m = defaultdict(list)
    for r in conn.execute("SELECT project_id, signal_id FROM project_signals ORDER BY signal_id"):
        if r["signal_id"] in by_id:
            m[r["project_id"]].append(by_id[r["signal_id"]])
    return m


def _merge_record(s):
    sig = s["sig"] or {}
    return {"record": s["signal_id"], "name": sig.get("project_name"),
            "stage": sig.get("signal_stage"), "date": signal_date(s),
            "summary_en": sig.get("summary_en"), "budget": sig.get("estimated_budget_eur"),
            "case_id": sig.get("case_id"),
            "quote": next(((ev.get("quote_original") or "")[:QUOTE_CHARS]
                           for ev in sig.get("evidence") or [] if isinstance(ev, dict)), None)}


def similar_project_pairs(conn, min_cosine=MERGE_PAIR_MIN_COSINE, max_pairs=500):
    """Pairs of distinct projects in the same org with high embedding similarity.
    Blocking: only pairs that share a normalised name token (>=4 chars, not in >20% of
    the org's projects) are scored, so this stays fast on thousands of projects."""
    try:
        from .merge import cosine, embed
    except ImportError:
        return []
    projs = conn.execute("SELECT id, name, org, summary_en, embedding FROM projects").fetchall()
    by_org = defaultdict(list)
    for p in projs:
        by_org[_norm_simple(p["org"])].append(p)
    pairs = []
    for org, plist in by_org.items():
        vecs, index = {}, defaultdict(set)
        for p in plist:
            vecs[p["id"]] = _json(p["embedding"]) or embed(f"{p['name']}\n{p['summary_en'] or ''}")
            for tok in set(_norm_simple(p["name"]).split()):
                if len(tok) >= 4:
                    index[tok[:6]].add(p["id"])
        limit = max(3, int(0.2 * len(plist)))
        cand = set()
        for ids in index.values():
            if len(ids) <= limit:
                ids = sorted(ids)
                cand.update((a, b) for i, a in enumerate(ids) for b in ids[i + 1:])
        names = {p["id"]: p["name"] for p in plist}
        for a, b in cand:
            sim = cosine(vecs[a], vecs[b])
            if sim >= min_cosine:
                pairs.append({"a": a, "b": b, "a_name": names[a], "b_name": names[b],
                              "cosine": round(sim, 3)})
    pairs.sort(key=lambda p: (-p["cosine"], p["a"], p["b"]))
    return pairs[:max_pairs]


def merge_quality(conn, judge, n, rng, signals=None):
    signals = load_signals(conn) if signals is None else signals
    psig = _project_signal_map(signals, conn)
    names = {r["id"]: (r["name"], r["org"]) for r in conn.execute("SELECT id, name, org FROM projects")}
    multi = sorted(pid for pid, ss in psig.items() if len(ss) >= 2)
    pairs = similar_project_pairs(conn)
    out = {"projects_multi_signal": len(multi), "candidate_pairs": len(pairs),
           "over_merge": {"sample": 0, "judged": 0, "bad": []},
           "under_merge": {"sample": 0, "judged": 0, "missed_merges": []}}
    if not judge.available:
        out["skipped"] = judge.fatal or "no judge"
        return out
    # over-merge: do all signals linked to one project describe the same project?
    sample = rng.sample(multi, min(n, len(multi)))
    om = out["over_merge"]
    om["sample"] = len(sample)
    bad = 0
    for pid in sample:
        recs = [_merge_record(s) for s in psig[pid]][:8]
        ans = judge("judge_merge", f"project:{pid}", org=names[pid][1], records=recs,
                    question="These records were merged into ONE project. Do they all describe the same real-world project?")
        if not isinstance(ans, dict) or _yes(ans.get("same_project")) is None:
            continue
        om["judged"] += 1
        if _yes(ans.get("same_project")) is False:
            bad += 1
            om["bad"].append({"project_id": pid, "name": names[pid][0],
                              "different_records": ans.get("different_records"),
                              "reason": ans.get("reason")})
    om["rate"] = wilson(bad, om["judged"])
    # under-merge: should two distinct, similar projects have been one?
    um = out["under_merge"]
    psample = rng.sample(pairs, min(n, len(pairs)))
    um["sample"] = len(psample)
    missed = 0
    for pr in psample:
        recs = []
        for group, pid in (("A", pr["a"]), ("B", pr["b"])):
            recs += [{**_merge_record(s), "group": group} for s in psig.get(pid, [])[:3]]
        ans = judge("judge_merge", f"pair:{pr['a']}-{pr['b']}", org=names[pr["a"]][1], records=recs,
                    question="Records in group A and group B were kept as TWO projects. Do A and B describe the same real-world project (should they be merged)?")
        if not isinstance(ans, dict) or _yes(ans.get("same_project")) is None:
            continue
        um["judged"] += 1
        if _yes(ans.get("same_project")):
            missed += 1
            um["missed_merges"].append({**pr, "reason": ans.get("reason")})
    um["rate"] = wilson(missed, um["judged"])
    if pairs and um["judged"]:
        um["estimated_missed_merges_in_candidates"] = round(len(pairs) * missed / um["judged"], 1)
    return out


# ============================================================== 5. coverage

_FI_TRANS = str.maketrans({"å": "a", "æ": "a"})
STOPWORDS = {"ja", "sekä", "tai", "och", "the", "and", "of", "for", "uusi", "new", "hanke",
             "project", "projekt", "helsingin", "helsinki", "kaupungin", "city", "vuosi", "vuonna"}
STEM = 5  # Finnish inflection: compare the first 5 characters of each word ("koulun" ~ "koulu")


def name_tokens(text):
    """Normalised word stems: lower case, keeps ä/ö, strips other diacritics and digits,
    drops stopwords and 1-2 letter words, truncates each word to STEM chars."""
    t = (text or "").lower().translate(_FI_TRANS)
    t = "".join(ch if ch in "äö" else unicodedata.normalize("NFKD", ch)[0] for ch in t)
    words = re.findall(r"[a-zäö]+", t)
    return {w[:STEM] for w in words if len(w) > 2 and w not in STOPWORDS}


def char_ngrams(text, n=3):
    t = " ".join(re.findall(r"[a-zäö]+", (text or "").lower()))
    t = f" {t} "
    return {t[i:i + n] for i in range(len(t) - n + 1)} if len(t) > n else set()


def match_score(ref_name, cand_tokens, cand_names):
    """max(stem containment of the reference row in the candidate, char-3-gram Jaccard
    of the reference name against any candidate name)."""
    rt = name_tokens(ref_name)
    if not rt:
        return 0.0
    containment = len(rt & cand_tokens) / len(rt)
    rg = char_ngrams(ref_name)
    jac = 0.0
    for nm in cand_names:
        g = char_ngrams(nm)
        if rg and g:
            jac = max(jac, len(rg & g) / len(rg | g))
    return max(containment, jac)


def _row_name(row):
    if isinstance(row, str):
        return row
    if isinstance(row, dict):
        for k in ("name", "project_name", "project", "title", "hanke", "kohde"):
            if isinstance(row.get(k), str) and row[k].strip():
                return row[k]
        return None
    if isinstance(row, (list, tuple)) and row and isinstance(row[0], str):
        return row[0]
    return getattr(row, "name", None)


def _row_finished(row, year=None):
    """True when a programme row ended before the current year (no money in this year or later)."""
    import datetime as _dt
    year = year or _dt.date.today().year
    end = row.get("end_year")
    years = [int(y) for y, v in (row.get("years") or {}).items() if str(y).isdigit() and v]
    last = max([y for y in [end] if isinstance(y, int)] + years, default=None)
    return last is not None and last < year


def reference_rows(conn, parse_rows=None):
    """Project rows of investment-programme documents. Returns (rows, note)."""
    if parse_rows is None:
        try:
            from .tables import parse_programme_rows as parse_rows
        except ImportError:
            return [], "genesis.tables.parse_programme_rows not available"
    # Helsinki publishes its investment programmes as appendices of the budget book, so
    # budget documents are parsed too. Newest first: when a project appears in several
    # years' books, the latest row wins the de-duplication below.
    docs = conn.execute("SELECT id, url, title, text FROM raw_documents"
                        " WHERE doc_type IN ('investment_programme','budget') AND text IS NOT NULL"
                        " ORDER BY COALESCE(published_at, retrieved_at) DESC, id DESC").fetchall()
    if not docs:
        return [], "no investment_programme or budget documents with text"
    rows, seen, errors = [], set(), 0
    for d in docs:
        try:
            parsed = parse_rows(d["text"]) or []
        except Exception:
            errors += 1
            continue
        for row in parsed:
            name = _row_name(row)
            if not name or not name_tokens(name):
                continue
            if isinstance(row, dict) and (row.get("aggregate") or _row_finished(row)):
                continue  # aggregate lines and projects already finished are not opportunities
            key = frozenset(name_tokens(name))
            if key in seen:
                continue
            seen.add(key)
            rows.append({"name": name.strip(), "doc_id": d["id"], "url": d["url"],
                         "budget": row.get("budget_eur") if isinstance(row, dict) else None})
    return rows, (f"{errors} documents failed to parse" if errors else None)


def coverage(conn, signals=None, parse_rows=None, threshold=COVERAGE_THRESHOLD):
    signals = load_signals(conn) if signals is None else signals
    psig = _project_signal_map(signals, conn)
    cands = []
    for p in conn.execute("SELECT id, name FROM projects"):
        names = [p["name"]] + [s["sig"].get("project_name") for s in psig.get(p["id"], []) if s["sig"]]
        text = " ".join(names + [ev.get("quote_original") or "" for s in psig.get(p["id"], []) if s["sig"]
                                 for ev in s["sig"].get("evidence") or [] if isinstance(ev, dict)])
        cands.append({"project_id": p["id"], "name": p["name"], "names": [n for n in names if n],
                      "tokens": name_tokens(text)})
    rows, note = reference_rows(conn, parse_rows)
    out = {"threshold": threshold, "reference_rows": len(rows), "note": note}
    if rows:
        matched, unmatched = 0, []
        for r in rows:
            best, best_c = 0.0, None
            for c in cands:
                sc = match_score(r["name"], c["tokens"], c["names"])
                if sc > best:
                    best, best_c = sc, c
            if best >= threshold:
                matched += 1
                r["matched_project"] = best_c["project_id"]
            else:
                unmatched.append({"name": r["name"], "url": r["url"], "best_score": round(best, 2),
                                  "best_candidate": best_c["name"] if best_c else None,
                                  "budget": r.get("budget")})
        unmatched.sort(key=lambda u: (-(u["budget"] or 0), u["best_score"]))
        out["covered"] = wilson(matched, len(rows))
        out["top_unmatched"] = unmatched[:30]
    out.update(timeline_metrics(conn, signals, psig))
    return out


def project_first_seen(conn, signals=None, psig=None):
    """{project_id: date} from projects.first_seen_date, else earliest signal date."""
    signals = load_signals(conn) if signals is None else signals
    psig = _project_signal_map(signals, conn) if psig is None else psig
    has = _has_column(conn, "projects", "first_seen_date")
    out = {}
    for p in conn.execute("SELECT id, created_at" + (", first_seen_date" if has else "") + " FROM projects"):
        d = _date(p["first_seen_date"]) if has else None
        if d is None:
            ds = [_date(signal_date(s)) for s in psig.get(p["id"], [])]
            ds = [x for x in ds if x]
            d = min(ds) if ds else _date(p["created_at"])
        out[p["id"]] = d
    return out


def timeline_metrics(conn, signals, psig):
    first = project_first_seen(conn, signals, psig)
    by_year = Counter(d.year for d in first.values() if d)
    lifecycle = {}
    if _has_column(conn, "projects", "lifecycle"):
        lifecycle = {r["id"]: (r["lifecycle"], r["last_event_date"]) for r in conn.execute(
            "SELECT id, lifecycle, last_event_date FROM projects")}
    leads = []
    for pid, ss in psig.items():
        events = [_date(signal_date(s)) for s in ss if s["sig"] and (
            s["sig"].get("signal_stage") in PROCUREMENT_STAGES or s.get("lifecycle") in PROCUREMENT_LIFECYCLES)]
        events = [e for e in events if e]
        if not events and lifecycle.get(pid, (None,))[0] in PROCUREMENT_LIFECYCLES:
            e = _date(lifecycle[pid][1])
            events = [e] if e else []
        if not events or not first.get(pid):
            continue
        months = max(0.0, (min(events) - first[pid]).days / 30.44)
        leads.append(round(months, 1))
    leads.sort()
    lead = {"projects_reaching_procurement": len(leads)}
    if leads:
        lead.update({
            "median_months": _median(leads), "mean_months": round(sum(leads) / len(leads), 1),
            "p25_months": _quantile(leads, 0.25), "p75_months": _quantile(leads, 0.75),
            "caught_only_at_procurement": sum(1 for x in leads if x < 1),
            "buckets": dict(Counter(_lead_bucket(x) for x in leads)),
        })
    return {"first_seen_by_year": dict(sorted(by_year.items())), "lead_time": lead}


def _median(xs):
    return _quantile(xs, 0.5)


def _quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return round(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo), 1)


def _lead_bucket(m):
    for lim, label in ((1, "<1 month"), (6, "1-6 months"), (12, "6-12 months"), (24, "12-24 months")):
        if m < lim:
            return label
    return "24+ months"


# ============================================================== 6. cost & speed

def call_cost(model, input_tokens, output_tokens, cost_usd):
    """Logged cost if present, else estimate from PRICES. Returns (usd, estimated: bool)."""
    if cost_usd is not None:
        return float(cost_usd), False
    pin, pout = PRICES.get(model, PRICES["default"])
    return ((input_tokens or 0) * pin + (output_tokens or 0) * pout) / 1e6, True


def cost_speed(conn, eval_since=None):
    steps, models = defaultdict(Counter), defaultdict(Counter)
    lat = defaultdict(list)
    eval_run = Counter()
    for r in conn.execute("SELECT step, model, input_tokens, output_tokens, cost_usd, latency_ms, ok,"
                          " created_at FROM llm_calls"):
        usd, est = call_cost(r["model"], r["input_tokens"], r["output_tokens"], r["cost_usd"])
        for bucket in (steps[r["step"]], models[r["model"]]):
            bucket["calls"] += 1
            bucket["failed"] += 1 - (r["ok"] or 0)
            bucket["input_tokens"] += r["input_tokens"] or 0
            bucket["output_tokens"] += r["output_tokens"] or 0
            bucket["cost_usd"] += usd
            bucket["estimated_cost_calls"] += est
        if r["latency_ms"] is not None:
            lat[r["step"]].append(r["latency_ms"])
        if r["step"] == EVAL_STEP and eval_since and (r["created_at"] or "") >= eval_since:
            eval_run["calls"] += 1
            eval_run["cost_usd"] += usd
    fmt = lambda c: {k: (round(v, 4) if k == "cost_usd" else v) for k, v in c.items()}
    per_step = {s: {**fmt(c), "avg_latency_ms": round(sum(lat[s]) / len(lat[s])) if lat[s] else None}
                for s, c in sorted(steps.items())}
    pipeline_cost = sum(c["cost_usd"] for s, c in steps.items() if s != EVAL_STEP)
    eval_cost = steps[EVAL_STEP]["cost_usd"] if EVAL_STEP in steps else 0.0
    docs = conn.execute("SELECT COUNT(*) FROM raw_documents").fetchone()[0]
    docs_read = conn.execute("SELECT COUNT(*) FROM raw_documents WHERE read_at IS NOT NULL").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0]
    projects = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    active = _active_projects(conn)
    per = lambda x: round(pipeline_cost / x, 5) if x else None
    out = {
        "per_step": per_step, "per_model": {m: fmt(c) for m, c in sorted(models.items())},
        "pipeline_cost_usd": round(pipeline_cost, 4), "evaluation_cost_usd": round(eval_cost, 4),
        "evaluation_cost_this_run_usd": round(eval_run["cost_usd"], 4) if eval_since else None,
        "evaluation_calls_this_run": eval_run["calls"] if eval_since else None,
        "documents": docs, "documents_read": docs_read, "chunks": chunks, "projects": projects,
        "active_projects": active,
        "cost_per_document_usd": per(docs_read or docs), "cost_per_project_usd": per(projects),
        "cost_per_active_project_usd": per(active),
        "price_table_note": "cost_usd from OpenRouter when logged; otherwise estimated from evaluate.PRICES",
    }
    out["runs"] = run_stats(conn)
    out["crawl_backlog"] = crawl_backlog(conn)
    return out


_DURATION_KEYS = ("seconds", "elapsed_s", "duration_s", "wall_s", "elapsed_seconds", "duration_seconds")


def run_stats(conn):
    runs = conn.execute("SELECT id, started_at, finished_at, ok, stats FROM runs ORDER BY id").fetchall()
    total_s, step_s, step_n = 0.0, Counter(), Counter()
    new_docs, recent = 0, []
    for r in runs:
        s = _json(r["stats"], {}) or {}
        secs = None
        try:
            if r["finished_at"]:
                secs = (dt.datetime.fromisoformat(r["finished_at"]) -
                        dt.datetime.fromisoformat(r["started_at"])).total_seconds()
        except ValueError:
            pass
        if secs is not None:
            total_s += secs
        for step, v in s.items() if isinstance(s, dict) else ():
            if isinstance(v, dict):
                d = next((v[k] for k in _DURATION_KEYS if isinstance(v.get(k), (int, float))), None)
                if d is not None:
                    step_s[step] += d
                    step_n[step] += 1
        coll = s.get("collect") if isinstance(s, dict) else None
        if isinstance(coll, dict):
            new_docs += coll.get("new_documents") or 0
        recent.append({"run": r["id"], "started_at": r["started_at"], "ok": r["ok"],
                       "wall_s": round(secs, 1) if secs is not None else None})
    hours = total_s / 3600
    return {
        "runs": len(runs), "failed_runs": sum(1 for r in runs if r["ok"] == 0),
        "total_wall_s": round(total_s, 1),
        "avg_wall_s": round(total_s / len(runs), 1) if runs else None,
        "new_documents_from_runs": new_docs,
        "docs_per_hour": round(new_docs / hours, 1) if hours > 0 and new_docs else None,
        "step_wall_s": {k: {"total_s": round(v, 1), "avg_s": round(v / step_n[k], 1)}
                        for k, v in sorted(step_s.items())},
        "step_wall_note": None if step_s else "runs.stats has no per-step durations "
                          f"(expected one of {', '.join(_DURATION_KEYS)} in each step's stats)",
        "recent": recent[-10:],
    }


def crawl_backlog(conn):
    by = defaultdict(Counter)
    for r in conn.execute("SELECT kind, status, COUNT(*) n FROM crawl_queue GROUP BY kind, status"):
        by[r["kind"]][r["status"]] = r["n"]
    oldest = conn.execute("SELECT MIN(discovered_at) FROM crawl_queue WHERE status='pending'").fetchone()[0]
    totals = Counter()
    for c in by.values():
        totals.update(c)
    return {"by_kind": {k: dict(v) for k, v in sorted(by.items())}, "totals": dict(totals),
            "pending": totals["pending"], "oldest_pending": oldest}


# ============================================================== 7. lifecycle

def _project_lifecycles(conn):
    if _has_column(conn, "projects", "lifecycle"):
        return conn.execute("SELECT id, lifecycle, relevance_score FROM projects").fetchall()
    return conn.execute("SELECT id, NULL AS lifecycle, relevance_score FROM projects").fetchall()


def _active_projects(conn):
    return sum(1 for r in _project_lifecycles(conn) if (r["lifecycle"] or "pre_tender") in ACTIVE_LIFECYCLES)


SCORE_BUCKETS = ["0-19", "20-39", "40-59", "60-79", "80-100"]


def _score_bucket(score):
    return SCORE_BUCKETS[min(max(int(score), 0) // 20, 4)]


def lifecycle_split(conn):
    rows = _project_lifecycles(conn)
    counts = Counter(r["lifecycle"] or "unknown" for r in rows)
    active = [r for r in rows if (r["lifecycle"] or "pre_tender") in ACTIVE_LIFECYCLES]
    scores = [r["relevance_score"] for r in active if r["relevance_score"] is not None]
    buckets = Counter(_score_bucket(x) for x in scores)
    return {
        "counts": dict(sorted(counts.items())),
        "active_pre_tender": len(active),
        "inactive": len(rows) - len(active),
        "unknown_counted_as_active": counts.get("unknown", 0),
        "active_scored": len(scores), "active_unscored": len(active) - len(scores),
        "score_buckets": {b: buckets[b] for b in SCORE_BUCKETS if buckets[b]},
        "score_median": _median(scores) if scores else None,
    }


# ============================================================== 8. feedback

def feedback_metrics(conn):
    rows = conn.execute(
        "SELECT f.verdict, p.id, p.current_stage, p.category, p.sales_note_prompt_version,"
        " (SELECT s.prompt_version FROM project_signals ps JOIN signals s ON s.id = ps.signal_id"
        "   WHERE ps.project_id = p.id ORDER BY s.created_at DESC, s.id DESC LIMIT 1) AS extract_version"
        " FROM feedback f JOIN projects p ON p.id = f.project_id").fetchall()
    if not rows:
        return None

    def rates(key):
        g = defaultdict(Counter)
        for r in rows:
            g[r[key] or "unknown"][r["verdict"]] += 1
        return {k: {"n": sum(c.values()), **{v: round(c[v] / sum(c.values()), 3)
                                             for v in ("useful", "not_useful", "wrong")}}
                for k, c in sorted(g.items())}

    overall = Counter(r["verdict"] for r in rows)
    return {
        "verdicts": len(rows), "projects_with_feedback": len({r["id"] for r in rows}),
        "useful_rate": wilson(overall["useful"], len(rows)),
        "wrong_rate": wilson(overall["wrong"], len(rows)),
        "by_stage": rates("current_stage"), "by_category": rates("category"),
        "by_extract_prompt_version": rates("extract_version"),
        "by_sales_note_prompt_version": rates("sales_note_prompt_version"),
    }


# ============================================================== report

def evaluate(conn, llm=None, sample=50, seed=1, today=None):
    """Run all sections. llm=None -> deterministic only. Returns the report dict."""
    started = dbmod.now()
    judge = Judge(llm)
    signals = load_signals(conn)
    report = {
        "generated_at": started, "sample_size": sample, "seed": seed, "judge": llm is not None,
        "judge_model": None,
        "integrity": integrity(conn, signals),
    }
    if llm is not None:
        from .llm import MODELS, FakeLLM
        report["judge_model"] = "fake" if isinstance(llm, FakeLLM) else MODELS["judge"]()
    # Each judge section gets its own RNG stream so changing one section's sample does
    # not reshuffle the others.
    report["precision"] = precision(conn, judge, sample, random.Random(f"{seed}:precision"), signals, today)
    report["filter_recall"] = filter_recall(conn, judge, sample, random.Random(f"{seed}:recall"))
    report["merge"] = merge_quality(conn, judge, sample, random.Random(f"{seed}:merge"), signals)
    report["coverage"] = coverage(conn, signals)
    report["lifecycle"] = lifecycle_split(conn)
    report["feedback_metrics"] = feedback_metrics(conn)
    conn.commit()  # judge calls are logged in llm_calls
    report["cost_speed"] = cost_speed(conn, eval_since=started if llm is not None else None)
    report["judge_errors"] = judge.errors
    report["judge_fatal_error"] = judge.fatal
    report["acceptance"] = acceptance(report)
    return report


def acceptance(report):
    integ = report["integrity"]
    prec = report["precision"]
    rec = report["filter_recall"]
    return {
        "precision>=70%": prec.get("pass"),
        "misses<=2_per_50_filtered_out": rec.get("pass"),
        "every_signal_has_url_and_verbatim_quote": integ["pass"] if integ["signals"] else None,
        "no_duplicate_projects_in_org": integ["duplicate_project_names"] == 0 if integ["projects"] else None,
        "over_merge_rate": (report["merge"].get("over_merge", {}).get("rate") or {}).get("rate"),
    }


def _pct(w):
    if not w or w.get("rate") is None:
        return "n/a"
    return f"{100 * w['rate']:.1f}% ({w['k']}/{w['n']}, 95% CI {100 * w['lo']:.1f}-{100 * w['hi']:.1f}%)"


def _fmt(v):
    if v is None:
        return "n/a"
    if v is True:
        return "PASS"
    if v is False:
        return "FAIL"
    return str(v)


def render_markdown(r):
    L = [f"# Genesis AI evaluation report", "",
         f"Generated {r['generated_at']} · sample {r['sample_size']} · seed {r['seed']} · "
         f"judge: {r['judge_model'] or 'off (--no-judge)'}", ""]
    if r.get("judge_fatal_error"):
        L += [f"> Judge stopped: {r['judge_fatal_error']}. Judge sections are incomplete.", ""]
    L += ["## Acceptance", "", "| Criterion | Result |", "|---|---|"]
    for k, v in r["acceptance"].items():
        L.append(f"| {k} | {_fmt(round(v, 3) if isinstance(v, float) else v)} |")
    i = r["integrity"]
    L += ["", "## 1. Integrity (all rows, deterministic)", "",
          f"- Signals: {i['signals']}; projects: {i['projects']}; signals not yet merged: {i['signals_not_merged']}",
          f"- With source URL: {_fmt(i['pct_with_source_url'])}%",
          f"- Every evidence quote verbatim in stored source text: {_fmt(i['pct_all_quotes_verbatim'])}% "
          f"({i['quotes_found']}/{i['quotes_checked']} quotes)",
          f"- Schema valid: {_fmt(i['pct_schema_valid'])}%",
          f"- Projects without signals: {i['projects_without_signals']}",
          f"- Duplicate project names within an org: {i['duplicate_project_names']}"]
    for b in i["signals_with_unverified_quote"][:10]:
        L.append(f"  - unverified quote {b['signal_id']}: \"{(b['quote'] or '')[:120]}\" {b['url'] or ''}")
    for d in i["duplicates"][:10]:
        L.append(f"  - duplicate \"{d['name']}\" ({d['org']}): projects {d['project_ids']}")
    p = r["precision"]
    L += ["", "## 2. Precision (judge, stage-stratified sample)", ""]
    if p.get("skipped"):
        L.append(f"Skipped: {p['skipped']}. Population: {p['population']} signals.")
    else:
        L += [f"- Real, identifiable future project: {_pct(p['precision'])} (unclear = not real)",
              f"- Excluding unclear: {_pct(p['precision_excl_unclear'])}",
              f"- Verdicts: {p['real_counts']}", "", "| Field | Accuracy |", "|---|---|"]
        L += [f"| {f} | {_pct(w)} |" for f, w in p["field_accuracy"].items()]
        L += ["", "| Stage | Judged | Real | Precision |", "|---|---|---|---|"]
        L += [f"| {st} | {v['judged']} | {v['real']} | {_fmt(v['precision'])} |" for st, v in p["by_stage"].items()]
        if p["false_positives"]:
            L += ["", "False positives / unclear:"]
            L += [f"- [{x['real_project']}] {x['project_name']} ({x['stage']}) — {x['reason']} {x['url'] or ''}"
                  for x in p["false_positives"][:25]]
    fr = r["filter_recall"]
    L += ["", "## 3. Filter recall (judge on filtered-out chunks)", "",
          f"Filtered-out population by method: {fr['population']}"]
    if fr.get("skipped"):
        L.append(f"Skipped: {fr['skipped']}.")
    for m, v in fr["methods"].items():
        if "miss_rate" not in v:
            continue
        L += ["", f"### {m}", f"- Miss rate (project not found elsewhere): {_pct(v['miss_rate'])} "
                              f"(population {v['population']})"]
        if v.get("miss_rate_incl_captured"):
            L.append(f"- Including misses already captured from another document: {_pct(v['miss_rate_incl_captured'])}")
        L += [f"  - {'CAPTURED' if x.get('captured_as') else 'MISS'}: {x['title'][:100]} — {x['project']} — "
              f"{x['judge_reason']} {x['url'] or ''}"
              + (f" (held as #{x['captured_as']['project_id']} {x['captured_as']['name']})" if x.get('captured_as') else "")
              for x in v["misses"]]
    if "weighted_miss_rate" in fr:
        L += ["", f"- Population-weighted miss rate: {100 * fr['weighted_miss_rate']:.1f}% "
                  f"→ expected misses per 50 filtered-out chunks: {fr['expected_misses_per_50']} "
                  f"(target ≤ {ACCEPT_MISSES_PER_50}); including already-captured: "
                  f"{fr.get('expected_misses_per_50_incl_captured')}"]
    mg = r["merge"]
    L += ["", "## 4. Merge quality", "",
          f"- Projects with ≥2 signals: {mg['projects_multi_signal']}; similar distinct pairs "
          f"(cosine ≥ {MERGE_PAIR_MIN_COSINE}): {mg['candidate_pairs']}"]
    if mg.get("skipped"):
        L.append(f"- Skipped: {mg['skipped']}.")
    else:
        L += [f"- Over-merge rate (projects mixing different projects): {_pct(mg['over_merge'].get('rate'))}",
              f"- Under-merge rate (similar pairs that are the same project): {_pct(mg['under_merge'].get('rate'))}"]
        L += [f"  - over-merged: #{b['project_id']} {b['name']} — {b['reason']}" for b in mg["over_merge"]["bad"][:10]]
        L += [f"  - should merge: #{b['a']} {b['a_name']} + #{b['b']} {b['b_name']} (cos {b['cosine']}) — {b['reason']}"
              for b in mg["under_merge"]["missed_merges"][:10]]
    c = r["coverage"]
    L += ["", "## 5. Coverage and lead time", ""]
    if c.get("covered"):
        L += [f"- Investment-programme rows covered (match score ≥ {c['threshold']}): {_pct(c['covered'])}",
              "", "Top unmatched reference rows:"]
        L += [f"- {u['name']} (best {u['best_score']}: {u['best_candidate']}) {u['url'] or ''}"
              for u in c["top_unmatched"][:20]]
    else:
        L.append(f"- Reference coverage not computed: {c.get('note')}")
    L += ["", f"- Projects first seen by year: {c['first_seen_by_year']}"]
    lt = c["lead_time"]
    if lt.get("median_months") is not None:
        L += [f"- Lead time (first seen → procurement/tender), {lt['projects_reaching_procurement']} projects: "
              f"median {lt['median_months']} months (IQR {lt['p25_months']}-{lt['p75_months']}), "
              f"mean {lt['mean_months']}; caught only at procurement: {lt['caught_only_at_procurement']}",
              f"- Buckets: {lt['buckets']}"]
    else:
        L.append("- Lead time: no project has reached procurement_coming/tender_open/tendered yet")
    cs = r["cost_speed"]
    L += ["", "## 6. Cost and speed", "",
          f"- Pipeline LLM cost: ${cs['pipeline_cost_usd']} · per document ${_fmt(cs['cost_per_document_usd'])} · "
          f"per project ${_fmt(cs['cost_per_project_usd'])} · per active project ${_fmt(cs['cost_per_active_project_usd'])}",
          f"- Evaluation (judge) cost: ${cs['evaluation_cost_usd']} total"
          + (f", ${cs['evaluation_cost_this_run_usd']} this run ({cs['evaluation_calls_this_run']} calls)"
             if cs.get("evaluation_cost_this_run_usd") is not None else ""),
          f"- Documents {cs['documents']} (read {cs['documents_read']}), chunks {cs['chunks']}", "",
          "| Step | Calls | Failed | In tok | Out tok | Cost USD | Avg latency ms |", "|---|---|---|---|---|---|---|"]
    for s, v in cs["per_step"].items():
        L.append(f"| {s} | {v['calls']} | {v['failed']} | {v['input_tokens']} | {v['output_tokens']} | "
                 f"{v['cost_usd']} | {_fmt(v['avg_latency_ms'])} |")
    rs = cs["runs"]
    L += ["", f"- Runs: {rs['runs']} (failed {rs['failed_runs']}), total wall {rs['total_wall_s']} s, "
              f"avg {_fmt(rs['avg_wall_s'])} s, docs/hour {_fmt(rs['docs_per_hour'])}"]
    if rs["step_wall_s"]:
        L.append(f"- Per-step wall time: {rs['step_wall_s']}")
    elif rs["step_wall_note"]:
        L.append(f"- {rs['step_wall_note']}")
    cb = cs["crawl_backlog"]
    L.append(f"- Crawl backlog: {cb['pending']} pending (oldest {cb['oldest_pending'] or 'n/a'}); "
             f"by kind {cb['by_kind']}")
    lc = r["lifecycle"]
    L += ["", "## 7. Lifecycle", "", f"- Counts: {lc['counts']}",
          f"- Active pre-tender: {lc['active_pre_tender']} (unknown lifecycle counted as active: "
          f"{lc['unknown_counted_as_active']}); inactive: {lc['inactive']}",
          f"- Active score buckets: {lc['score_buckets']} (median {_fmt(lc['score_median'])}, "
          f"unscored {lc['active_unscored']})"]
    fb = r.get("feedback_metrics")
    if fb:
        L += ["", "## 8. Sales feedback", "",
              f"- {fb['verdicts']} verdicts on {fb['projects_with_feedback']} projects; useful "
              f"{_pct(fb['useful_rate'])}; wrong {_pct(fb['wrong_rate'])}"]
        for key in ("by_stage", "by_category", "by_extract_prompt_version", "by_sales_note_prompt_version"):
            L += ["", f"{key}:", "", "| Group | n | useful | not_useful | wrong |", "|---|---|---|---|---|"]
            L += [f"| {g} | {v['n']} | {v['useful']} | {v['not_useful']} | {v['wrong']} |"
                  for g, v in fb[key].items()]
    return "\n".join(L) + "\n"


def write(report, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                     encoding="utf-8")
    (out / "report.md").write_text(render_markdown(report), encoding="utf-8")
    return out / "report.md"


def main(argv=None):
    p = argparse.ArgumentParser(description="Genesis AI evaluation: accuracy, coverage, cost, speed")
    p.add_argument("--db", default=os.getenv("GENESIS_DB", str(dbmod.DEFAULT_DB)))
    p.add_argument("--sample", type=int, default=50, help="sample size per judged section/method")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--no-judge", action="store_true", help="deterministic sections only (no API calls)")
    p.add_argument("--out", default=str(Path("output") / "evaluation"))
    a = p.parse_args(argv)
    if str(a.db) != ":memory:" and not Path(a.db).exists():
        print(f"Database not found: {a.db}")
        return 2
    conn = dbmod.connect(a.db)
    llm = None
    if not a.no_judge:
        from .llm import LLM
        llm = LLM(conn)
    try:
        report = evaluate(conn, llm=llm, sample=a.sample, seed=a.seed)
    finally:
        conn.close()
    path = write(report, a.out)
    print(f"Report: {path}")
    print(json.dumps(report["acceptance"], indent=2))
    if report.get("judge_fatal_error"):
        print(f"Judge stopped: {report['judge_fatal_error']} (use --no-judge for deterministic only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
