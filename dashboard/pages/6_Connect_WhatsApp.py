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
meta_ready = bool(agent.get("meta_verify_configured") and agent.get("meta_secret_configured"))
agent_connected = ycloud_ready or meta_ready
jobs = agent.get("jobs") or {}
src = agent.get("messages_by_source") or {}

ui_theme.render_kpi_cards(
    [
        {
            "label": "Official Agent",
            "value": "Connected" if agent_connected else "Needs Setup",
            "hint": "YCloud Coexistence" if ycloud_ready else ("Meta Cloud API" if meta_ready else "Enter API key & HTTPS URL"),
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


tab_official, tab_meta, tab_monitor, tab_fallback = st.tabs(
    [
        "🤖 Official Automated Agent (YCloud)",
        "🔌 Direct Meta Cloud API",
        "📡 Live Agent Pipeline Monitor",
        "📂 Older Chats > 6 Mo (.txt Fallback)",
    ]
)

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
    col_h1, col_h2 = st.columns([4, 1])
    col_h1.subheader("Live Agent Ingestion & Worker Health")
    if col_h2.button("🔄 Refresh Status"):
        st.rerun()

    st.write(
        {
            "Automation Mode": agent.get("mode"),
            "YCloud Coexistence Ready": ycloud_ready,
            "Direct Meta Ready": meta_ready,
            "Gemini AI Key Set": agent.get("gemini_configured"),
            "Storage Backend": agent.get("db_backend"),
            "Total Webhook Events": agent.get("total_events_received"),
            "Last Webhook Event At": agent.get("last_event_at") or "None yet",
            "Total Leads in Dashboard": agent.get("total_leads"),
        }
    )

    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Live Inbound", src.get("live", 0))
    s2.metric("Phone App Echoes", src.get("echo", 0))
    s3.metric("6-Mo History Sync", src.get("history", 0))
    s4.metric("Manual Exports", src.get("export", 0))

    failures = jobs.get("recent_failures") or []
    if failures:
        st.warning("Recent Failed Worker Jobs:")
        st.dataframe(failures, use_container_width=True)

    recent_events = agent.get("recent_events") or []
    if recent_events:
        st.markdown("**Recent Webhook Events Received**")
        st.dataframe(recent_events, use_container_width=True)
    else:
        st.info("No webhook events logged yet. Run the 1-Click Self-Test in Tab 1 or link YCloud to start streaming.")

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
