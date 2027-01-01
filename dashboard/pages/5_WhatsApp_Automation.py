import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("WhatsApp Replies", icon="💬")
api_client.require_login()

ui_theme.render_hero(
    "WhatsApp Replies & Automation",
    "Pick how replies work, review messages before sending, or send a quick WhatsApp message to any lead",
)

if st.session_state.get("wa_flash"):
    st.success(st.session_state.pop("wa_flash"))

try:
    status = api_client.get("/automation/status")
    leads = api_client.get("/leads").get("items", [])
except Exception as exc:
    st.error(f"Could not connect to SmartLead backend: {exc}")
    st.stop()

if not status.get("ycloud_configured"):
    st.info(
        "**Preview / Sandbox Delivery Active:** `YCLOUD_API_KEY` is not set yet, so clicking **Send on WhatsApp** "
        "saves and tests the message in **Sent Messages** locally. Add `YCLOUD_API_KEY` and `WA_BUSINESS_NUMBER` "
        "in `.env` when ready to deliver real WhatsApp messages to customer phones."
    )

current_mode = status.get("mode", "observe")
pending = [d for d in status.get("recent_drafts", []) if d.get("status") in ("pending", "failed")]
outbound = status.get("outbound_messages", [])

MODE_INFO = {
    "observe": {
        "title": "🤫 Listening Only",
        "short": "Listening Only",
        "badge": "Safest",
        "desc": "You reply from your phone as usual. AI quietly reads messages and tags Hot / Warm / Cold leads.",
        "accent": "#38BDF8",
    },
    "draft": {
        "title": "✍️ AI Writes, You Approve",
        "short": "Ask Before Sending",
        "badge": "Recommended",
        "desc": "AI writes a helpful reply here for you. Nothing is sent to your customer until you tap Send.",
        "accent": "#F59E0B",
    },
    "hybrid": {
        "title": "⚡ Smart Auto-Reply",
        "short": "Auto-Reply Active",
        "badge": "Fastest",
        "desc": "AI answers simple questions (hours, delivery areas) automatically, and asks you before quoting prices.",
        "accent": "#34D399",
    },
}

ui_theme.render_kpi_cards(
    [
        {
            "label": "Waiting for Your OK",
            "value": len(pending),
            "hint": "Replies ready for review" if pending else "All caught up",
            "accent": "#FB7185" if pending else "#34D399",
        },
        {
            "label": "Messages Sent",
            "value": len(outbound),
            "hint": "Recent WhatsApp replies",
            "accent": "#34D399",
        },
        {
            "label": "Current Setting",
            "value": MODE_INFO[current_mode]["short"],
            "hint": "Change anytime in 1 click below",
            "accent": MODE_INFO[current_mode]["accent"],
        },
        {
            "label": "Eligible Contacts",
            "value": sum(1 for l in leads if not l.get("opted_out")),
            "hint": "Customers open to WhatsApp updates",
            "accent": "#F59E0B",
        },
    ]
)

