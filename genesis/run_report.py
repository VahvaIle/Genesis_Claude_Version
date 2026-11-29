"""Pilot run report: funnel, errors, checks, KPIs, cost/time per step, diff vs previous run,
and example projects. Works on older DBs that lack newer columns (missing -> 0/unknown).

build() -> dict, render_markdown() -> str, write() -> paths; plus the CSV helpers
append_history(), ledger_total(), append_ledger().
"""
import csv
import datetime as dt
import json
import re
from pathlib import Path


def _cols(conn, table):
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return set()


def _scalar(conn, sql, params=(), default=0):
    try:
        v = conn.execute(sql, params).fetchone()
        return default if v is None or v[0] is None else v[0]
    except Exception:
        return default


def _json(s):
    try:
        v = json.loads(s) if s else None
    except (ValueError, TypeError):
        return None
    return v if isinstance(v, dict) else None


def project_key(name):
    """Normalised project name used to compare runs."""
    return re.sub(r"[^\w]+", " ", (name or "").lower()).strip()


def _funnel(conn):
    f = {}
    f["documents"] = _scalar(conn, "SELECT COUNT(*) FROM raw_documents")
    f["read"] = _scalar(conn, "SELECT COUNT(*) FROM raw_documents WHERE read_at IS NOT NULL")
    f["chunks"] = _scalar(conn, "SELECT COUNT(*) FROM document_chunks")
    by = {"rule": 0, "keyword": 0, "llm": 0, "other": 0}
    if "filter_result" in _cols(conn, "document_chunks"):
        for (fr,) in conn.execute("SELECT filter_result FROM document_chunks WHERE filter_result IS NOT NULL"):
            d = _json(fr)
            if d and d.get("relevant") is False:
                m = d.get("method")
                by[m if m in by else "other"] += 1
    f["filtered_out_by_method"] = by
    f["filtered_out"] = sum(by.values())
    f["signals"] = _scalar(conn, "SELECT COUNT(*) FROM signals")
    f["projects"] = _scalar(conn, "SELECT COUNT(*) FROM projects")
    pc = _cols(conn, "projects")
    shown, hidden = None, {}
    if "project_class" in pc:
        shown = _scalar(conn, "SELECT COUNT(*) FROM projects WHERE project_class IN ('act_now','monitor')")
    if "engagement" in pc:
        for (e,) in conn.execute("SELECT engagement FROM projects"):
            r = (_json(e) or {}).get("hidden_reason")
            if r:
                hidden[r] = hidden.get(r, 0) + 1
    f["shown"] = shown
    f["hidden_by_reason"] = hidden
    return f


def _doc_link(conn, doc_id):
    try:
        r = conn.execute("SELECT url FROM raw_documents WHERE id=?", (doc_id,)).fetchone()
        return r[0] if r else None
    except Exception:
        return None


def _errors(conn, limit=50):
    e = {"fetch": [], "parse": [], "llm": [], "extract": []}
    if "last_error" in _cols(conn, "crawl_queue"):
        for r in conn.execute("SELECT url,last_error FROM crawl_queue WHERE status='error' LIMIT ?", (limit,)):
            e["fetch"].append({"url": r[0], "error": r[1]})
    if "read_error" in _cols(conn, "raw_documents"):
        for r in conn.execute("SELECT url,read_error FROM raw_documents WHERE read_error IS NOT NULL LIMIT ?",
                              (limit,)):
            e["parse"].append({"url": r[0], "error": r[1]})
    lc = _cols(conn, "llm_calls")
    if "ok" in lc:
        sel = ",".join(c if c in lc else "NULL" for c in ("step", "ref", "error"))
        for r in conn.execute(f"SELECT {sel} FROM llm_calls WHERE ok=0 LIMIT ?", (limit,)):
            link = None
            m = re.match(r"chunk:(\d+)", r[1] or "")
            if m:
                row = conn.execute("SELECT document_id FROM document_chunks WHERE id=?", (int(m.group(1)),)).fetchone()
                link = _doc_link(conn, row[0]) if row else None
            e["llm"].append({"step": r[0], "ref": r[1], "error": r[2], "url": link})
    if "extract_error" in _cols(conn, "document_chunks"):
        for r in conn.execute("SELECT c.id,c.extract_error,d.url FROM document_chunks c "
                              "LEFT JOIN raw_documents d ON d.id=c.document_id "
                              "WHERE c.extract_error IS NOT NULL LIMIT ?", (limit,)):
            e["extract"].append({"chunk": r[0], "error": r[1], "url": r[2]})
    e["counts"] = {
        "fetch": _scalar(conn, "SELECT COUNT(*) FROM crawl_queue WHERE status='error'") if "status" in _cols(conn, "crawl_queue") else 0,
        "parse": _scalar(conn, "SELECT COUNT(*) FROM raw_documents WHERE read_error IS NOT NULL") if "read_error" in _cols(conn, "raw_documents") else 0,
        "llm": _scalar(conn, "SELECT COUNT(*) FROM llm_calls WHERE ok=0"),
        "extract": _scalar(conn, "SELECT COUNT(*) FROM document_chunks WHERE extract_error IS NOT NULL") if "extract_error" in _cols(conn, "document_chunks") else 0,
    }
    return e


