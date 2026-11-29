"""Step 5 - Merge: link every signal to one project, so the same project mentioned in
several documents shows up once with its history (spec acceptance criterion).

Signals with merged_at IS NULL are processed in DOCUMENT-DATE order (oldest first),
and every project field is recomputed from all its signals sorted by document date,
so processing order never changes the result (an older document processed later
cannot regress the stage or overwrite newer values).

How a signal finds its project:

0. CASE ID FIRST (no LLM): if the signal has a case_id (diaarinumero) that is already
   linked to projects (projects.case_ids), and excluding projects that already contain
   a signal from the same chunk (one chunk naming two projects = two projects):
   - a case project whose name is similar (max name cosine over the project's and its
     signals' names >= CASE_NAME_THRESHOLD) -> join it, no LLM call;
   - the case has exactly ONE project -> join it, no LLM call, unless the names are
     clearly different (cosine < CASE_SINGLE_MIN_SIM, e.g. a later decision in the
     case about a second school) -> fall through;
   - otherwise (one case can contain several projects, e.g. an investment programme
     or a decision covering two schools) the LLM decides among that case's projects
     (best TOP_K by name similarity).
1. Cross-case candidates = projects of the same organisation whose embedding has
   cosine >= CANDIDATE_THRESHOLD with the signal (best TOP_K first, same-chunk and
   already-checked projects skipped).
2. A candidate with cosine >= AUTO_MERGE_THRESHOLD *and* an identical normalised name
   is merged without an LLM call.
3. Otherwise the LLM decides (prompts/same_project.md -> {"same_project": bool}).
   The first "yes" wins.
4. No candidate / no "yes" -> a new project.

Project field rules (refresh_project), signals sorted by document date (oldest first):
- current_stage = highest STAGE_RANK seen (stages only move forward).
- lifecycle = lifecycle of the latest-dated signal that states one; completed /
  cancelled are sticky against signals of the SAME date (only a strictly later
  document can reopen a project). Signals without a lifecycle (older prompt versions)
  never override. No lifecycle at all -> tendered if stage tender_open else pre_tender.
- timeline: per field (planning_start / procurement / completion) the latest non-null
  value, with its basis in timeline_basis (stated / estimated; unknown -> estimated).
- estimated_budget_eur + budget_confidence: latest non-null budget and its confidence.
- summary_en / department / contact_hint: latest non-null; category: latest non-"other".
- services_needed, case_ids, stakeholders: union (dedup; stakeholders by role + name).
- first_seen_date / last_event_date: min / max document date of the evidence; the
  portal case history of those documents (entries up to today) can extend
  last_event_date.
- procurement_estimate / procurement_basis: genesis.timeline.estimate_procurement.

Embeddings: the spec asks for multilingual embeddings + pgvector; v1 runs on SQLite with
no embedding service, so `embed()` is a deterministic pure-Python hashed feature vector
(word tokens + character 3-5-grams, which copes reasonably with Finnish compounds and
inflection: "koulun"/"koulu"/"Kouluhanke" share most n-grams). It is pluggable: pass
`embed_fn=` to `run()` (e.g. a real embedding model) - vectors are stored as JSON in
projects.embedding and compared with `cosine()`.

Merge decisions depend on the projects created by earlier signals, so this step stays
sequential (it makes few LLM calls: case-ID joins are free).
"""
import datetime as dt
import hashlib
import json
import math
import re

from . import db as dbmod
from . import timeline as tl
from .llm import LLMError
from .signals import STAGE_RANK, TIMELINE_KEYS

DIMS = 512
# Hashed-n-gram cosine is much lower than neural-embedding cosine: unrelated Helsinki
# projects (sharing words like "school", "Helsinki", "renovation") score ~0.1-0.3, the same
# project worded differently ~0.4-0.8, near-identical records > 0.85.
CANDIDATE_THRESHOLD = 0.30
AUTO_MERGE_THRESHOLD = 0.85
CASE_NAME_THRESHOLD = 0.50     # same case + similar name -> join without LLM
CASE_SINGLE_MIN_SIM = 0.15     # same case, only project, but names this different -> ask
TOP_K = 3
QUOTE_CHARS = 300  # per evidence quote in the embed text
TERMINAL_LIFECYCLES = {"completed", "cancelled"}
MAX_STAKEHOLDERS = 20

