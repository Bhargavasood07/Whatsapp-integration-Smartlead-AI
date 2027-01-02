"""Self-contained SQLite compatibility layer for local runs without Docker/PostgreSQL."""

import json
import logging
import math
import re
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import UUID

logger = logging.getLogger(__name__)

_UUID_DEFAULT = (
    "(lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4' || "
    "substr(lower(hex(randomblob(2))),2) || '-' || "
    "substr('89ab', abs(random()) % 4 + 1, 1) || substr(lower(hex(randomblob(2))),2) || '-' || "
    "lower(hex(randomblob(6))))"
)

SQLITE_SCHEMA = f"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS contacts (
    id                 TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    workspace_email    TEXT NOT NULL DEFAULT 'owner@omission.in',
    phone              TEXT NOT NULL,
    name               TEXT,
    opted_out          INTEGER NOT NULL DEFAULT 0,
    opted_in_marketing INTEGER NOT NULL DEFAULT 0,
    bot_paused_until   TEXT,
    last_inbound_at    TEXT,
    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (workspace_email, phone)
);

CREATE TABLE IF NOT EXISTS user_workspaces (
    email                              TEXT PRIMARY KEY,
    display_name                       TEXT NOT NULL DEFAULT '',
    password_hash                      TEXT NOT NULL DEFAULT '',
    role                               TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('owner', 'user')),
    wa_business_number                 TEXT NOT NULL DEFAULT '',
    whatsapp_provider                  TEXT NOT NULL DEFAULT 'auto',
    openwa_session_id                  TEXT NOT NULL DEFAULT '',
    openwa_base_url                    TEXT NOT NULL DEFAULT '',
    openwa_api_key                     TEXT NOT NULL DEFAULT '',
    google_sheet_id                    TEXT NOT NULL DEFAULT '',
    google_sheet_url                   TEXT NOT NULL DEFAULT '',
    google_sheet_tab                   TEXT NOT NULL DEFAULT 'WhatsAppLeads',
    google_sheet_messages_tab          TEXT NOT NULL DEFAULT 'WhatsAppMessages',
    google_sheet_analytics_tab         TEXT NOT NULL DEFAULT 'AnalyticsSummary',
    google_sheet_old_tab               TEXT NOT NULL DEFAULT 'OldSheetSnapshot',
    google_sheet_verification_tab      TEXT NOT NULL DEFAULT 'VerificationHistory',
    google_apps_script_url             TEXT NOT NULL DEFAULT '',
    google_apps_script_secret          TEXT NOT NULL DEFAULT '',
    google_sheet_auto_sync_enabled     INTEGER NOT NULL DEFAULT 1,
    google_sheet_sync_interval_seconds INTEGER NOT NULL DEFAULT 15,
    dashboard_refresh_seconds          INTEGER NOT NULL DEFAULT 2,
    is_active                          INTEGER NOT NULL DEFAULT 1,
    created_at                         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at                         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id                  TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    wamid               TEXT UNIQUE,
    contact_id          TEXT NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    direction           TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    source              TEXT NOT NULL CHECK (source IN ('live', 'history', 'echo', 'export')),
    body                TEXT NOT NULL DEFAULT '',
    raw_type            TEXT NOT NULL DEFAULT 'text',
    delivery_status     TEXT,
    excel_sync_status   TEXT NOT NULL DEFAULT 'pending' CHECK (excel_sync_status IN ('pending', 'synced', 'failed', 'skipped')),
    excel_sync_attempts INTEGER NOT NULL DEFAULT 0,
    excel_last_error    TEXT,
    excel_synced_at     TEXT,
    excel_row_index     INTEGER,
    sent_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS leads (
    id                  TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    contact_id          TEXT NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    order_number        INTEGER NOT NULL DEFAULT 1,
    order_key           TEXT NOT NULL DEFAULT 'order-1',
    order_label         TEXT,
    source              TEXT NOT NULL DEFAULT 'whatsapp',
    score               TEXT NOT NULL DEFAULT 'Cold' CHECK (score IN ('Hot', 'Warm', 'Cold')),
    stage               TEXT NOT NULL DEFAULT 'Interested' CHECK (stage IN ('Interested', 'Negotiating', 'Converted', 'Lost')),
    product_interest    TEXT,
    service_needed      TEXT,
    client_name         TEXT,
    sender_name         TEXT,
    quantity            TEXT,
    order_size          TEXT,
    rate                TEXT,
    quality             TEXT,
    target_date         TEXT,
    delivery_through    TEXT,
    latest_intent       TEXT,
    latest_sentiment    TEXT DEFAULT 'neutral',
    keywords            TEXT NOT NULL DEFAULT '[]',
    message_count       INTEGER NOT NULL DEFAULT 0,
    inbound_count       INTEGER NOT NULL DEFAULT 0,
    outbound_count      INTEGER NOT NULL DEFAULT 0,
    last_interaction_at TEXT,
    followup_status     TEXT NOT NULL DEFAULT 'pending',
    followup_plan       TEXT NOT NULL DEFAULT 'Long-Term Nurturing',
    notes               TEXT,
    urgency             TEXT CHECK (urgency IN ('low', 'medium', 'high')),
    insight_summary     TEXT,
    next_followup_at    TEXT,
    last_synced_at      TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (contact_id, order_number)
);

