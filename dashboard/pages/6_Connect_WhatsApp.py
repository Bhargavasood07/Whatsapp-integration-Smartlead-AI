import base64

import httpx
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Connect WhatsApp", icon="🤖")
api_client.require_login()

ui_theme.render_hero(
    "Official WhatsApp Connection Agent",
    "Connect your WhatsApp Business App automatically via Official Coexistence or Meta Cloud API so live chats, replies & 6 months history flow directly into SmartLead",
)

if st.session_state.get("connect_flash"):
    st.success(st.session_state.pop("connect_flash"))

try:
    agent = api_client.get("/automation/agent-status")
except Exception as exc:
    st.error(f"Could not load agent integration status: {exc}")
    st.stop()

ycloud_ready = bool(agent.get("ycloud_configured") and agent.get("ycloud_webhook_configured"))
openwa_ready = bool(agent.get("openwa_configured"))
whapi_ready = bool(agent.get("whapi_configured"))
meta_ready = bool(agent.get("meta_verify_configured") and agent.get("meta_secret_configured"))
agent_connected = openwa_ready or whapi_ready or ycloud_ready or meta_ready
jobs = agent.get("jobs") or {}
src = agent.get("messages_by_source") or {}

provider_hint = (
    "OpenWA + n8n (Self-Hosted)"
    if (openwa_ready and (agent.get("active_whatsapp_provider") == "openwa" or not whapi_ready))
    else (
        "Whapi.Cloud + n8n"
        if whapi_ready
        else ("YCloud Coexistence" if ycloud_ready else ("Meta Cloud API" if meta_ready else "Connect OpenWA or Whapi"))
    )
)

ui_theme.render_kpi_cards(
    [
        {
            "label": "WhatsApp Provider",
            "value": "Connected" if agent_connected else "Needs Setup",
            "hint": provider_hint,
            "accent": "#34D399" if agent_connected else "#FBBF24",
        },
        {
            "label": "Business Number",
            "value": agent.get("wa_business_number") or "Not Linked",
            "hint": "Phone app stays active",
            "accent": "#38BDF8" if agent.get("wa_business_number") else "#94A3B8",
        },
        {
            "label": "Worker Queue",
            "value": f"{jobs.get('done', 0)} Done",
            "hint": f"Pending: {jobs.get('pending', 0)} · Failed: {jobs.get('failed', 0)}",
            "accent": "#EF4444" if jobs.get("failed", 0) else "#34D399",
        },
        {
            "label": "Streamed Messages",
            "value": src.get("total", 0),
            "hint": f"Live {src.get('live', 0)} · Echo {src.get('echo', 0)} · History {src.get('history', 0)}",
            "accent": "#F59E0B",
        },
    ]
)

st.markdown(
    ui_theme.clean_html(
        """
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:8px 0 18px 0;">
            <div style="background:rgba(17,24,39,0.82);border:1px solid rgba(56,189,248,0.28);border-radius:14px;padding:14px 16px;">
                <div style="font-size:0.74rem;font-weight:700;color:#38BDF8;text-transform:uppercase;letter-spacing:0.06em;">Step 1 · Automated API Setup</div>
                <div style="font-size:0.95rem;font-weight:700;color:#F8FAFC;margin-top:4px;">Agent Registers Webhooks</div>
                <div style="font-size:0.82rem;color:#94A3B8;margin-top:4px;">Agent verifies your YCloud API key, discovers your number &amp; subscribes all 5 Coexistence events automatically.</div>
            </div>
            <div style="background:rgba(17,24,39,0.82);border:1px solid rgba(245,158,11,0.28);border-radius:14px;padding:14px 16px;">
                <div style="font-size:0.74rem;font-weight:700;color:#FBBF24;text-transform:uppercase;letter-spacing:0.06em;">Step 2 · One-Time Phone Scan</div>
                <div style="font-size:0.95rem;font-weight:700;color:#F8FAFC;margin-top:4px;">Scan Official QR &amp; Share Chats</div>
                <div style="font-size:0.82rem;color:#94A3B8;margin-top:4px;">Confirm once inside WhatsApp Business App (via YCloud Coexistence) so up to 6 months of chats &amp; new replies mirror safely.</div>
            </div>
            <div style="background:rgba(17,24,39,0.82);border:1px solid rgba(16,185,129,0.28);border-radius:14px;padding:14px 16px;">
                <div style="font-size:0.74rem;font-weight:700;color:#34D399;text-transform:uppercase;letter-spacing:0.06em;">Step 3 · Zero-Touch Dashboard</div>
                <div style="font-size:0.95rem;font-weight:700;color:#F8FAFC;margin-top:4px;">AI Worker Processes Automatically</div>
                <div style="font-size:0.82rem;color:#94A3B8;margin-top:4px;">Every customer message &amp; phone reply streams into webhooks, runs Gemini/AI scoring, and updates the dashboard automatically.</div>
            </div>
        </div>
        """
    ),
    unsafe_allow_html=True,
)


def _format_api_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            detail = exc.response.json().get("detail")
            if detail:
                return str(detail)
        except Exception:
            pass
    return str(exc)


tab_openwa, tab_whapi, tab_official, tab_meta, tab_monitor, tab_fallback = st.tabs(
    [
        "🔑 OpenWA (Self-Hosted API Key)",
        "🟢 Whapi.Cloud (No Meta Approval)",
        "🤖 Official Automated Agent (YCloud)",
        "🔌 Direct Meta Cloud API",
        "📡 Live Agent Pipeline Monitor",
        "📂 Older Chats > 6 Mo (.txt Fallback)",
    ]
)