def _cost_by_step(conn):
    lc = _cols(conn, "llm_calls")
    cached = "SUM(COALESCE(cached,0))" if "cached" in lc else "0"
    listc = "SUM(COALESCE(list_cost_usd,0))" if "list_cost_usd" in lc else "0"
    out = {}
    try:
        for r in conn.execute(f"SELECT step, COUNT(*), {cached}, SUM(COALESCE(cost_usd,0)), {listc} "
                              "FROM llm_calls GROUP BY step ORDER BY step"):
            out[r[0]] = {"calls": r[1], "cached": r[2] or 0, "cost_usd": r[3] or 0.0, "list_cost_usd": r[4] or 0.0}
    except Exception:
        pass
    return out


def _examples(conn, n):
    pc = _cols(conn, "projects")
    if n <= 0 or "relevance_score" not in pc:
        return []
    cls = "project_class" in pc
    eng = "engagement" in pc
    sql = (f"SELECT id,name,{'project_class' if cls else 'NULL'},relevance_score,"
           f"{'engagement' if eng else 'NULL'},estimated_budget_eur FROM projects "
           + ("WHERE project_class IN ('act_now','monitor') " if cls else "")
           + "ORDER BY relevance_score DESC, id LIMIT ?")
    out = []
    for pid, name, c, score, e, budget in conn.execute(sql, (n,)).fetchall():
        ed = _json(e) or {}
        window = None
        best = ed.get("best") or {}
        if best.get("window_start"):
            # the opportunity the project's class and next step come from (genesis/engagement.py)
            window = {"service": best.get("service_id"), "start": best.get("window_start"),
                      "end": best.get("window_end"), "classification": best.get("classification")}
        try:
            if window:
                raise StopIteration
            w = conn.execute("SELECT service_id,window_start,window_end,classification FROM opportunities "
                             "WHERE project_id=? ORDER BY CASE classification WHEN 'act_now' THEN 0 WHEN 'monitor' THEN 1 ELSE 2 END, window_start LIMIT 1",
                             (pid,)).fetchone()
            if w:
                window = {"service": w[0], "start": w[1], "end": w[2], "classification": w[3]}
        except (Exception, StopIteration):
            pass
        url = None
        try:
            r = conn.execute("SELECT d.url FROM project_signals ps JOIN signals s ON s.id=ps.signal_id "
                             "JOIN document_chunks c ON c.id=s.chunk_id JOIN raw_documents d ON d.id=c.document_id "
                             "WHERE ps.project_id=? ORDER BY d.id LIMIT 1", (pid,)).fetchone()
            url = r[0] if r else None
        except Exception:
            pass
        out.append({"name": name, "class": c, "score": score, "window": window,
                    "next_step": ed.get("next_step"), "budget_eur": budget, "url": url})
    return out


def _project_classes(conn):
    pc = _cols(conn, "projects")
    out = {}
    if "project_class" not in pc:
        return out
    for name, c in conn.execute("SELECT name, project_class FROM projects"):
        if c:
            out[project_key(name)] = c
    return out


def _diff(prev, cur):
    if prev is None:
        return None
    return {"added": sorted(k for k in cur if k not in prev),
            "removed": sorted(k for k in prev if k not in cur),
            "reclassified": [{"key": k, "from": prev[k], "to": cur[k]}
                             for k in sorted(cur) if k in prev and prev[k] != cur[k]]}


def build(conn, *, run_meta, previous=None, kpis=None, checks=None, examples=5):
    """Assemble the report dict from the pilot DB and run metadata."""
    classes = _project_classes(conn)
    return {
        "run_meta": dict(run_meta or {}),
        "funnel": _funnel(conn),
        "errors": _errors(conn),
        "checks": dict(checks or {}),
        "kpis": dict(kpis or {}),
        "cost_by_step": _cost_by_step(conn),
        "diff": _diff(previous, classes),
        "project_classes": classes,
        "examples": _examples(conn, examples),
    }


def _fmt(v):
    return "unknown" if v is None else str(v)


def _table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        lines.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in r) + " |")
    return lines


