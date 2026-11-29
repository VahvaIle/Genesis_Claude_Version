"""Step 6b - Weekly digest for sales (spec: "Sales receives a weekly digest sorted by score").

Sections:
- "Active pre-tender opportunities" (lifecycle pre_tender / postponed): projects created
  or updated since `since` (default: 7 days ago), status != dismissed, score >= min_score,
  sorted by score desc. If fewer than MIN_CHANGED changed, the section is padded with the
  highest-scoring other open active projects (status new/sent/in_progress) so a quiet week
  still gives sales something to work on (marked "top open", not "updated").
  When genesis/engagement.py has written `opportunities` rows, the active projects are
  GROUPED by their best opportunity classification - Act now -> Monitor -> Late
  opportunity -> Too late -> Not yet assessed - and sorted by score within each group;
  with no opportunity rows at all the section is one table sorted by score.
  Table: Score | Project | Org | Stage | When | Budget | Milestone | Action
  (When = window of the best opportunity, else the year of the earliest date; Milestone =
  that opportunity's milestone and date with its basis, else the procurement estimate; Budget and
  dates carry their basis: "confirmed" / "est. by source" / "est. by Genesis"), then
  per-project details: description, opportunity rows (service, milestone, date + basis,
  window, classification, confidence, reasoning), sales note, stakeholders, facts vs
  estimates, decision timeline (our documents merged with the portal case history,
  chronological, each with a link) and all source links.
- "Already tendered / in implementation / completed / cancelled": changed projects with a
  closed lifecycle, one compact table row each (Project | Org | Status | Last event | Source).

All text from documents is untrusted: HTML output escapes everything and only links
http(s) URLs; Markdown output escapes table pipes and only prints http(s) URLs.

CLI:  python -m genesis.digest [--db PATH] [--days 7] [--min-score 0] [--email-to a@b]
                               [--slack] [--mark-sent]
"""
import argparse
import datetime as dt
import html
import json
import os
import smtplib
import sys
import urllib.request
from email.message import EmailMessage
from pathlib import Path

from . import db as dbmod
from . import timeline as tl
from .feedback import CLASSIFICATION_LABELS, CLASSIFICATIONS, opportunities_available, project_view
from .signals import ACTIVE_LIFECYCLES

COLUMNS = ["Score", "Project", "Org", "Stage", "When", "Budget", "Milestone", "Action"]
CLOSED_COLUMNS = ["Project", "Org", "Status", "Last event", "Source"]
MIN_CHANGED = 5
PAD_TO = 5
QUOTE_CHARS = 300
SECTIONS = [("active", "Active pre-tender opportunities"),
            ("closed", "Already tendered / in implementation / completed / cancelled")]
# Only actionable projects are shown (owner's MVP prompt): Act now, then Monitor.
GROUPS = ["act_now", "monitor", "unassessed"]
GROUP_LABELS = {"act_now": "Act now", "monitor": "Monitor", "unassessed": "Not yet assessed"}
OPP_COLUMNS = ["Service", "Milestone", "Date", "Window", "Classification", "Confidence", "Reasoning"]


def _since_default():
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).isoformat(timespec="seconds")


def _row(conn, p, section, changed):
    v = project_view(conn, p, detail=section == "active")
    return {
        "id": v["id"], "section": section, "changed": changed, "score": v["relevance_score"],
        "project": v["name"], "org": v["org"], "department": v["department"],
        "stage": v["stage_label"], "stage_key": v["current_stage"],
        "lifecycle": v["lifecycle"], "lifecycle_label": v["lifecycle_label"],
        "when": v["when"], "budget": v["budget_text"], "procurement": v["procurement_text"],
        # the window in "When" belongs to the best opportunity, so show that opportunity's milestone
        "milestone": (f'{v["opportunities"][0]["milestone_label"]}: {v["opportunities"][0]["date_text"] or "-"}'
                      if v["opportunities"] else v["procurement_text"]),
        "implementation": v["implementation_text"], "action": v["action"] or "-",
        "note": v["note"], "status": v["status"], "category": v["category"],
        "summary": v["summary_en"], "opportunities": v["opportunities"],
        "group": v["best_classification"] or "unassessed",
        "stakeholders": v["stakeholder_lines"], "last_event": v["last_event_date"] or "-",
        "history": v.get("history") or [], "timeline": v.get("decision_timeline") or [],
        "facts": v.get("facts") or {"facts": [], "estimates": []}, "sources": v.get("sources") or [],
        "source": _first_url(conn, v["id"]),
    }