with tab_openwa:
    conn_info = api_client.backend_connection_info()
    is_cloud_sandbox = bool(conn_info.get("is_cloud") and conn_info.get("is_embedded"))
    st.subheader("Connect OpenWA Self-Hosted WhatsApp API Gateway (Free X-API-Key)")

    try:
        owa_state = api_client.get("/automation/openwa-session")
    except Exception as exc:
        owa_state = {"configured": False, "status": "error", "error": _format_api_error(exc)}

    owa_status = str(owa_state.get("status") or "not_configured")
    owa_configured = bool(owa_state.get("configured"))

    if is_cloud_sandbox and not owa_configured:
        st.warning(
            "**Cloud Sandbox Active:** Streamlit Cloud cannot reach `http://localhost:2785` or local `.env` (`OPENWA_API_KEY`) directly. "
            "Connect your running **Live Localhost Backend (`:8000` HTTPS tunnel)** below to immediately use your local OpenWA WhatsApp session, pairing/QR, and live 18+ leads."
        )
        with st.container(border=True):
            st.markdown("#### 🌐 1-Click Live Localhost Bridge (Recommended for Website)")
            with st.form("openwa_cloud_bridge_form"):
                ob1, ob2 = st.columns([2.2, 1.2])
                ob_url = ob1.text_input(
                    "Live Backend HTTPS URL (Cloudflare Tunnel to port 8000)",
                    value=st.session_state.get("live_api_base_url") or "",
                    placeholder="https://your-api-tunnel.trycloudflare.com",
                )
                ob_pwd = ob2.text_input(
                    "Confirm Owner Password",
                    type="password",
                    placeholder="Optional if same JWT",
                )
                if st.form_submit_button("🔌 Connect Live Localhost Backend", type="primary"):
                    ok, msg = api_client.connect_live_backend_url(
                        ob_url,
                        email=st.session_state.get("owner_email") or "owner@omission.in",
                        password=ob_pwd,
                    )
                    if ok:
                        st.session_state["connect_flash"] = msg
                        st.rerun()
                    else:
                        st.error(msg)
            st.caption("For automatic connection on every visit, add `API_BASE_URL = \"https://...\"` in Streamlit Cloud App Settings -> Secrets.")
    else:
        st.info(
            "Powered by **rmyndharis/OpenWA** with `X-API-Key` auth. "
            "Scan the WhatsApp Linked Devices QR code (or request an 8-character pairing code) below — "
            "live messages automatically stream through **n8n (`:5678/webhook/openwa-lead-qualifier`)** "
            "into SmartLead's DB, lead scoring, and Google Sheets."
        )

    st_top1, st_top2 = st.columns([4, 1])
    st_top1.caption(
        f"Gateway: `{owa_state.get('base_url') or ('https://your-openwa-tunnel.trycloudflare.com' if is_cloud_sandbox else 'http://localhost:2785')}` · "
        f"Session ID: `{owa_state.get('session_id') or 'Not Created'}` · "
        f"Status: **`{owa_status}`**"
        + (f" · Linked Phone: **{owa_state.get('phone')}**" if owa_state.get("phone") else "")
    )
    if st_top2.button("🔄 Refresh OpenWA", key="refresh_openwa_btn"):
        st.rerun()

    if owa_status == "ready":
        st.success(
            f"OpenWA session is LIVE and authenticated for {owa_state.get('phone') or 'your WhatsApp account'} "
            f"({owa_state.get('push_name') or 'Connected'})!"
        )
    elif owa_status == "qr_ready" and owa_state.get("qr_code"):
        qr_col1, qr_col2 = st.columns([1, 2])
        qr_val = str(owa_state["qr_code"])
        try:
            if qr_val.startswith("data:image/") and "," in qr_val:
                qr_col1.image(base64.b64decode(qr_val.split(",", 1)[1]), caption="WhatsApp Linked Devices QR", width=260)
            else:
                qr_col1.image(qr_val, caption="WhatsApp Linked Devices QR", width=260)
        except Exception:
            qr_col1.warning("Could not decode QR preview; open your OpenWA Gateway URL directly to scan.")
        qr_col2.markdown(
            """
            **Link your WhatsApp Business App in 15 seconds:**
            1. Open **WhatsApp Business** on your phone.
            2. Tap **Settings (⋮)** -> **Linked Devices** -> **Link a Device**.
            3. Scan this QR code (or use the **8-character pairing code** below), then click **Refresh OpenWA**.
            """
        )
    elif owa_configured:
        st.warning(
            f"OpenWA session status is currently `{owa_status}`. Click **Connect / Start OpenWA Session** below."
        )
        if owa_state.get("error"):
            st.caption(f"Details: {owa_state['error']}")

    if st.session_state.get("openwa_pairing_code"):
        st.success(
            f"Enter this 8-character code in WhatsApp -> Linked Devices -> Link with phone number: "
            f"**`{st.session_state['openwa_pairing_code']}`**"
        )

    default_gw_url = (
        agent.get("openwa_base_url")
        if (agent.get("openwa_base_url") and not (is_cloud_sandbox and "localhost" in str(agent.get("openwa_base_url"))))
        else ("" if is_cloud_sandbox else "http://localhost:2785")
    )
    with st.form("openwa_connect_form"):
        oc1, oc2 = st.columns(2)
        openwa_api_key = oc1.text_input(
            "OpenWA X-API-Key (leave blank on localhost to reuse .env key)",
            type="password",
            placeholder="owa_k1_... (from OpenWA container startup logs)",
        )
        openwa_base_url = oc2.text_input(
            "OpenWA Gateway Base URL",
            value=default_gw_url,
            placeholder="https://your-openwa-tunnel.trycloudflare.com" if is_cloud_sandbox else "http://localhost:2785",
        )
        oc3, oc4, oc5, oc6 = st.columns(4)
        openwa_route = oc3.selectbox(
            "Webhook Destination",
            options=["n8n", "direct", "none"],
            format_func=lambda x: {
                "n8n": "n8n OpenWA Lead Qualifier (:5678)",
                "direct": "Direct SmartLead Backend (/webhooks/openwa)",
                "none": "Credentials Only",
            }[x],
        )
        openwa_session_name = oc4.text_input(
            "Session Name",
            value=agent.get("openwa_session_id") or "smartlead",
        )
        openwa_biz_num = oc5.text_input(
            "User WhatsApp Number",
            value=agent.get("wa_business_number") or "",
            placeholder="+9198XXXXXXXX",
        )
        openwa_n8n_url = oc6.text_input("n8n Internal Webhook Base", value="http://host.docker.internal:5678")

        if st.form_submit_button("⚡ Connect / Start OpenWA Session & Save Number", type="primary"):
            if not openwa_api_key.strip() and not owa_configured:
                st.error(
                    "Enter your `OpenWA X-API-Key` and Gateway URL first (or connect your Live Localhost Backend Bridge above)."
                )
            elif is_cloud_sandbox and (not openwa_base_url.strip() or "localhost" in openwa_base_url or "127.0.0.1" in openwa_base_url):
                st.error(
                    "On Streamlit Cloud, `localhost` is unreachable. Either connect your Live Backend Bridge (:8000 tunnel) above or enter an HTTPS OpenWA Gateway URL."
                )
            else:
                try:
                    res = api_client.post(
                        "/automation/connect-openwa",
                        {
                            "openwa_api_key": openwa_api_key.strip(),
                            "openwa_base_url": openwa_base_url.strip() or "http://localhost:2785",
                            "openwa_session_id": (owa_state.get("session_id") or "").strip(),
                            "session_name": openwa_session_name.strip() or "smartlead",
                            "wa_business_number": openwa_biz_num.strip(),
                            "webhook_route": openwa_route,
                            "n8n_base_url": openwa_n8n_url.strip() or "http://host.docker.internal:5678",
                        },
                    )
                    st.cache_data.clear()
                    st.session_state["connect_flash"] = (
                        f"Saved for active user! OpenWA session `{res.get('session_id')}` status: `{res.get('session_status')}`. "
                        + (res.get("next_step") or "")
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not connect OpenWA: {_format_api_error(exc)}")

    with st.expander("📱 Alternative: Link with 8-Character Phone Pairing Code (No QR Camera Needed)", expanded=(owa_status in ("qr_ready", "created", "disconnected"))):
        if owa_status == "ready":
            st.info(
                f"WhatsApp is already linked & LIVE as **{owa_state.get('phone') or 'your business number'}**. "
                "No pairing code is needed unless linking a new unlinked session ID."
            )
        elif not owa_configured:
            st.info(
                "Connect your **Live Localhost Backend Bridge** above (or enter your **OpenWA X-API-Key** & Gateway URL) before requesting a pairing code."
            )
        with st.form("openwa_pairing_form"):
            p1, p2 = st.columns([2, 1])
            pair_phone = p1.text_input(
                "Your WhatsApp Phone Number (digits with country code)",
                value=agent.get("wa_business_number") or "",
                placeholder="9198XXXXXXXX",
            )
            pair_sid = p2.text_input(
                "Session ID (optional)",
                value=owa_state.get("session_id") or "",
            )
            if st.form_submit_button("🔢 Generate Pairing Code", disabled=(not owa_configured)):
                if not pair_phone.strip():
                    st.error("Enter your WhatsApp phone number including country code (e.g. 9198XXXXXXXX).")
                else:
                    try:
                        p_res = api_client.post(
                            "/automation/openwa-pairing-code",
                            {"phone_number": pair_phone.strip(), "session_id": pair_sid.strip()},
                        )
                        if p_res.get("status") == "already_ready":
                            st.info(p_res.get("message") or "OpenWA session is already linked and ready!")
                        else:
                            st.session_state["openwa_pairing_code"] = p_res.get("code") or str(p_res)
                            st.rerun()
                    except Exception as exc:
                        st.error(f"Pairing code request failed: {_format_api_error(exc)}")

    col_t1, col_t2 = st.columns(2)
    if col_t1.button("▶ Run 1-Click OpenWA Signed Webhook Self-Test", key="openwa_self_test_btn"):
        try:
            rt = api_client.post(
                "/automation/test-webhook-roundtrip",
                {
                    "provider": "openwa",
                    "phone": "+919999000222",
                    "name": "OpenWA Live Check",
                    "text": "Hi! Looking for 40 custom wedding hampers for next Friday. Please share quote.",
                },
            )
            st.session_state["pipeline_test_result"] = rt
            lead = rt.get("lead") or {}
            st.session_state["connect_flash"] = (
                f"OpenWA self-test verified ({rt.get('event_id')})! Lead scored {lead.get('score', 'Updated')}."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"OpenWA self-test failed: {_format_api_error(exc)}")

    if owa_state.get("webhooks"):
        with st.expander("🔗 Registered OpenWA Webhooks", expanded=False):
            st.json(owa_state["webhooks"])

    with st.expander("📥 Fetch Existing OpenWA Chats into SmartLead DB", expanded=False):
        with st.form("openwa_fetch_history_form"):
            of1, of2, of3 = st.columns(3)
            owa_hist_phone = of1.text_input("Specific Customer Phone (optional)", placeholder="+9198XXXXXXXX")
            owa_chat_limit = of2.number_input("Recent Chats to Scan", min_value=1, max_value=100, value=10)
            owa_msgs_per_chat = of3.number_input("Messages per Chat", min_value=1, max_value=100, value=50)
            owa_analyze = st.checkbox("Run AI Lead Scoring after import", value=True, key="owa_hist_analyze")
            if st.form_submit_button("📥 Fetch OpenWA Chats Now"):
                try:
                    f_out = api_client.post(
                        "/automation/fetch-openwa-history",
                        {
                            "chat_phone": owa_hist_phone.strip(),
                            "chat_limit": int(owa_chat_limit),
                            "messages_per_chat": int(owa_msgs_per_chat),
                            "analyze": bool(owa_analyze),
                        },
                    )
                    st.session_state["connect_flash"] = (
                        f"Fetched {f_out.get('messages_fetched', 0)} message(s) across {f_out.get('chats_scanned', 0)} chat(s); "
                        f"inserted {f_out.get('messages_inserted', 0)} new rows and updated {f_out.get('contacts_updated', 0)} leads."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not fetch OpenWA chats: {_format_api_error(exc)}")

with tab_whapi:
    st.subheader("Connect Whapi.Cloud + n8n Lead Qualification (No Meta Verification)")
    st.info(
        "Built from **Whapi-Cloud/whatsapp-n8n-bot**, **awesome-n8n-templates (LeadBot 24h)**, "
        "**whatsapp-n8n-starter**, and **WeblineIndia**: scan your QR code in Whapi.Cloud, "
        "connect your token here, and incoming chats automatically route through n8n (`:5678`) "
        "for Gemini Hot/Warm/Cold lead scoring, Google Sheets CRM logging, SmartLead DB storage, and Excel Online sync."
    )

    with st.form("whapi_agent_form"):
        w1, w2 = st.columns(2)
        whapi_api_token = w1.text_input(
            "Whapi.Cloud API Token",
            type="password",
            placeholder="Paste Channel Token from panel.whapi.cloud",
        )
        whapi_public_url = w2.text_input(
            "Public HTTPS URL (optional, for auto webhook setup)",
            placeholder="https://your-tunnel-domain.trycloudflare.com",
            help="Leave blank if running locally first; set your HTTPS tunnel URL to auto-register the Whapi webhook.",
        )

        w3, w4 = st.columns(2)
        whapi_route = w3.selectbox(
            "Webhook Target",
            options=["n8n", "direct"],
            format_func=lambda x: "n8n Lead Qualifier (:5678/webhook/whapi-lead-qualifier)" if x == "n8n" else "SmartLead FastAPI Direct (:8000/webhooks/whapi)",
        )
        whapi_secret = w4.text_input(
            "Webhook Secret (optional)",
            type="password",
            placeholder="Optional shared secret for /webhooks/whapi",
        )

        w5, w6 = st.columns(2)
        whapi_gemini_key = w5.text_input(
            "Google Gemini API Key (optional)",
            type="password",
            placeholder="AIza... (upgrades rules to Gemini 3.1 Flash-Lite)",
        )
        whapi_sheet_id = w6.text_input(
            "Google Sheet ID (optional)",
            placeholder="1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms",
        )

        if st.form_submit_button("🟢 Connect Whapi.Cloud", type="primary"):
            if not whapi_api_token.strip():
                st.error("Please enter your Whapi.Cloud API Token.")
            else:
                try:
                    res = api_client.post(
                        "/automation/connect-whapi",
                        {
                            "whapi_api_token": whapi_api_token.strip(),
                            "public_base_url": whapi_public_url.strip(),
                            "webhook_route": whapi_route,
                            "whapi_webhook_secret": whapi_secret.strip(),
                            "gemini_api_key": whapi_gemini_key.strip(),
                            "google_sheet_id": whapi_sheet_id.strip(),
                        },
                    )
                    st.session_state["whapi_agent_result"] = res
                    st.session_state["connect_flash"] = (
                        f"Whapi.Cloud connected ({res.get('channel_status')})"
                        + (f" · Webhook: {res.get('webhook_url')}" if res.get("webhook_url") else ".")
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Whapi.Cloud setup failed: {_format_api_error(exc)}")

    whapi_res = st.session_state.get("whapi_agent_result")
    if whapi_res:
        with st.container(border=True):
            st.markdown("#### Whapi.Cloud Connection Status")
            wc1, wc2, wc3 = st.columns(3)
            wc1.metric("Channel Status", whapi_res.get("channel_status") or "connected")
            wc2.metric("Business Number", whapi_res.get("wa_business_number") or "Detected on first message")
            wc3.metric("Route", whapi_res.get("webhook_route") or "n8n")
            if whapi_res.get("webhook_url"):
                st.write("**Registered Webhook URL:**", f"`{whapi_res.get('webhook_url')}`")
            st.info(whapi_res.get("next_step", ""))

    st.markdown(
        """
        **Local Automation Endpoints:**
        - **n8n UI:** `http://localhost:5678`
        - **n8n Whapi Lead Qualifier Webhook:** `POST http://localhost:5678/webhook/whapi-lead-qualifier`
        - **n8n Order & FAQ Webhook:** `POST http://localhost:5678/webhook/whapi-order-assistant`
        - **SmartLead Direct Whapi Webhook:** `POST http://localhost:8000/webhooks/whapi`
        """
    )

    st.divider()
    st.subheader("⚡ 1-Click Whapi Pipeline Self-Test")
    with st.form("whapi_selftest_form"):
        wt1, wt2, wt3 = st.columns(3)
        wt_phone = wt1.text_input("Test Customer Phone", value="+919999000222")
        wt_name = wt2.text_input("Test Customer Name", value="Whapi Test Lead")
        wt_event = wt3.selectbox(
            "Event Type",
            options=["whatsapp.inbound_message.received", "whatsapp.smb.message.echoes"],
            format_func=lambda x: "Incoming Whapi Message (from_me=false)" if x.endswith("received") else "Owner Phone Echo (from_me=true)",
        )
        wt_text = st.text_input(
            "Sample WhatsApp Message",
            value="Hi! Want to order 30 custom wedding hampers for 15 Feb. How to pay via UPI?",
        )
        if st.form_submit_button("▶ Test Whapi Pipeline Now", type="secondary"):
            try:
                out = api_client.post(
                    "/automation/test-webhook-roundtrip",
                    {
                        "phone": wt_phone.strip(),
                        "name": wt_name.strip(),
                        "text": wt_text.strip(),
                        "event_type": wt_event,
                        "provider": "whapi",
                    },
                )
                st.session_state["whapi_test_result"] = out
                lead = out.get("lead") or {}
                st.session_state["connect_flash"] = (
                    f"Whapi pipeline verified ({out.get('event_id')})! "
                    f"Lead scored {lead.get('score', 'Updated')} · Intent: {lead.get('latest_intent', 'analyzed')}."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Whapi self-test failed: {_format_api_error(exc)}")

    whapi_test_out = st.session_state.get("whapi_test_result")
    if whapi_test_out:
        lead = whapi_test_out.get("lead") or {}
        with st.container(border=True):
            st.markdown("#### Latest Whapi Pipeline Verification")
            wm1, wm2, wm3 = st.columns(3)
            wm1.metric("Worker Jobs Run", whapi_test_out.get("worker_jobs_completed", 0))
            wm2.metric("AI Lead Score", lead.get("score") or "-")
            wm3.metric("Intent / Plan", f"{lead.get('latest_intent') or '-'} · {lead.get('followup_plan') or '-'}")
            if lead.get("insight_summary"):
                st.write(f"**Summary:** {lead['insight_summary']}")

    if st.button("📊 Sync SmartLead <-> Google Sheet Now"):
        try:
            sres = api_client.post("/integrations/sheets/sync-now", {})
            st.session_state["connect_flash"] = (
                f"Google Sheets sync ({sres.get('status')}): {sres.get('rows_synced', 0)} leads & "
                f"{sres.get('messages_synced', 0)} messages synced to tab '{sres.get('lead_tab', 'WhatsAppLeads')}'."
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Google Sheets sync note: {_format_api_error(exc)}")

    st.divider()
    st.subheader("📥 Fetch Existing WhatsApp Messages from Whapi.Cloud into Database")
    st.caption(
        "Pulls past 1-on-1 WhatsApp text chats via Whapi.Cloud (`GET /chats` + `GET /messages/list/{ChatID}`), "
        "deduplicates messages into SmartLead DB, queues Excel Online outbox, and scores leads (without sending replies). "
        "Prefer offline import? Use the `.txt Fallback` tab on the right."
    )
    with st.form("whapi_fetch_history_form"):
        fh1, fh2, fh3 = st.columns(3)
        fh_phone = fh1.text_input(
            "Specific Customer Phone (optional)",
            placeholder="Leave blank to fetch recent 1-on-1 chats",
        )
        fh_chats = fh2.number_input("Max Chats", min_value=1, max_value=100, value=10, step=1)
        fh_msgs = fh3.number_input("Messages per Chat", min_value=1, max_value=500, value=50, step=10)
        fh_analyze = st.checkbox("Run AI Lead Qualification on fetched chats", value=True)
        if st.form_submit_button("📥 Fetch WhatsApp Chats into Database", type="secondary"):
            try:
                fres = api_client.post(
                    "/automation/fetch-whapi-history",
                    {
                        "chat_phone": fh_phone.strip(),
                        "chat_limit": int(fh_chats),
                        "messages_per_chat": int(fh_msgs),
                        "analyze": fh_analyze,
                    },
                )
                st.session_state["connect_flash"] = (
                    f"Fetched {fres.get('messages_fetched', 0)} message(s) across {fres.get('chats_scanned', 0)} chat(s); "
                    f"saved {fres.get('messages_inserted', 0)} new message(s) into database ({fres.get('contacts_updated', 0)} lead(s) updated)."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Whapi fetch failed: {_format_api_error(exc)}")

with tab_official:
    st.subheader("Automate YCloud Coexistence Onboarding (Embedded Signup Partner)")
    st.info(
        "Important Meta Coexistence Requirement: Connecting an existing WhatsApp Business mobile app number requires "
        "Meta's Embedded Signup flow through an eligible Meta Solution Partner or Tech Provider (such as YCloud or 360dialog), "
        "not just entering a static phone number and token. History sharing during onboarding is optional."
    )
    st.caption(
        "No manual `.env` editing or copying event names needed. Enter your YCloud API Key and public HTTPS endpoint, "
        "and the Connection Agent automatically configures YCloud and saves encrypted signing credentials."
    )

    with st.form("ycloud_agent_form"):
        col1, col2 = st.columns(2)
        ycloud_api_key = col1.text_input(
            "YCloud API Key (X-API-Key)",
            type="password",
            placeholder="Paste key from YCloud -> Developers -> API Keys",
        )
        public_base_url = col2.text_input(
            "Public HTTPS URL of this Backend",
            placeholder="https://smartlead.omission.in (or active cloudflared/ngrok https URL)",
            help="Must be public https:// routing to FastAPI port 8000 so YCloud webhooks reach this server.",
        )

        col3, col4 = st.columns(2)
        wa_business_number = col3.text_input(
            "WhatsApp Business Number (optional)",
            value=agent.get("wa_business_number") or "",
            placeholder="+9198XXXXXXXX (auto-detected from YCloud if blank)",
        )
        gemini_api_key = col4.text_input(
            "Gemini API Key (optional)",
            type="password",
            placeholder="AIza... (upgrades local rules to Gemini structured AI)",
        )

        webhook_secret = st.text_input(
            "Existing Webhook Signing Secret (leave blank for automatic setup)",
            type="password",
            placeholder="Optional whsec_... (captured automatically when creating a new webhook)",
        )

        if st.form_submit_button("🤖 Run Official Connection Agent", type="primary"):
            if not ycloud_api_key.strip() or not public_base_url.strip():
                st.error("Please provide both your YCloud API Key and Public HTTPS URL.")
            else:
                try:
                    res = api_client.post(
                        "/automation/connect-ycloud",
                        {
                            "ycloud_api_key": ycloud_api_key.strip(),
                            "public_base_url": public_base_url.strip(),
                            "wa_business_number": wa_business_number.strip(),
                            "webhook_secret": webhook_secret.strip(),
                            "gemini_api_key": gemini_api_key.strip(),
                        },
                    )
                    st.session_state["connect_agent_result"] = res
                    st.session_state["connect_flash"] = (
                        f"Official Agent configured webhook {res.get('webhook_url')} "
                        f"for number {res.get('wa_business_number') or 'pending QR scan'}."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Connection Agent failed: {_format_api_error(exc)}")

    last_res = st.session_state.get("connect_agent_result")
    if last_res:
        with st.container(border=True):
            st.markdown("#### Last Official Agent Report")
            c_a, c_b, c_c = st.columns(3)
            c_a.metric("Business Number", last_res.get("wa_business_number") or "Scan QR Next")
            c_b.metric(
                "Signing Secret",
                "Saved" if last_res.get("webhook_secret_saved") else "Action Needed",
            )
            c_c.metric(
                "Public /health Reachable",
                "Yes" if last_res.get("public_health_reachable") else "Not Yet Reachable",
            )
            st.write("**Webhook URL:**", f"`{last_res.get('webhook_url')}`")
            st.write("**Subscribed Events:**", ", ".join(last_res.get("webhook_events") or []))
            st.info(last_res.get("next_step", ""))

    st.divider()
    st.subheader("⚡ 1-Click Automated Pipeline Self-Test")
    st.caption(
        "Verify right now that signed incoming WhatsApp events pass HMAC verification, enqueue into the worker, "
        "get scored by the AI engine, and appear immediately on Chat History & Lead Management."
    )

    with st.form("pipeline_selftest_form"):
        t1, t2, t3 = st.columns(3)
        test_phone = t1.text_input("Test Customer Phone", value="+919999000111")
        test_name = t2.text_input("Test Customer Name", value="Webhook Agent Check")
        test_event_type = t3.selectbox(
            "Webhook Event Type",
            options=["whatsapp.inbound_message.received", "whatsapp.smb.message.echoes"],
            format_func=lambda x: "Incoming Customer Chat" if x.endswith("received") else "Owner Phone Reply Echo",
        )
        test_text = st.text_input(
            "Sample WhatsApp Message",
            value="Hi! Looking for 40 custom wedding hampers for next Friday. Please share quote.",
        )

        if st.form_submit_button("▶ Test Automated Pipeline Now", type="secondary"):
            try:
                out = api_client.post(
                    "/automation/test-webhook-roundtrip",
                    {
                        "phone": test_phone.strip(),
                        "name": test_name.strip(),
                        "text": test_text.strip(),
                        "event_type": test_event_type,
                    },
                )
                st.session_state["pipeline_test_result"] = out
                lead = out.get("lead") or {}
                st.session_state["connect_flash"] = (
                    f"Pipeline self-test verified ({out.get('event_id')})! "
                    f"Lead scored {lead.get('score', 'Updated')} · Intent: {lead.get('latest_intent', 'analyzed')}."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Pipeline self-test failed: {_format_api_error(exc)}")

    test_out = st.session_state.get("pipeline_test_result")
    if test_out:
        lead = test_out.get("lead") or {}
        with st.container(border=True):
            st.markdown("#### Latest End-to-End Pipeline Verification")
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("HMAC Signature", "Verified" if test_out.get("signature_verified") else "Failed")
            m2.metric("Worker Jobs Run", test_out.get("worker_jobs_completed", 0))
            m3.metric("AI Lead Score", lead.get("score") or "-")
            m4.metric(
                "Urgency / Intent",
                f"{(lead.get('urgency') or '-').title()} · {lead.get('latest_intent') or '-'}",
            )
            if lead.get("insight_summary"):
                st.write(f"**Marketing Insight:** {lead['insight_summary']}")
            st.caption(
                f"Event `{test_out.get('event_id')}` processed for `{lead.get('name') or lead.get('phone')}` "
                f"(Total messages stored: {lead.get('message_count', '-')}). Open **Lead Management** or **Chat History and AI** to inspect it."
            )

    st.divider()
    st.subheader("🔒 Single-Lead Privacy Lock & Manual Chat Pipeline Controls")
    st.caption(
        "Optionally lock webhooks to a single customer phone/name (ideal when testing on your personal/business WhatsApp), "
        "enforce manual-chat-only mode, and set the debounce quiet period before marketing classification runs."
    )
    with st.form("single_user_lock_form"):
        s_c1, s_c2 = st.columns(2)
        lock_enabled = s_c1.checkbox(
            "Enable Single-User Lead Lock",
            value=bool(agent.get("single_user_lock_enabled", False)),
            help="When enabled (or when target phone/name is set), only matching WhatsApp chats are stored; others are safely ignored.",
        )
        manual_only = s_c2.checkbox(
            "Hard Lock: Manual Chat Only (Zero AI Auto-Sends)",
            value=bool(agent.get("manual_chat_only", True)),
        )
        s_c3, s_c4, s_c5 = st.columns(3)
        target_phone = s_c3.text_input(
            "Target Lead Phone (optional filter)",
            value=agent.get("target_lead_phone") or "",
            placeholder="+9198XXXXXXXX",
        )
        target_name = s_c4.text_input(
            "Target Lead Name (optional)",
            value=agent.get("target_lead_name") or "",
            placeholder="Exact WhatsApp profile name",
        )
        debounce_sec = s_c5.number_input(
            "Analysis Debounce (seconds)",
            min_value=0,
            max_value=600,
            value=int(agent.get("analysis_debounce_seconds", 30)),
            step=5,
        )
        if st.form_submit_button("Save Privacy & Pipeline Settings"):
            try:
                saved_cfg = api_client.post(
                    "/automation/configure-single-user",
                    {
                        "single_user_lock_enabled": lock_enabled,
                        "target_lead_phone": target_phone.strip(),
                        "target_lead_name": target_name.strip(),
                        "manual_chat_only": manual_only,
                        "analysis_debounce_seconds": int(debounce_sec),
                    },
                )
                st.session_state["connect_flash"] = (
                    f"Pipeline rules updated (Single-Lead Lock: {'ON' if saved_cfg.get('single_user_lock_enabled') else 'OFF'}, "
                    f"Debounce: {saved_cfg.get('analysis_debounce_seconds')}s, Manual-Only: {saved_cfg.get('manual_chat_only')})."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Could not update pipeline rules: {_format_api_error(exc)}")

with tab_meta:
    st.subheader("Connect Directly via Meta Developer Portal")
    st.caption(
        "Use this if you connect the WhatsApp Cloud API directly in developers.facebook.com instead of YCloud."
    )

    with st.form("meta_agent_form"):
        m_c1, m_c2 = st.columns(2)
        verify_token = m_c1.text_input(
            "Webhook Verify Token",
            placeholder="e.g. omission_meta_verify_2026",
        )
        app_secret = m_c2.text_input(
            "Meta App Secret (for X-Hub-Signature-256)",
            type="password",
            placeholder="Paste App Secret from Meta App -> Basic Settings",
        )
        meta_gemini_key = st.text_input(
            "Gemini API Key (optional)",
            type="password",
            placeholder="AIza... (optional)",
        )
        if st.form_submit_button("💾 Save Meta Webhook Credentials", type="primary"):
            if len(verify_token.strip()) < 4 or len(app_secret.strip()) < 6:
                st.error("Please enter both Verify Token (4+ chars) and Meta App Secret (6+ chars).")
            else:
                try:
                    res = api_client.post(
                        "/automation/configure-meta",
                        {
                            "verify_token": verify_token.strip(),
                            "app_secret": app_secret.strip(),
                            "gemini_api_key": meta_gemini_key.strip(),
                        },
                    )
                    st.session_state["connect_flash"] = (
                        f"Meta credentials saved ({res.get('callback_path')}). Subscribe to `messages` and `smb_message_echoes` in Meta Portal."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not save Meta credentials: {_format_api_error(exc)}")

    st.markdown(
        """
        **In Meta Developer Dashboard -> WhatsApp -> Configuration:**
        - **Callback URL:** `https://YOUR-HTTPS-DOMAIN/webhooks/whatsapp`
        - **Verify Token:** Same value entered above (`GET /webhooks/whatsapp` verifies automatically)
        - **Webhook Fields to Subscribe:** `messages` *(live inbound chats)* and `smb_message_echoes` *(if WhatsApp Business App Coexistence is enabled)*
        """
    )

with tab_monitor:
    col_h1, col_h2, col_h3 = st.columns([3.2, 1, 1])
    col_h1.subheader("Live Agent Ingestion & Worker Health")
    auto_mon = col_h2.toggle("Auto-Refresh (15s)", value=True, key="connect_mon_auto")
    if col_h3.button("🔄 Refresh Status"):
        st.rerun()

    @st.fragment(run_every=15 if auto_mon else None)
    def _render_live_monitor_health() -> None:
        fresh_agent = api_client.get("/automation/agent-status")
        fresh_jobs = fresh_agent.get("jobs") or {}
        fresh_src = fresh_agent.get("messages_by_source") or {}
        st.write(
            {
                "Active Provider": fresh_agent.get("active_whatsapp_provider"),
                "Automation Mode": fresh_agent.get("mode"),
                "OpenWA Configured": bool(fresh_agent.get("openwa_configured")),
                "OpenWA Base URL": fresh_agent.get("openwa_base_url") or "http://localhost:2785",
                "OpenWA Session ID": fresh_agent.get("openwa_session_id") or "None",
                "Google Sheet Configured": fresh_agent.get("google_sheet_configured"),
                "Google Sheet URL": fresh_agent.get("google_sheet_url") or "",
                "Google Sheet Auto-Sync (sec)": fresh_agent.get("google_sheet_sync_interval_seconds", 20),
                "Excel Sync Enabled": bool(fresh_agent.get("excel_sync_enabled", False)),
                "n8n URL": fresh_agent.get("n8n_base_url") or "http://localhost:5678",
                "Storage Backend": fresh_agent.get("db_backend"),
                "Total Webhook Events": fresh_agent.get("total_events_received"),
                "Last Webhook Event At": fresh_agent.get("last_event_at") or "None yet",
                "Total Leads in Dashboard": fresh_agent.get("total_leads"),
            }
        )

        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Live Inbound", fresh_src.get("live", 0))
        s2.metric("Phone App Echoes", fresh_src.get("echo", 0))
        s3.metric("6-Mo History Sync", fresh_src.get("history", 0))
        s4.metric("Manual Exports", fresh_src.get("export", 0))

        failures = fresh_jobs.get("recent_failures") or []
        if failures:
            st.warning("Recent Failed Worker Jobs:")
            st.dataframe(failures, width="stretch")

        recent_ev = fresh_agent.get("recent_events") or []
        if recent_ev:
            st.markdown("**Recent Webhook Events Received**")
            st.dataframe(recent_ev, width="stretch")
        else:
            st.info("No webhook events logged yet. Run the 1-Click Self-Test in Tab 1 or connect OpenWA/Whapi to start streaming.")

    _render_live_monitor_health()

with tab_fallback:
    st.subheader("Import Older Chats (> 6 Months) via WhatsApp .txt Export")
    st.caption(
        "Official Coexistence syncs up to 6 months of one-to-one WhatsApp Business App history automatically. "
        "Use this fallback only for older archived conversations."
    )

    with st.form("import_txt_form"):
        c1, c2, c3 = st.columns(3)
        c_phone = c1.text_input("Customer WhatsApp Number", placeholder="+919876543210")
        c_name = c2.text_input("Customer Name (optional)", placeholder="e.g. Kavita Singh")
        owner_name = c3.text_input(
            "Your Business Name inside the export",
            value="O-Mission Crafting",
            help="Messages sent by this name are marked as Owner replies.",
        )
        uploaded = st.file_uploader("Choose WhatsApp .txt export file", type=["txt"])
        pasted = st.text_area(
            "Or paste chat export lines directly",
            height=120,
            placeholder="29/12/2026, 10:15 am - Kavita Singh: Hi! What is the price for 35 custom wedding hampers?\n29/12/2026, 10:17 am - O-Mission Crafting: Hi Kavita! Sharing options shortly.",
        )
        analyze_flag = st.checkbox(
            "Automatically classify lead (Hot/Warm/Cold), intent, sentiment & keywords",
            value=True,
        )

        if st.form_submit_button("Import & Process Chat", type="primary"):
            raw_text = ""
            if uploaded is not None:
                raw_text = uploaded.read().decode("utf-8", errors="replace")
            elif pasted.strip():
                raw_text = pasted.strip()

            if not c_phone.strip() or not raw_text:
                st.error("Please enter the customer's WhatsApp number and upload or paste a chat export.")
            else:
                try:
                    res = api_client.post(
                        "/chats/import-export",
                        {
                            "contact_phone": c_phone.strip(),
                            "contact_name": c_name.strip() or None,
                            "owner_name": owner_name.strip() or "O-Mission Crafting",
                            "export_text": raw_text,
                            "analyze": analyze_flag,
                        },
                    )
                    summary_txt = (
                        f"Imported {res['messages_imported']} new message(s) "
                        f"(parsed {res['messages_parsed']})."
                    )
                    if res.get("score"):
                        summary_txt += f" AI classified lead as {res['score']} ({res['intent']} · {res['sentiment']})."
                    st.session_state["connect_flash"] = summary_txt + " Open 'Chat History and AI' or 'Lead Management' to view it!"
                    st.rerun()
                except Exception as exc:
                    st.error(f"Import failed: {exc}")
