"""Daily run: collect -> read -> filter -> extract -> merge -> score [-> weekly digest].

Each step is idempotent (works only on rows it has not handled yet), so the run
can be repeated or resumed after a failure without re-processing old documents.
"""
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

from . import db as dbmod
from . import catalogue as catmod
from .llm import LLM, BudgetExceeded, LLMError
from .llm_cache import DEFAULT_CACHE, CostBudget, LLMCache

AI_STEPS = ("filter", "extract", "merge", "score")
# sales_note runs after engage: the note must use the same dates and class as the table.
ALL_STEPS = ("collect", "read") + AI_STEPS + ("engage", "sales_note")


def select_run_docs(conn, max_docs):
    """Ids of at most `max_docs` documents that still have AI work (unfiltered chunks, or
    relevant chunks not yet extracted), richest and newest first (filter.PRIORITY_ORDER)."""
    from .filter import PRIORITY_ORDER
    rows = conn.execute(
        "SELECT d.id FROM document_chunks c JOIN raw_documents d ON d.id = c.document_id"
        " LEFT JOIN raw_documents p ON p.id = d.attachment_of"
        " WHERE c.filtered_at IS NULL OR (c.extracted_at IS NULL"
        " AND json_extract(c.filter_result, '$.relevant') = 1)"
        " ORDER BY " + PRIORITY_ORDER).fetchall()
    return list(dict.fromkeys(r["id"] for r in rows))[:max_docs]


def run(conn, *, steps=ALL_STEPS, limit=120, ai_limit=None, llm=None, cat=None, get=None,
        digest=False, digest_since_days=7, out_dir="output", log=print, max_docs=None):
    """Run the requested steps in order. Returns (ok, stats). A fatal AI error (auth, credits)
    stops the AI steps; reaching the cost cap (BudgetExceeded) stops the AI steps too, but the
    deterministic steps and the outputs still run, so every run writes its results."""
    from . import collect, read  # imported lazily so a no-AI run needs no AI modules
    stats, ok = {}, True
    run_id = conn.execute("INSERT INTO runs(started_at) VALUES (?)", (dbmod.now(),)).lastrowid
    conn.commit()
    cat = cat or catmod.load()
    try:
        if "collect" in steps:
            # Time budget keeps CI runs inside the job timeout; the queue resumes next run.
            budget = float(os.getenv("GENESIS_COLLECT_BUDGET_S", "0") or 0) or None
            stats["collect"] = _timed(collect.run, conn, limit=limit, time_budget_s=budget,
                                      **({"get": get} if get else {}))
            conn.commit()
        if "read" in steps:
            stats["read"] = _timed(read.run, conn)
            conn.commit()
        if any(s in steps for s in AI_STEPS):
            from . import filter as filtermod, extract, merge, score
            llm = llm or LLM(conn)
            if max_docs:
                docs = select_run_docs(conn, max_docs)
                dbmod.set_run_scope(conn, docs)
                stats["max_docs"] = {"limit": max_docs, "documents": len(docs)}
            try:
                if "filter" in steps:
                    stats["filter"] = _timed(filtermod.run, conn, llm, limit=ai_limit)
                    conn.commit()
                if "extract" in steps:
                    stats["extract"] = _timed(extract.run, conn, llm, cat, limit=ai_limit)
                    conn.commit()
                if "merge" in steps:
                    stats["merge"] = _timed(merge.run, conn, llm)
                    conn.commit()
                if "score" in steps:
                    stats["score"] = _timed(score.run, conn, llm, cat, write_notes=False)
                    conn.commit()
            except BudgetExceeded as e:
                conn.commit()
                stats["stopped_at_cap"] = str(e)
                log(f"Cost cap reached: {e}. Remaining AI work waits for the next run.")
            finally:
                if max_docs:
                    dbmod.set_run_scope(conn, None)
        if "engage" in steps:
            # Deterministic (no AI): recomputed every run because classes depend on today's date.
            try:
                from . import engagement
            except ImportError:
                stats["engage"] = {"skipped": "genesis.engagement not available"}
            else:
                from . import relevance
                stats["relevance"] = _timed(relevance.run, conn)
                stats["engage"] = _timed(engagement.run, conn, cat, cap=relevance.cap(cat))
                conn.commit()
        if "sales_note" in steps:
            from . import notes
            stats["sales_note"] = _timed(notes.run, conn, None if stats.get("stopped_at_cap") else llm, cat)
            if stats["sales_note"].get("stopped_at_cap"):
                stats.setdefault("stopped_at_cap", "cost cap reached in sales_note (template notes used)")
        if digest:
            stats["digest"] = send_digest(conn, since_days=digest_since_days, out_dir=out_dir, log=log)
    except LLMError as e:
        ok = False
        stats["fatal_error"] = str(e)
        log(f"AI step stopped: {e}. Check OPENROUTER_API_KEY, credits and model access.")
    finally:
        stats["llm_usage"] = llm_usage(conn, since_run=run_id)
        if llm is not None:
            stats["cost"] = {"spent_usd": round(llm.budget.spent, 4), "cap_usd": llm.budget.max_usd,
                             "cache_hits": llm.cache_hits, "cache_saved_usd": round(llm.cache_saved_usd, 4)}
        conn.execute("UPDATE runs SET finished_at=?, ok=?, stats=? WHERE id=?",
                     (dbmod.now(), int(ok), json.dumps(stats, ensure_ascii=False, default=str), run_id))
        conn.commit()
    return ok, stats


