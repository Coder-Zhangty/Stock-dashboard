ALTER TABLE research_workflow.snapshots ADD COLUMN IF NOT EXISTS retained_from timestamptz;
ALTER TABLE research_workflow.snapshots ADD COLUMN IF NOT EXISTS retain_until timestamptz;
ALTER TABLE research_workflow.runs ADD COLUMN IF NOT EXISTS archive_removed_reason text;

-- Cross-owner dispatch metadata only. The worker still reads/deletes artifacts under owner RLS.
CREATE TABLE IF NOT EXISTS research_workflow.archive_review (
    run_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    review_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_id,run_id) REFERENCES research_workflow.runs(owner_id,run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_archive_review_due ON research_workflow.archive_review(review_at,run_id);
