import urllib.parse

import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Users and Sheets", icon="👥")
api_client.require_login()

ui_theme.render_hero(
    "Users, WhatsApp Numbers & Dedicated Spreadsheets",
    "Assign a separate WhatsApp Business Number and brand-new Google Spreadsheet to each user, change settings anytime, and save cleanly",
    '<span class="badge b-pos">Per-User Isolation</span><span class="badge b-warm">Live Save to DB &amp; .env</span>',
)

if st.session_state.get("ws_flash"):
    st.success(st.session_state.pop("ws_flash"))
if st.session_state.get("ws_info"):
    st.info(st.session_state.pop("ws_info"))

try:
    ws_resp = api_client.get("/workspaces")
    workspaces = ws_resp.get("items") or []
    active_email = str(ws_resp.get("active_email") or st.session_state.get("owner_email") or "").strip().lower()
except Exception as exc:
    st.error(f"Could not load user workspaces: {api_client.format_http_error(exc)}")
    st.stop()

if not workspaces:
    workspaces = [{"email": active_email or "owner@omission.in", "display_name": "Primary Owner"}]

ws_by_email = {str(w.get("email") or "").lower(): w for w in workspaces if w.get("email")}
emails = list(ws_by_email.keys())
active_ws = ws_by_email.get(active_email, workspaces[0])

ui_theme.render_kpi_cards(
    [
        {
            "label": "Active User",
            "value": active_ws.get("display_name") or active_ws.get("email") or "Owner",
            "hint": active_ws.get("email") or "",
            "accent": "#38BDF8",
        },
        {
            "label": "User WhatsApp Number",
            "value": active_ws.get("wa_business_number") or "Not Set",
            "hint": f"Session: {active_ws.get('openwa_session_id') or 'auto'}",
            "accent": "#34D399" if active_ws.get("wa_business_number") else "#FBBF24",
        },
        {
            "label": "Dedicated Spreadsheet",
            "value": (
                (active_ws.get("google_sheet_id") or "")[:14] + "..."
                if len(active_ws.get("google_sheet_id") or "") > 14
                else (active_ws.get("google_sheet_id") or "Needs New Sheet")
            ),
            "hint": f"Tab: {active_ws.get('google_sheet_tab') or 'WhatsAppLeads'}",
            "accent": "#F59E0B",
        },
        {
            "label": "Total User Profiles",
            "value": len(workspaces),
            "hint": "Isolated leads, chats & sheets",
            "accent": "#A78BFA",
        },
    ]
)

if len(emails) > 1:
    sw1, sw2 = st.columns([2.4, 1.0])
    switch_pick = sw1.selectbox(
        "Switch Active Dashboard Session",
        options=emails,
        index=emails.index(active_email) if active_email in emails else 0,
        format_func=lambda e: f"{ws_by_email[e].get('display_name') or e} ({e}) — WA: {ws_by_email[e].get('wa_business_number') or 'unset'}",
        key="ws_page_switch_select",
    )
    if sw2.button("🔁 Switch Active User", width="stretch"):
        try:
            api_client.switch_workspace(switch_pick)
            st.session_state["ws_flash"] = f"Switched active session to `{switch_pick}`!"
            st.rerun()
        except Exception as exc:
            st.error(f"Switch failed: {api_client.format_http_error(exc)}")

table_rows = [
    {
        "User Email": w.get("email"),
        "Name": w.get("display_name"),
        "Role": w.get("role"),
        "WhatsApp Business Number": w.get("wa_business_number") or "Not Set",
        "OpenWA Session": w.get("openwa_session_id") or "-",
        "Google Sheet ID": w.get("google_sheet_id") or "Not Set",
        "Google Sheet URL": w.get("google_sheet_url") or "",
        "Sync (s)": w.get("google_sheet_sync_interval_seconds"),
    }
    for w in workspaces
]
st.dataframe(pd.DataFrame(table_rows), width="stretch", hide_index=True)

st.divider()
st.subheader("✏️ Change User WhatsApp Number & Spreadsheet (Save Changes)")

selected_email = st.selectbox(
    "Select User to Edit",
    options=emails,
    index=emails.index(active_email) if active_email in emails else 0,
    format_func=lambda e: f"{ws_by_email[e].get('display_name') or e} ({e})",
    key="ws_edit_target_select",
)
sel_ws = ws_by_email[selected_email]
encoded_sel = urllib.parse.quote(selected_email, safe="")

