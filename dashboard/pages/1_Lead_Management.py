import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Lead Management", icon="📋")
api_client.require_login()

health = api_client.get_health_safe()
refresh_secs = ui_theme.live_refresh_seconds(health, default=2)
sheet_url = (health or {}).get("google_sheet_url") or "https://docs.google.com/spreadsheets/d/1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98/edit?gid=0#gid=0"

ui_theme.render_hero(
    "Lead Management & Google Sheet Intelligence",
    "WhatsApp leads analyzed via n8n & AI, stored in real time into your live Google Sheet (gid=0), and synchronized bidirectionally every ≤ 30s",
    '<span class="badge b-pos">Google Sheets Primary · ≤ 30s Two-Way Sync</span>',
)

if st.session_state.get("lead_flash"):
    st.success(st.session_state.pop("lead_flash"))

c_ctrl1, c_ctrl2, c_ctrl3, c_ctrl4, c_ctrl5 = st.columns([1.4, 1.1, 1.1, 1.2, 1.1])
auto_refresh = c_ctrl1.toggle(f"⚡ Auto-Refresh ({refresh_secs}s)", value=True, key="lm_auto_refresh")
score_filter = c_ctrl2.selectbox("Lead Classification", ["All", "Hot", "Warm", "Cold"])
stage_filter = c_ctrl3.selectbox("Conversion Stage", ["All", "Interested", "Negotiating", "Converted", "Lost"])
if c_ctrl4.button("🔄 Sync Google Sheet Now", width="stretch"):
    try:
        synced = api_client.post("/integrations/sheets/sync-now", {})
        st.session_state["lead_flash"] = (
            f"Google Sheet sync ({synced.get('status')}): "
            f"{synced.get('rows_synced', 0)} lead(s), {synced.get('messages_synced', 0)} message(s), "
            f"{synced.get('sheet_edits_applied', 0)} Sheet edit(s) applied to DB!"
        )
        st.rerun()
    except Exception as exc:
        st.error(f"Google Sheet sync failed: {exc}")
c_ctrl5.link_button("📊 Open Google Sheet", sheet_url, width="stretch")

search = st.text_input("Search leads", placeholder="Client, sender, phone, quality, delivery, service...")


@st.cache_data(ttl=15, show_spinner=False)
def _cached_leads_csv_bytes(cache_tag: str) -> bytes:
    _ = cache_tag
    return api_client.get_bytes("/integrations/sheets/export-csv")


