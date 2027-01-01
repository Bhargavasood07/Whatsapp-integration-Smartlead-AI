-- WA-SmartLead AI: Observe-Only MVP Schema Extension
-- Adds full data categories: source, sentiment, keywords, engagement metrics,
-- follow-up tracking, conversion stages (Interested/Negotiating/Converted/Lost), and text_analyses.

-- 1. Drop old stage check constraint FIRST, migrate existing rows, then apply MVP constraint
ALTER TABLE leads DROP CONSTRAINT IF EXISTS leads_stage_check;

UPDATE leads SET stage = 'Interested'  WHERE stage = 'New';
UPDATE leads SET stage = 'Negotiating' WHERE stage IN ('Quoted', 'Follow-up');
UPDATE leads SET stage = 'Converted'   WHERE stage = 'Won';

ALTER TABLE leads
    ADD CONSTRAINT leads_stage_check
    CHECK (stage IN ('Interested', 'Negotiating', 'Converted', 'Lost'));

ALTER TABLE leads ALTER COLUMN stage SET DEFAULT 'Interested';

-- 2. Add MVP tracking columns on leads
ALTER TABLE leads
    ADD COLUMN IF NOT EXISTS source              TEXT NOT NULL DEFAULT 'whatsapp',
    ADD COLUMN IF NOT EXISTS latest_intent       TEXT,
    ADD COLUMN IF NOT EXISTS latest_sentiment    TEXT DEFAULT 'neutral'
        CHECK (latest_sentiment IN ('positive', 'neutral', 'negative', 'urgent')),
    ADD COLUMN IF NOT EXISTS keywords            TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS message_count       INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS inbound_count       INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS outbound_count      INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS last_interaction_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS followup_status     TEXT NOT NULL DEFAULT 'pending'
        CHECK (followup_status IN ('pending', 'scheduled', 'completed', 'overdue')),
    ADD COLUMN IF NOT EXISTS followup_plan       TEXT NOT NULL DEFAULT 'Long-Term Nurturing';

CREATE INDEX IF NOT EXISTS idx_leads_sentiment ON leads (latest_sentiment);
CREATE INDEX IF NOT EXISTS idx_leads_followup_status ON leads (followup_status, next_followup_at);

-- 3. Per-message AI Text Analysis table (Intent, Sentiment, Keywords, Requirements)
CREATE TABLE IF NOT EXISTS text_analyses (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id       UUID UNIQUE REFERENCES messages (id) ON DELETE CASCADE,
    contact_id       UUID NOT NULL REFERENCES contacts (id) ON DELETE CASCADE,
    intent           TEXT NOT NULL,
    sentiment        TEXT NOT NULL DEFAULT 'neutral'
                     CHECK (sentiment IN ('positive', 'neutral', 'negative', 'urgent')),
    keywords         TEXT[] NOT NULL DEFAULT '{}',
    product_interest TEXT,
    requirements     TEXT,
    summary          TEXT NOT NULL DEFAULT '',
    confidence       DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    lead_score       TEXT NOT NULL DEFAULT 'Cold'
                     CHECK (lead_score IN ('Hot', 'Warm', 'Cold')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_text_analyses_contact ON text_analyses (contact_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_text_analyses_sentiment ON text_analyses (sentiment);
