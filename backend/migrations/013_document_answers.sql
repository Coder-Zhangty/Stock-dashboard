CREATE TABLE IF NOT EXISTS research_workflow.document_answer_attempts (
    owner_id text NOT NULL,
    item_id text NOT NULL,
    version text NOT NULL,
    attempt_id uuid NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, attempt_id),
    FOREIGN KEY(owner_id,item_id,version)
        REFERENCES research_workflow.library_versions(owner_id,item_id,version) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_document_answer_item
    ON research_workflow.document_answer_attempts(owner_id,item_id,version);
ALTER TABLE research_workflow.document_answer_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_workflow.document_answer_attempts FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='research_workflow' AND tablename='document_answer_attempts'
                   AND policyname='session_owner') THEN
        CREATE POLICY session_owner ON research_workflow.document_answer_attempts
            USING (owner_id=current_setting('trade.research_owner',true))
            WITH CHECK (owner_id=current_setting('trade.research_owner',true));
    END IF;
END $$;