def _render_live_sheets_and_leads() -> list[dict]:
    sheet_data: dict = {}
    try:
        sheet_data = api_client.get("/integrations/sheets/leads-analysis")
    except Exception as exc:
        st.warning(f"Google Sheet analysis preview temporarily unavailable: {exc}")

    sync_state = sheet_data.get("sync_state") or {}
    transport = sync_state.get("transport") or sheet_data.get("transport") or "needs_runtime_bridge"
    last_synced = sync_state.get("last_synced_at") or "Synced via connected Google Sheet plugin / awaiting 24/7 bridge"
    live_url = sheet_data.get("google_sheet_url") or sheet_url

    bar1, bar2 = st.columns([3.2, 1])
    speed_txt = ui_theme.format_analysis_speed_line(health, sheet_data.get("last_analysis_metrics"))
    bar1.caption(
        f"{speed_txt} · Live Google Sheet (`{sheet_data.get('lead_tab', 'WhatsAppLeads')}`): "
        f"**{sheet_data.get('total_leads', 0)} leads**, **{sheet_data.get('total_messages', 0)} messages** · "
        f"Last Synced: `{last_synced}`"
    )
    with bar2:
        try:
            csv_conn = api_client.backend_connection_info()
            csv_tag = f"{csv_conn.get('url', '')}:{sheet_data.get('total_leads', 0)}:{sheet_data.get('total_messages', 0)}:{last_synced}"
            csv_bytes = _cached_leads_csv_bytes(csv_tag)
            st.download_button(
                "⬇️ Download Leads CSV",
                data=csv_bytes,
                file_name="WA-SmartLead-GoogleSheet-Leads.csv",
                mime="text/csv",
                width="stretch",
            )
        except Exception:
            st.button("⬇️ Download Leads CSV", disabled=True, width="stretch")

    if sync_state.get("last_error") and transport == "needs_runtime_bridge":
        st.info(
            "For unattended 24/7 background pushes from the worker/n8n every 20s even when closed, "
            "connect either a **Google Apps Script Web App URL** or `credentials/google-service-account.json` in the setup box below."
        )

    ui_theme.render_kpi_cards(
        [
            {
                "label": "Total Google Sheet Leads",
                "value": sheet_data.get("total_leads", 0),
                "hint": f"{sheet_data.get('total_messages', 0)} logged chat messages",
                "accent": "#38BDF8",
            },
            {
                "label": "Hot Leads",
                "value": sheet_data.get("hot_count", 0),
                "hint": "Priority order / deadline intent",
                "accent": "#F43F5E",
            },
            {
                "label": "Warm Leads",
                "value": sheet_data.get("warm_count", 0),
                "hint": "Pricing / customisation quotes",
                "accent": "#F59E0B",
            },
            {
                "label": "Cold Leads",
                "value": sheet_data.get("cold_count", 0),
                "hint": "Catalog / nurturing inquiries",
                "accent": "#60A5FA",
            },
        ]
    )

    if sheet_data.get("total_leads", 0) > 0:
        with st.expander("📊 Google Sheet Live Analysis (Service Demand, Delivery Modes & Urgency)", expanded=True):
            ch1, ch2, ch3 = st.columns(3)
            with ch1:
                st.markdown("**Service Needed Breakdown**")
                svc_map = sheet_data.get("by_service") or {}
                if svc_map:
                    st.bar_chart(pd.DataFrame({"Leads": list(svc_map.values())}, index=list(svc_map.keys())))
            with ch2:
                st.markdown("**Delivery Through Distribution**")
                dlv_map = sheet_data.get("by_delivery") or {}
                if dlv_map:
                    st.bar_chart(pd.DataFrame({"Leads": list(dlv_map.values())}, index=list(dlv_map.keys())))
            with ch3:
                st.markdown("**Order Attribute Extraction Coverage**")
                cov = sheet_data.get("field_coverage") or {}
                if cov:
                    cov_df = pd.DataFrame([{"Field": k, "Populated Leads": v} for k, v in cov.items()])
                    st.dataframe(cov_df, width="stretch", hide_index=True, height=230)

            urgent_rows = sheet_data.get("urgent_leads") or []
            if urgent_rows:
                st.markdown("**🔥 Priority / Deadline Leads Analyzed From Google Sheet**")
                st.dataframe(pd.DataFrame(urgent_rows), width="stretch", hide_index=True)

    params = {}
    if score_filter != "All":
        params["score"] = score_filter
    if stage_filter != "All":
        params["stage"] = stage_filter

    try:
        leads_list = api_client.get("/leads", params=params).get("items", [])
    except Exception as exc:
        st.error(f"Failed to load leads: {exc}")
        return []

    if search.strip():
        q = search.strip().lower()
        leads_list = [
            l
            for l in leads_list
            if any(
                q in str(l.get(k) or "").lower()
                for k in (
                    "name",
                    "client_name",
                    "sender_name",
                    "phone",
                    "product_interest",
                    "service_needed",
                    "quality",
                    "delivery_through",
                    "rate",
                    "quantity",
                    "target_date",
                    "order_size",
                    "order_label",
                )
            )
            or any(q in kw.lower() for kw in (l.get("keywords") or []))
        ]

    st.session_state["cached_leads_for_edit"] = leads_list
    if not leads_list:
        st.info("No leads match the current filters.")
        return []

    tab_cards, tab_table, tab_sheet = st.tabs(
        ["📇 Card View", "📊 Complete Order Table", f"📗 Live Google Sheet (`{sheet_data.get('lead_tab', 'WhatsAppLeads')}`)"]
    )

    with tab_cards:
        for lead_item in leads_list:
            ui_theme.render_lead_card(lead_item)

    with tab_table:
        df = pd.DataFrame(
            [
                {
                    "Order List": l.get("order_label") or f"Order #{l.get('order_number') or 1}",
                    "Classification": l.get("score"),
                    "Client Name": l.get("client_name") or l.get("name") or "-",
                    "Sender Name": l.get("sender_name") or l.get("name") or "-",
                    "Phone": l.get("phone"),
                    "Order Quantity": l.get("quantity") or "-",
                    "Rate": l.get("rate") or "-",
                    "Quality": l.get("quality") or "-",
                    "Time Due": l.get("target_date") or "-",
                    "Size of Order": l.get("order_size") or "-",
                    "Service Needed": l.get("service_needed") or l.get("product_interest") or "-",
                    "Delivery Through": l.get("delivery_through") or "-",
                    "Stage": l.get("stage"),
                    "Urgency": (l.get("urgency") or "-").title(),
                    "Intent": l.get("latest_intent") or "-",
                    "Messages": int(l.get("message_count") or 0),
                    "Last Message": (l.get("last_message_body") or "-")[:120],
                    "Last Interaction": str(l.get("last_interaction_at") or l.get("updated_at"))[:16].replace("T", " "),
                }
                for l in leads_list
            ]
        )
        st.dataframe(df, width="stretch", hide_index=True)

    with tab_sheet:
        st.markdown(f"[Open Live Google Sheet (gid=0)]({live_url})")
        sheet_rows = sheet_data.get("rows") or []
        if sheet_rows:
            sh_df = pd.DataFrame(sheet_rows)
            if score_filter != "All" and "Lead Score" in sh_df.columns:
                sh_df = sh_df[sh_df["Lead Score"] == score_filter]
            if stage_filter != "All" and "Stage" in sh_df.columns:
                sh_df = sh_df[sh_df["Stage"] == stage_filter]
            st.caption("Canonical Google Sheet rows (`WhatsAppLeads`):")
            st.dataframe(sh_df, width="stretch", hide_index=True)
        else:
            st.info("No Google Sheet rows yet. Click **🔄 Sync Google Sheet Now** or send a WhatsApp message.")

        msg_rows = sheet_data.get("recent_messages") or []
        if msg_rows:
            st.caption("Recent entries synced for `WhatsAppMessages` tab:")
            st.dataframe(pd.DataFrame(msg_rows), width="stretch", hide_index=True)

    return leads_list


