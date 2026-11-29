"""Capped pilot run on the fixed sample (owner's MVP prompt, Step 4).

    python -m genesis.pilot --cache-db data/cache.sqlite --llm-cache data/llm_cache.sqlite \
        --sample runs/pilot_sample.json --allow-paid --max-cost-usd 1.00 --max-docs 200 \
        --out output --runs-dir runs

1. Budget: the total in runs/cost_ledger.csv may not pass $10; this run's cap is
   min(--max-cost-usd, what is left). A paid call needs --allow-paid.
2. A FRESH pilot database (output/pilot.sqlite) gets the sample's documents from the crawl cache
   (never the backlog). Steps: read, filter, extract, merge, score, engage, sales_note. LLM answers
   are replayed from --llm-cache when the prompt and input are unchanged (free reruns).
3. Judge: a 30-signal sample (fixed seed) of the SHOWN projects' signals -> precision and
   "timing supported by source", inside the same cost cap.
4. Outputs: output/projects.json, output/dashboard.html, output/digest.*, and
   runs/<timestamp>/report.md|json (+ runs/latest/report.*, runs/history.csv, cost ledger).
5. Checks ("Done means"): no window before first evidence, no hidden class shown, dates agree
   across table / next step / sales note, every shown service has a supplier profile and a source
   link, the regression tests pass, the dashboard was generated from this pilot.
Exit code 0 when the pilot ran (whatever the checks say), 3 when the $10 budget is used up.
"""
import argparse
import datetime as dt
import io
import json
import random
import shutil
import sqlite3
import sys
import time
import unittest
from pathlib import Path

from . import catalogue as catmod
from . import dashboard_html, digest, evaluate, notes, pilot_sample, pipeline, projects_json, run_report
from . import db as dbmod
from .llm import LLM
from .llm_cache import CostBudget, LLMCache

TOTAL_BUDGET = 10.00
PRECISION_TARGET = 0.85
TIMING_TARGET = 0.90
STEPS = ("read", "filter", "extract", "merge", "score", "engage", "sales_note")
SHOWN_SERVICE = ("act_now", "act_now_urgent", "monitor")


def _j(v, d):
    try:
        return json.loads(v) if isinstance(v, str) else (v if v is not None else d)
    except ValueError:
        return d


# ---------------------------------------------------------------- checks

def check_windows(conn):
    bad = conn.execute("SELECT COUNT(*) FROM opportunities WHERE window_start IS NOT NULL"
                       " AND first_evidence IS NOT NULL AND window_start < first_evidence").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM opportunities WHERE window_start IS NOT NULL").fetchone()[0]
    return {"pass": bad == 0, "detail": f"{bad} of {n} windows start before first evidence"}


def check_hidden(data):
    bad = [p["name"] for p in data["projects"] if p["class"] not in ("act_now", "monitor")]
    bad += [f"{p['name']}: {s['service']} ({s['class']})" for p in data["projects"] for s in p["services"]
            if s["class"] not in SHOWN_SERVICE]
    return {"pass": not bad, "detail": f"{len(bad)} hidden items shown" + (f": {bad[:3]}" if bad else "")}


def check_dates(conn, data):
    bad = []
    for p in data["projects"]:
        row = conn.execute("SELECT engagement, sales_note FROM projects WHERE id=?", (p["id"],)).fetchone()
        eng, note = _j(row["engagement"], {}), _j(row["sales_note"], {})
        best = eng.get("best") or {}
        if (p["contact_window"]["start"], p["contact_window"]["end"]) != (best.get("window_start"), best.get("window_end")):
            bad.append(f"{p['name']}: table window differs from engagement")
        step = eng.get("next_step") or ""
        open_now = str(best.get("classification", "")).startswith("act_now")
        key = (best.get("window_end") if open_now else best.get("window_start")) or ""
        if not step or key[:7] not in step:
            bad.append(f"{p['name']}: next step does not use the window date {key[:7]}")
        if note.get("action") != step:
            bad.append(f"{p['name']}: sales-note action differs from next step")
        if not notes.dates_consistent(note.get("note"), note.get("dates")):
            bad.append(f"{p['name']}: sales note mentions another date")
        if not any(s["window_start"] == best.get("window_start") and s["window_end"] == best.get("window_end")
                   for s in p["services"]):
            bad.append(f"{p['name']}: best window not among the service rows")
    return {"pass": not bad, "detail": f"{len(bad)} disagreements in {len(data['projects'])} projects"
            + (f": {bad[:3]}" if bad else "")}


