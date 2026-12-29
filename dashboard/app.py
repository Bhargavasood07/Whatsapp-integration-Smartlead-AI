import altair as alt
import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("SmartLead Overview", icon="✨")

if not st.session_state.get("token"):
    ui_theme.render_sidebar(api_client.get_health_safe())
    _, col_mid, _ = st.columns([1.1, 1.3, 1.1])
    with col_mid:
        st.markdown(
            ui_theme.clean_html(
                """
                <div class="login-hero">
                    <div class="login-emblem">OM</div>
                    <h1 style="margin:0;font-size:1.7rem;font-weight:800;color:#F8FAFC;">O-Mission Crafting · SmartLead</h1>
                    <p style="margin:6px 0 18px 0;color:#94A3B8;font-size:0.92rem;">
                        WhatsApp Chat Analysis &amp; Lead Intelligence Console
                    </p>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )
        with st.form("login_form"):
            email = st.text_input("Owner Email", placeholder="owner@omission.in")
            password = st.text_input("Password", type="password", placeholder="Enter password")
            if st.form_submit_button("Sign In to SmartLead", type="primary", width="stretch"):
                try:
                    data = api_client.login(email, password)
                    st.session_state["token"] = data["access_token"]
                    st.session_state["owner_email"] = email
                    st.rerun()
                except Exception:
                    st.error("Invalid email or password.")
    st.stop()

try:
    health = api_client.get("/health")
    ui_theme.render_sidebar(health)
    summary = api_client.get("/analytics/summary")
    leads = api_client.get("/leads").get("items", [])
except Exception as exc:
    ui_theme.render_sidebar()
    st.error(f"Could not reach FastAPI backend: {exc}")
    st.stop()

ov = summary.get("overview", {})
total = ov.get("total_leads", 0)
hot = ov.get("hot_leads", 0)
warm = ov.get("warm_leads", 0)
cold = ov.get("cold_leads", 0)
other = ov.get("other_leads", warm + cold)
converted = ov.get("stage_converted", 0)
conv_rate = f"{round((converted / total) * 100, 1)}%" if total else "0%"

hero_badges = '<span class="badge b-pos">Manual Chat Mode · Zero Auto-Replies</span>'
if health.get("local_demo_mode"):
    hero_badges += '<span class="badge b-warm">Local Preview Mode</span>'

ui_theme.render_hero(
    "O-Mission Crafting | SmartLead",
    "Background WhatsApp text analysis, sentiment intelligence & Hot / Warm / Cold lead bifurcation",
    hero_badges,
)

ui_theme.render_kpi_cards(
    [
        {
            "label": "Total Leads",
            "value": total,
            "hint": f"{converted} converted ({conv_rate})",
            "accent": "#F59E0B",
        },
        {
            "label": "Hot Leads",
            "value": hot,
            "hint": "Priority Follow-up track",
            "accent": "#FB7185",
        },
        {
            "label": "Other Leads (Warm + Cold)",
            "value": other,
            "hint": f"{warm} Warm · {cold} Cold",
            "accent": "#38BDF8",
        },
        {
            "label": "Follow-ups Due",
            "value": ov.get("followups_due", 0),
            "hint": "Pending or overdue outreach",
            "accent": "#34D399",
        },
    ]
)

col_left, col_right = st.columns(2, gap="large")

with col_left:
    st.markdown('<div class="panel-card"><div class="panel-title">Lead Classification (Bifurcation)</div></div>', unsafe_allow_html=True)
    class_df = pd.DataFrame(
        [
            {"Category": "Hot", "Leads": hot, "Action": "Priority Follow-up"},
            {"Category": "Warm", "Leads": warm, "Action": "Regular Follow-up"},
            {"Category": "Cold", "Leads": cold, "Action": "Long-Term Nurturing"},
        ]
    )
    donut = (
        alt.Chart(class_df)
        .mark_arc(innerRadius=62, outerRadius=105, cornerRadius=6, padAngle=0.03)
        .encode(
            theta=alt.Theta("Leads:Q"),
            color=alt.Color(
                "Category:N",
                scale=alt.Scale(
                    domain=["Hot", "Warm", "Cold"],
                    range=["#FB7185", "#FBBF24", "#38BDF8"],
                ),
                legend=alt.Legend(orient="bottom", title=None, labelColor="#CBD5E1"),
            ),
            tooltip=["Category", "Leads", "Action"],
        )
        .properties(height=250)
        .configure_view(strokeWidth=0)
    )
    st.altair_chart(donut, width="stretch")
    st.dataframe(class_df, width="stretch", hide_index=True)

with col_right:
    st.markdown('<div class="panel-card"><div class="panel-title">Conversion Funnel</div></div>', unsafe_allow_html=True)
    conv_df = pd.DataFrame(
        [
            {"Stage": "Interested", "Leads": ov.get("stage_interested", 0)},
            {"Stage": "Negotiating", "Leads": ov.get("stage_negotiating", 0)},
            {"Stage": "Converted", "Leads": ov.get("stage_converted", 0)},
            {"Stage": "Lost", "Leads": ov.get("stage_lost", 0)},
        ]
    )
    funnel = (
        alt.Chart(conv_df)
        .mark_bar(cornerRadiusEnd=8, height=30)
        .encode(
            x=alt.X("Leads:Q", title=None, axis=alt.Axis(gridColor="#1E293B", labelColor="#94A3B8")),
            y=alt.Y(
                "Stage:N",
                sort=["Interested", "Negotiating", "Converted", "Lost"],
                title=None,
                axis=alt.Axis(labelColor="#E2E8F0", labelFontSize=12),
            ),
            color=alt.Color(
                "Stage:N",
                scale=alt.Scale(
                    domain=["Interested", "Negotiating", "Converted", "Lost"],
                    range=["#38BDF8", "#FBBF24", "#34D399", "#F87171"],
                ),
                legend=None,
            ),
            tooltip=["Stage", "Leads"],
        )
        .properties(height=250)
        .configure_view(strokeWidth=0)
    )
    st.altair_chart(funnel, width="stretch")
    st.dataframe(conv_df, width="stretch", hide_index=True)

st.divider()
st.subheader("🔥 Priority Hot Leads")
hot_list = [l for l in leads if l.get("score") == "Hot"]
if hot_list:
    for lead in hot_list:
        ui_theme.render_lead_card(lead)
else:
    st.info("No Hot leads yet.")