_WORD = re.compile(r"[^\W_]+", re.UNICODE)


# ---------------------------------------------------------------- embeddings

def _bucket(feature):
    h = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    n = int.from_bytes(h, "little")
    return n % DIMS, (1.0 if (n >> 63) & 1 else -1.0)


def embed(text):
    """Hashed bag of word tokens (weight 2) and char 3-5-grams of each word (weight 1),
    L2-normalised, DIMS floats. Deterministic across processes (no Python hash())."""
    vec = [0.0] * DIMS
    for word in _WORD.findall((text or "").lower()):
        feats = [("w:" + word, 2.0)]
        padded = f"<{word}>"
        for n in (3, 4, 5):
            feats += [("c:" + padded[i:i + n], 1.0) for i in range(len(padded) - n + 1)]
        for f, w in feats:
            i, sign = _bucket(f)
            vec[i] += sign * w
    norm = math.sqrt(sum(v * v for v in vec))
    return [round(v / norm, 6) for v in vec] if norm else vec


def cosine(a, b):
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def embed_text(signal):
    parts = [signal.get(k) for k in ("project_name", "organization", "department", "category",
                                     "summary_en")]
    parts += [(ev.get("quote_original") or "")[:QUOTE_CHARS] for ev in signal.get("evidence") or []]
    return "\n".join(p for p in parts if p)


def normalise_name(name):
    return " ".join(_WORD.findall((name or "").lower()))


def normalise_org(org):
    return normalise_name(org)


def name_similarity(a, b, embed_fn=embed):
    return cosine(embed_fn(normalise_name(a)), embed_fn(normalise_name(b)))


# ---------------------------------------------------------------- helpers

def _json(v, default):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default if v is None else v


def _signal_date(sig, created_at):
    """Date used to decide which signal is the most recent: latest evidence
    document_date, falling back to the signal's created_at."""
    dates = [ev.get("document_date") for ev in sig.get("evidence") or [] if ev.get("document_date")]
    return (max(dates) if dates else created_at or "")[:10] or (created_at or "")


_SIGNAL_SQL = (
    "SELECT s.id, s.signal_id, s.chunk_id, s.signal, s.confidence, s.earliest_date,"
    " s.prompt_version, s.created_at, s.merged_at, s.case_id AS case_id_col, s.lifecycle AS lifecycle_col,"
    " d.id AS doc_id, d.org AS doc_org, d.department AS doc_dept, d.url AS doc_url,"
    " d.published_at AS doc_published, d.meeting_date AS doc_meeting, d.body AS doc_body,"
    " d.case_history AS doc_case_history"
    " FROM signals s LEFT JOIN document_chunks c ON c.id = s.chunk_id"
    " LEFT JOIN raw_documents d ON d.id = c.document_id ")
_DOC_DATE_ORDER = ("COALESCE(substr(d.meeting_date, 1, 10), substr(d.published_at, 1, 10),"
                   " substr(s.created_at, 1, 10))")


def _load_signals(conn, where, params=()):
    out = []
    for r in conn.execute(_SIGNAL_SQL + where, params).fetchall():
        sig = json.loads(r["signal"])
        sig.setdefault("organization", None)
        if not sig.get("organization"):
            sig["organization"] = r["doc_org"]
        if not sig.get("department") and r["doc_dept"]:
            sig["department"] = r["doc_dept"]
        sig["case_id"] = r["case_id_col"] or sig.get("case_id")
        sig["lifecycle"] = r["lifecycle_col"] or sig.get("lifecycle")
        out.append({"row": r, "sig": sig, "date": _signal_date(sig, r["created_at"])})
    return out