def check_profiles(data):
    bad = [p["name"] for p in data["projects"] if not p["main_source_url"]]
    bad += [f"{p['name']}: {s['service']}" for p in data["projects"] for s in p["services"]
            if not s["supplier_profile"].strip()]
    return {"pass": not bad, "detail": f"{len(bad)} shown items without a supplier profile or source link"
            + (f": {bad[:3]}" if bad else "")}


def check_regression():
    suite = unittest.defaultTestLoader.loadTestsFromName("tests.test_regression_timing")
    res = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    return {"pass": res.wasSuccessful(),
            "detail": f"{res.testsRun} tests, {len(res.failures)} failures, {len(res.errors)} errors"}


def _pct(v):
    return "n/a" if v is None else f"{v * 100:.1f}%"


# ---------------------------------------------------------------- run

def run_pilot(a):
    started = time.monotonic()
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    runs_dir, out = Path(a.runs_dir), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    runs_dir.mkdir(parents=True, exist_ok=True)
    ledger = runs_dir / "cost_ledger.csv"
    spent_before = run_report.ledger_total(ledger) if ledger.exists() else 0.0
    left = round(TOTAL_BUDGET - spent_before, 4)
    if a.allow_paid and left <= 0.01:
        print(f"STOP: ${spent_before:.2f} of ${TOTAL_BUDGET:.2f} already spent; ask the owner before another paid run.")
        return 3
    cap = min(a.max_cost_usd, left) if a.allow_paid else 0.0
    today = a.today or dt.date.today().isoformat()
    import os
    os.environ["GENESIS_TODAY"] = today[:10]   # extraction prompt date: stable cache keys across days

    sample = pilot_sample.load_sample(a.sample)
    db_path = out / "pilot.sqlite"
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)
    conn = dbmod.connect(str(db_path))
    src = sqlite3.connect(f"file:{Path(a.cache_db).as_posix()}?mode=ro", uri=True)
    copy = pilot_sample.copy_sample(src, conn, sample)
    src.close()
    conn.commit()
    n_docs = min(copy.get("documents", 0), a.max_docs)
    print(f"Pilot {ts}: {n_docs} documents from the sample (max {a.max_docs}); estimated cost: up to the "
          f"${cap:.2f} cap on a cold run (about $0.30-0.80), about $0 when answers are replayed; "
          f"spent so far ${spent_before:.2f} of ${TOTAL_BUDGET:.2f}.")

    cat = catmod.load()
    cache = LLMCache(a.llm_cache)
    llm = LLM(conn, cache=cache, budget=CostBudget(cap), allow_paid=a.allow_paid)
    t0 = time.monotonic()
    ok, stats = pipeline.run(conn, steps=STEPS, llm=llm, cat=cat, max_docs=a.max_docs, out_dir=str(out), log=print)
    pipeline_s = round(time.monotonic() - t0, 1)

    # judge: signals of the SHOWN projects (what sales sees)
    shown = [r[0] for r in conn.execute("SELECT id FROM projects WHERE project_class IN ('act_now','monitor')")]
    sig_ids = {r[0] for r in conn.execute(
        f"SELECT signal_id FROM project_signals WHERE project_id IN ({','.join(map(str, shown or [-1]))})")}
    shown_sigs = [s for s in evaluate.load_signals(conn) if s["id"] in sig_ids]
    t1 = time.monotonic()
    judge = evaluate.Judge(None if llm.budget.exhausted else llm)
    prec = evaluate.precision(conn, judge, a.judge_n, random.Random(a.seed), signals=shown_sigs, today=today)
    judge_s = round(time.monotonic() - t1, 1)
    p_rate = (prec.get("precision") or {}).get("rate")
    t = (prec.get("field_accuracy") or {}).get("timeline_supported") or {}
    kpis = {
        "precision (shown projects' signals)": {"value": p_rate, "target": ">= 85%", "n": prec.get("judged", 0),
                                                "pass": None if p_rate is None else p_rate >= PRECISION_TARGET},
        "timing supported by source": {"value": t.get("rate"), "target": ">= 90%", "n": t.get("n", 0),
                                       "pass": None if t.get("rate") is None else t["rate"] >= TIMING_TARGET},
    }

    # book the money as soon as the AI work is done, whatever happens next
    spent = round(llm.budget.spent, 4)
    run_report.append_ledger(ledger, ts, spent, f"pilot; cache hits {llm.cache_hits}")

    data = projects_json.build(conn, cat, today=today)
    projects_json.write(data, out)
    dash = dashboard_html.write(data, out)
    try:
        digest.write(digest.build(conn, since="1900-01-01"), out)
    except Exception as e:  # the digest is a by-product; never lose a pilot over it
        print(f"digest failed: {type(e).__name__}: {e}")

    checks = {
        "no window starts before first evidence": check_windows(conn),
        "no hidden class is shown": check_hidden(data),
        "dates agree across table, next step and sales note": check_dates(conn, data),
        "every shown service has a supplier profile and a source link": check_profiles(data),
        "all regression tests pass": check_regression(),
        "dashboard generated from this pilot": {"pass": Path(dash).exists() and data["run_date"] == today[:10],
                                                "detail": str(dash)},
    }
    for name, k in kpis.items():
        checks[f"KPI: {name} {k['target']}"] = {"pass": bool(k["pass"]), "detail": f"{_pct(k['value'])} (n={k['n']})"}

    run_meta = {"run_id": ts, "today": today, "started": ts, "seconds": round(time.monotonic() - started, 1),
                "steps": {**{k: v.get("seconds") for k, v in stats.items() if isinstance(v, dict) and "seconds" in v},
                          "judge": judge_s, "pipeline_total": pipeline_s},
                "cost_usd": spent, "cap_usd": cap, "cumulative_usd": round(spent_before + spent, 4),
                "cache_hits": llm.cache_hits, "cache_saved_usd": round(llm.cache_saved_usd, 4),
                "stopped_at_cap": stats.get("stopped_at_cap"), "fatal_error": stats.get("fatal_error"),
                "documents": n_docs, "copy": copy,
                "judge": {k: prec.get(k) for k in ("population", "sample", "judged", "skipped")},
                "false_positives": prec.get("false_positives", [])[:10], "pipeline_ok": ok,
                "summary": data["summary"]}
    prev_path = runs_dir / "latest" / "report.json"
    previous = _j(prev_path.read_text(encoding="utf-8"), {}).get("project_classes") if prev_path.exists() else None
    report = run_report.build(conn, run_meta=run_meta, previous=previous, kpis=kpis, checks=checks)
    paths = run_report.write(report, runs_dir / ts)
    (runs_dir / "latest").mkdir(parents=True, exist_ok=True)
    shutil.copy(paths["json"], runs_dir / "latest" / "report.json")
    shutil.copy(paths["markdown"], runs_dir / "latest" / "report.md")
    run_report.append_history(report, runs_dir / "history.csv")
    cache.close()
    conn.close()

    print(f"\nPilot {ts} finished in {run_meta['seconds']}s; cost ${spent:.4f} (cap ${cap:.2f}), "
          f"total ${run_meta['cumulative_usd']:.2f} of ${TOTAL_BUDGET:.2f}; cache hits {llm.cache_hits}.")
    print(f"Shown: {data['summary']}")
    for name, c in checks.items():
        print(f"  [{'PASS' if c['pass'] else 'FAIL'}] {name}: {c['detail']}")
    print(f"Report: {paths['markdown']}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Capped Genesis pilot on the fixed sample")
    p.add_argument("--cache-db", default="data/cache.sqlite", help="crawl database the sample is copied from (read only)")
    p.add_argument("--llm-cache", default="data/llm_cache.sqlite")
    p.add_argument("--sample", default="runs/pilot_sample.json")
    p.add_argument("--allow-paid", action="store_true")
    p.add_argument("--max-cost-usd", type=float, default=1.00)
    p.add_argument("--max-docs", type=int, default=200)
    p.add_argument("--judge-n", type=int, default=30)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--today", default=None)
    p.add_argument("--out", default="output")
    p.add_argument("--runs-dir", default="runs")
    return run_pilot(p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