if auto_refresh and hasattr(st, "fragment"):
    @st.fragment(run_every=refresh_secs)
    def _auto_live_section() -> None:
        _render_live_sheets_and_leads()

    _auto_live_section()
else:
    _render_live_sheets_and_leads()

leads = st.session_state.get("cached_leads_for_edit") or []
if leads:
    st.divider()
    st.subheader("Update Lead Classification, Order Attributes & Google Sheet Record")
    lead_by_id = {l["id"]: l for l in leads}
    chosen_id = st.selectbox(
        "Select order / lead row to edit",
        list(lead_by_id.keys()),
        format_func=lambda lid: (
            f"{lead_by_id[lid].get('order_label') or 'Order #1'} · "
            f"{lead_by_id[lid].get('client_name') or lead_by_id[lid].get('name') or lead_by_id[lid]['phone']} "
            f"· {lead_by_id[lid]['phone']} ({lead_by_id[lid]['score']} · {lead_by_id[lid]['stage']})"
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

        f1, f2, f3 = st.columns(3)
        client_name_in = f1.text_input("Client Name", value=lead.get("client_name") or lead.get("name") or "")
        sender_name_in = f2.text_input("Sender Name", value=lead.get("sender_name") or lead.get("name") or "")
        qty_in = f3.text_input("Order Quantity", value=lead.get("quantity") or "")

        f4, f5, f6 = st.columns(3)
        rate_in = f4.text_input("Rate", value=lead.get("rate") or "")
        quality_in = f5.text_input("Quality", value=lead.get("quality") or "")
        due_in = f6.text_input("Time Due", value=lead.get("target_date") or "")

        f7, f8, f9 = st.columns(3)
        size_in = f7.text_input("Size of Order", value=lead.get("order_size") or "")
        service_in = f8.text_input(
            "Service Needed",
            value=lead.get("service_needed") or lead.get("product_interest") or "",
        )
        delivery_in = f9.text_input("Delivery Through", value=lead.get("delivery_through") or "")

        notes = st.text_area("Owner Business Notes & Decisions", value=lead.get("notes") or "")

        if st.form_submit_button("💾 Save Changes & Update Google Sheet", type="primary"):
            api_client.patch(
                f"/leads/{lead['id']}",
                {
                    "score": new_score,
                    "stage": new_stage,
                    "followup_status": new_fu,
                    "client_name": client_name_in.strip() or None,
                    "sender_name": sender_name_in.strip() or None,
                    "quantity": qty_in.strip() or None,
                    "rate": rate_in.strip() or None,
                    "quality": quality_in.strip() or None,
                    "target_date": due_in.strip() or None,
                    "order_size": size_in.strip() or None,
                    "service_needed": service_in.strip() or None,
                    "product_interest": service_in.strip() or None,
                    "delivery_through": delivery_in.strip() or None,
                    "notes": notes,
                },
            )
            st.session_state["lead_flash"] = "Lead and Google Sheet record updated successfully."
            st.rerun()

ui_theme.render_daily_verification_panel(api_client, key_prefix="leads")

with st.expander("🔌 Configure 24/7 Google Sheet Auto-Sync Bridge (≤ 30s Two-Way Sync)", expanded=False):
    import urllib.parse

    active_user_email = str((health or {}).get("workspace_email") or st.session_state.get("owner_email") or "owner@omission.in").strip().lower()
    active_user_wa = str((health or {}).get("wa_business_number") or "").strip()
    st.caption(
        f"Editing spreadsheet settings for active user **`{active_user_email}`** "
        f"(WhatsApp Number: **`{active_user_wa or 'Not Set'}`**). Switch users or manage numbers anytime on **Users and Sheets**."
    )
    if st.button("🆕 Create Brand-New Google Spreadsheet for Active User", key="lm_create_new_sheet_btn"):
        try:
            cres = api_client.post(f"/workspaces/{urllib.parse.quote(active_user_email, safe='')}/create-sheet", {})
            st.cache_data.clear()
            if cres.get("created_remote"):
                st.session_state["lead_flash"] = cres.get("message") or "Created a brand-new Google Sheet for this user!"
                st.rerun()
            else:
                st.info(cres.get("message") or "Create a sheet at sheets.new, paste URL below, and Save.")
                st.link_button("Open Google Sheets (sheets.new)", "https://sheets.new")
        except Exception as exc:
            st.error(f"Could not create new Google Sheet: {exc}")

    try:
        sh_status = api_client.get("/integrations/sheets/status")
    except Exception:
        sh_status = {}
    st.write(
        {
            "Google Sheet ID": sh_status.get("google_sheet_id"),
            "Google Sheet URL": sh_status.get("google_sheet_url"),
            "Lead Tab (gid=0)": sh_status.get("lead_tab"),
            "Messages Tab": sh_status.get("messages_tab"),
            "Analytics Tab": sh_status.get("analytics_tab"),
            "Runtime Transport": sh_status.get("transport"),
            "Service Account JSON Exists": sh_status.get("service_account_configured"),
            "Apps Script Web App Set": sh_status.get("apps_script_configured"),
            "Sync Interval (sec)": sh_status.get("sync_interval_seconds"),
            "Website Auto-Refresh (sec)": sh_status.get("dashboard_refresh_seconds"),
            "Excel Sync Disabled": not bool(sh_status.get("excel_sync_enabled")),
        }
    )
    with st.form("sheets_bridge_config_form"):
        b1, b2 = st.columns(2)
        in_sheet = b1.text_input("Google Sheet URL or ID", value=sh_status.get("google_sheet_url") or sheet_url)
        in_tab = b2.text_input("Primary Sheet Tab (gid=0)", value=sh_status.get("lead_tab") or "WhatsAppLeads")
        b3, b4 = st.columns(2)
        in_gas_url = b3.text_input("Google Apps Script Web App URL (optional for zero-Cloud 24/7 sync)", placeholder="https://script.google.com/macros/s/.../exec")
        in_gas_sec = b4.text_input("Apps Script Shared Secret (optional)", type="password")
        b5, b6, b7 = st.columns(3)
        in_interval = b5.number_input("Google Sheet Auto-Sync (sec, ≤ 30)", min_value=5, max_value=30, value=int(sh_status.get("sync_interval_seconds") or 20))
        in_dash = b6.number_input("Website Auto-Refresh (sec, 2-30)", min_value=2, max_value=30, value=int(sh_status.get("dashboard_refresh_seconds") or 2))
        in_auto = b7.checkbox("Enable 2-Way Auto-Sync", value=bool(sh_status.get("auto_sync_enabled", True)))
        if st.form_submit_button("💾 Save Google Sheet Auto-Sync Config", type="primary"):
            try:
                api_client.post(
                    "/integrations/sheets/configure",
                    {
                        "google_sheet_id": in_sheet.strip(),
                        "google_sheet_tab": in_tab.strip() or "WhatsAppLeads",
                        "google_apps_script_url": in_gas_url.strip(),
                        "google_apps_script_secret": in_gas_sec.strip(),
                        "google_sheet_auto_sync_enabled": in_auto,
                        "google_sheet_sync_interval_seconds": int(in_interval),
                        "dashboard_refresh_seconds": int(in_dash),
                        "excel_sync_enabled": False,
                    },
                )
                st.session_state["lead_flash"] = "Google Sheet auto-sync settings saved cleanly!"
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save settings: {exc}")

    if st.checkbox("Show Copy-Paste Google Apps Script (`Code.gs`) for 24/7 No-Cloud Two-Way Sync", value=False):
        try:
            gas_info = api_client.get("/integrations/sheets/apps-script-code")
            st.caption("In your Google Sheet: **Extensions → Apps Script** → paste this code → **Deploy → New deployment → Web app (Anyone)** → paste URL above.")
            st.code(gas_info.get("code") or "", language="javascript")
        except Exception as exc:
            st.warning(f"Could not load Apps Script template: {exc}")