def _project_signals(conn, project_id):
    sigs = _load_signals(conn, "JOIN project_signals ps ON ps.signal_id = s.id WHERE ps.project_id = ?",
                         (project_id,))
    sigs.sort(key=lambda x: (x["date"], x["row"]["created_at"], x["row"]["id"]))
    return sigs


def compact_project(conn, project_id):
    """Small JSON-able view of a project for the same_project prompt."""
    p = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    hist = project_history(conn, project_id)
    return {
        "name": p["name"], "organization": p["org"], "department": p["department"],
        "category": p["category"], "current_stage": p["current_stage"], "lifecycle": p["lifecycle"],
        "case_ids": _json(p["case_ids"], []),
        "summary_en": p["summary_en"], "timeline": _json(p["timeline"], None),
        "estimated_budget_eur": p["estimated_budget_eur"],
        "stakeholders": _json(p["stakeholders"], [])[:6],
        "history": [{"date": h["date"], "stage": h["stage"], "name": h["project_name"],
                     "quote": (h["quote"] or "")[:QUOTE_CHARS]} for h in hist[-5:]],
    }


def compact_signal(sig):
    return {
        "name": sig.get("project_name"), "organization": sig.get("organization"),
        "department": sig.get("department"), "category": sig.get("category"),
        "stage": sig.get("signal_stage"), "lifecycle": sig.get("lifecycle"),
        "case_id": sig.get("case_id"), "summary_en": sig.get("summary_en"),
        "timeline": sig.get("expected_timeline"),
        "estimated_budget_eur": sig.get("estimated_budget_eur"),
        "stakeholders": (sig.get("stakeholders") or [])[:6],
        "quotes": [(ev.get("quote_original") or "")[:QUOTE_CHARS] for ev in sig.get("evidence") or []][:3],
    }


_NOT_SAME_CHUNK = ("NOT EXISTS (SELECT 1 FROM project_signals ps JOIN signals s ON s.id = ps.signal_id"
                   " WHERE ps.project_id = p.id AND s.chunk_id = ?)")


def _candidates(conn, org, vec, chunk_id, skip=()):
    rows = conn.execute(
        "SELECT p.id, p.name, p.org, p.embedding FROM projects p WHERE p.embedding IS NOT NULL"
        " AND " + _NOT_SAME_CHUNK, (chunk_id,)).fetchall()
    org_n = normalise_org(org)
    scored = []
    for r in rows:
        if r["id"] in skip or normalise_org(r["org"]) != org_n:
            continue
        sim = cosine(vec, json.loads(r["embedding"]))
        if sim >= CANDIDATE_THRESHOLD:
            scored.append((sim, r["id"], r["name"]))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return scored[:TOP_K]


def _project_names(conn, project_id):
    p = conn.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
    names = [p["name"]] if p else []
    for r in conn.execute("SELECT s.signal FROM signals s JOIN project_signals ps ON ps.signal_id = s.id"
                          " WHERE ps.project_id = ?", (project_id,)):
        n = json.loads(r["signal"]).get("project_name")
        if n and n not in names:
            names.append(n)
    return names


def case_projects(conn, case_id, chunk_id, name, embed_fn=embed):
    """(n_projects_in_case, [(name_sim, project_id)] for projects not containing this chunk)."""
    rows = conn.execute(
        "SELECT p.id, " + _NOT_SAME_CHUNK + " AS avail FROM projects p"
        " WHERE EXISTS (SELECT 1 FROM json_each(COALESCE(p.case_ids, '[]')) j WHERE j.value = ?)"
        " ORDER BY p.id", (chunk_id, case_id)).fetchall()
    target = embed_fn(normalise_name(name))
    scored = []
    for r in rows:
        if not r["avail"]:
            continue
        sim = max((cosine(target, embed_fn(normalise_name(n))) for n in _project_names(conn, r["id"])),
                  default=0.0)
        scored.append((sim, r["id"]))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return len(rows), scored


def _today_iso():
    return dt.date.today().isoformat()


