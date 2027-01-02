import altair as alt
import httpx
import pandas as pd
import streamlit as st
import urllib.parse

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
                        WhatsApp Chat Analysis &amp; Google Sheet Lead Intelligence Console
                    </p>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )
        tab_signin, tab_register = st.tabs(["🔐 Sign In", "➕ Create New User"])
        with tab_signin:
            with st.form("login_form"):
                email = st.text_input("Owner / User Email", placeholder="owner@omission.in")
                password = st.text_input("Password", type="password", placeholder="Enter password")
                if st.form_submit_button("Sign In to SmartLead", type="primary", width="stretch"):
                    clean_email = email.strip()
                    try:
                        data = api_client.login(clean_email, password)
                        st.session_state["token"] = data["access_token"]
                        st.session_state["owner_email"] = clean_email
                        st.rerun()
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code == 401:
                            st.error("Invalid email or password.")
                        else:
                            st.error(f"Sign-in error (HTTP {exc.response.status_code}): {exc.response.text[:200]}")
                    except Exception as exc:
                        st.error(f"Backend connection error: {exc}")
        with tab_register:
            with st.form("create_user_login_form"):
                reg_email = st.text_input("User Email", placeholder="user2@omission.in")
                reg_name = st.text_input("Display Name", placeholder="Sales Rep / Store 2")
                reg_pwd = st.text_input("Password", type="password", placeholder="Minimum 4 characters")
                reg_wa = st.text_input("WhatsApp Business Number (with country code)", placeholder="+91 98XXXXXXXX")
                reg_sheet = st.text_input(
                    "New Google Spreadsheet URL or ID (leave blank to auto-create)",
                    placeholder="https://docs.google.com/spreadsheets/d/...",
                )
                reg_auto = st.checkbox("Auto-create a brand-new Google Sheet automatically", value=True)
                if st.form_submit_button("✨ Create User & Sign In", type="primary", width="stretch"):
                    try:
                        res = api_client.register(
                            reg_email,
                            reg_pwd,
                            display_name=reg_name,
                            wa_business_number=reg_wa,
                            google_sheet_id=reg_sheet,
                            auto_create_sheet=reg_auto,
                        )
                        st.session_state["token"] = res["access_token"]
                        ws_info = res.get("workspace") or {}
                        st.session_state["owner_email"] = ws_info.get("email") or reg_email.strip().lower()
                        if res.get("created_remote_sheet"):
                            st.session_state["overview_flash"] = (
                                f"Account created with WhatsApp `{ws_info.get('wa_business_number') or 'unset'}` "
                                f"and brand-new Google Sheet `{ws_info.get('google_sheet_id')}`!"
                            )
                        else:
                            st.session_state["overview_flash"] = (
                                f"Account created for `{st.session_state['owner_email']}`! "
                                "Visit 'Users and Sheets' or expand User Settings below to assign/create a Google Sheet URL."
                            )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not create user: {api_client.format_http_error(exc)}")
    st.stop()

try:
    health = api_client.get("/health")
    ui_theme.render_sidebar(health)
except httpx.HTTPStatusError as exc:
    ui_theme.render_sidebar()
    if exc.response.status_code == 401:
        st.session_state.pop("token", None)
        st.rerun()
    st.error(f"Could not reach FastAPI backend: {exc}")
    st.stop()
except Exception as exc:
    ui_theme.render_sidebar()
    st.error(f"Could not reach FastAPI backend: {exc}")
    st.stop()

conn_info = api_client.backend_connection_info()
refresh_secs = ui_theme.live_refresh_seconds(health, default=2)
sheet_url = health.get("google_sheet_url") or ""

hero_badges = '<span class="badge b-pos">Manual Chat Mode · Zero Auto-Replies</span>'
if sheet_url:
    hero_badges += '<span class="badge b-pos">Google Sheet Sync ≤ 30s</span>'
if conn_info.get("is_cloud") and conn_info.get("is_embedded"):
    hero_badges += '<span class="badge b-warm">Cloud Standalone Preview · Bridge Recommended</span>'