def _first_url(conn, project_id):
    r = conn.execute(
        "SELECT d.url FROM project_signals ps JOIN signals s ON s.id = ps.signal_id"
        " JOIN document_chunks c ON c.id = s.chunk_id JOIN raw_documents d ON d.id = c.document_id"
        " WHERE ps.project_id = ? ORDER BY COALESCE(d.meeting_date, d.published_at) DESC, s.id DESC LIMIT 1",
        (project_id,)).fetchone()
    return r["url"] if r else None


def build(conn, since=None, min_score=0, limit=50):
    since = since or _since_default()
    order = " ORDER BY COALESCE(relevance_score, -1) DESC, updated_at DESC, id"
    act = sorted(ACTIVE_LIFECYCLES)
    act_sql = f"COALESCE(lifecycle, 'pre_tender') IN ({','.join('?' * len(act))})"
    base = ("SELECT * FROM projects WHERE status != 'dismissed' AND COALESCE(relevance_score, 0) >= ?"
            " AND (created_at >= ? OR updated_at >= ?)")
    changed = conn.execute(base + f" AND {act_sql}" + order + " LIMIT ?",
                           (min_score, since, since, *act, limit)).fetchall()
    rows = [_row(conn, p, "active", True) for p in changed]
    if len(rows) < MIN_CHANGED:
        seen = [r["id"] for r in rows] or [-1]
        extra = conn.execute(
            "SELECT * FROM projects WHERE status IN ('new','sent','in_progress')"
            f" AND COALESCE(relevance_score, 0) >= ? AND {act_sql}"
            f" AND id NOT IN ({','.join('?' * len(seen))})" + order + " LIMIT ?",
            (min_score, *act, *seen, PAD_TO)).fetchall()
        rows += [_row(conn, p, "active", False) for p in extra]
    grouped = opportunities_available(conn)
    if grouped:
        # hidden projects (expired, too late, tendered, not a project ...) never reach sales
        rows = [r for r in rows if r["group"] in ("act_now", "monitor")]
    if not grouped:
        for r in rows:
            r["group"] = None
    rows.sort(key=lambda r: (GROUPS.index(r["group"]) if r["group"] else 0,
                             -(r["score"] if r["score"] is not None else -1), not r["changed"], r["id"]))
    closed = conn.execute(base + f" AND NOT {act_sql}" + order + " LIMIT ?",
                          (min_score, since, since, *act, limit)).fetchall()
    rows += [_row(conn, p, "closed", True) for p in closed]
    title = f"Genesis AI - weekly project signals ({dt.date.today().isoformat()})"
    return {"title": title, "since": since, "rows": rows,
            "markdown": _markdown(title, since, rows), "html": _html(title, since, rows)}


# ---------------------------------------------------------------- rendering

def _md(text):
    """One-line Markdown-safe text: pipes escaped, '<'/'>' as entities (no raw HTML)."""
    out = " ".join(str(text if text is not None else "-").split())
    return out.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|")


def _score(v):
    return "-" if v is None else str(v)


def _quote(q):
    q = " ".join((q or "").split())
    return q if len(q) <= QUOTE_CHARS else q[:QUOTE_CHARS - 1] + "…"


def _safe_url(url):
    return url if isinstance(url, str) and url.lower().startswith(("http://", "https://")) else None


def _active_cells(r):
    return [_score(r["score"]), r["project"], r["org"], r["stage"], r["when"], r["budget"],
            r["milestone"], r["action"]]


def _closed_cells(r):
    return [r["project"], r["org"], r["lifecycle_label"], r["last_event"], _safe_url(r["source"]) or "-"]


def _opp_cells(o):
    return [o["service"], o["milestone_label"], o["date_text"], o["window"], o["classification_label"],
            o["confidence_text"], o.get("reasoning") or "-"]


def _active_groups(sec):
    """[(heading or None, rows)] - one unlabeled group when opportunities are not computed."""
    if not any(r.get("group") for r in sec):
        return [(None, sec)]
    return [(GROUP_LABELS[g], [r for r in sec if r["group"] == g]) for g in GROUPS
            if any(r["group"] == g for r in sec)]


