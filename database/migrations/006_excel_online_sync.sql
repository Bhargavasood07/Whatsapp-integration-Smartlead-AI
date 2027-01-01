-- Microsoft Excel Online connection and durable message sync status.
CREATE TABLE IF NOT EXISTS excel_oauth_tokens (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    refresh_token_ciphertext TEXT NOT NULL,
    connected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS excel_message_sync (
    message_id UUID PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'synced', 'failed')),
    synced_at TIMESTAMPTZ,
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_excel_message_sync_status
    ON excel_message_sync(status, updated_at);
