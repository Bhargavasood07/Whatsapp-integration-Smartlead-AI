import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("WhatsApp Inbox", icon="💬")
if not api_client.require_login():
    st.stop()

ui_theme.render_hero(
    "WhatsApp Inbox",
    "New incoming WhatsApp messages captured by your connected business number.",
    '<span class="badge b-pos">Live database feed</span>',
)

status_col, refresh_col = st.columns([3, 1])
with status_col:
    st.caption("Messages are stored in Supabase first. Excel synchronization runs independently.")
with refresh_col:
    if st.button("↻ Refresh", use_container_width=True):
        st.rerun()

try:
    status = api_client.get("/integrations/excel/status")
    if status.get("connected"):
        st.success(f"Excel Online connected · {status.get('workbook')}")
    else:
        st.warning("Excel Online is not connected yet. Complete setup below.")
except Exception as exc:
    st.error(f"Could not read Excel connection status: {exc}")

with st.expander("Connect Microsoft Excel Online", expanded=not bool(status.get("connected")) if "status" in locals() else True):
    st.markdown("**Step 1 — Start Microsoft sign-in**")
    if st.button("Generate Microsoft sign-in code", type="primary"):
        try:
            login = api_client.post("/integrations/excel/device-code")
            st.session_state["excel_device_code"] = login["device_code"]
            st.session_state["excel_user_code"] = login["user_code"]
            st.session_state["excel_verify_uri"] = login["verification_uri"]
            st.info(login.get("message") or "Open the Microsoft verification page and enter the code.")
        except Exception as exc:
            st.error(str(exc))
    if st.session_state.get("excel_user_code"):
        st.code(st.session_state["excel_user_code"], language=None)
        st.markdown(f"[Open Microsoft sign-in]({st.session_state.get('excel_verify_uri', 'https://microsoft.com/devicelogin')})")
        st.markdown("**Step 2 — After approving access, check connection**")
        if st.button("I've approved access — finish connection"):
            try:
                result = api_client.post("/integrations/excel/complete-device-login",
                    {"device_code": st.session_state["excel_device_code"]})
                if result.get("status") == "connected":
                    pending = api_client.post("/integrations/excel/sync-pending")
                    st.success(result["message"] + " Pending messages queued: " + str(pending.get("count", 0)))
                    st.session_state.pop("excel_device_code", None)
                    st.session_state.pop("excel_user_code", None)
                    st.rerun()
                else:
                    st.info(result.get("message", "Approval is still pending. Try again shortly."))
            except Exception as exc:
                st.error(str(exc))

st.divider()
st.subheader("Recent WhatsApp messages")
col1, col2 = st.columns(2)
with col1:
    limit = st.selectbox("Rows to show", [25, 50, 100, 200], index=1)
with col2:
    direction = st.selectbox("Direction", ["All", "Incoming", "Outgoing"])
try:
    data = api_client.get("/chats/messages-feed", {"limit": limit})
    rows = data.get("items", [])
    if direction != "All":
        wanted = "inbound" if direction == "Incoming" else "outbound"
        rows = [r for r in rows if r.get("direction") == wanted]
    if rows:
        df = pd.DataFrame([{
            "Received": str(r.get("sent_at", "")),
            "Customer": r.get("name") or "Unknown",
            "WhatsApp Number": r.get("phone", ""),
            "Direction": r.get("direction", ""),
            "Message": r.get("body", ""),
            "Type": r.get("raw_type", "text"),
            "Lead": r.get("lead_score") or "New",
            "Excel": r.get("excel_sync_status") or "Pending",
        } for r in rows])
        st.dataframe(df, use_container_width=True, hide_index=True)
    else:
        st.info("No WhatsApp messages received yet. Send a message to your connected WhatsApp Business number.")
except Exception as exc:
    st.error(f"Could not load WhatsApp messages: {exc}")
