import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("Follow-Up Management", icon="📅")
api_client.require_login()

health = api_client.get_health_safe()
refresh_secs = ui_theme.live_refresh_seconds(health, default=15)

ui_theme.render_hero(
    "Follow-Up Management",
    "Action queues organized by AI lead bifurcation (Priority Hot, Warm, Cold) — synced with Google Sheets within 30s",
)

auto_refresh = st.toggle(f"⚡ Auto-Refresh Follow-Up Queues ({refresh_secs}s)", value=True, key="fu_auto_refresh")


def _render_bucket(bucket_leads: list[dict], key_prefix: str) -> None:
    if not bucket_leads:
        st.info("No open leads in this track.")
        return
    for l in bucket_leads:
        lead_id = l["id"]
        ui_theme.render_lead_card(l)
        due = str(l.get("next_followup_at") or "-")[:16].replace("T", " ")
        with st.expander(f"Update follow-up & notes · Due {due}", expanded=(l["score"] == "Hot")):
            note = st.text_input(
                "Business note / next step",
                value=l.get("notes") or "",
                key=f"{key_prefix}_note_{lead_id}",
            )
            c1, c2, c3, _ = st.columns([1.2, 1.2, 1.2, 3])
            if c1.button("Mark Scheduled", key=f"{key_prefix}_sched_{lead_id}", width="stretch"):
                api_client.patch(f"/leads/{lead_id}", {"followup_status": "scheduled", "notes": note})
                st.rerun()
            if c2.button("Mark Completed", key=f"{key_prefix}_done_{lead_id}", type="primary", width="stretch"):
                api_client.patch(f"/leads/{lead_id}", {"followup_status": "completed", "notes": note})
                st.rerun()
            if c3.button("Mark Converted", key=f"{key_prefix}_conv_{lead_id}", width="stretch"):
                api_client.patch(
                    f"/leads/{lead_id}",
                    {"stage": "Converted", "followup_status": "completed", "notes": note},
                )
                st.rerun()


def _render_followups_live() -> None:
    try:
        leads = api_client.get("/leads").get("items", [])
    except Exception as exc:
        st.error(f"Failed to load follow-ups: {exc}")
        return

    active_leads = [l for l in leads if l.get("stage") not in ("Converted", "Lost")]
    hot_leads = [l for l in active_leads if l["score"] == "Hot"]
    warm_leads = [l for l in active_leads if l["score"] == "Warm"]
    cold_leads = [l for l in active_leads if l["score"] == "Cold"]

    tab_hot, tab_warm, tab_cold = st.tabs(
        [
            f"🔥 Priority Follow-up ({len(hot_leads)})",
            f"🌤️ Regular Follow-up ({len(warm_leads)})",
            f"❄️ Long-Term Nurturing ({len(cold_leads)})",
        ]
    )

    with tab_hot:
        _render_bucket(hot_leads, "hot")
    with tab_warm:
        _render_bucket(warm_leads, "warm")
    with tab_cold:
        _render_bucket(cold_leads, "cold")


if auto_refresh and hasattr(st, "fragment"):
    @st.fragment(run_every=refresh_secs)
    def _auto_followups_fragment() -> None:
        _render_followups_live()

    _auto_followups_fragment()
else:
    _render_followups_live()