CREATE TABLE IF NOT EXISTS drafts (
    id             TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    message_id     TEXT REFERENCES messages (id) ON DELETE SET NULL,
    contact_id     TEXT NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    text           TEXT NOT NULL,
    edited_text    TEXT,
    intent         TEXT NOT NULL,
    confidence     REAL NOT NULL DEFAULT 0.0,
    needs_human    INTEGER NOT NULL DEFAULT 1,
    action         TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',
    used_fact_ids  TEXT NOT NULL DEFAULT '[]',
    provider_wamid TEXT,
    error_message  TEXT,
    approved_at    TEXT,
    sent_at        TEXT,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_drafts_message_unique
    ON drafts (message_id) WHERE message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS knowledge (
    id         TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    title      TEXT NOT NULL UNIQUE,
    category   TEXT NOT NULL DEFAULT 'faq',
    content    TEXT NOT NULL,
    embedding  TEXT,
    approved   INTEGER NOT NULL DEFAULT 0,
    version    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS customer_memory (
    id          TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    contact_id  TEXT NOT NULL UNIQUE REFERENCES contacts (id) ON DELETE CASCADE,
    summary     TEXT NOT NULL DEFAULT '',
    budget      TEXT,
    requirement TEXT,
    objections  TEXT,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS events (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    raw         TEXT NOT NULL,
    received_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    type         TEXT NOT NULL,
    payload      TEXT NOT NULL DEFAULT '{{}}',
    status       TEXT NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    last_error   TEXT,
    run_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    locked_at    TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS auto_reply_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_id      TEXT NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    draft_id        TEXT REFERENCES drafts (id) ON DELETE SET NULL,
    idempotency_key TEXT UNIQUE,
    provider_wamid  TEXT,
    sent_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS text_analyses (
    id               TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
    message_id       TEXT UNIQUE REFERENCES messages (id) ON DELETE CASCADE,
    contact_id       TEXT NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    intent           TEXT NOT NULL,
    sentiment        TEXT NOT NULL DEFAULT 'neutral',
    keywords         TEXT NOT NULL DEFAULT '[]',
    product_interest TEXT,
    requirements     TEXT,
    summary          TEXT NOT NULL DEFAULT '',
    confidence       REAL NOT NULL DEFAULT 0.0,
    urgency          TEXT CHECK (urgency IN ('low', 'medium', 'high')),
    lead_score       TEXT NOT NULL DEFAULT 'Cold',
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS excel_oauth_tokens (
    id                       INTEGER PRIMARY KEY CHECK (id = 1),
    refresh_token_ciphertext TEXT NOT NULL,
    account_email            TEXT,
    tenant_id                TEXT,
    connected_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at               TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS excel_message_sync (
    message_id TEXT PRIMARY KEY REFERENCES messages (id) ON DELETE CASCADE,
    status     TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'synced', 'failed', 'skipped')),
    attempts   INTEGER NOT NULL DEFAULT 0,
    row_index  INTEGER,
    synced_at  TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
"""

_CAST_RE = re.compile(r"::(?:jsonb|vector|uuid\[\]|uuid|int|text)", re.IGNORECASE)
_BOOL_COLS = {
    "opted_out",
    "opted_in_marketing",
    "approved",
    "needs_human",
    "has_embedding",
    "is_active",
    "google_sheet_auto_sync_enabled",
}
_JSON_LIST_COLS = {"keywords", "used_fact_ids"}
_JSON_DICT_COLS = {"value", "raw", "payload"}


def _translate_sql(sql: str) -> str:
    s = _CAST_RE.sub("", sql)
    s = s.replace("NOW() - INTERVAL '1 hour'", "strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour')")
    s = s.replace("NOW() - INTERVAL '24 hours'", "strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-24 hours')")
    s = s.replace("NOW()", "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')")
    s = s.replace("jsonb_build_object(", "json_object(")
    s = s.replace("GREATEST(", "MAX(")
    s = s.replace("LEAST(", "MIN(")
    s = re.sub(r"\bFOR\s+UPDATE\s+SKIP\s+LOCKED\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTRUE\b", "1", s)
    s = re.sub(r"\bFALSE\b", "0", s)
    s = s.replace("%s", "?")
    return s


def _adapt_param(val: Any) -> Any:
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(val, (list, dict)):
        return json.dumps(val)
    if isinstance(val, bool):
        return 1 if val else 0
    return val


def _convert_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out: dict[str, Any] = {}
    for key in row.keys():
        val = row[key]
        if key in _BOOL_COLS and val is not None:
            out[key] = bool(val)
        elif key in _JSON_LIST_COLS and isinstance(val, str):
            try:
                out[key] = json.loads(val)
            except Exception:
                out[key] = []
        elif key in _JSON_DICT_COLS and isinstance(val, str):
            try:
                out[key] = json.loads(val)
            except Exception:
                out[key] = val
        else:
            out[key] = val
    return out


class SQLiteCursor:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._cur: sqlite3.Cursor | None = None
        self.rowcount: int = 0

    async def __aenter__(self) -> "SQLiteCursor":
        self._cur = self._conn.cursor()
        return self

    async def __aexit__(self, *args: Any) -> bool:
        if self._cur is not None:
            self._cur.close()
        return False

    async def execute(self, sql: str, params: tuple | list | None = None) -> None:
        assert self._cur is not None
        translated = _translate_sql(sql)
        adapted = tuple(_adapt_param(p) for p in params) if params else ()
        self._cur.execute(translated, adapted)
        self.rowcount = self._cur.rowcount

    async def fetchone(self) -> dict[str, Any] | None:
        assert self._cur is not None
        return _convert_row(self._cur.fetchone())

    async def fetchall(self) -> list[dict[str, Any]]:
        assert self._cur is not None
        return [_convert_row(r) for r in self._cur.fetchall() if r is not None]


class SQLiteConnection:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def cursor(self) -> SQLiteCursor:
        return SQLiteCursor(self._conn)

    async def commit(self) -> None:
        self._conn.commit()

    async def rollback(self) -> None:
        self._conn.rollback()


def _seed_sqlite_if_empty(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    count = cur.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
    if count > 0:
        return

    now = datetime.now(timezone.utc)
    samples = [
        (
            "+919800000101",
            "Priya Sharma",
            0,
            "Hot",
            "Negotiating",
            "50 Custom Wedding Gift Boxes (Gold Foil Monogram)",
            "50",
            "2027-01-20",
            "custom_order",
            "urgent",
            ["wedding boxes", "gold foil", "50 units", "upi"],
            "pending",
            "Priority Follow-up",
            "Owner sent sample pricing manually; waiting for advance UPI screenshot.",
            "Hi, we want to place an order for 50 custom gift boxes by 20 Jan. Please share UPI details to pay the advance.",
            "Hi Priya! Sharing our UPI ID shortly along with the gold foil sample mockup for 50 boxes.",
            "Thank you, Priya! For 50 custom monogrammed gift boxes by 20 Jan, I am checking production slots and will send your quote and UPI details shortly.",
            "draft",
        ),
        (
            "+919800000102",
            "Rohan Verma",
            0,
            "Warm",
            "Interested",
            "25 Corporate Hampers with Logo Engraving",
            "25",
            None,
            "pricing",
            "positive",
            ["corporate hampers", "logo engraving", "bulk quote", "25 units"],
            "scheduled",
            "Regular Follow-up",
            "Requested bulk quote for Q1 corporate gifting.",
            "Hello! What is the price for 25 customised wooden hampers with our company logo?",
            "Hello Rohan! We do laser engraving on wooden hampers. Let me send the 25-unit rate card.",
            "Hello Rohan! Pricing for customised logo hampers depends on box size and finish — our team will share a quote for 25 units shortly.",
            "draft",
        ),
        (
            "+919800000103",
            "Ananya Iyer",
            0,
            "Cold",
            "Interested",
            "Catalog & Bengaluru Delivery",
            None,
            None,
            "hours",
            "neutral",
            ["working hours", "bengaluru", "delivery", "catalog"],
            "pending",
            "Long-Term Nurturing",
            "General browsing inquiry.",
            "Hi, what are your working hours and do you deliver to Bengaluru?",
            None,
            "Hi Ananya! Welcome to O-Mission Crafting. We are sharing our hours and Bengaluru delivery details with you shortly.",
            "draft",
        ),
        (
            "+919800000104",
            "Vikram Mehta",
            0,
            "Hot",
            "Negotiating",
            "Order #OM-214 Damaged Lid Replacement",
            "1",
            None,
            "complaint",
            "negative",
            ["damaged", "refund", "cracked lid", "replacement"],
            "overdue",
            "Priority Follow-up",
            "Owner called directly to arrange free replacement box.",
            "My parcel arrived with a cracked lid. I want a refund or speak to the owner directly!",
            "Extremely sorry about that Vikram! Sending a free replacement box today.",
            "",
            "alert_owner",
        ),
        (
            "+919800000105",
            "Neha Kapoor",
            0,
            "Hot",
            "Converted",
            "10 Handmade Festive Hampers",
            "10",
            "2026-12-31",
            "payment",
            "positive",
            ["festive hamper", "confirmed", "ribbon", "paid"],
            "completed",
            "Priority Follow-up",
            "Order confirmed and advance received.",
            "Paid the advance! Please go ahead with maroon ribbon for all 10 hampers.",
            "Received with thanks Neha! All 10 hampers will be finished with maroon ribbon.",
            "",
            None,
        ),
        (
            "+919800000106",
            "Arjun Nair",
            1,
            "Cold",
            "Lost",
            "Festive Candles",
            None,
            None,
            "other",
            "neutral",
            ["stop", "candles", "opt-out"],
            "completed",
            "Long-Term Nurturing",
            "Opted out via STOP.",
            "STOP",
            None,
            "",
            None,
        ),
    ]

    for idx, row in enumerate(samples):
        (
            phone, name, opted_out, score, stage, interest, qty, target_date,
            intent, sentiment, kws, fu_status, fu_plan, notes, in_body, out_body,
            draft_text, draft_action,
        ) = row
        cid = str(uuid.uuid4())
        in_ts = (now - timedelta(minutes=30 + idx * 40)).strftime("%Y-%m-%dT%H:%M:%SZ")
        out_ts = (now - timedelta(minutes=25 + idx * 40)).strftime("%Y-%m-%dT%H:%M:%SZ")
        last_ts = out_ts if out_body else in_ts
        msg_cnt = 2 if out_body else 1
        out_cnt = 1 if out_body else 0
        fu_ts = (
            now if score == "Hot" else (now + timedelta(hours=20) if score == "Warm" else now + timedelta(days=3))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        cur.execute(
            "INSERT INTO contacts (id, phone, name, opted_out, last_inbound_at) VALUES (?, ?, ?, ?, ?)",
            (cid, phone, name, opted_out, in_ts),
        )
        mid = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO messages (id, wamid, contact_id, direction, source, body, delivery_status, sent_at) VALUES (?, ?, ?, 'inbound', 'live', ?, 'delivered', ?)",
            (mid, f"local_in_{idx}", cid, in_body, in_ts),
        )
        if out_body:
            cur.execute(
                "INSERT INTO messages (id, wamid, contact_id, direction, source, body, delivery_status, sent_at) VALUES (?, ?, ?, 'outbound', 'echo', ?, 'read', ?)",
                (str(uuid.uuid4()), f"local_out_{idx}", cid, out_body, out_ts),
            )

        urgency_val = "high" if score == "Hot" else ("medium" if score == "Warm" else "low")
        cur.execute(
            """
            INSERT INTO leads (
                id, contact_id, source, score, stage, product_interest, quantity, target_date,
                latest_intent, latest_sentiment, keywords, message_count, inbound_count, outbound_count,
                last_interaction_at, followup_status, followup_plan, notes, urgency, insight_summary, next_followup_at
            ) VALUES (?, ?, 'whatsapp', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()), cid, score, stage, interest, qty, target_date,
                intent, sentiment, json.dumps(kws), msg_cnt, out_cnt,
                last_ts, fu_status, fu_plan, notes, urgency_val, notes, fu_ts,
            ),
        )
        cur.execute(
            """
            INSERT INTO text_analyses (id, message_id, contact_id, intent, sentiment, keywords, product_interest, requirements, summary, confidence, urgency, lead_score)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0.92, ?, ?)
            """,
            (str(uuid.uuid4()), mid, cid, intent, sentiment, json.dumps(kws), interest, notes, notes, urgency_val, score),
        )
        cur.execute(
            "INSERT INTO customer_memory (id, contact_id, summary, requirement) VALUES (?, ?, ?, ?)",
            (str(uuid.uuid4()), cid, notes, interest),
        )
        if draft_action and draft_text:
            cur.execute(
                """
                INSERT INTO drafts (id, message_id, contact_id, text, intent, confidence, needs_human, action, status)
                VALUES (?, ?, ?, ?, ?, 0.91, 1, ?, 'pending')
                """,
                (str(uuid.uuid4()), mid, cid, draft_text, intent, draft_action),
            )

    starter_facts = [
        ("Business Hours & Location", "hours", "Monday to Saturday, 10:00 AM – 7:00 PM IST. Handcrafted studio in India.", 1),
        ("Delivery Areas & Standard Timelines", "shipping", "Pan-India shipping via courier partners. Standard dispatch in 2-5 business days depending on customisation.", 1),
        ("Catalog & Customisation Overview", "catalog", "Handcrafted wedding gift boxes, corporate hampers, festive boxes, and custom foil/laser branding.", 1),
    ]
    for title, cat, content, approved in starter_facts:
        cur.execute(
            "INSERT OR IGNORE INTO knowledge (id, title, category, content, approved) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), title, cat, content, approved),
        )

    conn.commit()
    logger.info("Seeded local SQLite preview database with O-Mission Crafting sample data.")


def _ensure_sqlite_migrations(conn: sqlite3.Connection) -> None:
    """Safely upgrade pre-existing smartlead_local.db files with new columns & multi-order leads."""
    contact_cols = {row[1] for row in conn.execute("PRAGMA table_info(contacts)").fetchall()}
    lead_cols = {row[1] for row in conn.execute("PRAGMA table_info(leads)").fetchall()}
    ta_cols = {row[1] for row in conn.execute("PRAGMA table_info(text_analyses)").fetchall()}
    msg_cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}

    if "workspace_email" not in contact_cols:
        conn.execute("ALTER TABLE contacts ADD COLUMN workspace_email TEXT NOT NULL DEFAULT 'owner@omission.in'")
    if "opted_in_marketing" not in contact_cols:
        conn.execute("ALTER TABLE contacts ADD COLUMN opted_in_marketing INTEGER NOT NULL DEFAULT 0")

    c_ddl_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='contacts'").fetchone()
    c_ddl_norm = re.sub(r"\s+", " ", str((c_ddl_row[0] if c_ddl_row else "") or "").lower())
    if "unique (workspace_email, phone)" not in c_ddl_norm and "unique(workspace_email, phone)" not in c_ddl_norm:
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute(
                f"""
                CREATE TABLE contacts_v2 (
                    id                 TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
                    workspace_email    TEXT NOT NULL DEFAULT 'owner@omission.in',
                    phone              TEXT NOT NULL,
                    name               TEXT,
                    opted_out          INTEGER NOT NULL DEFAULT 0,
                    opted_in_marketing INTEGER NOT NULL DEFAULT 0,
                    bot_paused_until   TEXT,
                    last_inbound_at    TEXT,
                    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    updated_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    UNIQUE (workspace_email, phone)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO contacts_v2 (
                    id, workspace_email, phone, name, opted_out, opted_in_marketing,
                    bot_paused_until, last_inbound_at, created_at, updated_at
                )
                SELECT
                    id, COALESCE(NULLIF(workspace_email, ''), 'owner@omission.in'), phone, name,
                    opted_out, opted_in_marketing, bot_paused_until, last_inbound_at, created_at, updated_at
                FROM contacts
                """
            )
            conn.execute("DROP TABLE contacts")
            conn.execute("ALTER TABLE contacts_v2 RENAME TO contacts")
            conn.commit()
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_contacts_workspace_phone ON contacts (workspace_email, phone)")
    if "urgency" not in lead_cols:
        conn.execute("ALTER TABLE leads ADD COLUMN urgency TEXT")
    if "insight_summary" not in lead_cols:
        conn.execute("ALTER TABLE leads ADD COLUMN insight_summary TEXT")
    for col in (
        "client_name",
        "sender_name",
        "rate",
        "quality",
        "order_size",
        "service_needed",
        "delivery_through",
        "order_key",
        "order_label",
    ):
        if col not in lead_cols:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {col} TEXT")
    if "order_number" not in lead_cols:
        conn.execute("ALTER TABLE leads ADD COLUMN order_number INTEGER NOT NULL DEFAULT 1")

    # Upgrade legacy single-lead-per-contact UNIQUE(contact_id) constraint to UNIQUE(contact_id, order_number)
    ddl_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='leads'").fetchone()
    ddl_norm = re.sub(r"\s+", " ", str((ddl_row[0] if ddl_row else "") or "").lower())
    if "unique (contact_id, order_number)" not in ddl_norm and "unique(contact_id, order_number)" not in ddl_norm:
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute(
                f"""
                CREATE TABLE leads_v2 (
                    id                  TEXT PRIMARY KEY DEFAULT {_UUID_DEFAULT},
                    contact_id          TEXT NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
                    order_number        INTEGER NOT NULL DEFAULT 1,
                    order_key           TEXT NOT NULL DEFAULT 'order-1',
                    order_label         TEXT,
                    source              TEXT NOT NULL DEFAULT 'whatsapp',
                    score               TEXT NOT NULL DEFAULT 'Cold' CHECK (score IN ('Hot', 'Warm', 'Cold')),
                    stage               TEXT NOT NULL DEFAULT 'Interested' CHECK (stage IN ('Interested', 'Negotiating', 'Converted', 'Lost')),
                    product_interest    TEXT,
                    service_needed      TEXT,
                    client_name         TEXT,
                    sender_name         TEXT,
                    quantity            TEXT,
                    order_size          TEXT,
                    rate                TEXT,
                    quality             TEXT,
                    target_date         TEXT,
                    delivery_through    TEXT,
                    latest_intent       TEXT,
                    latest_sentiment    TEXT DEFAULT 'neutral',
                    keywords            TEXT NOT NULL DEFAULT '[]',
                    message_count       INTEGER NOT NULL DEFAULT 0,
                    inbound_count       INTEGER NOT NULL DEFAULT 0,
                    outbound_count      INTEGER NOT NULL DEFAULT 0,
                    last_interaction_at TEXT,
                    followup_status     TEXT NOT NULL DEFAULT 'pending',
                    followup_plan       TEXT NOT NULL DEFAULT 'Long-Term Nurturing',
                    notes               TEXT,
                    urgency             TEXT CHECK (urgency IN ('low', 'medium', 'high')),
                    insight_summary     TEXT,
                    next_followup_at    TEXT,
                    last_synced_at      TEXT,
                    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    UNIQUE (contact_id, order_number)
                )
                """
            )
            cur_lead_cols = {row[1] for row in conn.execute("PRAGMA table_info(leads)").fetchall()}

            def _lc(name: str, fallback_sql: str = "NULL") -> str:
                return name if name in cur_lead_cols else fallback_sql

            now_expr = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
            conn.execute(
                f"""
                INSERT INTO leads_v2 (
                    id, contact_id, order_number, order_key, order_label, source, score, stage,
                    product_interest, service_needed, client_name, sender_name, quantity,
                    order_size, rate, quality, target_date, delivery_through,
                    latest_intent, latest_sentiment, keywords, message_count,
                    inbound_count, outbound_count, last_interaction_at, followup_status,
                    followup_plan, notes, urgency, insight_summary, next_followup_at,
                    last_synced_at, created_at, updated_at
                )
                SELECT
                    id, contact_id,
                    COALESCE({_lc('order_number', '1')}, 1),
                    COALESCE(NULLIF({_lc('order_key', "'order-1'")}, ''), 'order-1'),
                    {_lc('order_label')},
                    {_lc('source', "'whatsapp'")},
                    {_lc('score', "'Warm'")},
                    {_lc('stage', "'Interested'")},
                    {_lc('product_interest')}, {_lc('service_needed')}, {_lc('client_name')},
                    {_lc('sender_name')}, {_lc('quantity')},
                    {_lc('order_size')}, {_lc('rate')}, {_lc('quality')},
                    {_lc('target_date')}, {_lc('delivery_through')},
                    {_lc('latest_intent')}, {_lc('latest_sentiment', "'neutral'")},
                    {_lc('keywords', "'[]'")}, {_lc('message_count', '0')},
                    {_lc('inbound_count', '0')}, {_lc('outbound_count', '0')},
                    {_lc('last_interaction_at')}, {_lc('followup_status', "'pending'")},
                    {_lc('followup_plan', "'Long-Term Nurturing'")}, {_lc('notes')},
                    {_lc('urgency')}, {_lc('insight_summary')}, {_lc('next_followup_at')},
                    {_lc('last_synced_at')}, {_lc('created_at', now_expr)}, {_lc('updated_at', now_expr)}
                FROM leads
                """
            )
            conn.execute("DROP TABLE leads")
            conn.execute("ALTER TABLE leads_v2 RENAME TO leads")
            conn.commit()
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_contact_order_key ON leads (contact_id, order_key)")
    conn.execute(
        """
        UPDATE leads
        SET order_label = 'Order #' || COALESCE(order_number, 1) ||
            COALESCE(' · ' || NULLIF(COALESCE(service_needed, product_interest), ''), '')
        WHERE order_label IS NULL OR order_label = ''
        """
    )
    if "urgency" not in ta_cols:
        conn.execute("ALTER TABLE text_analyses ADD COLUMN urgency TEXT")
    if "excel_sync_status" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN excel_sync_status TEXT NOT NULL DEFAULT 'pending'")
    if "excel_sync_attempts" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN excel_sync_attempts INTEGER NOT NULL DEFAULT 0")
    if "excel_last_error" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN excel_last_error TEXT")
    if "excel_synced_at" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN excel_synced_at TEXT")
    if "excel_row_index" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN excel_row_index INTEGER")
    conn.execute(
        """
        INSERT OR IGNORE INTO excel_message_sync (message_id, status, attempts, row_index, synced_at, last_error)
        SELECT id, COALESCE(excel_sync_status, 'pending'), COALESCE(excel_sync_attempts, 0),
               excel_row_index, excel_synced_at, excel_last_error
        FROM messages
        """
    )
    conn.commit()


class SQLitePool:
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._conn: sqlite3.Connection | None = None

    def open_sync(self) -> None:
        path = Path(self._db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=20.0)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=15000;")
        except sqlite3.Error:
            pass
        self._conn.executescript(SQLITE_SCHEMA)
        _ensure_sqlite_migrations(self._conn)
        _seed_sqlite_if_empty(self._conn)
        logger.info("Local SQLite database ready at %s", path)

    def close_sync(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[SQLiteConnection]:
        if self._conn is None:
            raise RuntimeError("SQLite pool is not initialized.")
        yield SQLiteConnection(self._conn)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)
