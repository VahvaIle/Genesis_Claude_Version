"""Genesis AI sales dashboard (spec: "Simple web dashboard (Streamlit ...)").

    pip install -r requirements-dashboard.txt
    streamlit run dashboard.py          # DB path from env GENESIS_DB (default data/genesis.sqlite)

All DB logic is in genesis/feedback.py (tested without Streamlit); this file is only UI.
Document text is untrusted: it is shown with st.text / st.dataframe / st.caption (no
Markdown or HTML rendering), and only http(s) links get a button.
"""
import os

import streamlit as st

from genesis import db as dbmod
from genesis import feedback as fb
from genesis import timeline as tl
from genesis.merge import stage_label

DB_PATH = os.environ.get("GENESIS_DB", str(dbmod.DEFAULT_DB))


def get_conn():
    # A fresh connection per script run: sqlite3 connections must not be shared
    # across Streamlit's worker threads.
    return dbmod.connect(DB_PATH)


def _safe_url(url):
    return isinstance(url, str) and url.lower().startswith(("http://", "https://"))


def _label(text):
    """Untrusted text inside a Markdown label: neutralise Markdown/HTML characters."""
    s = " ".join(str(text if text is not None else "-").split())
    for ch in "\\`*_{}[]()<>#+-!|~$":
        s = s.replace(ch, "\\" + ch)
    return s


def active_table(projects):
    return [{"Score": p["relevance_score"], "Project": p["name"], "Org": p["org"],
             "Stage": p["stage_label"], "When": p["when"], "Budget": p["budget_text"],
             "Procurement": p["procurement_text"], "Action": p["action"] or "-",
             "Opportunity": p["best_classification_label"] or "-", "Status": p["status"],
             "Category": p["category"]} for p in projects]


def opportunity_table(opps):
    return [{"Service": o["service"], "Milestone": o["milestone_label"], "Date": o["date_text"],
             "Window": o["window"], "Classification": o["classification_label"],
             "Confidence": o["confidence_text"], "Reasoning": o.get("reasoning") or "-"} for o in opps]


def active_groups(projects):
    """[(label or None, projects)] by best opportunity classification (Act now -> Monitor ->
    Late opportunity -> Too late -> Not yet assessed); one group when none is computed."""
    if not any(p["best_classification"] for p in projects):
        return [(None, projects)]
    order = fb.CLASSIFICATIONS + [None]
    labels = dict(fb.CLASSIFICATION_LABELS)
    labels[None] = "Not yet assessed"
    return [(labels[c], [p for p in projects if p["best_classification"] == c]) for c in order
            if any(p["best_classification"] == c for p in projects)]


def closed_table(projects):
    return [{"Project": p["name"], "Org": p["org"], "Status": p["lifecycle_label"],
             "Stage": p["stage_label"], "Last event": p["last_event_date"] or "-",
             "Budget": p["budget_text"], "Score": p["relevance_score"]} for p in projects]


