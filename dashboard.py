"""Genesis AI sales dashboard (spec: "Simple web dashboard (Streamlit ...)").

    pip install -r requirements-dashboard.txt
    streamlit run dashboard.py          # DB path from env GENESIS_DB (default data/genesis.sqlite)

All DB logic is in genesis/feedback.py (tested without Streamlit); this file is only UI.
"""
import os

import streamlit as st

from genesis import db as dbmod
from genesis import feedback as fb
from genesis.merge import stage_label

DB_PATH = os.environ.get("GENESIS_DB", str(dbmod.DEFAULT_DB))


def get_conn():
    # A fresh connection per script run: sqlite3 connections must not be shared
    # across Streamlit's worker threads.
    return dbmod.connect(DB_PATH)


def main():
    st.set_page_config(page_title="Genesis AI signals", layout="wide")
    conn = get_conn()
    opts = fb.filter_options(conn)

    st.sidebar.header("Who are you?")
    user = st.sidebar.text_input("Your name", key="user")
    st.sidebar.header("Filters")
    stages = st.sidebar.multiselect("Stage", opts["stages"], format_func=stage_label)
    categories = st.sidebar.multiselect("Category", opts["categories"])
    statuses = st.sidebar.multiselect("Status", opts["statuses"], default=["new", "sent", "in_progress"])
    min_score = st.sidebar.slider("Min score", 0, 100, 0)

    st.title("Project signals")
    projects = fb.list_projects(conn, stages=stages, categories=categories,
                                min_score=min_score, statuses=statuses)
    if not projects:
        st.info("No projects match the filters.")
        return
    st.dataframe(
        [{"Score": p["relevance_score"], "Project": p["name"], "Org": p["org"],
          "Stage": p["stage_label"], "When": p["year"] or "-", "Action": p["action"] or "-",
          "Status": p["status"], "Category": p["category"]} for p in projects],
        use_container_width=True, hide_index=True)

    labels = {p["id"]: f"[{p['relevance_score'] if p['relevance_score'] is not None else '-'}] {p['name']}"
              for p in projects}
    pid = st.selectbox("Project detail", list(labels), format_func=labels.get)
    p = fb.get_project(conn, pid)
    if p is None:
        return

    st.header(p["name"])
    st.caption(f"{p['org']} - {p['department'] or 'department unknown'} - {p['category']} - "
               f"stage: {p['stage_label']} - status: {p['status']}")
    if p["note"]:
        st.markdown(f"**Sales note:** {p['note']}")
    if p["action"]:
        st.markdown(f"**Next action:** {p['action']}")
    cols = st.columns(3)
    cols[0].metric("Score", p["relevance_score"] if p["relevance_score"] is not None else "-")
    cols[1].metric("Budget (EUR)", f"{p['estimated_budget_eur']:,.0f}" if p["estimated_budget_eur"] else "-")
    cols[2].metric("Earliest date", p["earliest_date"] or "-")
    if p["timeline"]:
        st.write("Timeline:", p["timeline"])
    if p["services_needed"]:
        st.write("Services needed:", ", ".join(p["services_needed"]))
    if p["contact_hint"]:
        st.write("Contact hint:", p["contact_hint"])

    st.subheader("History and evidence")
    for h in p["history"]:
        st.markdown(f"**{h['date']} - {h['stage_label']}** ({h['project_name']})")
        for ev in h["evidence"]:
            url = ev.get("source_url") or h["url"]
            st.text(ev.get("quote_original") or "")  # st.text: untrusted text, no markdown
            if ev.get("quote_en"):
                st.caption(ev["quote_en"])
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                st.link_button("Open source", url)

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

    with st.expander("Feedback summary"):
        st.json(fb.feedback_summary(conn))


main()
