import json
import httpx
import pandas as pd
import streamlit as st

import api_client
import ui_theme

ui_theme.setup_page("FreeModel Workflow", icon="⚡")
api_client.require_login()

ui_theme.render_hero(
    "FreeModel Workflow Backend (w0my9y5851b07p4pul)",
    "Integrated execution engine for 'WhatsApp lead pipeline': 23-node inbound scoring + approval queue + morning follow-up digest",
)

if st.session_state.get("fm_flash"):
    st.success(st.session_state.pop("fm_flash"))


def _err_msg(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            detail = exc.response.json().get("detail")
            if detail:
                return str(detail)
        except Exception:
            pass
    return str(exc)


try:
    fm = api_client.get("/freemodel/status")
except Exception as exc:
    st.error(f"Could not load FreeModel integration status: {_err_msg(exc)}")
    st.stop()

graph = fm.get("graph") or {}
pending_approvals = fm.get("pending_approvals") or []
mode_labels = {"native": "Native Engine", "cloud": "FreeModel Cloud", "hybrid": "Hybrid (Both)"}
cur_mode = fm.get("execution_mode", "native")

ui_theme.render_kpi_cards(
    [
        {
            "label": "Execution Backend",
            "value": mode_labels.get(cur_mode, cur_mode.title()),
            "hint": f"ID: {fm.get('workflow_id', 'w0my9y5851b07p4pul')}",
            "accent": "#34D399" if cur_mode == "native" or fm.get("cloud_ready") else "#FBBF24",
        },
        {
            "label": "Workflow Graph",
            "value": f"{graph.get('total_elements', 0)} Nodes",
            "hint": f"{graph.get('total_edges', 0)} edges · 2 trigger pipelines",
            "accent": "#38BDF8",
        },
        {
            "label": "Pending Approvals (n7)",
            "value": fm.get("pending_approvals_count", 0),
            "hint": "Waiting owner reply decision",
            "accent": "#FB7185" if fm.get("pending_approvals_count", 0) else "#34D399",
        },
        {
            "label": "FreeModel Leads",
            "value": fm.get("freemodel_leads_count", 0),
            "hint": "Cloud API: Ready" if fm.get("api_key_configured") else "Cloud Key: Optional (Native Active)",
            "accent": "#F59E0B",
        },
    ]
)

tab_run, tab_digest, tab_cloud = st.tabs(
    [
        f"▶️ Run & Approve Replies ({len(pending_approvals)})",
        "🌅 Daily Waiting Digest (n10–n15)",
        "🔌 Cloud Bridge & Fixed Workflow JSON",
    ]
)

with tab_run:
    st.subheader("Pipeline A — Inbound Customer Workflow (`n1 → n2 → n19 → n5/n6 → n7`)")
    st.caption(
        "Simulates or executes a live `n1` WhatsApp trigger payload (`{from, name, text}`): scores Hot/Warm/Cold + intent (`n2`), "
        "upserts contact/message/lead (`n19`), fires urgent alert if Hot (`n5/n6`), and queues owner approval (`n7`)."
    )

    with st.form("fm_inbound_form"):
        c1, c2 = st.columns(2)
        in_phone = c1.text_input("Customer WhatsApp (`from`)", value="+919876543210")
        in_name = c2.text_input("Customer Name (`name`)", value="Neha")
        in_text = st.text_area(
            "Inbound Customer Message (`text`)",
            value="Hi, please send the price list for 50 custom gift boxes needed urgently!",
            height=90,
        )
        if st.form_submit_button("▶️ Execute FreeModel Inbound Pipeline", type="primary"):
            if not in_phone.strip() or not in_text.strip():
                st.error("Both customer phone and message text are required.")
            else:
                try:
                    res = api_client.post(
                        "/freemodel/run",
                        {
                            "from": in_phone.strip(),
                            "name": in_name.strip() or "WhatsApp customer",
                            "text": in_text.strip(),
                            "type": "text",
                        },
                    )
                    st.session_state["fm_last_run"] = res
                    st.session_state["fm_flash"] = (
                        f"Executed {res.get('workflow_id')} in {res.get('execution_mode')} mode! "
                        f"Scored {res.get('score', '-')} ({res.get('intent', '-')})."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Workflow execution failed: {_err_msg(exc)}")

    last_run = st.session_state.get("fm_last_run")
    if last_run:
        with st.container(border=True):
            st.markdown("#### Latest Workflow Execution Trace")
            if last_run.get("score"):
                r1, r2, r3, r4 = st.columns(4)
                r1.metric("n2 Score", last_run.get("score"))
                r2.metric("n2 Intent", last_run.get("intent") or "-")
                r3.metric("n6 Hot Alert", "Triggered" if last_run.get("hot_alert_triggered") else "Skipped")
                r4.metric("n7 Status", "Waiting Approval" if last_run.get("waiting_approval") else "Done")
                st.write("**n2 Reason:**", last_run.get("reason") or "-")
                st.info(f"**n2 Drafted Reply (<60 words):** {last_run.get('draft_reply') or '-'}")
            if last_run.get("cloud_error"):
                st.warning(f"Cloud forward note: {last_run['cloud_error']}")
            trace = last_run.get("trace") or []
            if trace:
                st.dataframe(pd.DataFrame(trace), width="stretch", hide_index=True)

    st.divider()
    st.subheader(f"Node n7 Approval Queue — Ask Owner Before Sending ({len(pending_approvals)})")
    if not pending_approvals:
        st.info("No pending replies waiting at node `n7`. Run an inbound message above to test the approval branch (`n8/n21` vs `n17/n23`).")
    else:
        for d in pending_approvals:
            did = d["id"]
            with st.container(border=True):
                top_l, top_r = st.columns([3, 1])
                top_l.markdown(
                    f"**{d.get('contact_name') or d.get('phone')}** (`{d.get('phone')}`) · "
                    f"Score: `{d.get('score') or '-'}` · Urgency: `{(d.get('urgency') or '-').title()}`"
                )
                top_r.caption(f"Intent: `{d.get('intent')}`")
                if d.get("insight_summary"):
                    st.caption(f"Reason / Insight: {d['insight_summary']}")
                edited_text = st.text_area(
                    "Reply to send on WhatsApp (`n8` -> `n21`)",
                    value=d.get("text") or "",
                    key=f"fm_edit_{did}",
                    height=80,
                )
                b1, b2, _ = st.columns([1.3, 1.3, 3])
                if b1.button("✅ Approve & Send (n7.o0 -> n8)", key=f"fm_ok_{did}", type="primary"):
                    try:
                        out = api_client.post(f"/freemodel/approve/{did}", {"edited_text": edited_text})
                        st.session_state["fm_flash"] = (
                            f"Approved branch executed ({' -> '.join(out.get('trace') or [])}) · Provider ID: {out.get('provider_wamid')}"
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Approve failed: {_err_msg(exc)}")
                if b2.button("✖️ Reject & Log (n7.o1 -> n17)", key=f"fm_rej_{did}"):
                    try:
                        out = api_client.post(f"/freemodel/reject/{did}", {})
                        st.session_state["fm_flash"] = (
                            f"Rejected branch executed ({' -> '.join(out.get('trace') or [])})."
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Reject failed: {_err_msg(exc)}")

with tab_digest:
    st.subheader("Pipeline B — Scheduled Waiting Leads Digest (`n10 → n11 → n12 → n24 → n14 → n15`)")
    st.caption(
        "Finds leads whose status is still waiting for a reply, deduplicates by phone (`n24`), aggregates into one list (`n14`), "
        "and generates your follow-up alert (`n15`)."
    )
    d_c1, d_c2 = st.columns([2, 1])
    cutoff_hrs = d_c1.slider(
        "Only include leads waiting at least (hours) — set 0 to inspect all waiting leads now",
        min_value=0,
        max_value=72,
        value=0,
        step=6,
    )
    if d_c2.button("🌅 Run Waiting Digest Now", type="primary"):
        try:
            digest = api_client.post("/freemodel/daily-digest", {"older_than_hours": int(cutoff_hrs)})
            st.session_state["fm_digest"] = digest
        except Exception as exc:
            st.error(f"Digest failed: {_err_msg(exc)}")

    digest = st.session_state.get("fm_digest")
    if digest:
        st.success(f"**{digest.get('alert_title')}** (`{' -> '.join(digest.get('trace') or [])}`)")
        items = digest.get("items") or []
        if items:
            st.dataframe(pd.DataFrame(items), width="stretch", hide_index=True)
        else:
            st.info("No leads matched that cutoff window.")

with tab_cloud:
    st.subheader("Connect FreeModel Cloud (`hooks.freemodel.in`) & Export Repaired Workflow JSON")
    st.markdown(
        f"""
        - **FreeModel Run Endpoint:** `POST {fm.get('base_url')}/workflows/{fm.get('workflow_id')}/run?wait=1`
        - **Website Inbound Webhook Endpoint:** `POST /freemodel/webhook` *(accepts `{{from, name, text, type, message_id}}` with Bearer token)*
        - **Two bugs found & fixed in your exported workflow JSON:**
          1. Node `n19` (*Save the lead on my website*) held one-time DDL (`CREATE TABLE ... CREATE ROLE`) instead of a parameterized `UPSERT RETURNING contact_id, message_id`.
          2. Nodes `n20` & `n22` passed `steps.n3.id` (FreeModel integer row ID) into PostgreSQL `drafts.message_id` (`UUID`), which fails with `invalid input syntax for type uuid`. Fixed to pass `steps.n19.message_id`.
        """
    )

    with st.form("fm_config_form"):
        cfg_c1, cfg_c2 = st.columns(2)
        exec_mode = cfg_c1.selectbox(
            "Backend Execution Mode",
            options=["native", "hybrid", "cloud"],
            index=["native", "hybrid", "cloud"].index(cur_mode if cur_mode in ("native", "hybrid", "cloud") else "native"),
            format_func=lambda x: {
                "native": "Native Engine (Run all 22 nodes inside FastAPI right now)",
                "hybrid": "Hybrid (Run locally AND forward to FreeModel Cloud API)",
                "cloud": "Cloud Only (Delegate via hooks.freemodel.in Run API)",
            }[x],
        )
        wf_id = cfg_c2.text_input("FreeModel Workflow ID", value=fm.get("workflow_id") or "w0my9y5851b07p4pul")
        cfg_c3, cfg_c4 = st.columns(2)
        base_url = cfg_c3.text_input("FreeModel Hooks Base URL", value=fm.get("base_url") or "https://hooks.freemodel.in/v1")
        api_key = cfg_c4.text_input(
            "FreeModel API Key (from flow.freemodel.in -> Share -> Create API key)",
            type="password",
            placeholder="Leave blank if keeping saved key or running Native mode",
        )
        if st.form_submit_button("💾 Save FreeModel Backend Configuration", type="primary"):
            try:
                upd = api_client.post(
                    "/freemodel/configure",
                    {
                        "execution_mode": exec_mode,
                        "workflow_id": wf_id.strip(),
                        "base_url": base_url.strip(),
                        "api_key": api_key.strip(),
                    },
                )
                st.session_state["fm_flash"] = f"FreeModel backend updated (mode={upd['execution_mode']})."
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save configuration: {_err_msg(exc)}")

    st.divider()
    try:
        fixed_bp = api_client.get("/freemodel/fixed-export")
        st.download_button(
            label="⬇️ Download Repaired FreeModel JSON (Fixed n19 SQL + n20/n22 UUIDs)",
            data=json.dumps(fixed_bp, indent=2),
            file_name="whatsapp-lead-pipeline.fixed.json",
            mime="application/json",
        )
    except Exception:
        pass
