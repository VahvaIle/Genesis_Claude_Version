"""Step 6b - Weekly digest for sales (spec: "Sales receives a weekly digest sorted by score").

Contents:
- "New or updated this week": projects created or updated since `since` (default: 7
  days ago), status != dismissed, score >= min_score, sorted by score desc.
- "Top open projects": if fewer than MIN_CHANGED projects changed, the digest is padded
  with the highest-scoring other open projects (status new/sent/in_progress) so a quiet
  week still gives sales something to work on.

Each section is a table  Score | Project | Org | Stage | When | Action  followed by per-
project details: the 2-sentence note, stage history and evidence links (URL + quote).
When = year of the project's earliest timeline date. All text from documents is
untrusted: HTML output escapes everything and only links http(s) URLs.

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
from .merge import project_history, stage_label
from .score import parse_sales_note

COLUMNS = ["Score", "Project", "Org", "Stage", "When", "Action"]
MIN_CHANGED = 5
PAD_TO = 5
QUOTE_CHARS = 300


def _since_default():
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).isoformat(timespec="seconds")


def _row(conn, p, section):
    note, action = parse_sales_note(p["sales_note"])
    return {
        "id": p["id"], "section": section, "score": p["relevance_score"],
        "project": p["name"], "org": p["org"], "department": p["department"],
        "stage": stage_label(p["current_stage"]), "stage_key": p["current_stage"],
        "when": (p["earliest_date"] or "")[:4] or "-", "action": action or "-",
        "note": note, "status": p["status"], "category": p["category"],
        "history": project_history(conn, p["id"]),
    }


def build(conn, since=None, min_score=0, limit=50):
    since = since or _since_default()
    order = " ORDER BY COALESCE(relevance_score, -1) DESC, updated_at DESC, id"
    changed = conn.execute(
        "SELECT * FROM projects WHERE status != 'dismissed' AND COALESCE(relevance_score, 0) >= ?"
        " AND (created_at >= ? OR updated_at >= ?)" + order + " LIMIT ?",
        (min_score, since, since, limit)).fetchall()
    rows = [_row(conn, p, "changed") for p in changed]
    if len(rows) < MIN_CHANGED:
        seen = [r["id"] for r in rows] or [-1]
        extra = conn.execute(
            "SELECT * FROM projects WHERE status IN ('new','sent','in_progress')"
            " AND COALESCE(relevance_score, 0) >= ?"
            f" AND id NOT IN ({','.join('?' * len(seen))})" + order + " LIMIT ?",
            (min_score, *seen, PAD_TO)).fetchall()
        rows += [_row(conn, p, "open") for p in extra]
    title = f"Genesis AI - weekly project signals ({dt.date.today().isoformat()})"
    return {"title": title, "since": since, "rows": rows,
            "markdown": _markdown(title, since, rows), "html": _html(title, since, rows)}


# ---------------------------------------------------------------- rendering

SECTIONS = [("changed", "New or updated this week"), ("open", "Top open projects")]


def _md(text):
    return " ".join(str(text if text is not None else "-").split()).replace("|", "\\|")


def _score(v):
    return "-" if v is None else str(v)


def _quote(q):
    q = " ".join((q or "").split())
    return q if len(q) <= QUOTE_CHARS else q[:QUOTE_CHARS - 1] + "…"


def _markdown(title, since, rows):
    out = [f"# {title}", "", f"Projects new or updated since {since[:10]}, sorted by score.", ""]
    if not rows:
        out.append("No projects this week.")
    for key, heading in SECTIONS:
        sec = [r for r in rows if r["section"] == key]
        if not sec:
            continue
        out += [f"## {heading}", "", "| " + " | ".join(COLUMNS) + " |",
                "|" + "---|" * len(COLUMNS)]
        for r in sec:
            out.append("| " + " | ".join(_md(x) for x in (_score(r["score"]), r["project"], r["org"],
                                                          r["stage"], r["when"], r["action"])) + " |")
        out.append("")
        for r in sec:
            out += [f"### {_md(r['project'])} ({_score(r['score'])})", ""]
            if r["note"]:
                out += [_md(r["note"]), ""]
            out.append("Stage history:")
            for h in r["history"]:
                out.append(f"- {_md(h['date'])} - {_md(h['stage_label'])}")
            out.append("")
            out.append("Evidence:")
            for h in r["history"]:
                for ev in h["evidence"]:
                    out.append(f"- <{ev.get('source_url') or h['url']}> “{_md(_quote(ev.get('quote_original')))}”")
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def _e(text):
    return html.escape("-" if text is None else str(text), quote=True)


def _link(url, label):
    if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
        return f'<a href="{_e(url)}" style="color:#1a56db;">{_e(label)}</a>'
    return _e(label)


TD = 'style="padding:6px 8px;border-bottom:1px solid #e5e7eb;vertical-align:top;"'
TH = 'style="padding:6px 8px;border-bottom:2px solid #9ca3af;text-align:left;background:#f3f4f6;"'


def _html(title, since, rows):
    parts = [
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<title>{_e(title)}</title></head>"
        '<body style="margin:0;padding:16px;background:#ffffff;color:#111827;'
        'font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.4;">',
        f'<h1 style="font-size:20px;margin:0 0 8px;">{_e(title)}</h1>',
        f'<p style="margin:0 0 16px;color:#4b5563;">Projects new or updated since {_e(since[:10])}, sorted by score.</p>',
    ]
    if not rows:
        parts.append("<p>No projects this week.</p>")
    for key, heading in SECTIONS:
        sec = [r for r in rows if r["section"] == key]
        if not sec:
            continue
        parts.append(f'<h2 style="font-size:17px;margin:20px 0 8px;">{_e(heading)}</h2>')
        parts.append('<table role="presentation" cellpadding="0" cellspacing="0" '
                     'style="border-collapse:collapse;width:100%;max-width:900px;">')
        parts.append("<tr>" + "".join(f"<th {TH}>{_e(c)}</th>" for c in COLUMNS) + "</tr>")
        for r in sec:
            cells = [_score(r["score"]), f'<a href="#p{r["id"]}" style="color:#1a56db;">{_e(r["project"])}</a>',
                     r["org"], r["stage"], r["when"], r["action"]]
            parts.append("<tr>" + "".join(
                f"<td {TD}>{c if i == 1 else _e(c)}</td>" for i, c in enumerate(cells)) + "</tr>")
        parts.append("</table>")
        for r in sec:
            parts.append(f'<div id="p{r["id"]}" style="margin:18px 0 0;padding:10px 12px;'
                         'border-left:4px solid #1a56db;background:#f9fafb;">')
            parts.append(f'<p style="margin:0 0 6px;font-weight:bold;">{_e(r["project"])} '
                         f'<span style="color:#4b5563;font-weight:normal;">score {_e(_score(r["score"]))}</span></p>')
            if r["note"]:
                parts.append(f'<p style="margin:0 0 6px;">{_e(r["note"])}</p>')
            parts.append('<p style="margin:6px 0 2px;font-weight:bold;">Stage history</p><ul style="margin:0 0 6px;padding-left:18px;">')
            parts += [f"<li>{_e(h['date'])} &ndash; {_e(h['stage_label'])}</li>" for h in r["history"]]
            parts.append('</ul><p style="margin:6px 0 2px;font-weight:bold;">Evidence</p><ul style="margin:0;padding-left:18px;">')
            for h in r["history"]:
                for ev in h["evidence"]:
                    url = ev.get("source_url") or h["url"]
                    parts.append(f"<li>{_link(url, url or 'source')}<br>"
                                 f'<span style="color:#374151;">&ldquo;{_e(_quote(ev.get("quote_original")))}&rdquo;</span></li>')
            parts.append("</ul></div>")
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
    lines = [f"*{result['title']}*"]
    for r in result["rows"][:top]:
        lines.append(f"{_score(r['score'])} | {r['project']} | {r['org']} | {r['stage']} | {r['when']} | {r['action']}")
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
