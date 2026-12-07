ALTER TABLE research_workflow.runs ADD COLUMN IF NOT EXISTS tags text[] NOT NULL DEFAULT '{}';
ALTER TABLE research_workflow.industry_notes ADD COLUMN IF NOT EXISTS tags text[] NOT NULL DEFAULT '{}';
ALTER TABLE research_workflow.criteria ADD COLUMN IF NOT EXISTS tags text[] NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS research_notes_owner_archive
    ON research_workflow.industry_notes(owner_id,created_at DESC,note_id DESC);
CREATE INDEX IF NOT EXISTS research_criteria_owner_archive
    ON research_workflow.criteria(owner_id,created_at DESC,criterion_id DESC);