def _case_history_dates(sigs, today):
    out = []
    seen_docs = set()
    for x in sigs:
        r = x["row"]
        if r["doc_id"] in seen_docs:
            continue
        seen_docs.add(r["doc_id"])
        for h in _json(r["doc_case_history"], []) or []:
            d = (h.get("date") or "")[:10] if isinstance(h, dict) else ""
            if len(d) == 10 and d <= today:
                out.append(d)
    return out


def merge_lifecycle(sigs):
    """sigs sorted oldest -> newest (by document date). See module docstring."""
    current, current_date = None, None
    for x in sigs:
        lc = x["sig"].get("lifecycle")
        if not lc:
            continue
        if current in TERMINAL_LIFECYCLES and x["date"] == current_date and lc not in TERMINAL_LIFECYCLES:
            continue  # sticky against same-date signals
        current, current_date = lc, x["date"]
    return current


def merge_stakeholders(sigs):
    out, seen = [], set()
    for x in sigs:
        for s in x["sig"].get("stakeholders") or []:
            if not isinstance(s, dict) or not s.get("name"):
                continue
            key = (s.get("role"), normalise_name(s["name"]))
            if key in seen:
                continue
            seen.add(key)
            out.append({"role": s.get("role") or "other", "name": s["name"]})
    return out[:MAX_STAKEHOLDERS]


def refresh_project(conn, project_id, embed_fn=embed, today=None):
    """Recompute a project's fields from all its linked signals (rules: module docstring)."""
    sigs = _project_signals(conn, project_id)
    if not sigs:
        return
    today = today or _today_iso()
    stage = max((x["sig"]["signal_stage"] for x in sigs if x["sig"].get("signal_stage") in STAGE_RANK),
                key=STAGE_RANK.get, default=None)
    dates = [x["row"]["earliest_date"] or x["sig"].get("earliest_date") for x in sigs]
    dates = [d for d in dates if d]
    latest = {}
    timeline = {k: None for k in TIMELINE_KEYS}
    basis = {k: None for k in TIMELINE_KEYS}
    for x in sigs:  # oldest -> newest, newer non-null values win
        s = x["sig"]
        t = s.get("expected_timeline") or {}
        b = s.get("timeline_basis") or {}
        for k in TIMELINE_KEYS:
            if t.get(k):
                timeline[k] = t[k]
                basis[k] = b.get(k) if b.get(k) in ("stated", "estimated") else "estimated"
        for key, val in (("summary_en", s.get("summary_en")), ("department", s.get("department")),
                         ("contact_hint", s.get("contact_hint"))):
            if val is not None:
                latest[key] = val
        if s.get("estimated_budget_eur") is not None:
            latest["budget"] = s["estimated_budget_eur"]
            latest["budget_confidence"] = s.get("budget_confidence") or "stated"
        if s.get("category") and (s["category"] != "other" or "category" not in latest):
            latest["category"] = s["category"]
        if s.get("project_type"):
            latest["project_type"] = s["project_type"]
    has_timeline = any(timeline.values())
    lifecycle = merge_lifecycle(sigs) or ("tendered" if stage == "tender_open" else "pre_tender")
    services = list(dict.fromkeys(sv for x in sigs for sv in x["sig"].get("services_needed") or []))
    case_ids = list(dict.fromkeys(x["sig"]["case_id"] for x in sigs if x["sig"].get("case_id")))
    doc_dates = [x["date"] for x in sigs if x["date"]]
    event_dates = [d for d in doc_dates if d <= today] + _case_history_dates(sigs, today)
    first_seen = min(doc_dates) if doc_dates else None
    last_event = max(event_dates) if event_dates else (max(doc_dates) if doc_dates else None)
    proc, proc_basis = tl.estimate_procurement(timeline, basis, stage, lifecycle, last_event)
    p = conn.execute("SELECT name, org FROM projects WHERE id=?", (project_id,)).fetchone()
    text = "\n".join(embed_text(x["sig"]) for x in sigs[-5:])
    conn.execute(
        "UPDATE projects SET department=?, category=?, current_stage=?, earliest_date=?, timeline=?,"
        " timeline_basis=?, summary_en=?, services_needed=?, estimated_budget_eur=?, budget_confidence=?,"
        " contact_hint=?, embedding=?, case_ids=?, lifecycle=?, stakeholders=?, first_seen_date=?,"
        " last_event_date=?, procurement_estimate=?, procurement_basis=?, updated_at=? WHERE id=?",
        (latest.get("department"), latest.get("category"), stage, min(dates) if dates else None,
         json.dumps(timeline, ensure_ascii=False) if has_timeline else None,
         json.dumps(basis) if has_timeline else None,
         latest.get("summary_en"), json.dumps(services, ensure_ascii=False),
         latest.get("budget"), latest.get("budget_confidence", "not_stated"), latest.get("contact_hint"),
         json.dumps(embed_fn(f"{p['name']}\n{p['org']}\n{text}")),
         json.dumps(case_ids, ensure_ascii=False), lifecycle,
         json.dumps(merge_stakeholders(sigs), ensure_ascii=False), first_seen, last_event,
         proc, proc_basis, dbmod.now(), project_id))
    if latest.get("project_type"):
        conn.execute("UPDATE projects SET project_type=? WHERE id=?", (latest["project_type"], project_id))