def _timed(fn, *args, **kwargs):
    """Run a step and add its wall time (seconds) to its stats dict (used by genesis.evaluate)."""
    import time
    t = time.monotonic()
    out = fn(*args, **kwargs)
    if isinstance(out, dict):
        out["seconds"] = round(time.monotonic() - t, 1)
    return out


def send_digest(conn, since_days=7, out_dir="output", log=print):
    from . import digest
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=since_days)).isoformat(timespec="seconds")
    result = digest.build(conn, since=since)
    digest.write(result, out_dir=out_dir)
    info = {"rows": len(result["rows"]), "written": str(Path(out_dir) / "digest.html")}
    to = os.getenv("DIGEST_TO", "").strip()
    if to:
        info["email"] = digest.send_email(result, to)
    hook = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if hook:
        info["slack"] = digest.send_slack(result, hook)
    if to or hook:
        delivered = (info.get("email") or {}).get("sent") or (info.get("slack") or {}).get("sent")
        if delivered:
            digest.mark_sent(conn, [r["id"] for r in result["rows"]])
        conn.commit()
    log(f"Digest: {info['rows']} projects -> {info['written']}")
    return info


def llm_usage(conn, since_run=None):
    """Per-step LLM call counts, tokens and cost for this run (spec: measure real token cost)."""
    started = None
    if since_run is not None:
        row = conn.execute("SELECT started_at FROM runs WHERE id=?", (since_run,)).fetchone()
        started = row["started_at"] if row else None
    rows = conn.execute(
        "SELECT step, model, COUNT(*) calls, SUM(1-ok) failed, SUM(COALESCE(input_tokens,0)) input_tokens,"
        " SUM(COALESCE(output_tokens,0)) output_tokens, ROUND(SUM(COALESCE(cost_usd,0)),4) cost_usd"
        " FROM llm_calls WHERE (? IS NULL OR created_at >= ?) GROUP BY step, model ORDER BY step",
        (started, started)).fetchall()
    return [dict(r) for r in rows]


def main(argv=None):
    p = argparse.ArgumentParser(description="Genesis AI daily signal pipeline (Helsinki v1)")
    p.add_argument("--db", default=os.getenv("GENESIS_DB", str(dbmod.DEFAULT_DB)))
    p.add_argument("--limit", type=int, default=120, help="max URLs to visit in collect")
    p.add_argument("--ai-limit", type=int, default=None,
                   help="max chunks sent to the AI filter/extract per run (cost cap for sampling)")
    p.add_argument("--no-ai", action="store_true", help="only collect + read (no OpenRouter charges)")
    p.add_argument("--steps", help="comma-separated subset of: " + ",".join(ALL_STEPS))
    p.add_argument("--digest", action="store_true", help="build (and send, if configured) the weekly digest")
    p.add_argument("--digest-only", action="store_true", help="only build/send the digest")
    p.add_argument("--out", default="output")
    p.add_argument("--allow-paid", action="store_true",
                   help="allow paid OpenRouter calls (without it only cached answers are used)")
    p.add_argument("--max-cost-usd", type=float, default=1.00,
                   help="stop AI calls before this run's cost would pass this many USD (default 1.00)")
    p.add_argument("--max-docs", type=int, default=200,
                   help="max documents whose chunks the AI steps process in this run (default 200; 0 = no cap)")
    p.add_argument("--cache", default=os.getenv("GENESIS_LLM_CACHE", str(DEFAULT_CACHE)),
                   help="LLM answer cache (replayed for free); 'none' disables it")
    a = p.parse_args(argv)

    steps = ALL_STEPS
    if a.steps:
        steps = tuple(s.strip() for s in a.steps.split(",") if s.strip())
        unknown = set(steps) - set(ALL_STEPS)
        if unknown:
            p.error(f"unknown steps: {', '.join(sorted(unknown))}")
    if a.no_ai:
        steps = tuple(s for s in steps if s not in AI_STEPS)
    if a.digest_only:
        steps = ()

    conn = dbmod.connect(a.db)
    llm = None
    if any(s in steps for s in AI_STEPS):
        cache = None if a.cache == "none" else LLMCache(a.cache)
        llm = LLM(conn, cache=cache, budget=CostBudget(a.max_cost_usd), allow_paid=a.allow_paid)
        if not a.allow_paid:
            print("Paid AI calls are off (no --allow-paid): only cached answers are used; "
                  "uncached work stops the AI steps.")
    ok, stats = run(conn, steps=steps, limit=a.limit, ai_limit=a.ai_limit, llm=llm,
                    digest=a.digest or a.digest_only, out_dir=a.out, max_docs=a.max_docs or None)
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
    coll = stats.get("collect") or {}
    if "collect" in steps and coll.get("errors") and not coll.get("new_documents") and not coll.get("duplicates"):
        print("Coverage gate failed: collect produced no documents.")
        return 2
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
