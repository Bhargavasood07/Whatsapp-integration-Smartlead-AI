-- Excel Online synchronization tracking & durable retry columns on messages
ALTER TABLE messages
    ADD COLUMN IF NOT EXISTS excel_sync_status   TEXT NOT NULL DEFAULT 'pending'
        CHECK (excel_sync_status IN ('pending', 'synced', 'failed', 'skipped')),
    ADD COLUMN IF NOT EXISTS excel_sync_attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS excel_last_error    TEXT,
    ADD COLUMN IF NOT EXISTS excel_synced_at     TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS excel_row_index     INTEGER;

CREATE INDEX IF NOT EXISTS idx_messages_excel_sync_status
    ON messages (excel_sync_status, sent_at DESC);
