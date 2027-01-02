"""Shared visual design system & components for O-Mission Crafting | SmartLead."""

from datetime import datetime, timezone
import html
from typing import Any

import streamlit as st

CUSTOM_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap');

html, body, [class*="css"] {
    font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
}

code, pre, .mono {
    font-family: 'JetBrains Mono', monospace;
}

/* Main canvas subtle ambient gradient */
[data-testid="stAppViewContainer"] {
    background:
        radial-gradient(900px 420px at 12% -5%, rgba(245, 158, 11, 0.08), transparent 60%),
        radial-gradient(800px 400px at 88% 0%, rgba(16, 185, 129, 0.06), transparent 60%),
        #0A0E17;
}

/* Clean top bar & hide deploy clutter while preserving sidebar toggle */
#MainMenu {visibility: hidden;}
footer {visibility: hidden;}
[data-testid="stAppDeployButton"] {display: none;}
header[data-testid="stHeader"] {
    background: rgba(10, 14, 23, 0.72);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid rgba(148, 163, 184, 0.08);
}

/* Main padding polish */
.block-container,
[data-testid="stMainBlockContainer"] {
    padding-top: 2rem;
    padding-bottom: 3rem;
    max-width: 1380px !important;
}

/* Sidebar styling */
[data-testid="stSidebar"] {
    background: linear-gradient(180deg, #0F1623 0%, #0B101B 100%);
    border-right: 1px solid rgba(148, 163, 184, 0.12);
}

.brand-box {
    background: linear-gradient(135deg, rgba(245, 158, 11, 0.16), rgba(217, 119, 6, 0.05));
    border: 1px solid rgba(245, 158, 11, 0.30);
    border-radius: 14px;
    padding: 14px 16px;
    margin-bottom: 14px;
}
.brand-title {
    font-size: 1.05rem;
    font-weight: 800;
    color: #F8FAFC;
    letter-spacing: -0.02em;
    margin: 0;
}
.brand-sub {
    font-size: 0.75rem;
    color: #FBBF24;
    font-weight: 600;
    margin-top: 2px;
}
.status-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 0.72rem;
    font-weight: 600;
    background: rgba(16, 185, 129, 0.14);
    color: #34D399;
    border: 1px solid rgba(16, 185, 129, 0.3);
    margin-top: 8px;
}
.status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #34D399;
    box-shadow: 0 0 8px #34D399;
}

/* Hero header */
.hero-card {
    background: linear-gradient(135deg, rgba(17, 24, 39, 0.92), rgba(15, 23, 42, 0.75));
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 18px;
    padding: 22px 26px;
    margin-bottom: 20px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.28);
}
.hero-title {
    font-size: 1.65rem;
    font-weight: 800;
    color: #F8FAFC;
    letter-spacing: -0.025em;
    margin: 0;
}
.hero-subtitle {
    font-size: 0.9rem;
    color: #94A3B8;
    margin-top: 4px;
}
.hero-badges {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
}

/* KPI Grid */
.kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 14px;
    margin-bottom: 20px;
}
@media (max-width: 900px) {
    .kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}