def _md_details(r):
    out = [f"#### {_md(r['project'])} ({_score(r['score'])})", "",
           f"{_md(r['org'])} - {_md(r['department'])} - {_md(r['stage'])} - "
           f"{_md(r['lifecycle_label'])} - {'updated this week' if r['changed'] else 'top open'}", ""]
    if r["summary"]:
        out += [_md(r["summary"]), ""]
    if r["opportunities"]:
        out += ["Opportunities:", "", "| " + " | ".join(OPP_COLUMNS) + " |", "|" + "---|" * len(OPP_COLUMNS)]
        out += ["| " + " | ".join(_md(c) for c in _opp_cells(o)) + " |" for o in r["opportunities"]]
        out.append("")
    if r["note"]:
        out += [f"Sales note: {_md(r['note'])}", ""]
    if r["stakeholders"]:
        out.append("Stakeholders:")
        out += [f"- {_md(s)}" for s in r["stakeholders"]]
        out.append("")
    out.append("Facts (stated in the sources):")
    out += [f"- {_md(k)}: {_md(v)}" for k, v in r["facts"]["facts"]] or ["- none"]
    out.append("")
    out.append("Estimates (not confirmed):")
    out += [f"- {_md(k)}: {_md(v)} ({_md(tl.basis_label(b))})" for k, v, b in r["facts"]["estimates"]] or ["- none"]
    out.append("")
    out.append("Decision timeline:")
    for e in r["timeline"]:
        url = _safe_url(e["url"])
        line = f"- {_md(e['date'])} {_md(e['body'] or '')} - {_md(e['label'])}"
        if e.get("quote"):
            line += f" “{_md(_quote(e['quote']))}”"
        out.append(line + (f" <{url}>" if url else ""))
    out.append("")
    out.append("Sources:")
    out += [f"- <{u}>" for u in (_safe_url(u) for u in r["sources"]) if u] or ["- none"]
    out.append("")
    return out


def _markdown(title, since, rows):
    out = [f"# {title}", "", f"Projects new or updated since {since[:10]}. Active pre-tender "
           "opportunities sorted by score; closed projects listed separately.", ""]
    if not rows:
        out.append("No projects this week.")
    for key, heading in SECTIONS:
        sec = [r for r in rows if r["section"] == key]
        if not sec:
            continue
        cols, cells = (COLUMNS, _active_cells) if key == "active" else (CLOSED_COLUMNS, _closed_cells)
        out += [f"## {heading}", ""]
        for sub, group in (_active_groups(sec) if key == "active" else [(None, sec)]):
            if sub:
                out += [f"### {sub}", ""]
            out += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            out += ["| " + " | ".join(_md(x) for x in cells(r)) + " |" for r in group]
            out.append("")
        if key == "active":
            for r in sec:
                out += _md_details(r)
    return "\n".join(out).rstrip() + "\n"


def _e(text):
    return html.escape("-" if text is None else str(text), quote=True)


def _link(url, label):
    if _safe_url(url):
        return f'<a href="{_e(url)}" style="color:#1a56db;">{_e(label)}</a>'
    return _e(label)


TD = 'style="padding:6px 8px;border-bottom:1px solid #e5e7eb;vertical-align:top;"'
TH = 'style="padding:6px 8px;border-bottom:2px solid #9ca3af;text-align:left;background:#f3f4f6;"'
H3 = 'style="margin:6px 0 2px;font-weight:bold;"'
UL = 'style="margin:0 0 6px;padding-left:18px;"'


