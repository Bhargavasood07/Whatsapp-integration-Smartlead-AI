import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Chat History & AI", icon="💬")
api_client.require_login()

ui_theme.render_hero(
    "Customer Chat History & AI Insights",
    "Review manual WhatsApp conversations side-by-side with background AI intent, sentiment & keyword analysis",
)

try:
    chats = api_client.get("/chats").get("items", [])
except Exception as exc:
    st.error(f"Failed to load chats: {exc}")
    st.stop()

if not chats:
    st.info("No conversations captured yet.")
    st.stop()

by_id = {c["id"]: c for c in chats}
chat_id = st.selectbox(
    "Select customer conversation",
    list(by_id.keys()),
    format_func=lambda cid: (
        f"{by_id[cid].get('name') or by_id[cid]['phone']} · {by_id[cid]['phone']} "
        f"({by_id[cid].get('lead_score') or 'Cold'} · {by_id[cid].get('lead_stage') or 'Interested'})"
    ),
)

detail = api_client.get(f"/chats/{chat_id}/messages")
contact = detail["contact"]
lead = detail.get("lead") or {}
messages = detail.get("messages", [])

col_chat, col_insights = st.columns([3, 2], gap="large")

with col_chat:
    st.subheader(f"Conversation · {contact.get('name') or contact['phone']}")
    st.caption(
        f"Phone: `{contact['phone']}` · Source: `{lead.get('source', 'whatsapp')}` · "
        f"Total messages: `{lead.get('message_count', len(messages))}`"
    )
    ui_theme.render_chat_timeline(messages)

with col_insights:
    st.subheader("AI Intelligence Brief")
    score_html = ui_theme.score_badge(lead.get("score") or "Cold")
    stage_html = ui_theme.stage_badge(lead.get("stage") or "Interested")
    sent_html = ui_theme.sentiment_badge(lead.get("latest_sentiment"))
    fu_html = ui_theme.status_badge(lead.get("followup_status"))
    kws_html = ui_theme.keyword_pills(lead.get("keywords"))

    last_seen = str(lead.get("last_interaction_at") or "-")[:19].replace("T", " ")
    qty_date = f"{lead.get('quantity') or '-'} / {lead.get('target_date') or '-'}"

    st.markdown(
        ui_theme.clean_html(
            f"""
            <div class="panel-card">
                <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px;">
                    {score_html} {stage_html} {sent_html} {fu_html}
                </div>
                <div style="font-size:0.86rem;color:#CBD5E1;line-height:1.7;">
                    <div><strong>Intent:</strong> <code>{ui_theme.esc(lead.get('latest_intent') or '-')}</code></div>
                    <div><strong>Urgency:</strong> {ui_theme.esc((lead.get('urgency') or '-').title())}</div>
                    <div><strong>Marketing Insight:</strong> {ui_theme.esc(lead.get('insight_summary') or '-')}</div>
                    <div><strong>Follow-up Track:</strong> {ui_theme.esc(lead.get('followup_plan') or '-')}</div>
                    <div><strong>Customer Interest:</strong> {ui_theme.esc(lead.get('product_interest') or '-')}</div>
                    <div><strong>Quantity / Target Date:</strong> {ui_theme.esc(qty_date)}</div>
                    <div><strong>Engagement:</strong> {int(lead.get('inbound_count') or 0)} incoming · {int(lead.get('outbound_count') or 0)} manual replies</div>
                    <div><strong>Last Interaction:</strong> <code>{ui_theme.esc(last_seen)}</code></div>
                </div>
                {kws_html}
            </div>
            """
        ),
        unsafe_allow_html=True,
    )

    if lead.get("memory_summary"):
        st.info(f"**AI Summary:** {lead['memory_summary']}")

    if lead.get("notes"):
        st.warning(f"**Owner Business Notes:** {lead['notes']}")