@media (max-width: 520px) {
    .kpi-grid {
        grid-template-columns: 1fr;
    }
}
.kpi-card {
    background: rgba(17, 24, 39, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.15);
    border-top: 3px solid var(--kpi-accent, #F59E0B);
    border-radius: 14px;
    padding: 16px 18px;
    transition: transform 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}
.kpi-card:hover {
    transform: translateY(-2px);
    border-color: rgba(248, 250, 252, 0.25);
    box-shadow: 0 10px 24px rgba(0, 0, 0, 0.28);
}
.kpi-label {
    font-size: 0.76rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: #94A3B8;
}
.kpi-val {
    font-size: clamp(1.25rem, 1.65vw, 1.85rem);
    font-weight: 800;
    color: #F8FAFC;
    line-height: 1.2;
    margin-top: 6px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.kpi-hint {
    font-size: 0.78rem;
    color: #CBD5E1;
    margin-top: 6px;
}

/* Section panel */
.panel-card {
    background: rgba(17, 24, 39, 0.78);
    border: 1px solid rgba(148, 163, 184, 0.14);
    border-radius: 16px;
    padding: 18px 20px;
    margin-bottom: 14px;
}
.panel-title {
    font-size: 1.02rem;
    font-weight: 700;
    color: #F8FAFC;
    margin: 0 0 10px 0;
}

/* Lead cards */
.lead-card {
    background: rgba(17, 24, 39, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.14);
    border-radius: 14px;
    padding: 14px 18px;
    margin-bottom: 10px;
    transition: border-color 0.15s ease, background 0.15s ease;
}
.lead-card:hover {
    border-color: rgba(245, 158, 11, 0.42);
    background: rgba(22, 31, 48, 0.92);
}
.lead-top {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
}
.lead-name {
    font-size: 1rem;
    font-weight: 700;
    color: #F8FAFC;
}
.lead-phone {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.78rem;
    color: #94A3B8;
    margin-left: 8px;
}
.lead-meta {
    font-size: 0.84rem;
    color: #CBD5E1;
    margin-top: 6px;
}
.lead-notes {
    font-size: 0.8rem;
    color: #94A3B8;
    margin-top: 6px;
    padding-left: 10px;
    border-left: 2px solid rgba(245, 158, 11, 0.45);
}

/* Badges & Keyword chips */
.badge {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.73rem;
    font-weight: 700;
    letter-spacing: 0.01em;
    white-space: nowrap;
}
.b-hot { background: rgba(244, 63, 94, 0.16); color: #FDA4AF; border: 1px solid rgba(244, 63, 94, 0.4); }
.b-warm { background: rgba(245, 158, 11, 0.16); color: #FCD34D; border: 1px solid rgba(245, 158, 11, 0.4); }
.b-cold { background: rgba(56, 189, 248, 0.14); color: #7DD3FC; border: 1px solid rgba(56, 189, 248, 0.35); }
.b-pos { background: rgba(16, 185, 129, 0.15); color: #6EE7B7; border: 1px solid rgba(16, 185, 129, 0.35); }
.b-neg { background: rgba(239, 68, 68, 0.16); color: #FCA5A5; border: 1px solid rgba(239, 68, 68, 0.38); }
.b-urg { background: rgba(249, 115, 22, 0.18); color: #FDBA74; border: 1px solid rgba(249, 115, 22, 0.45); }
.b-neu { background: rgba(148, 163, 184, 0.14); color: #CBD5E1; border: 1px solid rgba(148, 163, 184, 0.28); }
.b-brand { background: rgba(245, 158, 11, 0.14); color: #FBBF24; border: 1px solid rgba(245, 158, 11, 0.35); }

.kw-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
}
.kw-chip {
    background: rgba(30, 41, 59, 0.9);
    color: #CBD5E1;
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 0.72rem;
    font-family: 'JetBrains Mono', monospace;
}

/* WhatsApp-style Chat Timeline */
.chat-wrap {
    display: flex;
    flex-direction: column;
    gap: 10px;
    background: rgba(11, 16, 27, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.14);
    border-radius: 16px;
    padding: 16px;
}
.msg-row-in {
    display: flex;
    justify-content: flex-start;
}
.msg-row-out {
    display: flex;
    justify-content: flex-end;
}
.bubble-in {
    max-width: 82%;
    background: #1E293B;
    border: 1px solid rgba(148, 163, 184, 0.18);
    color: #F8FAFC;
    border-radius: 4px 16px 16px 16px;
    padding: 11px 14px;
    font-size: 0.9rem;
    line-height: 1.45;
}
.bubble-out {
    max-width: 82%;
    background: linear-gradient(135deg, #064E3B, #065F46);
    border: 1px solid rgba(52, 211, 153, 0.28);
    color: #ECFDF5;
    border-radius: 16px 4px 16px 16px;
    padding: 11px 14px;
    font-size: 0.9rem;
    line-height: 1.45;
}
.msg-meta {
    font-size: 0.72rem;
    color: #94A3B8;
    margin-top: 6px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
}

/* Login box polish */
.login-hero {
    text-align: center;
    padding: 22px 16px 8px 16px;
}
.login-emblem {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 54px;
    height: 54px;
    border-radius: 16px;
    background: linear-gradient(135deg, #F59E0B, #D97706);
    color: #0A0E17;
    font-weight: 800;
    font-size: 1.25rem;
    box-shadow: 0 10px 26px rgba(245, 158, 11, 0.28);
    margin-bottom: 12px;
}

/* Buttons & inputs polish */
div[data-testid="stForm"] {
    background: rgba(17, 24, 39, 0.78);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 16px;
    padding: 18px 20px;
}
.stTabs [data-baseweb="tab-list"] {
    gap: 8px;
}
.stTabs [data-baseweb="tab"] {
    border-radius: 10px;
    padding: 8px 16px;
    background: rgba(17, 24, 39, 0.7);
    border: 1px solid rgba(148, 163, 184, 0.14);
}
.stTabs [aria-selected="true"] {
    background: rgba(245, 158, 11, 0.16) !important;
    border-color: rgba(245, 158, 11, 0.45) !important;
    color: #FCD34D !important;
}
</style>
"""


def esc(val: Any) -> str:
    return html.escape("" if val is None else str(val))


def score_badge(score: str) -> str:
    s = (score or "Cold").strip()
    if s == "Hot":
        return '<span class="badge b-hot">🔥 Hot</span>'
    if s == "Warm":
        return '<span class="badge b-warm">🌤️ Warm</span>'
    return '<span class="badge b-cold">❄️ Cold</span>'


def sentiment_badge(sentiment: str | None) -> str:
    s = (sentiment or "neutral").lower()
    cls = {
        "positive": "b-pos",
        "negative": "b-neg",
        "urgent": "b-urg",
    }.get(s, "b-neu")
    return f'<span class="badge {cls}">{esc(s.title())}</span>'


def stage_badge(stage: str | None) -> str:
    s = (stage or "Interested").strip()
    cls = {
        "Converted": "b-pos",
        "Negotiating": "b-warm",
        "Lost": "b-neg",
    }.get(s, "b-cold")
    return f'<span class="badge {cls}">{esc(s)}</span>'


def status_badge(status: str | None) -> str:
    s = (status or "pending").lower()
    cls = {
        "completed": "b-pos",
        "scheduled": "b-cold",
        "overdue": "b-neg",
    }.get(s, "b-warm")
    return f'<span class="badge {cls}">{esc(s.title())}</span>'


def keyword_pills(keywords: list[str] | None) -> str:
    if not keywords:
        return ""
    chips = "".join(f'<span class="kw-chip">#{esc(k)}</span>' for k in keywords[:8])
    return f'<div class="kw-row">{chips}</div>'


def inject_css() -> None:
    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


def setup_page(title: str, icon: str = "✨") -> None:
    st.set_page_config(
        page_title=f"{title} · O-Mission Crafting",
        page_icon=icon,
        layout="wide",
    )
    inject_css()


def clean_html(raw: str) -> str:
    """Strip indentation and blank lines so Markdown never turns HTML into a code block."""
    return "".join(line.strip() for line in raw.splitlines() if line.strip())


def live_refresh_seconds(health: dict[str, Any] | None = None, *, default: int = 2) -> int:
    import api_client

    raw = (health or {}).get("dashboard_refresh_seconds") or default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = default
    if api_client.is_cloud_runtime() or api_client.is_embedded_backend():
        return max(8, min(30, val))
    return max(2, min(30, val))


def format_analysis_speed_line(health: dict[str, Any] | None = None, extra_metrics: dict[str, Any] | None = None) -> str:
    metrics = extra_metrics or (health or {}).get("last_analysis_metrics") or {}
    ms = metrics.get("analysis_ms")
    at = metrics.get("analyzed_at") or ""
    if ms is not None:
        return f"⚡ Analyzed in {ms} ms ({metrics.get('score') or '-'} · {metrics.get('phone') or '-'} @ {at})"
    return "⚡ Sub-10ms real-time AI & rule extraction ready"


def render_sidebar(health: dict[str, Any] | None = None) -> None:
    import api_client

    with st.sidebar:
        conn_info = api_client.backend_connection_info()
        is_embedded = bool(conn_info.get("is_embedded"))
        is_cloud = bool(conn_info.get("is_cloud"))
        observe = (health or {}).get("observe_only_mode", True)
        auto_send = (health or {}).get("auto_send_enabled", False)
        db_ok = (health or {}).get("db", "ok") == "ok"
        sheet_url = (health or {}).get("google_sheet_url") or ""
        sheet_interval = int((health or {}).get("google_sheet_sync_interval_seconds") or 15)
        sheet_auto = bool((health or {}).get("google_sheet_auto_sync_enabled", True))
        dash_sec = live_refresh_seconds(health, default=2)
        mode_text = (
            "Listening Only"
            if observe
            else ("Auto-Reply Active" if auto_send else "Ask Before Sending")
        )
        db_backend = (health or {}).get("db_backend", "")
        if not db_ok:
            db_text = "DB Offline"
        elif is_cloud and is_embedded:
            db_text = "Cloud Sandbox DB (Connect Bridge)"
        elif is_cloud and not is_embedded:
            db_text = "Live Remote API Connected"
        elif db_backend == "sqlite":
            db_text = "Local SQLite Store"
        else:
            db_text = "PostgreSQL Connected"

        sheet_line = (
            f"📊 Google Sheet Sync ({sheet_interval}s) · UI ({dash_sec}s)"
            if (sheet_url and sheet_auto)
            else f"⏱️ UI Auto-Refresh ({dash_sec}s)"
        )

        wa_num = esc(str((health or {}).get("wa_business_number") or "Not Set"))
        st.markdown(
            clean_html(
                f"""
                <div class="brand-box">
                    <div class="brand-title">O-Mission Crafting</div>
                    <div class="brand-sub">SmartLead · WhatsApp AI</div>
                    <div class="status-pill"><span class="status-dot"></span>{esc(mode_text)}</div>
                    <div style="font-size:0.72rem;color:#94A3B8;margin-top:6px;">● {esc(db_text)}</div>
                    <div style="font-size:0.72rem;color:#38BDF8;margin-top:3px;">📱 WA: {wa_num}</div>
                    <div style="font-size:0.71rem;color:#34D399;margin-top:3px;">{esc(sheet_line)}</div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

        if sheet_url:
            st.link_button("📊 Open Live Google Sheet", sheet_url, width="stretch")

        if st.session_state.get("token"):
            owner = esc(st.session_state.get("owner_email", "owner"))
            st.caption(f"Signed in: `{owner}`")
            try:
                ws_list = (api_client.get("/workspaces").get("items") or []) if hasattr(api_client, "get") else []
            except Exception:
                ws_list = []
            if len(ws_list) > 1:
                ws_emails = [str(w.get("email") or "") for w in ws_list if w.get("email")]
                cur_ws = str((health or {}).get("workspace_email") or st.session_state.get("owner_email") or "").strip().lower()
                default_idx = ws_emails.index(cur_ws) if cur_ws in ws_emails else 0
                ws_labels = {
                    str(w.get("email") or ""): f"{w.get('display_name') or w.get('email')} ({w.get('wa_business_number') or 'No WA'})"
                    for w in ws_list
                }
                picked_ws = st.selectbox(
                    "Active User Workspace",
                    options=ws_emails,
                    index=default_idx,
                    format_func=lambda e: ws_labels.get(e, e),
                    key="sb_active_workspace_pick",
                )
                if picked_ws != cur_ws and st.button("🔁 Switch User & Load Sheet", key="sb_switch_ws_btn", width="stretch"):
                    try:
                        api_client.switch_workspace(picked_ws)
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Switch failed: {exc}")
            if is_cloud or is_embedded or st.session_state.get("live_api_base_url"):
                with st.expander("🔌 Live Backend Bridge", expanded=(is_cloud and is_embedded)):
                    with st.form("sidebar_live_bridge_form"):
                        sb_url = st.text_input(
                            "Backend URL",
                            value=st.session_state.get("live_api_base_url") or "",
                            placeholder="https://...trycloudflare.com",
                        )
                        sb_pwd = st.text_input(
                            "Password",
                            type="password",
                            placeholder="Owner password",
                        )
                        if st.form_submit_button("Connect Live", type="primary", width="stretch"):
                            ok, msg = api_client.connect_live_backend_url(
                                sb_url,
                                email=st.session_state.get("owner_email") or "owner@omission.in",
                                password=sb_pwd,
                            )
                            if ok:
                                st.success(msg)
                                st.rerun()
                            else:
                                st.error(msg)
                    if st.session_state.get("live_api_base_url") and st.button(
                        "Disconnect Bridge", key="sb_disconnect_bridge", width="stretch"
                    ):
                        st.session_state.pop("live_api_base_url", None)
                        api_client.clear_backend_cache()
                        st.cache_data.clear()
                        st.rerun()
            if st.button("Sign Out", width="stretch"):
                st.session_state.clear()
                st.rerun()


def render_hero(title: str, subtitle: str, badges_html: str = "") -> None:
    st.markdown(
        clean_html(
            f"""
            <div class="hero-card">
                <div>
                    <h1 class="hero-title">{esc(title)}</h1>
                    <div class="hero-subtitle">{esc(subtitle)}</div>
                </div>
                <div class="hero-badges">{badges_html}</div>
            </div>
            """
        ),
        unsafe_allow_html=True,
    )


def render_kpi_cards(cards: list[dict[str, Any]]) -> None:
    html_cards = []
    for c in cards:
        accent = c.get("accent", "#F59E0B")
        html_cards.append(
            clean_html(
                f"""
                <div class="kpi-card" style="--kpi-accent:{accent};">
                    <div class="kpi-label">{esc(c['label'])}</div>
                    <div class="kpi-val">{esc(c['value'])}</div>
                    <div class="kpi-hint">{esc(c.get('hint', ''))}</div>
                </div>
                """
            )
        )
    st.markdown(f'<div class="kpi-grid">{"".join(html_cards)}</div>', unsafe_allow_html=True)


def render_lead_card(lead: dict[str, Any]) -> None:
    client_name = esc(lead.get("client_name") or lead.get("name") or lead.get("phone"))
    sender_name = esc(lead.get("sender_name") or lead.get("name") or "-")
    phone = esc(lead.get("phone"))
    interest = esc(lead.get("service_needed") or lead.get("product_interest") or "General inquiry")
    intent = esc(lead.get("latest_intent") or "-")
    msgs = int(lead.get("message_count") or 0)
    plan = esc(lead.get("followup_plan") or "Long-Term Nurturing")
    notes = lead.get("notes")
    notes_html = f'<div class="lead-notes">{esc(notes)}</div>' if notes else ""
    kws_html = keyword_pills(lead.get("keywords"))
    order_specs = [
        ("Sender", sender_name if sender_name != client_name else ""),
        ("Qty", lead.get("quantity")),
        ("Rate", lead.get("rate")),
        ("Quality", lead.get("quality")),
        ("Due", lead.get("target_date")),
        ("Size", lead.get("order_size")),
        ("Delivery", lead.get("delivery_through")),
    ]
    specs_html = " &nbsp;·&nbsp; ".join(
        f"<strong>{label}:</strong> {esc(val)}"
        for label, val in order_specs
        if val and str(val).strip() not in ("", "-")
    )
    specs_block = f'<div class="lead-meta">{specs_html}</div>' if specs_html else ""
    order_lbl = str(lead.get("order_label") or "").strip() or (
        f"Order #{int(lead.get('order_number') or 1)}"
    )
    paused_raw = lead.get("bot_paused_until")
    is_paused_card = False
    if paused_raw:
        try:
            pdt = datetime.fromisoformat(str(paused_raw).replace("Z", "+00:00"))
            if pdt.tzinfo is None:
                pdt = pdt.replace(tzinfo=timezone.utc)
            is_paused_card = pdt > datetime.now(timezone.utc)
        except Exception:
            is_paused_card = False
    order_cnt = int(lead.get("contact_order_count") or 1)
    order_badge_txt = f"📦 {order_lbl}" if order_cnt <= 1 else f"📦 {order_lbl} ({order_cnt} orders)"
    insight_html = "".join(
        f'<div class="lead-meta"><strong>{label}:</strong> {esc(value)}</div>'
        for label, value in (
            ("Urgency", (lead.get("urgency") or "").title()),
            ("Insight", lead.get("insight_summary")),
            ("Last msg", (lead.get("last_message_body") or "")[:160]),
            ("Your last reply", (lead.get("last_manual_reply") or "")[:160]),
        )
        if value
    )

    badge_items = [
        f'<span class="badge b-brand">{esc(order_badge_txt)}</span>',
        score_badge(lead.get("score", "Cold")),
        stage_badge(lead.get("stage", "Interested")),
        sentiment_badge(lead.get("latest_sentiment")),
        status_badge(lead.get("followup_status")),
    ]
    if is_paused_card:
        badge_items.append('<span class="badge b-warm">⏸️ Chat Paused · Existing Data</span>')
    badges = " ".join(badge_items)

    st.markdown(
        clean_html(
            f"""
            <div class="lead-card">
                <div class="lead-top">
                    <div><span class="lead-name">{client_name}</span><span class="lead-phone">{phone}</span></div>
                    <div style="display:flex;flex-wrap:wrap;gap:6px;">{badges}</div>
                </div>
                <div class="lead-meta">
                    <strong>Service:</strong> {interest} &nbsp;·&nbsp;
                    <strong>Intent:</strong> <code>{intent}</code> &nbsp;·&nbsp;
                    <strong>Msgs:</strong> {msgs} &nbsp;·&nbsp;
                    <strong>Track:</strong> {plan}
                </div>
                {specs_block}
                {insight_html}
                {kws_html}
                {notes_html}
            </div>
            """
        ),
        unsafe_allow_html=True,
    )


def render_chat_timeline(messages: list[dict[str, Any]]) -> None:
    if not messages:
        st.info("No messages recorded in this conversation yet.")
        return

    chunks: list[str] = ['<div class="chat-wrap">']
    for m in messages:
        is_in = m.get("direction") == "inbound"
        row_cls = "msg-row-in" if is_in else "msg-row-out"
        bubble_cls = "bubble-in" if is_in else "bubble-out"
        who = "Customer" if is_in else "Owner · Manual WhatsApp"
        ts = str(m.get("sent_at") or "")[:19].replace("T", " ")
        body = esc(m.get("body") or "").replace("\n", "<br/>")

        tags = ""
        if m.get("intent"):
            tags += f' <span class="badge b-brand">{esc(m["intent"])}</span>'
        if m.get("sentiment"):
            tags += f' {sentiment_badge(m["sentiment"])}'
        kws = keyword_pills(m.get("keywords"))

        chunks.append(
            clean_html(
                f"""
                <div class="{row_cls}">
                    <div class="{bubble_cls}">
                        <div>{body}</div>
                        {kws}
                        <div class="msg-meta">
                            <span>{esc(who)}</span> · <span>{esc(ts)}</span>{tags}
                        </div>
                    </div>
                </div>
                """
            )
        )
    chunks.append("</div>")
    st.markdown("".join(chunks), unsafe_allow_html=True)


@st.cache_data(ttl=20, show_spinner=False)
def _cached_dl_bytes(base_url: str, token_sig: str, which: str, kind: str, cache_tag: str) -> bytes:
    import api_client

    _ = (base_url, token_sig, cache_tag)
    return api_client.get_bytes(
        "/integrations/sheets/verification/download",
        {"which": which, "kind": kind},
    )


def _render_dl_row(
    api_client_mod: Any,
    specs: list[tuple[str, str, str, str, str]],
    *,
    key_prefix: str,
    cache_tag: str = "",
) -> None:
    conn = api_client_mod.backend_connection_info() if hasattr(api_client_mod, "backend_connection_info") else {}
    base_url = str(conn.get("url") or "")
    tok = str(st.session_state.get("token") or "")[-12:]
    cols = st.columns(len(specs))
    for idx, (which, kind, label, fname, mime) in enumerate(specs):
        try:
            payload = _cached_dl_bytes(base_url, tok, which, kind, cache_tag)
        except Exception:
            payload = b""
        cols[idx].download_button(
            label=label,
            data=payload,
            file_name=fname,
            mime=mime,
            key=f"{key_prefix}_dl_{which}_{kind}",
            disabled=not bool(payload),
            width="stretch",
        )


def render_quick_verification_downloads(api_client_mod: Any, *, key_prefix: str = "home") -> None:
    """Compact Home/Overview bar for 1-click Old & New sheet verification downloads."""
    try:
        vdata = api_client_mod.get("/integrations/sheets/verification/status")
    except Exception:
        return

    old_snap = vdata.get("old_snapshot") or {}
    new_snap = vdata.get("new_snapshot") or {}
    diff = vdata.get("diff") or {}
    old_lbl = str(old_snap.get("label") or diff.get("old_date") or "old")
    new_lbl = str(new_snap.get("label") or diff.get("new_date") or "new")
    xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    st.divider()
    st.subheader("📅 Daily Google Sheet Verification · Old vs New Downloads")
    st.caption(
        f"Old Sheet (`{old_lbl}`): **{diff.get('old_lead_count', 0)} leads** · "
        f"New Sheet (`{new_lbl}`): **{diff.get('new_lead_count', 0)} leads** · "
        f"Delta: **+{diff.get('added_count', 0)} new / {diff.get('modified_count', 0)} updated** · "
        f"Status: **{diff.get('verification_status', 'VERIFIED')}**"
    )
    tag = f"{old_lbl}:{new_lbl}:{diff.get('old_sha256', '')}:{diff.get('new_sha256', '')}"
    _render_dl_row(
        api_client_mod,
        [
            ("new_xlsx", "leads", f"✨ New Sheet ({new_lbl}).xlsx", f"SmartLead-NEW-Sheet-{new_lbl}.xlsx", xlsx_mime),
            ("old_xlsx", "leads", f"📜 Old Sheet ({old_lbl}).xlsx", f"SmartLead-OLD-Sheet-{old_lbl}.xlsx", xlsx_mime),
            ("comparison_xlsx", "leads", "⚖️ Old vs New Report.xlsx", f"SmartLead-Verification-Comparison-{old_lbl}_vs_{new_lbl}.xlsx", xlsx_mime),
            ("bundle", "leads", "📦 Full Pack (.zip)", f"SmartLead-Verification-Old-{old_lbl}_vs_New-{new_lbl}.zip", "application/zip"),
        ],
        key_prefix=key_prefix,
        cache_tag=tag,
    )


def render_daily_verification_panel(
    api_client_mod: Any,
    *,
    key_prefix: str = "leads",
    show_header: bool = True,
) -> None:
    """Shared dashboard UI for daily Old vs New Google Sheet verification & XLSX/CSV/ZIP downloads."""
    import pandas as pd

    if show_header:
        st.divider()
        st.subheader("📅 Daily Google Sheet Refresh & Old-vs-New Verification Downloads")
        st.caption(
            "Every day automatically preserves the previous verified snapshot as Old Sheet, refreshes today's New Sheet live, "
            "computes SHA-256 integrity checksums & row deltas, and lets you download Old, New, Diff, and full ZIP verification packs."
        )

    try:
        vdata = api_client_mod.get("/integrations/sheets/verification/status")
    except Exception as exc:
        st.warning(f"Daily verification service unavailable right now: {exc}")
        return

    old_snap = vdata.get("old_snapshot") or {}
    new_snap = vdata.get("new_snapshot") or {}
    diff = vdata.get("diff") or {}
    old_lbl = str(old_snap.get("label") or diff.get("old_date") or "old")
    new_lbl = str(new_snap.get("label") or diff.get("new_date") or "new")

    a1, a2, a3, a4 = st.columns([1.4, 1.0, 1.0, 1.0])
    if a1.button("🔄 Run Daily Rollover & Verify Now", key=f"{key_prefix}_run_rollover", type="primary", width="stretch"):
        try:
            res = api_client_mod.post("/integrations/sheets/daily-rollover?force=true&sync_google_sheet=true")
            rdiff = res.get("diff") or {}
            st.success(
                f"Verified {rdiff.get('old_date')} ({rdiff.get('old_lead_count', 0)} leads) → "
                f"{rdiff.get('new_date')} ({rdiff.get('new_lead_count', 0)} leads). "
                f"Status: {rdiff.get('verification_status', 'VERIFIED')}"
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Daily rollover failed: {exc}")

    if vdata.get("google_sheet_url"):
        a2.link_button("📊 Open Google Sheet", vdata["google_sheet_url"], width="stretch")
    if vdata.get("google_sheet_xlsx_export_url"):
        a3.link_button("📥 Export Live Sheet (.xlsx)", vdata["google_sheet_xlsx_export_url"], width="stretch")
    if vdata.get("google_sheet_csv_export_url"):
        a4.link_button("📥 Export Live Sheet (.csv)", vdata["google_sheet_csv_export_url"], width="stretch")

    render_kpi_cards(
        [
            {
                "label": f"Old Sheet ({old_lbl})",
                "value": f"{diff.get('old_lead_count', 0)} leads",
                "hint": f"{diff.get('old_message_count', 0)} msgs · SHA {str(diff.get('old_sha256') or '')[:12]}…",
                "accent": "#94A3B8",
            },
            {
                "label": f"New Sheet ({new_lbl})",
                "value": f"{diff.get('new_lead_count', 0)} leads",
                "hint": f"{diff.get('new_message_count', 0)} msgs · SHA {str(diff.get('new_sha256') or '')[:12]}…",
                "accent": "#34D399",
            },
            {
                "label": "Verified Delta",
                "value": f"+{diff.get('added_count', 0)} / {diff.get('modified_count', 0)} upd",
                "hint": f"+{diff.get('message_delta', 0)} msgs · {diff.get('unchanged_count', 0)} unchanged",
                "accent": "#F59E0B",
            },
            {
                "label": "Audit Status",
                "value": diff.get("verification_status", "VERIFIED"),
                "hint": f"Tab: {vdata.get('old_tab', 'OldSheetSnapshot')}",
                "accent": "#38BDF8",
            },
        ]
    )

    tag = f"{old_lbl}:{new_lbl}:{diff.get('old_sha256', '')}:{diff.get('new_sha256', '')}"
    xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    xlsx_specs = [
        ("new_xlsx", "leads", f"✨ Download New Sheet ({new_lbl}).xlsx", f"SmartLead-NEW-Sheet-{new_lbl}.xlsx", xlsx_mime),
        ("old_xlsx", "leads", f"📜 Download Old Sheet ({old_lbl}).xlsx", f"SmartLead-OLD-Sheet-{old_lbl}.xlsx", xlsx_mime),
        ("comparison_xlsx", "leads", f"⚖️ Old vs New Comparison ({old_lbl} vs {new_lbl}).xlsx", f"SmartLead-Verification-Comparison-{old_lbl}_vs_{new_lbl}.xlsx", xlsx_mime),
    ]
    _render_dl_row(api_client_mod, xlsx_specs, key_prefix=f"{key_prefix}_xlsx", cache_tag=tag)

    dl_specs = [
        ("bundle", "leads", f"📦 Complete Verification Pack ({old_lbl} vs {new_lbl}).zip", f"SmartLead-Verification-Old-{old_lbl}_vs_New-{new_lbl}.zip", "application/zip"),
        ("diff", "leads", f"📊 Old vs New Diff Report ({old_lbl} vs {new_lbl}).csv", f"SmartLead-Verification-Diff-{old_lbl}_vs_{new_lbl}.csv", "text/csv"),
        ("old", "leads", f"📜 Old Sheet Leads ({old_lbl}).csv", f"SmartLead-OLD-WhatsAppLeads-{old_lbl}.csv", "text/csv"),
        ("new", "leads", f"✨ New Sheet Leads ({new_lbl}).csv", f"SmartLead-NEW-WhatsAppLeads-{new_lbl}.csv", "text/csv"),
        ("old", "messages", f"💬 Old Sheet Messages ({old_lbl}).csv", f"SmartLead-OLD-WhatsAppMessages-{old_lbl}.csv", "text/csv"),
        ("new", "messages", f"⚡ New Sheet Messages ({new_lbl}).csv", f"SmartLead-NEW-WhatsAppMessages-{new_lbl}.csv", "text/csv"),
    ]
    _render_dl_row(api_client_mod, dl_specs[:2], key_prefix=f"{key_prefix}_r1", cache_tag=tag)
    _render_dl_row(api_client_mod, dl_specs[2:], key_prefix=f"{key_prefix}_r2", cache_tag=tag)

    tab_diff, tab_old, tab_new, tab_hist = st.tabs(
        [
            "🔍 Old vs New Diff Report",
            f"📜 Old Sheet ({old_lbl})",
            f"✨ New Sheet ({new_lbl})",
            "🗓️ Daily Verification History",
        ]
    )
    with tab_diff:
        drows = diff.get("diff_rows") or []
        if drows:
            st.dataframe(pd.DataFrame(drows), width="stretch", hide_index=True)
        else:
            st.success("Old Sheet and New Sheet are 100% identical (0 row deltas).")

    with tab_old:
        old_preview = vdata.get("old_leads_preview") or []
        if old_preview:
            st.dataframe(pd.DataFrame(old_preview), width="stretch", hide_index=True)
        else:
            st.info("No rows in Old Sheet snapshot yet.")

    with tab_new:
        new_preview = vdata.get("new_leads_preview") or []
        if new_preview:
            st.dataframe(pd.DataFrame(new_preview), width="stretch", hide_index=True)
        else:
            st.info("No rows in New Sheet snapshot yet.")

    with tab_hist:
        hist = vdata.get("history") or []
        if hist:
            st.dataframe(pd.DataFrame(hist), width="stretch", hide_index=True)
        else:
            st.info("No verification history entries yet.")