def show_detail(conn, pid, user):
    p = fb.get_project(conn, pid)
    if p is None:
        return
    st.header(p["name"])
    st.caption(f"{p['org']} - {p['department'] or 'department unknown'} - {p['category']} - "
               f"stage: {p['stage_label']} - {p['lifecycle_label']} - status: {p['status']}")
    if p["summary_en"]:
        st.text(p["summary_en"])
    if p["opportunities"]:
        st.subheader("Opportunities")
        st.dataframe(opportunity_table(p["opportunities"]), use_container_width=True, hide_index=True)
    if p["note"]:
        st.caption("Sales note")
        st.text(p["note"])
    if p["action"]:
        st.caption("Next action")
        st.text(p["action"])
    cols = st.columns(4)
    cols[0].metric("Score", p["relevance_score"] if p["relevance_score"] is not None else "-")
    cols[1].metric("Budget", p["budget_text"])
    cols[2].metric("Procurement", p["procurement_text"])
    cols[3].metric("Completion", p["implementation_text"])

    left, right = st.columns(2)
    with left:
        st.subheader("Facts (stated in the sources)")
        st.dataframe([{"Field": k, "Value": v} for k, v in p["facts"]["facts"]] or [{"Field": "-", "Value": "none"}],
                     use_container_width=True, hide_index=True)
    with right:
        st.subheader("Estimates (not confirmed)")
        st.dataframe([{"Field": k, "Value": v, "Basis": tl.basis_label(b)}
                      for k, v, b in p["facts"]["estimates"]] or [{"Field": "-", "Value": "none", "Basis": "-"}],
                     use_container_width=True, hide_index=True)

    if p["stakeholder_lines"]:
        st.subheader("Stakeholders")
        st.text("\n".join(p["stakeholder_lines"]))
    if p["services_needed"]:
        st.text("Services needed: " + ", ".join(p["services_needed"]))
    if p["contact_hint"]:
        st.text("Contact hint: " + p["contact_hint"])

    st.subheader("Decision timeline")
    for e in p["decision_timeline"]:
        st.markdown(f"**{_label(e['date'])}** {_label(e['body'] or '')} - {_label(e['label'])}"
                    f" ({'our document' if e['source'] == 'document' else 'portal case history'})")
        if e.get("quote"):
            st.text(e["quote"])  # st.text: untrusted text, no markdown
        if _safe_url(e.get("url")):
            st.link_button("Open source", e["url"])

    with st.expander("All evidence and source links"):
        for h in p["history"]:
            st.markdown(f"**{_label(h['date'])} - {_label(h['stage_label'])}** ({_label(h['project_name'])})")
            for ev in h["evidence"]:
                st.text(ev.get("quote_original") or "")
                if ev.get("quote_en"):
                    st.caption(ev["quote_en"])
        for u in p["sources"]:
            if _safe_url(u):
                st.text(u)

    st.subheader("Feedback")
    comment = st.text_area("Comment (optional)", key=f"comment_{pid}")
    b1, b2, b3 = st.columns(3)
    for col, verdict, label in ((b1, "useful", "Useful"), (b2, "not_useful", "Not useful"),
                                (b3, "wrong", "Wrong")):
        if col.button(label, key=f"{verdict}_{pid}"):
            if not user.strip():
                st.warning("Enter your name in the sidebar first.")
            else:
                fb.add_feedback(conn, pid, user, verdict, comment)
                st.success(f"Saved: {label}. The score is updated on the next pipeline run.")
    for f in p["feedback"]:
        st.caption(f"{f['created_at'][:16]} {f['user'] or '?'}: {f['verdict']} {f['comment'] or ''}")

    st.subheader("Status")
    new_status = st.selectbox("Status", fb.STATUSES, index=fb.STATUSES.index(p["status"]),
                              key=f"status_{pid}")
    if new_status != p["status"] and st.button("Save status", key=f"save_status_{pid}"):
        fb.set_status(conn, pid, new_status)
        st.rerun()


def main():
    st.set_page_config(page_title="Genesis AI signals", layout="wide")
    conn = get_conn()
    try:
        render(conn)
    finally:
        conn.close()


def render(conn):
    opts = fb.filter_options(conn)

    st.sidebar.header("Who are you?")
    user = st.sidebar.text_input("Your name", key="user")
    st.sidebar.header("Filters")
    stages = st.sidebar.multiselect("Stage", opts["stages"], format_func=stage_label)
    categories = st.sidebar.multiselect("Category", opts["categories"])
    statuses = st.sidebar.multiselect("Status", opts["statuses"], default=["new", "sent", "in_progress"])
    min_score = st.sidebar.slider("Min score", 0, 100, 0)
    kw = dict(stages=stages, categories=categories, min_score=min_score, statuses=statuses)

    st.title("Project signals")
    active = fb.list_projects(conn, active=True, **kw)
    closed = fb.list_projects(conn, active=False, **kw)
    tab_active, tab_closed = st.tabs([f"Active pre-tender opportunities ({len(active)})",
                                      f"Already tendered / in implementation / completed / cancelled ({len(closed)})"])
    with tab_active:
        if active:
            for label, group in active_groups(active):
                if label:
                    st.subheader(f"{label} ({len(group)})")
                st.dataframe(active_table(group), use_container_width=True, hide_index=True)
        else:
            st.info("No active projects match the filters.")
    with tab_closed:
        if closed:
            st.dataframe(closed_table(closed), use_container_width=True, hide_index=True)
        else:
            st.info("No closed projects match the filters.")

    projects = active + closed
    if not projects:
        return
    labels = {p["id"]: f"[{p['relevance_score'] if p['relevance_score'] is not None else '-'}] "
                       f"{p['name']}{'' if p['active'] else ' (' + p['lifecycle_label'] + ')'}"
              for p in projects}
    pid = st.selectbox("Project detail", list(labels), format_func=labels.get)
    show_detail(conn, pid, user)

    with st.expander("Feedback summary"):
        st.json(fb.feedback_summary(conn))


main()