st.markdown("##### 🆕 Provision or Download a Brand-New Spreadsheet for This User")
nc1, nc2, nc3, nc4 = st.columns([2.0, 1.3, 1.2, 1.1])
new_sheet_title = nc1.text_input(
    "New Spreadsheet Title",
    value=f"SmartLead · {sel_ws.get('display_name') or selected_email}",
    key=f"sheet_title_{selected_email}",
)
if nc2.button("🆕 Create New Google Sheet", type="primary", width="stretch", key=f"btn_create_gs_{selected_email}"):
    try:
        cres = api_client.post(
            f"/workspaces/{encoded_sel}/create-sheet",
            {
                "title": new_sheet_title.strip(),
                "lead_tab": sel_ws.get("google_sheet_tab") or "WhatsAppLeads",
                "messages_tab": sel_ws.get("google_sheet_messages_tab") or "WhatsAppMessages",
                "analytics_tab": sel_ws.get("google_sheet_analytics_tab") or "AnalyticsSummary",
            },
        )
        st.cache_data.clear()
        if cres.get("created_remote"):
            st.session_state["ws_flash"] = cres.get("message") or "Created a brand-new Google Spreadsheet and saved changes!"
            st.rerun()
        else:
            st.session_state["ws_needs_manual_sheet"] = selected_email
            st.session_state["ws_info"] = cres.get("message")
    except Exception as exc:
        st.error(f"Could not create Google Sheet: {api_client.format_http_error(exc)}")

try:
    starter_bytes = api_client.get_bytes(f"/workspaces/{encoded_sel}/starter-xlsx")
    nc3.download_button(
        "⬇️ Download Starter .xlsx",
        data=starter_bytes,
        file_name=f"SmartLead-Starter-{selected_email.split('@', 1)[0]}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        width="stretch",
        key=f"dl_starter_{selected_email}",
    )
except Exception:
    nc3.button("⬇️ Download Starter .xlsx", disabled=True, width="stretch", key=f"dl_starter_dis_{selected_email}")

nc4.link_button("➕ Open sheets.new", "https://sheets.new", width="stretch")

if sel_ws.get("google_sheet_url"):
    st.link_button(
        f"📊 Open Current Google Sheet for {selected_email}",
        sel_ws["google_sheet_url"],
    )