st.subheader("How should SmartLead handle incoming WhatsApp messages?")
cols = st.columns(3, gap="medium")
for idx, mode_key in enumerate(["observe", "draft", "hybrid"]):
    info = MODE_INFO[mode_key]
    is_active = current_mode == mode_key
    border_col = info["accent"] if is_active else "rgba(148, 163, 184, 0.16)"
    bg_col = "rgba(23, 32, 51, 0.96)" if is_active else "rgba(17, 24, 39, 0.72)"
    active_pill = (
        '<span class="badge b-pos">✓ Active Now</span>'
        if is_active
        else f'<span class="badge b-neu">{info["badge"]}</span>'
    )

    with cols[idx]:
        st.markdown(
            ui_theme.clean_html(
                f"""
                <div style="background:{bg_col};border:1.5px solid {border_col};border-radius:14px;padding:16px 18px;min-height:132px;margin-bottom:8px;">
                    <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:6px;margin-bottom:8px;">
                        <strong style="font-size:0.96rem;color:#F8FAFC;white-space:nowrap;">{info['title']}</strong>
                        {active_pill}
                    </div>
                    <div style="font-size:0.84rem;color:#CBD5E1;line-height:1.45;">{info['desc']}</div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )
        btn_label = "Selected ✓" if is_active else f"Switch to {info['short']}"
        if st.button(
            btn_label,
            key=f"mode_btn_{mode_key}",
            type="primary" if is_active else "secondary",
            disabled=is_active,
            width="stretch",
        ):
            api_client.post("/automation/mode", {"mode": mode_key})
            st.session_state["wa_flash"] = f"Updated! SmartLead is now set to: {info['short']}."
            st.rerun()

st.divider()

REASON_TEXT = {
    "alert_owner": "Needs your personal attention (complaint, refund, or requested a person)",
    "template_draft": "Over 24 hours since customer wrote — requires template message",
    "draft": "Pricing, custom order, or quote — waiting for your approval",
    "send": "Ready to send on WhatsApp",
}

tab_review, tab_quick, tab_history = st.tabs(
    [
        f"✉️ Replies Waiting for You ({len(pending)})",
        "💬 Send a Quick Message",
        f"📜 Sent Messages ({len(outbound)})",
    ]
)

with tab_review:
    if not pending:
        st.markdown(
            ui_theme.clean_html(
                """
                <div class="panel-card" style="text-align:center;padding:28px 20px;">
                    <div style="font-size:1.5rem;margin-bottom:6px;">🎉</div>
                    <div style="font-size:1.05rem;font-weight:700;color:#F8FAFC;">All caught up!</div>
                    <div style="font-size:0.86rem;color:#94A3B8;margin-top:4px;">
                        No WhatsApp replies are waiting for your approval right now.
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )
    else:
        for d in pending:
            did = d["id"]
            who = ui_theme.esc(d.get("contact_name") or d.get("phone"))
            phone = ui_theme.esc(d.get("phone"))
            reason = ui_theme.esc(REASON_TEXT.get(d.get("action", ""), "Waiting for your review"))
            cust_msg = d.get("customer_message")
            score_html = ui_theme.score_badge(d.get("lead_score") or "Cold")

            cust_block = (
                f'<div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:#0F172A;border-left:3px solid #38BDF8;font-size:0.86rem;color:#E2E8F0;">'
                f'<span style="color:#94A3B8;font-size:0.76rem;display:block;margin-bottom:2px;">Customer wrote:</span>'
                f'{ui_theme.esc(cust_msg)}</div>'
                if cust_msg
                else ""
            )

            st.markdown(
                ui_theme.clean_html(
                    f"""
                    <div class="lead-card">
                        <div class="lead-top">
                            <div><span class="lead-name">{who}</span><span class="lead-phone">{phone}</span></div>
                            <div style="display:flex;gap:6px;align-items:center;">
                                {score_html}
                                <span class="badge b-warm">Waiting for OK</span>
                            </div>
                        </div>
                        <div style="font-size:0.82rem;color:#FCD34D;margin-top:6px;">{reason}</div>
                        {cust_block}
                    </div>
                    """
                ),
                unsafe_allow_html=True,
            )

            edited = st.text_area(
                "Edit reply before sending (optional)",
                value=d.get("text") or "",
                key=f"wa_draft_{did}",
                height=90,
            )
            c1, c2, _ = st.columns([1.4, 1, 3.6])
            if c1.button("Send on WhatsApp", key=f"wa_app_{did}", type="primary", width="stretch"):
                if not edited.strip():
                    st.error("Please type a reply before sending.")
                else:
                    try:
                        res = api_client.post(f"/drafts/{did}/approve", {"edited_text": edited})
                        suffix = " (Preview logged)" if not status.get("ycloud_configured") else ""
                        st.session_state["wa_flash"] = f"Sent reply to {d.get('contact_name') or d.get('phone')}!{suffix}"
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not send reply: {exc}")
            if c2.button("Skip", key=f"wa_rej_{did}", width="stretch"):
                api_client.post(f"/drafts/{did}/reject", {"reason": "Skipped by owner"})
                st.session_state["wa_flash"] = "Skipped reply."
                st.rerun()

with tab_quick:
    eligible = [l for l in leads if not l.get("opted_out")]
    if not eligible:
        st.info("No customers available to message yet.")
    else:
        cmap = {f"{l.get('name') or l['phone']} · {l['phone']} ({l['score']})": l for l in eligible}
        with st.form("send_wa_form"):
            chosen_c = st.selectbox("Choose customer", list(cmap.keys()))
            msg_body = st.text_area(
                "Your WhatsApp message",
                value="Hi! Thank you for contacting O-Mission Crafting. Let us know if you would like pricing or customisation options.",
                height=110,
            )
            st.caption("If a customer hasn't replied in the last 24 hours, SmartLead automatically sends your approved WhatsApp template.")
            if st.form_submit_button("Send on WhatsApp", type="primary"):
                c_obj = cmap[chosen_c]
                if not msg_body.strip():
                    st.error("Please enter a message before sending.")
                else:
                    try:
                        res = api_client.post(
                            "/automation/send-whatsapp",
                            {
                                "contact_id": str(c_obj["contact_id"]),
                                "message": msg_body.strip(),
                                "use_template_if_outside_window": True,
                            },
                        )
                        suffix = " (Preview logged)" if res.get("demo") else ""
                        st.session_state["wa_flash"] = (
                            f"Message sent to {c_obj.get('name') or c_obj['phone']} "
                            f"({res.get('send_type', 'text')}){suffix}!"
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not send message: {exc}")

with tab_history:
    if outbound:
        how_sent_map = {
            "echo": "Sent manually from phone",
            "live": "Sent by SmartLead",
            "history": "Older chat history",
        }
        df_out = pd.DataFrame(
            [
                {
                    "When": str(m["sent_at"])[:16].replace("T", " "),
                    "Customer": m.get("contact_name") or m.get("phone"),
                    "Phone": m.get("phone"),
                    "Sent Via": how_sent_map.get(m.get("source", "live"), "Sent by SmartLead"),
                    "Status": str(m.get("delivery_status") or "sent").title(),
                    "Message": m.get("body"),
                }
                for m in outbound
            ]
        )
        st.dataframe(df_out, width="stretch", hide_index=True)
    else:
        st.info("No sent WhatsApp messages recorded yet.")

    st.divider()
    with st.expander("🧪 Try a sample customer message (optional sandbox test)"):
        st.caption("See how SmartLead handles a new WhatsApp message under your current setting without affecting real customers.")
        with st.form("sim_wa_form"):
            c_p, c_n = st.columns(2)
            sim_phone = c_p.text_input("Sample Phone", value="+919800000888")
            sim_name = c_n.text_input("Sample Name", value="Sample Customer")
            sim_text = st.text_area(
                "Sample Customer Question",
                value="Hi! What are your shop hours and do you deliver gift hampers to Mumbai?",
                height=80,
            )
            if st.form_submit_button("Test How SmartLead Responds", type="primary"):
                res = api_client.post(
                    "/automation/simulate-inbound",
                    {"phone": sim_phone, "name": sim_name, "text": sim_text},
                )
                if res.get("auto_sent"):
                    st.session_state["wa_flash"] = "Test complete: SmartLead auto-replied and logged it under Sent Messages!"
                elif res.get("observe_only_mode"):
                    st.session_state["wa_flash"] = "Test complete: In Listening Only mode, AI scored the lead quietly with no reply sent."
                else:
                    st.session_state["wa_flash"] = "Test complete: AI prepared a draft reply — see 'Replies Waiting for You'!"
                st.rerun()
