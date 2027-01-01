-- Marketing insights for the manual-chat pipeline (safe to re-run)
ALTER TABLE leads
    ADD COLUMN IF NOT EXISTS urgency         TEXT CHECK (urgency IN ('low', 'medium', 'high')),
    ADD COLUMN IF NOT EXISTS insight_summary TEXT;

ALTER TABLE text_analyses
    ADD COLUMN IF NOT EXISTS urgency TEXT CHECK (urgency IN ('low', 'medium', 'high'));
