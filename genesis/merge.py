"""Step 5 - Merge: link every signal to one project, so the same project mentioned in
several documents shows up once with its history (spec acceptance criterion).

How a signal finds its project (signals with merged_at IS NULL, oldest first):

1. Candidates = projects of the same organisation whose embedding has cosine
   similarity >= CANDIDATE_THRESHOLD with the signal (best TOP_K first). Projects that
   already contain a signal from the same document chunk are skipped: one chunk
   mentioning two projects means two different projects.
2. A candidate with cosine >= AUTO_MERGE_THRESHOLD *and* an identical normalised name
   is merged without an LLM call.
3. Otherwise the LLM decides (prompts/same_project.md -> {"same_project": bool}).
   The first "yes" wins.
4. No candidate / no "yes" -> a new project.

Embeddings: the spec asks for multilingual embeddings + pgvector; v1 runs on SQLite with
no embedding service, so `embed()` is a deterministic pure-Python hashed feature vector
(word tokens + character 3-5-grams, which copes reasonably with Finnish compounds and
inflection: "koulun"/"koulu"/"Kouluhanke" share most n-grams). It is pluggable: pass
`embed_fn=` to `run()` (e.g. a real embedding model) - vectors are stored as JSON in
projects.embedding and compared with `cosine()`.
"""
import hashlib
import json
import math
import re

from . import db as dbmod
from .llm import LLMError
from .signals import STAGE_RANK

DIMS = 512
# Hashed-n-gram cosine is much lower than neural-embedding cosine: unrelated Helsinki
# projects (sharing words like "school", "Helsinki", "renovation") score ~0.1-0.3, the same
# project worded differently ~0.4-0.8, near-identical records > 0.85.
CANDIDATE_THRESHOLD = 0.30
AUTO_MERGE_THRESHOLD = 0.85
TOP_K = 3
QUOTE_CHARS = 300  # per evidence quote in the embed text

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


# ---------------------------------------------------------------- helpers

def _signal_date(sig, created_at):
    """Date used to decide which signal is the most recent: latest evidence
    document_date, falling back to the signal's created_at."""
    dates = [ev.get("document_date") for ev in sig.get("evidence") or [] if ev.get("document_date")]
    return (max(dates) if dates else created_at or "")[:10] or (created_at or "")


def _load_signals(conn, where, params=()):
    rows = conn.execute(
        "SELECT s.id, s.signal_id, s.chunk_id, s.signal, s.confidence, s.earliest_date,"
        " s.prompt_version, s.created_at, s.merged_at, d.org AS doc_org, d.department AS doc_dept,"
        " d.url AS doc_url, d.published_at AS doc_published"
        " FROM signals s LEFT JOIN document_chunks c ON c.id = s.chunk_id"
        " LEFT JOIN raw_documents d ON d.id = c.document_id " + where, params).fetchall()
    out = []
    for r in rows:
        sig = json.loads(r["signal"])
        sig.setdefault("organization", None)
        if not sig.get("organization"):
            sig["organization"] = r["doc_org"]
        if not sig.get("department") and r["doc_dept"]:
            sig["department"] = r["doc_dept"]
        out.append({"row": r, "sig": sig, "date": _signal_date(sig, r["created_at"])})
    return out


def compact_project(conn, project_id):
    """Small JSON-able view of a project for the same_project prompt."""
    p = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    hist = project_history(conn, project_id)
    return {
        "name": p["name"], "organization": p["org"], "department": p["department"],
        "category": p["category"], "current_stage": p["current_stage"],
        "summary_en": p["summary_en"], "timeline": json.loads(p["timeline"] or "null"),
        "estimated_budget_eur": p["estimated_budget_eur"],
        "history": [{"date": h["date"], "stage": h["stage"], "name": h["project_name"],
                     "quote": (h["quote"] or "")[:QUOTE_CHARS]} for h in hist[-5:]],
    }


def compact_signal(sig):
    return {
        "name": sig.get("project_name"), "organization": sig.get("organization"),
        "department": sig.get("department"), "category": sig.get("category"),
        "stage": sig.get("signal_stage"), "summary_en": sig.get("summary_en"),
        "timeline": sig.get("expected_timeline"),
        "estimated_budget_eur": sig.get("estimated_budget_eur"),
        "quotes": [(ev.get("quote_original") or "")[:QUOTE_CHARS] for ev in sig.get("evidence") or []][:3],
    }


def _candidates(conn, org, vec, chunk_id):
    rows = conn.execute(
        "SELECT p.id, p.name, p.org, p.embedding FROM projects p WHERE p.embedding IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM project_signals ps JOIN signals s ON s.id = ps.signal_id"
        "                 WHERE ps.project_id = p.id AND s.chunk_id = ?)", (chunk_id,)).fetchall()
    org_n = normalise_org(org)
    scored = []
    for r in rows:
        if normalise_org(r["org"]) != org_n:
            continue
        sim = cosine(vec, json.loads(r["embedding"]))
        if sim >= CANDIDATE_THRESHOLD:
            scored.append((sim, r["id"], r["name"]))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return scored[:TOP_K]


