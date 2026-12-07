CREATE TABLE IF NOT EXISTS research_workflow.audit_entries (
    owner_id text NOT NULL,
    sequence bigint NOT NULL,
    payload jsonb NOT NULL,
    digest text NOT NULL,
    PRIMARY KEY (owner_id, sequence)
);
CREATE INDEX IF NOT EXISTS research_history_owner_created
    ON research_workflow.runs(owner_id, created_at DESC, run_id DESC);
ALTER TABLE research_workflow.audit_entries ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_workflow.audit_entries FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='research_workflow' AND tablename='audit_entries'
                   AND policyname='session_owner') THEN
        CREATE POLICY session_owner ON research_workflow.audit_entries
            USING (owner_id=current_setting('trade.research_owner',true))
            WITH CHECK (owner_id=current_setting('trade.research_owner',true));
    END IF;
END $$;