def render_markdown(report):
    """Render the report dict as Markdown."""
    m, f, L = report["run_meta"], report["funnel"], []
    L.append(f"# Pilot report {m.get('run_id', '')}".strip())
    L.append("")
    L.append(f"Started {_fmt(m.get('started'))}, finished {_fmt(m.get('finished'))}. "
             f"Cost this run: ${float(m.get('cost_usd') or 0):.4f}; cumulative: ${float(m.get('cumulative_usd') or 0):.4f}.")
    L += ["", "## Funnel", ""]
    by = f["filtered_out_by_method"]
    rows = [("documents collected", f["documents"]), ("documents read", f["read"]), ("chunks", f["chunks"]),
            ("filtered out (rule)", by["rule"]), ("filtered out (keyword)", by["keyword"]),
            ("filtered out (llm)", by["llm"]), ("signals", f["signals"]), ("projects", f["projects"]),
            ("shown (act_now/monitor)", _fmt(f["shown"]))]
    for r, n in sorted(f["hidden_by_reason"].items()):
        rows.append((f"hidden: {r}", n))
    L += _table(["stage", "count"], rows)
    L += ["", "## Errors", ""]
    e = report["errors"]
    L += _table(["kind", "count"], [(k, e["counts"][k]) for k in ("fetch", "parse", "llm", "extract")])
    for kind in ("fetch", "parse", "llm", "extract"):
        for x in e[kind]:
            L.append(f"- {kind}: {x.get('url') or x.get('ref') or x.get('chunk')} - {str(x.get('error'))[:200]}")
    L += ["", "## Checks", ""]
    if report["checks"]:
        L += _table(["check", "result", "detail"],
                    [(k, "PASS" if v.get("pass") else "FAIL", v.get("detail", "")) for k, v in report["checks"].items()])
    else:
        L.append("No checks.")
    L += ["", "## KPIs", ""]
    if report["kpis"]:
        def res(v):
            return "n/a" if v.get("pass") is None else "PASS" if v["pass"] else "FAIL"
        L += _table(["kpi", "value", "target", "n", "result"],
                    [(k, _fmt(v.get("value")), v.get("target", ""), v.get("n", ""), res(v)) for k, v in report["kpis"].items()])
    else:
        L.append("No KPIs.")
    L += ["", "## Cost and time per step", ""]
    steps = (m.get("steps") or {})
    names = sorted(set(steps) | set(report["cost_by_step"]))
    rows = []
    for s in names:
        c = report["cost_by_step"].get(s, {})
        rows.append((s, f"{float(steps[s]):.1f}" if s in steps else "", c.get("calls", 0), c.get("cached", 0),
                     f"{c.get('cost_usd', 0):.4f}", f"{c.get('list_cost_usd', 0):.4f}"))
    L += _table(["step", "seconds", "calls", "cached", "cost_usd", "list_cost_usd"], rows)
    L += ["", "## Diff vs previous pilot", ""]
    d = report["diff"]
    if d is None:
        L.append("No previous report.")
    else:
        L.append(f"Added {len(d['added'])}, removed {len(d['removed'])}, reclassified {len(d['reclassified'])}.")
        L += [f"- added: {k}" for k in d["added"]] + [f"- removed: {k}" for k in d["removed"]]
        L += [f"- reclassified: {x['key']}: {x['from']} -> {x['to']}" for x in d["reclassified"]]
    L += ["", "## Example projects", ""]
    if report["examples"]:
        rows = []
        for x in report["examples"]:
            w = x["window"]
            rows.append((x["name"], x["class"] or "unknown", x["score"],
                         f"{w['service']} {w['start']}..{w['end']}" if w else "", x["next_step"] or "",
                         x["budget_eur"] or "", x["url"] or ""))
        L += _table(["name", "class", "score", "best window", "next step", "budget EUR", "source"], rows)
    else:
        L.append("No example projects.")
    return "\n".join(L) + "\n"


def write(report, out_dir):
    """Write report.md and report.json into out_dir; return their paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    md, js = out / "report.md", out / "report.json"
    md.write_text(render_markdown(report), encoding="utf-8")
    js.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"markdown": str(md), "json": str(js)}


HISTORY_COLS = ["run_id", "date", "documents", "chunks", "signals", "projects", "shown", "cost_usd", "checks_failed"]


def append_history(report, path="runs/history.csv"):
    """Append one summary row for this run to the history CSV."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    f, m = report["funnel"], report["run_meta"]
    row = {"run_id": m.get("run_id", ""), "date": m.get("finished") or m.get("started") or "",
           "documents": f["documents"], "chunks": f["chunks"], "signals": f["signals"],
           "projects": f["projects"], "shown": "" if f["shown"] is None else f["shown"],
           "cost_usd": m.get("cost_usd", 0),
           "checks_failed": sum(1 for v in report["checks"].values() if not v.get("pass"))}
    new = not p.exists() or p.stat().st_size == 0
    with p.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, HISTORY_COLS)
        if new:
            w.writeheader()
        w.writerow(row)


LEDGER_COLS = ["run_id", "date", "cost_usd", "cumulative_usd", "note"]


def ledger_total(path="runs/cost_ledger.csv"):
    """Cumulative spend recorded in the ledger (0.0 if missing)."""
    p = Path(path)
    if not p.exists():
        return 0.0
    total = 0.0
    with p.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                total += float(r.get("cost_usd") or 0)
            except ValueError:
                pass
    return total


def append_ledger(path, run_id, cost_usd, note=""):
    """Append a cost row; cumulative_usd is the previous total plus cost_usd."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    cum = ledger_total(p) + float(cost_usd)
    new = not p.exists() or p.stat().st_size == 0
    with p.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(LEDGER_COLS)
        w.writerow([run_id, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    f"{float(cost_usd):.6f}", f"{cum:.6f}", note])
    return cum
