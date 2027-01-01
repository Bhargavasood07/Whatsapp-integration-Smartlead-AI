-- Microsoft Excel Online connection and durable message sync tracking.
CREATE TABLE IF NOT EXISTS excel_oauth_tokens (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    refresh_token_ciphertext TEXT NOT NULL,
    account_email TEXT,
    tenant_id TEXT,
    connected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS excel_message_sync (
    message_id UUID PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'synced', 'failed', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 0,
    row_index INTEGER,
    synced_at TIMESTAMPTZ,
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_excel_message_sync_status
    ON excel_message_sync(status, updated_at);

ALTER TABLE messages
    ADD COLUMN IF NOT EXISTS excel_sync_status   TEXT NOT NULL DEFAULT 'pending'
        CHECK (excel_sync_status IN ('pending', 'synced', 'failed', 'skipped')),
    ADD COLUMN IF NOT EXISTS excel_sync_attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS excel_last_error    TEXT,
    ADD COLUMN IF NOT EXISTS excel_synced_at     TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS excel_row_index     INTEGER;

CREATE INDEX IF NOT EXISTS idx_messages_excel_sync_status
    ON messages (excel_sync_status, sent_at DESC);
