-- 009: Per-user WhatsApp Business Numbers and per-user Google Spreadsheets

CREATE TABLE IF NOT EXISTS user_workspaces (
    email                             TEXT PRIMARY KEY,
    display_name                      TEXT NOT NULL DEFAULT '',
    password_hash                     TEXT NOT NULL DEFAULT '',
    role                              TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('owner', 'user')),
    wa_business_number                TEXT NOT NULL DEFAULT '',
    whatsapp_provider                 TEXT NOT NULL DEFAULT 'auto',
    openwa_session_id                 TEXT NOT NULL DEFAULT '',
    openwa_base_url                   TEXT NOT NULL DEFAULT '',
    openwa_api_key                    TEXT NOT NULL DEFAULT '',
    google_sheet_id                   TEXT NOT NULL DEFAULT '',
    google_sheet_url                  TEXT NOT NULL DEFAULT '',
    google_sheet_tab                  TEXT NOT NULL DEFAULT 'WhatsAppLeads',
    google_sheet_messages_tab         TEXT NOT NULL DEFAULT 'WhatsAppMessages',
    google_sheet_analytics_tab        TEXT NOT NULL DEFAULT 'AnalyticsSummary',
    google_sheet_old_tab              TEXT NOT NULL DEFAULT 'OldSheetSnapshot',
    google_sheet_verification_tab     TEXT NOT NULL DEFAULT 'VerificationHistory',
    google_apps_script_url            TEXT NOT NULL DEFAULT '',
    google_apps_script_secret         TEXT NOT NULL DEFAULT '',
    google_sheet_auto_sync_enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    google_sheet_sync_interval_seconds INTEGER NOT NULL DEFAULT 15,
    dashboard_refresh_seconds         INTEGER NOT NULL DEFAULT 2,
    is_active                         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at                        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE contacts ADD COLUMN IF NOT EXISTS workspace_email TEXT NOT NULL DEFAULT 'owner@omission.in';

ALTER TABLE contacts DROP CONSTRAINT IF EXISTS contacts_phone_key;

CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_workspace_phone
    ON contacts (workspace_email, phone);