with st.form(key=f"edit_ws_form_{selected_email}"):
    f1, f2, f3 = st.columns(3)
    in_display = f1.text_input("Display Name", value=sel_ws.get("display_name") or "")
    in_wa = f2.text_input(
        "WhatsApp Business Number (with country code)",
        value=sel_ws.get("wa_business_number") or "",
        placeholder="+919876543210",
    )
    in_session = f3.text_input(
        "OpenWA Session Name / ID",
        value=sel_ws.get("openwa_session_id") or "",
        placeholder="smartlead / wa_user2",
    )

    g1, g2 = st.columns([2.2, 1.0])
    in_sheet_url = g1.text_input(
        "Google Spreadsheet URL or ID (paste new Sheet link to switch spreadsheet)",
        value=sel_ws.get("google_sheet_url") or sel_ws.get("google_sheet_id") or "",
        placeholder="https://docs.google.com/spreadsheets/d/...",
    )
    providers = ["auto", "openwa", "whapi", "ycloud", "meta"]
    cur_prov = str(sel_ws.get("whatsapp_provider") or "auto").lower()
    in_provider = g2.selectbox(
        "WhatsApp Provider",
        options=providers,
        index=providers.index(cur_prov) if cur_prov in providers else 0,
    )

    t1, t2, t3 = st.columns(3)
    in_lead_tab = t1.text_input("Leads Tab (gid=0)", value=sel_ws.get("google_sheet_tab") or "WhatsAppLeads")
    in_msg_tab = t2.text_input("Messages Tab", value=sel_ws.get("google_sheet_messages_tab") or "WhatsAppMessages")
    in_ana_tab = t3.text_input("Analytics Tab", value=sel_ws.get("google_sheet_analytics_tab") or "AnalyticsSummary")

    o1, o2, o3 = st.columns(3)
    in_owa_url = o1.text_input(
        "OpenWA Gateway URL (optional override)",
        value=sel_ws.get("openwa_base_url") or "",
        placeholder="http://localhost:2785",
    )
    in_owa_key = o2.text_input(
        "OpenWA X-API-Key (blank = keep existing)",
        type="password",
        placeholder="Leave blank to keep existing key",
    )
    in_pwd = o3.text_input(
        "Reset Password (optional)",
        type="password",
        placeholder="Leave blank to keep unchanged",
    )

    a1, a2 = st.columns(2)
    in_gas_url = a1.text_input(
        "Google Apps Script Web App URL (optional 24/7 bridge)",
        value=sel_ws.get("google_apps_script_url") or "",
        placeholder="https://script.google.com/macros/s/.../exec",
    )
    in_gas_sec = a2.text_input(
        "Apps Script Secret (blank = keep existing)",
        type="password",
    )

    s1, s2, s3, s4 = st.columns(4)
    in_interval = s1.number_input(
        "Auto-Sync Interval (sec)",
        min_value=5,
        max_value=30,
        value=int(sel_ws.get("google_sheet_sync_interval_seconds") or 15),
    )
    in_dash = s2.number_input(
        "Website Refresh (sec)",
        min_value=2,
        max_value=30,
        value=int(sel_ws.get("dashboard_refresh_seconds") or 2),
    )
    in_auto = s3.checkbox("Auto-Sync Enabled", value=bool(sel_ws.get("google_sheet_auto_sync_enabled", True)))
    in_sync_now = s4.checkbox("Sync Sheet Immediately on Save", value=False)

    if st.form_submit_button("💾 Save Changes", type="primary", width="stretch"):
        payload = {
            "display_name": in_display.strip(),
            "wa_business_number": in_wa.strip(),
            "openwa_session_id": in_session.strip(),
            "google_sheet_id": in_sheet_url.strip(),
            "whatsapp_provider": in_provider,
            "google_sheet_tab": in_lead_tab.strip() or "WhatsAppLeads",
            "google_sheet_messages_tab": in_msg_tab.strip() or "WhatsAppMessages",
            "google_sheet_analytics_tab": in_ana_tab.strip() or "AnalyticsSummary",
            "openwa_base_url": in_owa_url.strip(),
            "google_apps_script_url": in_gas_url.strip(),
            "google_sheet_auto_sync_enabled": bool(in_auto),
            "google_sheet_sync_interval_seconds": int(in_interval),
            "dashboard_refresh_seconds": int(in_dash),
            "sync_sheet_now": bool(in_sync_now),
        }
        if in_owa_key.strip():
            payload["openwa_api_key"] = in_owa_key.strip()
        if in_gas_sec.strip():
            payload["google_apps_script_secret"] = in_gas_sec.strip()
        if in_pwd.strip():
            payload["password"] = in_pwd.strip()

        try:
            saved_resp = api_client.put(f"/workspaces/{encoded_sel}", payload)
            st.cache_data.clear()
            saved_ws = saved_resp.get("workspace") or {}
            st.session_state["ws_flash"] = (
                f"Saved changes for `{selected_email}` — WhatsApp Number: "
                f"`{saved_ws.get('wa_business_number') or 'unset'}`, Spreadsheet: "
                f"`{saved_ws.get('google_sheet_id') or 'unset'}`!"
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Could not save changes: {api_client.format_http_error(exc)}")

st.divider()
st.subheader("➕ Add New User with Own WhatsApp Number & Brand-New Spreadsheet")

with st.form("create_new_user_workspace_form"):
    c1, c2, c3 = st.columns(3)
    new_email = c1.text_input("New User Email", placeholder="sales2@omission.in")
    new_name = c2.text_input("Display Name", placeholder="Sales Desk 2")
    new_pwd = c3.text_input("Password", type="password", placeholder="Minimum 4 characters")

    c4, c5, c6 = st.columns(3)
    new_wa = c4.text_input("User's WhatsApp Business Number", placeholder="+9198XXXXXXXX")
    new_sheet = c5.text_input(
        "New Google Spreadsheet URL or ID (blank = auto-create)",
        placeholder="https://docs.google.com/spreadsheets/d/...",
    )
    new_sid = c6.text_input("OpenWA Session Name / ID (optional)", placeholder="Auto-generated if blank")

    o_auto, o_switch = st.columns(2)
    auto_create = o_auto.checkbox("Auto-create brand-new Google Spreadsheet if URL/ID is blank", value=True)
    switch_immediately = o_switch.checkbox("Switch active session to new user immediately", value=True)

    if st.form_submit_button("✨ Create User & Save", type="primary", width="stretch"):
        try:
            created = api_client.post(
                "/workspaces",
                {
                    "email": new_email.strip(),
                    "display_name": new_name.strip(),
                    "password": new_pwd,
                    "wa_business_number": new_wa.strip(),
                    "google_sheet_id": new_sheet.strip(),
                    "openwa_session_id": new_sid.strip(),
                    "auto_create_sheet": bool(auto_create),
                },
            )
            st.cache_data.clear()
            created_ws = created.get("workspace") or {}
            if switch_immediately and created_ws.get("email"):
                api_client.switch_workspace(created_ws["email"])
            st.session_state["ws_flash"] = (
                f"{created.get('note') or 'Created new user!'} "
                f"WhatsApp: `{created_ws.get('wa_business_number') or 'unset'}` · "
                f"Spreadsheet: `{created_ws.get('google_sheet_id') or 'ready for Sheet URL'}`."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Could not create user workspace: {api_client.format_http_error(exc)}")