def _create_project(conn, sig, ts):
    cur = conn.execute(
        "INSERT INTO projects(name, org, category, case_ids, created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (sig["project_name"], sig.get("organization") or "unknown", sig.get("category"),
         json.dumps([sig["case_id"]] if sig.get("case_id") else []), ts, ts))
    return cur.lastrowid


def _ask(conn, llm, stats, r, sig, pid):
    stats["llm_calls"] += 1
    ans = llm.call_json("merge", "same_project", ref=f"signal:{r['id']}",
                        project_a=compact_project(conn, pid), project_b=compact_signal(sig))
    return ans.get("same_project") is True


def find_project(conn, llm, item, stats, embed_fn=embed):
    """Project id the signal belongs to, or None (-> new project). Raises LLMError."""
    r, sig = item["row"], item["sig"]
    checked = set()
    if sig.get("case_id"):
        n_case, scored = case_projects(conn, sig["case_id"], r["chunk_id"], sig["project_name"], embed_fn)
        if scored:
            best_sim, best_id = scored[0]
            if best_sim >= CASE_NAME_THRESHOLD or (n_case == 1 and best_sim >= CASE_SINGLE_MIN_SIM):
                stats["case_joined"] += 1
                return best_id
            for _, pid in scored[:TOP_K]:
                checked.add(pid)
                if _ask(conn, llm, stats, r, sig, pid):
                    stats["case_llm_joined"] += 1
                    return pid
    vec = embed_fn(embed_text(sig))
    for sim, pid, pname in _candidates(conn, sig.get("organization"), vec, r["chunk_id"], checked):
        if sim >= AUTO_MERGE_THRESHOLD and normalise_name(pname) == normalise_name(sig["project_name"]):
            stats["auto_merged"] += 1
            return pid
        if _ask(conn, llm, stats, r, sig, pid):
            return pid
    return None


# ---------------------------------------------------------------- step entry point

def run(conn, llm, limit=None, embed_fn=embed):
    stats = {"signals": 0, "merged": 0, "case_joined": 0, "case_llm_joined": 0, "auto_merged": 0,
             "created": 0, "llm_calls": 0, "llm_errors": 0}
    sql = f"WHERE s.merged_at IS NULL ORDER BY {_DOC_DATE_ORDER}, s.created_at, s.id"
    params = ()
    if limit:
        sql += " LIMIT ?"
        params = (int(limit),)
    for item in _load_signals(conn, sql, params):
        r, sig = item["row"], item["sig"]
        stats["signals"] += 1
        try:
            target = find_project(conn, llm, item, stats, embed_fn)
        except LLMError as e:
            if e.fatal:
                conn.commit()
                raise
            stats["llm_errors"] += 1
            conn.commit()
            continue  # left unmerged, retried next run
        ts = dbmod.now()
        if target is None:
            target = _create_project(conn, sig, ts)
            stats["created"] += 1
        else:
            stats["merged"] += 1
        conn.execute("INSERT OR IGNORE INTO project_signals(project_id, signal_id) VALUES (?,?)",
                     (target, r["id"]))
        refresh_project(conn, target, embed_fn)
        conn.execute("UPDATE signals SET merged_at=? WHERE id=?", (ts, r["id"]))
        conn.commit()
    return stats