def refresh_project(conn, project_id, embed_fn=embed):
    """Recompute a project's fields from all its linked signals (update rule):
    stage = highest STAGE_RANK; earliest_date = min non-null; timeline/summary/department/
    contact_hint/estimated_budget_eur from the most recent signal, never overwritten by null;
    services_needed = union; embedding recomputed; updated_at = now."""
    sigs = _load_signals(conn, "JOIN project_signals ps ON ps.signal_id = s.id WHERE ps.project_id = ?",
                         (project_id,))
    if not sigs:
        return
    sigs.sort(key=lambda x: (x["date"], x["row"]["created_at"], x["row"]["id"]))
    stage = max((x["sig"]["signal_stage"] for x in sigs if x["sig"].get("signal_stage") in STAGE_RANK),
                key=STAGE_RANK.get, default=None)
    dates = [x["row"]["earliest_date"] or x["sig"].get("earliest_date") for x in sigs]
    dates = [d for d in dates if d]
    latest = {}
    for x in sigs:  # oldest -> newest, newer non-null values win
        s = x["sig"]
        for key, val in (("timeline", s.get("expected_timeline") if any((s.get("expected_timeline") or {}).values()) else None),
                         ("summary_en", s.get("summary_en")), ("department", s.get("department")),
                         ("contact_hint", s.get("contact_hint")),
                         ("estimated_budget_eur", s.get("estimated_budget_eur"))):
            if val is not None:
                latest[key] = val
        if s.get("category") and (s["category"] != "other" or "category" not in latest):
            latest["category"] = s["category"]
    services = list(dict.fromkeys(sv for x in sigs for sv in x["sig"].get("services_needed") or []))
    p = conn.execute("SELECT name, org FROM projects WHERE id=?", (project_id,)).fetchone()
    text = "\n".join(embed_text(x["sig"]) for x in sigs[-5:])
    conn.execute(
        "UPDATE projects SET department=?, category=?, current_stage=?, earliest_date=?, timeline=?,"
        " summary_en=?, services_needed=?, estimated_budget_eur=?, contact_hint=?, embedding=?, updated_at=?"
        " WHERE id=?",
        (latest.get("department"), latest.get("category"), stage, min(dates) if dates else None,
         json.dumps(latest.get("timeline"), ensure_ascii=False) if latest.get("timeline") else None,
         latest.get("summary_en"), json.dumps(services, ensure_ascii=False),
         latest.get("estimated_budget_eur"), latest.get("contact_hint"),
         json.dumps(embed_fn(f"{p['name']}\n{p['org']}\n{text}")), dbmod.now(), project_id))


def _create_project(conn, sig, ts):
    cur = conn.execute(
        "INSERT INTO projects(name, org, category, created_at, updated_at) VALUES (?,?,?,?,?)",
        (sig["project_name"], sig.get("organization") or "unknown", sig.get("category"), ts, ts))
    return cur.lastrowid


# ---------------------------------------------------------------- step entry point

def run(conn, llm, limit=None, embed_fn=embed):
    stats = {"signals": 0, "merged": 0, "auto_merged": 0, "created": 0, "llm_calls": 0,
             "llm_errors": 0}
    sql = "WHERE s.merged_at IS NULL ORDER BY s.created_at, s.id"
    params = ()
    if limit:
        sql += " LIMIT ?"
        params = (int(limit),)
    for item in _load_signals(conn, sql, params):
        r, sig = item["row"], item["sig"]
        stats["signals"] += 1
        vec = embed_fn(embed_text(sig))
        target = None
        try:
            for sim, pid, pname in _candidates(conn, sig.get("organization"), vec, r["chunk_id"]):
                if sim >= AUTO_MERGE_THRESHOLD and normalise_name(pname) == normalise_name(sig["project_name"]):
                    target = pid
                    stats["auto_merged"] += 1
                    break
                stats["llm_calls"] += 1
                ans = llm.call_json("merge", "same_project", ref=f"signal:{r['id']}",
                                    project_a=compact_project(conn, pid), project_b=compact_signal(sig))
                if ans.get("same_project") is True:
                    target = pid
                    break
        except LLMError as e:
            if e.fatal:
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
    stage, date, first quote/url and the full evidence list - for digest and dashboard."""
    out = []
    for x in _load_signals(conn, "JOIN project_signals ps ON ps.signal_id = s.id WHERE ps.project_id = ?",
                           (project_id,)):
        s, r = x["sig"], x["row"]
        ev = s.get("evidence") or []
        first = ev[0] if ev else {}
        out.append({
            "signal_id": r["signal_id"], "id": r["id"], "date": x["date"],
            "stage": s.get("signal_stage"), "stage_label": stage_label(s.get("signal_stage")),
            "project_name": s.get("project_name"), "summary_en": s.get("summary_en"),
            "quote": first.get("quote_original"), "quote_en": first.get("quote_en"),
            "url": first.get("source_url") or r["doc_url"],
            "document_type": first.get("document_type"), "confidence": s.get("confidence"),
            "prompt_version": r["prompt_version"], "evidence": ev,
            "created_at": r["created_at"],
        })
    out.sort(key=lambda h: (h["date"] or "", h["created_at"] or "", h["id"]))
    return out


def stage_label(stage):
    """'need_identified' -> 'Need identified'."""
    return stage.replace("_", " ").capitalize() if stage else ""

