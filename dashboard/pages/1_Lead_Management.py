import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Lead Management", icon="📋")
api_client.require_login()

ui_theme.render_hero(
    "Lead Management",
    "Filter, inspect, and update lead classifications, conversion stages, follow-ups, and owner notes",
)

c1, c2, c3 = st.columns(3)
score_filter = c1.selectbox("Lead Classification", ["All", "Hot", "Warm", "Cold"])
stage_filter = c2.selectbox("Conversion Stage", ["All", "Interested", "Negotiating", "Converted", "Lost"])
search = c3.text_input("Search leads", placeholder="Name, phone, keyword, product...")

params = {}
if score_filter != "All":
    params["score"] = score_filter
if stage_filter != "All":
    params["stage"] = stage_filter

try:
    leads = api_client.get("/leads", params=params).get("items", [])
except Exception as exc:
    st.error(f"Failed to load leads: {exc}")
    st.stop()

if search.strip():
    q = search.strip().lower()
    leads = [
        l
        for l in leads
        if q in (l.get("name") or "").lower()
        or q in (l.get("phone") or "").lower()
        or q in (l.get("product_interest") or "").lower()
        or any(q in kw.lower() for kw in (l.get("keywords") or []))
    ]

if not leads:
    st.info("No leads match the current filters.")
    st.stop()

tab_cards, tab_table = st.tabs(["📇 Card View", "📊 Table View"])

with tab_cards:
    for lead in leads:
        ui_theme.render_lead_card(lead)

with tab_table:
    df = pd.DataFrame(
        [
            {
                "Name": l.get("name") or "-",
                "Phone": l.get("phone"),
                "Source": l.get("source", "whatsapp"),
                "Class": l.get("score"),
                "Stage": l.get("stage"),
                "Interest": l.get("product_interest") or "-",
                "Intent": l.get("latest_intent") or "-",
                "Sentiment": l.get("latest_sentiment") or "-",
                "Urgency": (l.get("urgency") or "-").title(),
                "Insight": l.get("insight_summary") or "-",
                "Your Last Reply": l.get("last_manual_reply") or "-",
                "Keywords": ", ".join(l.get("keywords") or []),
                "Messages": int(l.get("message_count") or 0),
                "Last Interaction": str(l.get("last_interaction_at") or l.get("updated_at"))[:16].replace("T", " "),
                "Follow-up": f"{l.get('followup_plan', '')} ({l.get('followup_status', 'pending')})",
            }
            for l in leads
        ]
    )
    st.dataframe(df, width="stretch", hide_index=True)

st.divider()
st.subheader("Update Lead Classification, Stage & Business Notes")
lead_by_id = {l["id"]: l for l in leads}
chosen_id = st.selectbox(
    "Select lead to edit",
    list(lead_by_id.keys()),
    format_func=lambda lid: (
        f"{lead_by_id[lid].get('name') or lead_by_id[lid]['phone']} · {lead_by_id[lid]['phone']} "
        f"({lead_by_id[lid]['score']} · {lead_by_id[lid]['stage']})"
    ),
)
lead = lead_by_id[chosen_id]

with st.form("lead_update_form"):
    col_a, col_b, col_c = st.columns(3)
    new_score = col_a.selectbox(
        "Lead Classification",
        ["Hot", "Warm", "Cold"],
        index=["Hot", "Warm", "Cold"].index(lead["score"]),
    )
    stages = ["Interested", "Negotiating", "Converted", "Lost"]
    new_stage = col_b.selectbox(
        "Conversion Stage",
        stages,
        index=stages.index(lead["stage"]) if lead["stage"] in stages else 0,
    )
    fu_statuses = ["pending", "scheduled", "completed", "overdue"]
    new_fu = col_c.selectbox(
        "Follow-up Status",
        fu_statuses,
        index=fu_statuses.index(lead.get("followup_status", "pending")),
    )
    interest = st.text_input("Product / Service Requirement", value=lead.get("product_interest") or "")
    notes = st.text_area("Owner Business Notes & Decisions", value=lead.get("notes") or "")

    if st.form_submit_button("Save Lead Changes", type="primary"):
        api_client.patch(
            f"/leads/{lead['id']}",
            {
                "score": new_score,
                "stage": new_stage,
                "followup_status": new_fu,
                "product_interest": interest,
                "notes": notes,
            },
        )
        st.success("Lead updated successfully.")
        st.rerun()
