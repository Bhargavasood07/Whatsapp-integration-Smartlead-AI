import httpx
import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("WhatsApp Inbox", icon="📥")
api_client.require_login()

health = api_client.get_health_safe()
sheet_url = (health or {}).get("google_sheet_url") or "https://docs.google.com/spreadsheets/d/1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98/edit?gid=0#gid=0"

ui_theme.render_hero(
    "WhatsApp Inbox & Google Sheet Sync",
    "Messages stream from OpenWA → n8n → SmartLead DB and synchronize automatically into Google Sheets (WhatsAppMessages & WhatsAppLeads) within 30s.",
    '<span class="badge b-pos">Live Database Feed · Google Sheets Sync ≤ 30s</span>',
)

if st.session_state.get("inbox_flash"):
    st.success(st.session_state.pop("inbox_flash"))


def _err_txt(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            detail = exc.response.json().get("detail")
            if detail:
                return str(detail)
        except Exception:
            pass
    return str(exc)


try:
    sheet_st = api_client.get("/integrations/sheets/status")
except Exception as exc:
    st.error(f"Could not load Google Sheet integration status: {_err_txt(exc)}")
    sheet_st = {}

c1, c2, c3, c4 = st.columns([1.8, 1, 1, 1])
search_q = c1.text_input("Search Customer Number / Name", placeholder="+9198... or Priya")
score_f = c2.selectbox("Lead Score", ["All", "Hot", "Warm", "Cold"])
dir_f = c3.selectbox("Direction", ["All", "inbound", "outbound"])
use_dates = c4.checkbox("Filter by Date", value=False)

date_from = None
date_to = None
if use_dates:
    d_col1, d_col2 = st.columns(2)
    date_from = d_col1.date_input("From Date").isoformat()
    date_to = d_col2.date_input("To Date").isoformat()

params = {"limit": 200}
if search_q.strip():
    params["search"] = search_q.strip()
if score_f != "All":
    params["score"] = score_f
if dir_f != "All":
    params["direction"] = dir_f
if date_from:
    params["date_from"] = date_from
if date_to:
    params["date_to"] = date_to

try:
    inbox = api_client.get("/chats/messages/inbox", params=params)
except Exception as exc:
    st.error(f"Could not load WhatsApp messages: {_err_txt(exc)}")
    st.stop()

items = inbox.get("items", [])
summary = inbox.get("summary") or {}
last_state = sheet_st.get("last_sync_state") or {}
live_sheet_url = sheet_st.get("google_sheet_url") or sheet_url

ui_theme.render_kpi_cards(
    [
        {
            "label": "Total Messages",
            "value": summary.get("total", 0),
            "hint": f"{summary.get('inbound', 0)} incoming customer messages",
            "accent": "#38BDF8",
        },
        {
            "label": "Google Sheet Synced",
            "value": last_state.get("messages_synced", summary.get("sheet_synced", 0)),
            "hint": f"Tab: {sheet_st.get('messages_tab', 'WhatsAppMessages')}",
            "accent": "#34D399",
        },
        {
            "label": "Sheet Auto-Sync",
            "value": f"{sheet_st.get('sync_interval_seconds', 20)}s",
            "hint": f"Transport: {sheet_st.get('transport', 'ready')}",
            "accent": "#FBBF24",
        },
        {
            "label": "Edits Pulled Back",
            "value": last_state.get("sheet_edits_applied", 0),
            "hint": f"Last: {last_state.get('last_synced_at') or 'Live'}",
            "accent": "#F59E0B",
        },
    ]
)

tab_msgs, tab_sheet = st.tabs(
    [
        f"📥 Incoming & Outgoing Messages ({len(items)})",
        "📊 Google Sheet Two-Way Sync Settings",
    ]
)

with tab_msgs:
    act1, act2, act3, act4 = st.columns([1.6, 1.8, 1.4, 1.4])
    if act1.button("🔄 Refresh & Catch Up OpenWA", width="stretch"):
        try:
            sync_res = api_client.post("/automation/sync-openwa-inbox", {})
            st.session_state["inbox_flash"] = (
                f"OpenWA sync ({sync_res.get('status', 'ok')}): "
                f"{sync_res.get('messages_inserted', 0)} new messages caught up, "
                f"{sync_res.get('contacts_repaired', 0)} contacts resolved."
            )
        except Exception as exc:
            st.warning(f"OpenWA catch-up skipped: {_err_txt(exc)}")
        else:
            st.rerun()
    if act2.button("📊 Sync Two-Way with Google Sheet", type="primary", width="stretch"):
        try:
            res = api_client.post("/integrations/sheets/sync-now", {})
            st.session_state["inbox_flash"] = (
                f"Google Sheet sync ({res.get('status')}): {res.get('rows_synced', 0)} lead(s), "
                f"{res.get('messages_synced', 0)} message(s), {res.get('sheet_edits_applied', 0)} Sheet edit(s) pulled."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Google Sheet sync failed: {_err_txt(exc)}")

    act3.link_button("📗 Open Google Sheet", live_sheet_url, width="stretch")
    inbox_refresh_sec = ui_theme.live_refresh_seconds(health, default=2)
    auto_live = act4.toggle(f"Live Auto-Refresh ({inbox_refresh_sec}s)", value=True, key="inbox_auto_live")

    @st.fragment(run_every=inbox_refresh_sec if auto_live else None)
    def _render_live_inbox_table() -> None:
        try:
            fresh_inbox = api_client.get("/chats/messages/inbox", params=params)
        except Exception as exc:
            st.error(f"Could not load WhatsApp messages: {_err_txt(exc)}")
            return
        fresh_items = fresh_inbox.get("items", [])
        fresh_summary = fresh_inbox.get("summary") or {}
        st.caption(
            f"{ui_theme.format_analysis_speed_line(health)} · Live DB Inbox: {fresh_summary.get('total', 0)} messages "
            f"({fresh_summary.get('inbound', 0)} incoming)"
        )
        if not fresh_items:
            st.info("No WhatsApp messages match the current filters.")
            return
        df = pd.DataFrame(
            [
                {
                    "Message ID": r.get("message_id"),
                    "Customer Name": r.get("customer_name") or "-",
                    "Phone Number": r.get("phone_number") or "-",
                    "Message": r.get("body") or "",
                    "Message Type": r.get("message_type") or "text",
                    "Direction": r.get("direction") or "inbound",
                    "Received At": str(r.get("received_at") or "")[:19].replace("T", " "),
                    "Lead Score": r.get("lead_score") or "Cold",
                    "Google Sheet Sync": str(r.get("google_sheet_sync_status") or "pending").title(),
                    "Sheet Synced At": str(r.get("google_sheet_synced_at") or "-")[:19].replace("T", " "),
                }
                for r in fresh_items
            ]
        )
        st.dataframe(df, width="stretch", hide_index=True)

    _render_live_inbox_table()

with tab_sheet:
    st.subheader("Live Google Sheet Destination (`1X5VmNqhYG5nLYN5sh8kscA0s3gDMBWCrby4UCrdtt98`)")
    st.write(
        {
            "Google Sheet URL": live_sheet_url,
            "Leads Tab (gid=0)": sheet_st.get("lead_tab", "WhatsAppLeads"),
            "Messages Tab": sheet_st.get("messages_tab", "WhatsAppMessages"),
            "Analytics Tab": sheet_st.get("analytics_tab", "AnalyticsSummary"),
            "Runtime Transport": sheet_st.get("transport"),
            "Last Synced At": last_state.get("last_synced_at") or "Not yet run in worker",
            "Last Status": last_state.get("status") or "ready",
            "Auto-Sync Interval (sec)": sheet_st.get("sync_interval_seconds", 20),
            "Excel Writing Disabled": not bool(sheet_st.get("excel_sync_enabled")),
        }
    )
    st.info(
        "Entries are no longer stored in Excel (`EXCEL_SYNC_ENABLED=false`). All leads, extracted order details, "
        "messages, and summaries are routed to your Google Sheet. Open **Lead Management** to configure a 24/7 "
        "Apps Script Web App URL or Service Account JSON if running headless outside Antigravity."
    )