def _html_details(r):
    p = [f'<div id="p{r["id"]}" style="margin:18px 0 0;padding:10px 12px;'
         'border-left:4px solid #1a56db;background:#f9fafb;">',
         f'<p style="margin:0 0 4px;font-weight:bold;">{_e(r["project"])} '
         f'<span style="color:#4b5563;font-weight:normal;">score {_e(_score(r["score"]))} &middot; '
         f'{_e("updated this week" if r["changed"] else "top open")}'
         + (f' &middot; {_e(GROUP_LABELS[r["group"]])}' if r.get("group") else "") + '</span></p>',
         f'<p style="margin:0 0 6px;color:#4b5563;">{_e(r["org"])} &middot; {_e(r["department"])} &middot; '
         f'{_e(r["stage"])} &middot; {_e(r["lifecycle_label"])}</p>']
    if r["summary"]:
        p.append(f'<p style="margin:0 0 6px;">{_e(r["summary"])}</p>')
    if r["opportunities"]:
        p.append(f"<p {H3}>Opportunities</p>"
                 '<table role="presentation" cellpadding="0" cellspacing="0" '
                 'style="border-collapse:collapse;width:100%;margin:0 0 6px;">'
                 "<tr>" + "".join(f"<th {TH}>{_e(c)}</th>" for c in OPP_COLUMNS) + "</tr>"
                 + "".join("<tr>" + "".join(f"<td {TD}>{_e(c)}</td>" for c in _opp_cells(o)) + "</tr>"
                           for o in r["opportunities"]) + "</table>")
    if r["note"]:
        p.append(f'<p style="margin:0 0 6px;"><b>Sales note:</b> {_e(r["note"])}</p>')
    if r["stakeholders"]:
        p.append(f"<p {H3}>Stakeholders</p><ul {UL}>" + "".join(f"<li>{_e(s)}</li>" for s in r["stakeholders"])
                 + "</ul>")
    facts = "".join(f"<li>{_e(k)}: {_e(v)}</li>" for k, v in r["facts"]["facts"]) or "<li>none</li>"
    ests = "".join(f"<li>{_e(k)}: {_e(v)} <i>({_e(tl.basis_label(b))})</i></li>"
                   for k, v, b in r["facts"]["estimates"]) or "<li>none</li>"
    p.append(f"<p {H3}>Facts (stated in the sources)</p><ul {UL}>{facts}</ul>")
    p.append(f"<p {H3}>Estimates (not confirmed)</p><ul {UL}>{ests}</ul>")
    p.append(f"<p {H3}>Decision timeline</p><ul {UL}>")
    for e in r["timeline"]:
        quote = (f'<br><span style="color:#374151;">&ldquo;{_e(_quote(e["quote"]))}&rdquo;</span>'
                 if e.get("quote") else "")
        p.append(f"<li>{_e(e['date'])} {_e(e['body'] or '')} &ndash; "
                 f"{_link(e['url'], e['label']) if e['url'] else _e(e['label'])}{quote}</li>")
    p.append(f"</ul><p {H3}>Sources</p><ul {UL}>")
    p += [f"<li>{_link(u, u)}</li>" for u in r["sources"] if _safe_url(u)] or ["<li>none</li>"]
    p.append("</ul></div>")
    return p


def _html(title, since, rows):
    parts = [
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<title>{_e(title)}</title></head>"
        '<body style="margin:0;padding:16px;background:#ffffff;color:#111827;'
        'font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.4;">',
        f'<h1 style="font-size:20px;margin:0 0 8px;">{_e(title)}</h1>',
        f'<p style="margin:0 0 16px;color:#4b5563;">Projects new or updated since {_e(since[:10])}. '
        'Active pre-tender opportunities sorted by score; closed projects listed separately.</p>',
    ]
    if not rows:
        parts.append("<p>No projects this week.</p>")
    for key, heading in SECTIONS:
        sec = [r for r in rows if r["section"] == key]
        if not sec:
            continue
        cols = COLUMNS if key == "active" else CLOSED_COLUMNS
        parts.append(f'<h2 style="font-size:17px;margin:20px 0 8px;">{_e(heading)}</h2>')
        for sub, group in (_active_groups(sec) if key == "active" else [(None, sec)]):
            if sub:
                parts.append(f'<h3 style="font-size:15px;margin:14px 0 6px;">{_e(sub)}</h3>')
            parts.append('<table role="presentation" cellpadding="0" cellspacing="0" '
                         'style="border-collapse:collapse;width:100%;max-width:1100px;">')
            parts.append("<tr>" + "".join(f"<th {TH}>{_e(c)}</th>" for c in cols) + "</tr>")
            for r in group:
                if key == "active":
                    cells = [_e(c) for c in _active_cells(r)]
                    cells[1] = f'<a href="#p{r["id"]}" style="color:#1a56db;">{_e(r["project"])}</a>'
                else:
                    cells = [_e(c) for c in _closed_cells(r)[:4]]
                    cells.append(_link(r["source"], "source") if _safe_url(r["source"]) else "-")
                parts.append("<tr>" + "".join(f"<td {TD}>{c}</td>" for c in cells) + "</tr>")
            parts.append("</table>")
        if key == "active":
            for r in sec:
                parts += _html_details(r)
    parts.append("</body></html>")
    return "\n".join(parts)


