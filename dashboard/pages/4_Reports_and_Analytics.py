import altair as alt
import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Reports & Analytics", icon="📈")
api_client.require_login()

health = api_client.get_health_safe()
refresh_secs = ui_theme.live_refresh_seconds(health, default=15)
sheet_url = (health or {}).get("google_sheet_url") or ""

ui_theme.render_hero(
    "Reports & Analytics",
    "Conversion funnel performance, sentiment & intent distributions, top keywords, and live Google Sheet analysis log",
)

c_top1, c_top2 = st.columns([2, 1.2])
auto_refresh = c_top1.toggle(f"⚡ Auto-Refresh Analytics ({refresh_secs}s)", value=True, key="rep_auto_refresh")
if sheet_url:
    c_top2.link_button("📊 View Google Sheet Analytics Tab", sheet_url, width="stretch")


def _render_analytics_live() -> None:
    try:
        summary = api_client.get("/analytics/summary")
    except Exception as exc:
        st.error(f"Failed to load analytics: {exc}")
        return

    ov = summary.get("overview", {})
    total_leads = ov.get("total_leads", 0)
    converted = ov.get("stage_converted", 0)
    conv_rate = f"{round((converted / total_leads) * 100, 1)}%" if total_leads else "0.0%"

    ui_theme.render_kpi_cards(
        [
            {"label": "Total Tracked Leads", "value": total_leads, "hint": "Across all sources", "accent": "#F59E0B"},
            {"label": "Converted Leads", "value": converted, "hint": "Orders won", "accent": "#34D399"},
            {"label": "Conversion Rate", "value": conv_rate, "hint": "Converted / Total", "accent": "#38BDF8"},
            {"label": "Negotiating", "value": ov.get("stage_negotiating", 0), "hint": "Active quotes", "accent": "#FBBF24"},
        ]
    )

    col1, col2 = st.columns(2, gap="large")
    with col1:
        st.subheader("Customer Sentiment Distribution")
        sents = summary.get("sentiments", [])
        if sents:
            df_s = pd.DataFrame(sents)
            chart_s = (
                alt.Chart(df_s)
                .mark_bar(cornerRadiusTopLeft=6, cornerRadiusTopRight=6, width=38)
                .encode(
                    x=alt.X("sentiment:N", title=None, axis=alt.Axis(labelAngle=0, labelColor="#E2E8F0")),
                    y=alt.Y("count:Q", title=None, axis=alt.Axis(gridColor="#1E293B", labelColor="#94A3B8")),
                    color=alt.Color(
                        "sentiment:N",
                        scale=alt.Scale(
                            domain=["positive", "urgent", "neutral", "negative"],
                            range=["#34D399", "#F97316", "#94A3B8", "#EF4444"],
                        ),
                        legend=None,
                    ),
                    tooltip=["sentiment", "count"],
                )
                .properties(height=260)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(chart_s, width="stretch")
        else:
            st.info("No sentiment data yet.")

    with col2:
        st.subheader("Detected Customer Intents")
        intents = summary.get("intents", [])
        if intents:
            df_i = pd.DataFrame(intents)
            chart_i = (
                alt.Chart(df_i)
                .mark_bar(cornerRadiusEnd=6, height=24, color="#F59E0B")
                .encode(
                    x=alt.X("count:Q", title=None, axis=alt.Axis(gridColor="#1E293B", labelColor="#94A3B8")),
                    y=alt.Y("intent:N", sort="-x", title=None, axis=alt.Axis(labelColor="#E2E8F0")),
                    tooltip=["intent", "count"],
                )
                .properties(height=260)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(chart_i, width="stretch")
        else:
            st.info("No intent data yet.")

    col3, col4 = st.columns(2, gap="large")
    with col3:
        st.subheader("Top Extracted Keywords")
        kws = summary.get("keywords", [])
        if kws:
            df_k = pd.DataFrame(kws)
            chart_k = (
                alt.Chart(df_k)
                .mark_bar(cornerRadiusEnd=6, height=20, color="#38BDF8")
                .encode(
                    x=alt.X("count:Q", title=None, axis=alt.Axis(gridColor="#1E293B", labelColor="#94A3B8")),
                    y=alt.Y("keyword:N", sort="-x", title=None, axis=alt.Axis(labelColor="#E2E8F0")),
                    tooltip=["keyword", "count"],
                )
                .properties(height=280)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(chart_k, width="stretch")
        else:
            st.info("No keywords extracted yet.")

    with col4:
        st.subheader("Lead Sources")
        srcs = summary.get("sources", [])
        if srcs:
            df_src = pd.DataFrame(srcs)
            chart_src = (
                alt.Chart(df_src)
                .mark_arc(innerRadius=55, outerRadius=95, cornerRadius=6)
                .encode(
                    theta="count:Q",
                    color=alt.Color(
                        "source:N",
                        scale=alt.Scale(range=["#34D399", "#FBBF24", "#38BDF8"]),
                        legend=alt.Legend(orient="bottom", title=None, labelColor="#CBD5E1"),
                    ),
                    tooltip=["source", "count"],
                )
                .properties(height=240)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(chart_src, width="stretch")
            st.dataframe(df_src, width="stretch", hide_index=True)
        else:
            st.info("No source breakdown yet.")

    st.divider()
    st.subheader("Recent Background Text Analyses")
    recent = summary.get("recent_analyses", [])
    if recent:
        df_r = pd.DataFrame(
            [
                {
                    "Time": str(r["created_at"])[:19].replace("T", " "),
                    "Customer": r.get("contact_name") or r.get("phone"),
                    "Class": r.get("lead_score"),
                    "Intent": r.get("intent"),
                    "Sentiment": r.get("sentiment"),
                    "Keywords": ", ".join(r.get("keywords") or []),
                    "Summary": r.get("summary") or "",
                }
                for r in recent
            ]
        )
        st.dataframe(df_r, width="stretch", hide_index=True)
    else:
        st.info("No text analysis records yet.")


if auto_refresh and hasattr(st, "fragment"):
    @st.fragment(run_every=refresh_secs)
    def _auto_reports_fragment() -> None:
        _render_analytics_live()

    _auto_reports_fragment()
else:
    _render_analytics_live()

ui_theme.render_daily_verification_panel(api_client, key_prefix="reports")
