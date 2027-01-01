import httpx
import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("WhatsApp Inbox", icon="📥")
api_client.require_login()

ui_theme.render_hero(
    "WhatsApp Inbox & Excel Online Sync",
    "Messages are stored in the database first. Microsoft Excel Online synchronization runs independently.",
    '<span class="badge b-pos">Live Database Feed · Durable Excel Outbox</span>',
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
            "hint": f"Table: {excel_st.get('table', 'WhatsAppMessages')}",
            "accent": "#34D399",
        },
        {
            "label": "Pending Sync",
            "value": summary.get("pending", 0),
            "hint": "Queued for Excel connection" if summary.get("pending", 0) else "Queue empty",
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
        "📊 Connect Microsoft Excel Online (Work / School Account)",
    ]
)

with tab_msgs:
    act1, act2, act3 = st.columns([1.4, 1.8, 3])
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
        st.info("No WhatsApp messages match the current filters.")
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
    st.subheader("Connect Microsoft Excel Online (`WA-SmartLead-Messages.xlsx`)")
    if connected:
        st.success(
            f"Microsoft Excel Online connected · Workbook: {excel_st.get('workbook', 'WA-SmartLead-Messages.xlsx')} "
            + (f"({excel_st['account_email']})" if excel_st.get("account_email") else "")
        )
    else:
        st.warning(
            "Microsoft Graph's Excel Workbook REST API supports **Microsoft 365 Work / School (OneDrive for Business / SharePoint)** accounts, "
            "not personal Outlook / Hotmail / OneDrive accounts."
        )

    st.write(
        {
            "Microsoft OAuth Status": "Connected (Encrypted Refresh Token in DB)" if connected else "Needs Authorization",
            "Excel Sync Enabled": excel_st.get("excel_sync_enabled", True),
            "Fernet Encryption Key": "Configured" if excel_st.get("has_encryption_key") else "Auto-generated on save",
            "Workbook Path": excel_st.get("workbook", "WA-SmartLead-Messages.xlsx"),
            "Formatted Table": excel_st.get("table", "WhatsAppMessages"),
            "Columns": excel_st.get("columns", []),
        }
    )

    with st.expander("1. Configure Microsoft Entra Application (`EXCEL_CLIENT_ID`)", expanded=not bool(excel_st.get("oauth_app_configured"))):
        with st.form("excel_oauth_config_form"):
            e1, e2 = st.columns(2)
            excel_client_id = e1.text_input("Microsoft Entra Client ID (`EXCEL_CLIENT_ID`)", placeholder="Paste Application (client) ID from Entra ID")
            excel_tenant = e2.text_input("Tenant ID (`EXCEL_TENANT_ID`)", value=excel_st.get("excel_tenant_id") or "organizations")
            e3, e4 = st.columns(2)
            excel_wb = e3.text_input("Workbook Path (`EXCEL_WORKBOOK_PATH`)", value=excel_st.get("workbook") or "WA-SmartLead-Messages.xlsx")
            excel_tbl = e4.text_input("Formatted Table Name (`EXCEL_TABLE_NAME`)", value=excel_st.get("table") or "WhatsAppMessages")
            sync_enabled = st.checkbox(
                "Automatically sync new WhatsApp messages to Excel Online in background worker",
                value=bool(excel_st.get("excel_sync_enabled", True)),
            )

            if st.form_submit_button("💾 Save Excel Settings (Auto-Generates Fernet Key if Unset)", type="primary"):
                try:
                    api_client.post(
                        "/integrations/excel/configure",
                        {
                            "excel_sync_enabled": sync_enabled,
                            "excel_client_id": excel_client_id.strip(),
                            "excel_tenant_id": excel_tenant.strip(),
                            "excel_workbook_path": excel_wb.strip(),
                            "excel_table_name": excel_tbl.strip(),
                            "auto_generate_encryption_key": True,
                        },
                    )
                    st.session_state["inbox_flash"] = "Microsoft Excel Online configuration saved."
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not save Excel settings: {_err_txt(exc)}")

    st.markdown("### 2. Recommended Device-Code Sign-In (Public Client · No Client Secret Required)")
    d_col1, d_col2 = st.columns(2)
    with d_col1:
        if st.button("🔐 Generate Microsoft Sign-In Code (`Files.ReadWrite`)", type="primary"):
            try:
                login = api_client.post("/integrations/excel/device-code")
                st.session_state["excel_device_code"] = login["device_code"]
                st.session_state["excel_user_code"] = login["user_code"]
                st.session_state["excel_verify_uri"] = login.get("verification_uri") or "https://microsoft.com/devicelogin"
                st.info(login.get("message") or "Open Microsoft sign-in and enter the code below.")
            except Exception as exc:
                st.error(f"Could not start Microsoft device login: {_err_txt(exc)}")

    if st.session_state.get("excel_user_code"):
        st.code(st.session_state["excel_user_code"], language=None)
        st.markdown(f"[Open Microsoft Sign-In]({st.session_state.get('excel_verify_uri', 'https://microsoft.com/devicelogin')})")
        if st.button("✅ I've Approved Access — Finish Connection"):
            try:
                result = api_client.post(
                    "/integrations/excel/complete-device-login",
                    {"device_code": st.session_state["excel_device_code"]},
                )
                if result.get("status") == "connected":
                    pending = api_client.post("/integrations/excel/sync-pending", {"run_now": False})
                    st.session_state["inbox_flash"] = (
                        f"{result.get('message', 'Connected!')} Pending messages queued for sync: {pending.get('count', 0)}"
                    )
                    st.session_state.pop("excel_device_code", None)
                    st.session_state.pop("excel_user_code", None)
                    st.rerun()
                else:
                    st.info(result.get("message", "Approval is still pending. Try again shortly."))
            except Exception as exc:
                st.error(_err_txt(exc))

    with d_col2:
        if st.button("📄 Create / Verify `WA-SmartLead-Messages.xlsx` Workbook"):
            try:
                prov = api_client.post("/integrations/excel/provision-workbook", {})
                st.session_state["inbox_flash"] = f"Workbook check: {prov.get('status')} (created={prov.get('created')})."
                st.rerun()
            except Exception as exc:
                st.error(f"Workbook verification failed: {_err_txt(exc)}")