# ---------------------------------------------------------------- delivery

def write(result, out_dir="output"):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "digest.md").write_text(result["markdown"], encoding="utf-8")
    (out / "digest.html").write_text(result["html"], encoding="utf-8")
    return [str(out / "digest.md"), str(out / "digest.html")]


def send_email(result, to, env=None):
    """Send via SMTP (env SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, DIGEST_FROM).
    Port 465 -> SSL, otherwise STARTTLS when the server offers it. Returns a status dict;
    no-op with a clear message if SMTP is not configured."""
    env = os.environ if env is None else env
    host = (env.get("SMTP_HOST") or "").strip()
    recipients = [to] if isinstance(to, str) else list(to or [])
    recipients = [r.strip() for r in recipients if r and r.strip()]
    if not host or not recipients:
        msg = "email not sent: SMTP_HOST and a recipient are required"
        print(msg, file=sys.stderr)
        return {"sent": False, "reason": msg}
    port = int(env.get("SMTP_PORT") or 587)
    user, password = env.get("SMTP_USER"), env.get("SMTP_PASSWORD")
    sender = env.get("DIGEST_FROM") or user or "genesis-digest@localhost"
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = result["title"], sender, ", ".join(recipients)
    m.set_content(result["markdown"])
    m.add_alternative(result["html"], subtype="html")
    smtp_cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with smtp_cls(host, port, timeout=30) as s:
        if port != 465:
            s.ehlo()
            if s.has_extn("starttls"):
                s.starttls()
                s.ehlo()
        if user and password:
            s.login(user, password)
        s.send_message(m)
    return {"sent": True, "to": recipients}


def slack_text(result, top=10):
    """Top active opportunities, one line each (Score | Project | Org | Stage | When |
    Budget | Milestone | Action), plus a count of closed projects."""
    lines = [f"*{result['title']}*"]
    active = [r for r in result["rows"] if r["section"] == "active"]
    for r in active[:top]:
        lines.append(" | ".join(str(c) for c in _active_cells(r)))
    closed = len(result["rows"]) - len(active)
    if closed:
        lines.append(f"(+{closed} already tendered / in implementation / completed / cancelled)")
    if not result["rows"]:
        lines.append("No projects this week.")
    return "\n".join(lines)


def send_slack(result, webhook_url=None, top=10):
    """POST the top lines to a Slack incoming webhook (env SLACK_WEBHOOK_URL)."""
    url = (webhook_url or os.environ.get("SLACK_WEBHOOK_URL") or "").strip()
    if not url.startswith("https://"):
        msg = "slack not sent: an https webhook URL is required (SLACK_WEBHOOK_URL)"
        print(msg, file=sys.stderr)
        return {"sent": False, "reason": msg}
    body = json.dumps({"text": slack_text(result, top)}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return {"sent": 200 <= resp.status < 300, "status": resp.status}


def mark_sent(conn, project_ids):
    """status 'new' -> 'sent' for the given projects (others unchanged). Returns the count."""
    ids = [int(i) for i in project_ids]
    if not ids:
        return 0
    cur = conn.execute(f"UPDATE projects SET status='sent' WHERE status='new' AND id IN ({','.join('?' * len(ids))})", ids)
    conn.commit()
    return cur.rowcount


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build (and optionally send) the weekly digest.")
    ap.add_argument("--db", default=os.environ.get("GENESIS_DB", str(dbmod.DEFAULT_DB)))
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--min-score", type=int, default=0)
    ap.add_argument("--out", default="output")
    ap.add_argument("--email-to", action="append", default=[])
    ap.add_argument("--slack", action="store_true")
    ap.add_argument("--mark-sent", action="store_true")
    a = ap.parse_args(argv)
    conn = dbmod.connect(a.db)
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=a.days)).isoformat(timespec="seconds")
    result = build(conn, since=since, min_score=a.min_score)
    print("\n".join(write(result, a.out)))
    if a.email_to:
        print(send_email(result, a.email_to))
    if a.slack:
        print(send_slack(result))
    if a.mark_sent:
        print("marked sent:", mark_sent(conn, [r["id"] for r in result["rows"]]))


if __name__ == "__main__":
    main()
