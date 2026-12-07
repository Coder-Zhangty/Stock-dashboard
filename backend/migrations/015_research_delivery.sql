ALTER TABLE research_workflow.criteria ADD COLUMN IF NOT EXISTS notify_push boolean NOT NULL DEFAULT false;

-- Cross-owner worker dispatch metadata; no symbol, title, statement or destination token.
CREATE TABLE IF NOT EXISTS research_workflow.criterion_delivery (
    event_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    criterion_id uuid NOT NULL,
    revision integer NOT NULL,
    next_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    lease uuid,
    attempts integer NOT NULL DEFAULT 0,
    delivered jsonb NOT NULL DEFAULT '[]',
    state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting','sending','delivered','undelivered','cancelled')),
    UNIQUE (criterion_id, revision),
    FOREIGN KEY(owner_id,criterion_id) REFERENCES research_workflow.criteria(owner_id,criterion_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_delivery_due ON research_workflow.criterion_delivery(next_at)
    WHERE state IN ('waiting','sending');