# ---------------------------------------------------------------- history

def project_history(conn, project_id):
    """Signals of a project ordered by date (oldest first): one dict per signal with
    stage, lifecycle, date, first quote/url and the full evidence list - for digest and dashboard."""
    out = []
    for x in _project_signals(conn, project_id):
        s, r = x["sig"], x["row"]
        ev = s.get("evidence") or []
        first = ev[0] if ev else {}
        out.append({
            "signal_id": r["signal_id"], "id": r["id"], "date": x["date"],
            "stage": s.get("signal_stage"), "stage_label": stage_label(s.get("signal_stage")),
            "lifecycle": s.get("lifecycle"), "case_id": s.get("case_id"), "body": r["doc_body"],
            "project_name": s.get("project_name"), "summary_en": s.get("summary_en"),
            "quote": first.get("quote_original"), "quote_en": first.get("quote_en"),
            "url": first.get("source_url") or r["doc_url"],
            "document_type": first.get("document_type"), "confidence": s.get("confidence"),
            "prompt_version": r["prompt_version"], "evidence": ev,
            "created_at": r["created_at"],
        })
    out.sort(key=lambda h: (h["date"] or "", h["created_at"] or "", h["id"]))
    return out


def decision_timeline(conn, project_id, history=None):
    """Chronological decision timeline: our signals (with stage/lifecycle, quote, link)
    merged with the portal's case history (all raw_documents of the project's case IDs),
    each entry with a link. Portal entries that coincide with a signal (same date and
    body, or same URL) are folded into the signal entry."""
    history = project_history(conn, project_id) if history is None else history
    p = conn.execute("SELECT case_ids FROM projects WHERE id=?", (project_id,)).fetchone()
    case_ids = _json(p["case_ids"], []) if p else []
    entries = []
    for h in history:
        entries.append({"date": h["date"], "source": "document", "body": h["body"],
                        "label": h["stage_label"] + (f" ({h['lifecycle'].replace('_', ' ')})"
                                                     if h.get("lifecycle") else ""),
                        "summary": h["summary_en"], "quote": h["quote"], "url": h["url"],
                        "case_id": h["case_id"]})
    seen = {((e["date"] or "")[:10], normalise_name(e["body"])) for e in entries}
    seen_urls = {e["url"] for e in entries if e["url"]}
    portal = {}
    for cid in case_ids:
        for r in conn.execute("SELECT url, body, meeting_date, case_history FROM raw_documents"
                              " WHERE case_id = ?", (cid,)):
            items = [h for h in _json(r["case_history"], []) or [] if isinstance(h, dict)]
            if r["meeting_date"]:
                items.append({"date": r["meeting_date"], "body": r["body"], "url": r["url"]})
            for h in items:
                date = (h.get("date") or "")[:10]
                key = (date, normalise_name(h.get("body")))
                if not date or key in seen or h.get("url") in seen_urls or key in portal:
                    continue
                portal[key] = {"date": date, "source": "portal", "body": h.get("body"),
                               "label": h.get("meeting") or "Decision / handling", "summary": None,
                               "quote": None, "url": h.get("url"), "case_id": cid}
    entries += list(portal.values())
    entries.sort(key=lambda e: ((e["date"] or "")[:10], 0 if e["source"] == "portal" else 1))
    return entries


def stage_label(stage):
    """'need_identified' -> 'Need identified'."""
    return stage.replace("_", " ").capitalize() if stage else ""
