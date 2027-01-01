"""Generate daily WhatsApp Hot/Warm/Cold follow-up & Coexistence sync digest."""

from datetime import datetime, timezone
from pathlib import Path
import sqlite3

SMARTLEAD_DB = Path(__file__).resolve().parents[1] / "smartlead_local.db"
MVP_DB = Path(__file__).resolve().parents[2] / "Whatsapp-integration-Smartlead-AI" / "smartlead.db"
REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"


def _query_smartlead_db(db_path: Path) -> dict:
    if not db_path.exists():
        return {"exists": False}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()}
        urg_col = "l.urgency" if "urgency" in cols else "NULL AS urgency"
        ins_col = "l.insight_summary" if "insight_summary" in cols else "NULL AS insight_summary"
        leads = conn.execute(
            f"""
            SELECT c.name, c.phone, l.score, l.stage, {urg_col}, l.followup_status,
                   l.followup_plan, {ins_col}, l.notes, l.next_followup_at
            FROM leads l
            JOIN contacts c ON c.id = l.contact_id
            ORDER BY CASE l.score WHEN 'Hot' THEN 1 WHEN 'Warm' THEN 2 ELSE 3 END,
                     COALESCE(l.last_interaction_at, l.updated_at) DESC
            """
        ).fetchall()
        sources = {
            r["source"]: r["cnt"]
            for r in conn.execute("SELECT source, COUNT(*) AS cnt FROM messages GROUP BY source").fetchall()
        }
        events_cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        return {
            "exists": True,
            "leads": [dict(r) for r in leads],
            "sources": sources,
            "events_cnt": int(events_cnt),
        }
    finally:
        conn.close()


def _query_mvp_db(db_path: Path) -> dict:
    if not db_path.exists():
        return {"exists": False}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()}
        msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        urg_col = "urgency" if "urgency" in cols else "NULL AS urgency"
        ins_col = "insight_summary" if "insight_summary" in cols else "NULL AS insight_summary"
        leads = conn.execute(
            f"""
            SELECT name, phone, category, stage, {urg_col}, follow_up_status,
                   {ins_col}, ai_summary, next_follow_up
            FROM leads
            ORDER BY updated_at DESC
            """
        ).fetchall()
        if "source" in msg_cols:
            sources = {
                (r["source"] or "cloud_inbound"): r["cnt"]
                for r in conn.execute("SELECT source, COUNT(*) AS cnt FROM messages GROUP BY source").fetchall()
            }
        else:
            sources = {"total": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]}
        has_wh = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='webhook_events'"
        ).fetchone()[0]
        events_cnt = conn.execute("SELECT COUNT(*) FROM webhook_events").fetchone()[0] if has_wh else 0
        return {
            "exists": True,
            "leads": [dict(r) for r in leads],
            "sources": sources,
            "events_cnt": int(events_cnt),
        }
    finally:
        conn.close()


def main() -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    now_local = datetime.now().astimezone()
    report_path = REPORTS_DIR / f"daily_digest_{now_local.strftime('%Y-%m-%d')}.md"

    sl = _query_smartlead_db(SMARTLEAD_DB)
    mvp = _query_mvp_db(MVP_DB)

    lines: list[str] = [
        f"# O-Mission Crafting · SmartLead Daily Digest ({now_local.strftime('%Y-%m-%d %H:%M %Z')})",
        "",
    ]

    if sl.get("exists"):
        leads = sl["leads"]
        hot = [l for l in leads if l["score"] == "Hot" and l["stage"] not in ("Converted", "Lost")]
        warm = [l for l in leads if l["score"] == "Warm" and l["stage"] not in ("Converted", "Lost")]
        lines.extend(
            [
                "## SmartLead Console (`Whatsapp-smartlead-ai`)",
                f"- **Total Leads:** {len(leads)} | **Priority Hot Due:** {len(hot)} | **Regular Warm Due:** {len(warm)}",
                f"- **Coexistence Messages:** {sl['sources']} | **Webhook Events:** {sl['events_cnt']}",
                "",
                "### Priority Leads Requiring Manual Follow-Up",
            ]
        )
        for l in (hot + warm)[:10]:
            urg = (l.get("urgency") or "-").upper()
            ins = l.get("insight_summary") or l.get("notes") or "-"
            lines.append(
                f"- **{l.get('name') or l['phone']}** (`{l['phone']}`) — `{l['score']}` · `{urg}` · Status: `{l['followup_status']}` — {ins}"
            )
        lines.append("")

    if mvp.get("exists"):
        leads = mvp["leads"]
        hot = [l for l in leads if l["category"] == "Hot" and l["stage"] not in ("Converted", "Lost")]
        warm = [l for l in leads if l["category"] == "Warm" and l["stage"] not in ("Converted", "Lost")]
        lines.extend(
            [
                "## Merged GitHub MVP (`Whatsapp-integration-Smartlead-AI`)",
                f"- **Total Leads:** {len(leads)} | **Hot Due:** {len(hot)} | **Warm Due:** {len(warm)}",
                f"- **Message Sources:** {mvp['sources']} | **Webhook Events:** {mvp['events_cnt']}",
                "",
            ]
        )

    lines.append(f"_Generated at {datetime.now(timezone.utc).isoformat()}_")
    content = "\n".join(lines) + "\n"
    report_path.write_text(content, encoding="utf-8")
    print(f"WROTE_REPORT={report_path}")
    print(content)


if __name__ == "__main__":
    main()