elif health.get("local_demo_mode"):
    hero_badges += '<span class="badge b-warm">Local Preview Mode</span>'

ui_theme.render_hero(
    "O-Mission Crafting | SmartLead",
    "Real-time WhatsApp analysis, Hot / Warm / Cold bifurcation & 2-way Google Sheet sync within 30s",
    hero_badges,
)

if conn_info.get("fallback_reason"):
    st.warning(conn_info["fallback_reason"])

if st.session_state.get("overview_flash"):
    st.success(st.session_state.pop("overview_flash"))

active_ws_email = str(health.get("workspace_email") or st.session_state.get("owner_email") or "").strip().lower()
active_wa_num = str(health.get("wa_business_number") or "").strip()
active_sheet_id = str(health.get("google_sheet_id") or "").strip()

with st.expander(
    f"👤 User Settings · `{active_ws_email}` | 📱 WhatsApp: `{active_wa_num or 'Not Set'}` | 📊 Sheet: `{active_sheet_id[:16] + '...' if len(active_sheet_id) > 16 else (active_sheet_id or 'Needs New Sheet')}`",
    expanded=False,
):
    try:
        cur_ws = (api_client.get("/workspaces/current").get("workspace") or {})
    except Exception:
        cur_ws = {
            "email": active_ws_email,
            "wa_business_number": active_wa_num,
            "google_sheet_url": sheet_url,
            "google_sheet_id": active_sheet_id,
            "openwa_session_id": "",
        }
    q_c1, q_c2 = st.columns([2.2, 1.2])
    q_c1.caption("Change this user's WhatsApp Business Number or assign a new Google Spreadsheet URL, then click **Save**.")
    if q_c2.button("🆕 Create New Spreadsheet", key="ov_create_sheet_btn", width="stretch"):
        try:
            cres = api_client.post(f"/workspaces/{urllib.parse.quote(active_ws_email, safe='')}/create-sheet", {})
            if cres.get("created_remote"):
                st.cache_data.clear()
                st.session_state["overview_flash"] = cres.get("message") or "Created brand-new Google Spreadsheet & saved!"
                st.rerun()
            else:
                st.info(cres.get("message") or "Paste your new Google Sheet URL below and click Save Changes.")
                st.link_button("Open Google Sheets (sheets.new)", "https://sheets.new")
        except Exception as exc:
            st.error(f"Could not create spreadsheet: {api_client.format_http_error(exc)}")

    with st.form("overview_workspace_quick_edit"):
        oe1, oe2, oe3 = st.columns([1.2, 1.8, 1.0])
        new_wa_in = oe1.text_input(
            "WhatsApp Business Number",
            value=cur_ws.get("wa_business_number") or active_wa_num,
            placeholder="+919876543210",
        )
        new_sheet_in = oe2.text_input(
            "User's Google Spreadsheet URL or ID",
            value=cur_ws.get("google_sheet_url") or cur_ws.get("google_sheet_id") or sheet_url,
            placeholder="https://docs.google.com/spreadsheets/d/...",
        )
        new_sid_in = oe3.text_input(
            "OpenWA Session ID",
            value=cur_ws.get("openwa_session_id") or "",
            placeholder="smartlead / wa_user2",
        )
        if st.form_submit_button("💾 Save WhatsApp Number & Spreadsheet Changes", type="primary"):
            try:
                api_client.put(
                    "/workspaces/current",
                    {
                        "wa_business_number": new_wa_in.strip(),
                        "google_sheet_id": new_sheet_in.strip(),
                        "openwa_session_id": new_sid_in.strip() or None,
                    },
                )
                st.cache_data.clear()
                st.session_state["overview_flash"] = (
                    f"Saved changes for `{active_ws_email}`: WhatsApp `{new_wa_in.strip() or 'unset'}`, "
                    f"Spreadsheet updated!"
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save changes: {api_client.format_http_error(exc)}")

if conn_info.get("is_cloud") or conn_info.get("is_embedded"):
    with st.expander(
        "🌐 Cloud Bridge · Connect Live Localhost Backend (:8000) for Real WhatsApp & Google Sheet Data"
        if conn_info.get("is_embedded")
        else f"🌐 Connected Live Remote Backend: `{conn_info.get('url')}`",
        expanded=False,
    ):
        st.caption(
            "Streamlit Cloud runs in an isolated container and cannot directly reach `localhost:8000`, `localhost:2785` (OpenWA), "
            "or local Google OAuth unless bridged. Point `API_BASE_URL` in Streamlit Secrets (or enter a live HTTPS tunnel URL below) "
            "to mirror `http://127.0.0.1:8501/` 1:1 with real WhatsApp chats, OpenWA status & Google Sheet sync."
        )
        with st.form("cloud_live_bridge_form"):
            b1, b2 = st.columns([2.2, 1.2])
            bridge_url = b1.text_input(
                "Live Backend HTTPS URL (e.g. Cloudflare Tunnel to port 8000)",
                value=st.session_state.get("live_api_base_url") or "",
                placeholder="https://your-api-tunnel.trycloudflare.com",
            )
            bridge_pwd = b2.text_input(
                "Confirm Password (to authenticate on remote backend)",
                type="password",
                placeholder="Optional if same JWT",
            )
            c_btn1, c_btn2 = st.columns([1.4, 1.0])
            if c_btn1.form_submit_button("🔌 Connect Live Backend", type="primary"):
                ok, msg = api_client.connect_live_backend_url(
                    bridge_url,
                    email=st.session_state.get("owner_email") or "owner@omission.in",
                    password=bridge_pwd,
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)
            if c_btn2.form_submit_button("Reset to Cloud Embedded"):
                st.session_state.pop("live_api_base_url", None)
                api_client.clear_backend_cache()
                st.rerun()

ctrl1, ctrl2, ctrl3 = st.columns([1.8, 1.3, 1.3])
auto_refresh = ctrl1.toggle(f"⚡ Auto-Refresh Overview ({refresh_secs}s)", value=True, key="overview_auto_refresh")
if ctrl2.button("🔄 Sync Two-Way with Google Sheet", width="stretch"):
    try:
        res = api_client.post("/integrations/sheets/sync-now", {})
        st.success(f"Synced {res.get('rows_synced', 0)} lead(s) & {res.get('messages_synced', 0)} message(s) ({res.get('status')}).")
    except Exception as exc:
        st.warning(f"Sync check: {exc}")
if sheet_url:
    ctrl3.link_button("📊 Open Google Sheet", sheet_url, width="stretch")


def _render_overview_live() -> None:
    try:
        summary = api_client.get("/analytics/summary")
        leads = api_client.get("/leads").get("items", [])
        sheet_st = api_client.get("/integrations/sheets/status")
    except Exception as exc:
        st.error(f"Could not refresh dashboard metrics: {exc}")
        return

    ov = summary.get("overview", {})
    total = ov.get("total_leads", 0)
    hot = ov.get("hot_leads", 0)
    warm = ov.get("warm_leads", 0)
    cold = ov.get("cold_leads", 0)
    other = ov.get("other_leads", warm + cold)
    converted = ov.get("stage_converted", 0)
    conv_rate = f"{round((converted / total) * 100, 1)}%" if total else "0%"

    last_state = sheet_st.get("last_sync_state") or {}
    speed_txt = ui_theme.format_analysis_speed_line(health, sheet_st.get("last_analysis_metrics"))
    st.caption(
        f"{speed_txt} · Website Refresh: **{refresh_secs}s** · "
        f"Google Sheet (`{sheet_st.get('lead_tab', 'WhatsAppLeads')}`) Synced: `{last_state.get('last_synced_at') or 'Live'} `"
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


if auto_refresh and hasattr(st, "fragment"):
    @st.fragment(run_every=refresh_secs)
    def _auto_overview_fragment() -> None:
        _render_overview_live()

    _auto_overview_fragment()
else:
    _render_overview_live()

ui_theme.render_quick_verification_downloads(api_client, key_prefix="home_verify")
