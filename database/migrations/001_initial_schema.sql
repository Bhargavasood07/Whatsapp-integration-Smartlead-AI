-- WA-SmartLead AI: Initial Supabase PostgreSQL + pgvector Schema
-- Compatible with Supabase Free tier (500 MB limit — run nightly backups via scripts/backup.sh)

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Contacts
CREATE TABLE IF NOT EXISTS contacts (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    phone               TEXT NOT NULL UNIQUE,
    name                TEXT,
    opted_out           BOOLEAN NOT NULL DEFAULT FALSE,
    opted_in_marketing  BOOLEAN NOT NULL DEFAULT FALSE,
    bot_paused_until    TIMESTAMPTZ,
    last_inbound_at     TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_contacts_phone ON contacts (phone);
CREATE INDEX IF NOT EXISTS idx_contacts_paused ON contacts (bot_paused_until) WHERE bot_paused_until IS NOT NULL;

-- 2. Messages (original messages are NEVER overwritten)
CREATE TABLE IF NOT EXISTS messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    wamid           TEXT UNIQUE,
    contact_id      UUID NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    direction       TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    source          TEXT NOT NULL CHECK (source IN ('live', 'history', 'echo', 'export')),
    body            TEXT NOT NULL DEFAULT '',
    raw_type        TEXT NOT NULL DEFAULT 'text',
    delivery_status TEXT,
    sent_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_contact_sent ON messages (contact_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_wamid ON messages (wamid) WHERE wamid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_source ON messages (source);

-- 3. Leads CRM Pipeline
CREATE TABLE IF NOT EXISTS leads (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contact_id       UUID NOT NULL UNIQUE REFERENCES contacts (id) ON DELETE CASCADE,
    score            TEXT NOT NULL DEFAULT 'Cold' CHECK (score IN ('Hot', 'Warm', 'Cold')),
    stage            TEXT NOT NULL DEFAULT 'New' CHECK (stage IN ('New', 'Quoted', 'Follow-up', 'Won', 'Lost')),
    product_interest TEXT,
    quantity         TEXT,
    target_date      TEXT,
    notes            TEXT,
    next_followup_at TIMESTAMPTZ,
    last_synced_at   TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_leads_score_stage ON leads (score, stage);
CREATE INDEX IF NOT EXISTS idx_leads_followup ON leads (next_followup_at) WHERE next_followup_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_leads_unsynced ON leads (updated_at) WHERE last_synced_at IS NULL OR updated_at > last_synced_at;

-- 4. Drafts & Approvals
CREATE TABLE IF NOT EXISTS drafts (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id     UUID REFERENCES messages (id) ON DELETE SET NULL,
    contact_id     UUID NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    text           TEXT NOT NULL,
    edited_text    TEXT,
    intent         TEXT NOT NULL,
    confidence     DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    needs_human    BOOLEAN NOT NULL DEFAULT TRUE,
    action         TEXT NOT NULL CHECK (action IN ('send', 'draft', 'template_draft', 'alert_owner', 'skip')),
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'approved', 'edited', 'rejected', 'sent', 'failed', 'skipped')),
    used_fact_ids  UUID[] NOT NULL DEFAULT '{}',
    provider_wamid TEXT,
    error_message  TEXT,
    approved_at    TIMESTAMPTZ,
    sent_at        TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_drafts_status_created ON drafts (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_drafts_contact ON drafts (contact_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_drafts_message_unique ON drafts (message_id) WHERE message_id IS NOT NULL;

-- 5. Knowledge Base (Approved Facts Sheet with 768-dim Gemini embeddings)
CREATE TABLE IF NOT EXISTS knowledge (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title      TEXT NOT NULL UNIQUE,
    category   TEXT NOT NULL DEFAULT 'faq',
    content    TEXT NOT NULL,
    embedding  vector(768),
    approved   BOOLEAN NOT NULL DEFAULT FALSE,
    version    INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_knowledge_approved ON knowledge (approved);
CREATE INDEX IF NOT EXISTS idx_knowledge_embedding ON knowledge
    USING ivfflat (embedding vector_cosine_ops) WITH (lists = 10);

-- 6. Customer Memory (summaries & extracted facts linked to contacts)
CREATE TABLE IF NOT EXISTS customer_memory (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contact_id  UUID NOT NULL UNIQUE REFERENCES contacts (id) ON DELETE CASCADE,
    summary     TEXT NOT NULL DEFAULT '',
    budget      TEXT,
    requirement TEXT,
    objections  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 7. Raw Webhook Events (idempotent deduplication)
CREATE TABLE IF NOT EXISTS events (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    raw         JSONB NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_events_type_received ON events (type, received_at DESC);

-- 8. Durable PostgreSQL Job Queue (no Redis needed for a single WhatsApp number)
CREATE TABLE IF NOT EXISTS jobs (
    id           BIGSERIAL PRIMARY KEY,
    type         TEXT NOT NULL,
    payload      JSONB NOT NULL DEFAULT '{}'::jsonb,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    last_error   TEXT,
    run_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_at    TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jobs_dequeue ON jobs (status, run_at)
    WHERE status IN ('pending', 'running');

-- 9. Auto-Reply Send Log (enforces hourly per-contact cap & prevents duplicate sends on retry)
CREATE TABLE IF NOT EXISTS auto_reply_log (
    id             BIGSERIAL PRIMARY KEY,
    contact_id     UUID NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    draft_id       UUID REFERENCES drafts (id) ON DELETE SET NULL,
    idempotency_key TEXT UNIQUE,
    provider_wamid TEXT,
    sent_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_auto_reply_contact_time ON auto_reply_log (contact_id, sent_at DESC);

-- 10. Semantic retrieval helper function (approved facts ONLY)
CREATE OR REPLACE FUNCTION match_knowledge(
    query_embedding vector(768),
    match_count INT DEFAULT 5,
    min_similarity FLOAT DEFAULT 0.45
)
RETURNS TABLE (
    id UUID,
    title TEXT,
    category TEXT,
    content TEXT,
    similarity FLOAT
)
LANGUAGE sql STABLE
AS $$
    SELECT
        k.id,
        k.title,
        k.category,
        k.content,
        1 - (k.embedding <=> query_embedding) AS similarity
    FROM knowledge k
    WHERE k.approved = TRUE
      AND k.embedding IS NOT NULL
      AND 1 - (k.embedding <=> query_embedding) >= min_similarity
    ORDER BY k.embedding <=> query_embedding
    LIMIT match_count;
$$;

-- Trigger helper to keep updated_at current
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['contacts', 'leads', 'drafts', 'knowledge', 'jobs', 'customer_memory']
    LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS trg_%I_updated_at ON %I;', tbl, tbl);
        EXECUTE format(
            'CREATE TRIGGER trg_%I_updated_at BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION set_updated_at();',
            tbl, tbl
        );
    END LOOP;
END;
$$;
