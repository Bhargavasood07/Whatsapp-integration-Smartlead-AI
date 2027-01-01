import httpx
import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("WhatsApp Inbox", icon="📥")
api_client.require_login()

ui_theme.render_hero(
    "WhatsApp Inbox & Excel Online Sync",
    "Browse real-time incoming & outgoing WhatsApp messages alongside Microsoft Graph Excel Online sync status",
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
    excel_st = api_client.get("/integrations/excel/status")
except Exception as exc:
    st.error(f"Could not load Excel integration status: {_err_txt(exc)}")
    excel_st = {}

c1, c2, c3, c4, c5 = st.columns(5)
search_q = c1.text_input("Search Customer Number / Name", placeholder="+9198... or Priya")
score_f = c2.selectbox("Lead Score", ["All", "Hot", "Warm", "Cold"])
excel_f = c3.selectbox("Excel Sync Status", ["All", "pending", "synced", "failed", "skipped"])
dir_f = c4.selectbox("Direction", ["All", "inbound", "outbound"])
use_dates = c5.checkbox("Filter by Date", value=False)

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
if excel_f != "All":
    params["excel_status"] = excel_f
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
connected = bool(excel_st.get("connected"))

ui_theme.render_kpi_cards(
    [
        {
            "label": "Total Messages",
            "value": summary.get("total", 0),
            "hint": f"{summary.get('inbound', 0)} incoming customer messages",
            "accent": "#38BDF8",
        },
        {
            "label": "Excel Synced",
            "value": summary.get("synced", 0),
            "hint": f"Table: {excel_st.get('ms_excel_table_name', 'WhatsAppMessages')}",
            "accent": "#34D399",
        },
        {
            "label": "Pending Sync",
            "value": summary.get("pending", 0),
            "hint": "Waiting for worker / OAuth" if summary.get("pending", 0) else "Queue empty",
            "accent": "#FBBF24",
        },
        {
            "label": "Failed Sync",
            "value": summary.get("failed", 0),
            "hint": "Retryable with 1 click" if summary.get("failed", 0) else "0 sync errors",
            "accent": "#EF4444" if summary.get("failed", 0) else "#34D399",
        },
    ]
)

tab_msgs, tab_excel = st.tabs(
    [
        f"📥 Incoming & Outgoing Messages ({len(items)})",
        "📊 Microsoft Excel Online Setup (Work / School Account)",
    ]
)

with tab_msgs:
    act1, act2, act3 = st.columns([1.4, 1.4, 3])
    if act1.button("🔄 Refresh Inbox"):
        st.rerun()
    if act2.button("⬆️ Sync Pending to Excel Now", type="primary"):
        try:
            res = api_client.post("/integrations/excel/sync-pending", {"limit": 100, "include_failed": True, "run_now": True})
            st.session_state["inbox_flash"] = (
                f"Excel Sync run: {res.get('synced', 0)} synced, {res.get('pending', 0)} pending, {res.get('failed', 0)} failed."
                + (f" Note: {res['last_error']}" if res.get("last_error") else "")
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Sync failed: {_err_txt(exc)}")

    if not items:
        st.info("No messages match the current filters.")
    else:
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
                    "Excel Sync Status": str(r.get("excel_sync_status") or "pending").title(),
                    "Sync Attempts": int(r.get("excel_sync_attempts") or 0),
                    "Last Error": r.get("excel_last_error") or "",
                }
                for r in items
            ]
        )
        st.dataframe(df, width="stretch", hide_index=True)

with tab_excel:
    st.subheader("Connect Microsoft 365 Excel Online (`WA-SmartLead-Messages.xlsx`)")
    st.warning(
        "Microsoft Graph's Excel Workbook REST API (`/workbook/tables/WhatsAppMessages/rows/add`) supports **Microsoft 365 Work / School (OneDrive for Business & SharePoint)** accounts, "
        "not personal consumer Outlook / Hotmail / OneDrive accounts."
    )
    st.write(
        {
            "Microsoft Graph OAuth Status": "Connected (Refresh Token Stored)" if connected else "Needs Authorization",
            "Excel Sync Enabled": excel_st.get("excel_sync_enabled", True),
            "Target Workbook": excel_st.get("ms_excel_file_path", "WA-SmartLead-Messages.xlsx"),
            "Formatted Excel Table": excel_st.get("ms_excel_table_name", "WhatsAppMessages"),
            "Columns": excel_st.get("columns", []),
        }
    )

    with st.form("excel_oauth_config_form"):
        e1, e2 = st.columns(2)
        ms_client_id = e1.text_input("Microsoft Entra Application (Client) ID", placeholder="Paste Client ID from Azure / Entra App Registration")
        ms_client_secret = e2.text_input("Client Secret (for Confidential Web App)", type="password", placeholder="Optional for Public Client; required for Web App")
        e3, e4 = st.columns(2)
        ms_tenant = e3.text_input("Tenant ID", value=excel_st.get("ms_tenant_id") or "organizations", help="Use 'organizations' or your Work/School Tenant GUID.")
        ms_redirect = e4.text_input("OAuth Redirect URI", value=excel_st.get("ms_redirect_uri") or "http://localhost:8000/integrations/excel/callback")
        e5, e6 = st.columns(2)
        ms_file = e5.text_input("Workbook Path in OneDrive for Business", value=excel_st.get("ms_excel_file_path") or "WA-SmartLead-Messages.xlsx")
        ms_table = e6.text_input("Formatted Table Name", value=excel_st.get("ms_excel_table_name") or "WhatsAppMessages")
        sync_enabled = st.checkbox("Automatically append new WhatsApp messages to Excel Online in background worker", value=bool(excel_st.get("excel_sync_enabled", True)))

        if st.form_submit_button("💾 Save Microsoft Excel Configuration", type="primary"):
            try:
                api_client.post(
                    "/integrations/excel/configure",
                    {
                        "excel_sync_enabled": sync_enabled,
                        "ms_client_id": ms_client_id.strip(),
                        "ms_client_secret": ms_client_secret.strip(),
                        "ms_tenant_id": ms_tenant.strip(),
                        "ms_redirect_uri": ms_redirect.strip(),
                        "ms_excel_file_path": ms_file.strip(),
                        "ms_excel_table_name": ms_table.strip(),
                    },
                )
                st.session_state["inbox_flash"] = "Microsoft Excel configuration saved."
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save Excel config: {_err_txt(exc)}")

    col_auth, col_prov = st.columns(2)
    if col_auth.button("🔐 Generate Microsoft Sign-In Link (`Files.ReadWrite`)"):
        try:
            auth = api_client.get("/integrations/excel/auth-url")
            st.markdown(f"[Click here to Authorize Microsoft 365 Work/School Account]({auth['auth_url']})")
            st.code(auth["auth_url"], language="text")
        except Exception as exc:
            st.error(f"Configure MS Client ID first: {_err_txt(exc)}")

    if col_prov.button("📄 Create / Verify `WA-SmartLead-Messages.xlsx` Workbook"):
        try:
            prov = api_client.post("/integrations/excel/provision-workbook", {})
            st.session_state["inbox_flash"] = f"Excel workbook status: {prov.get('status')} (created={prov.get('created')})."
            st.rerun()
        except Exception as exc:
            st.error(f"Workbook check failed: {_err_txt(exc)}")
