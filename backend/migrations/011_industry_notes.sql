CREATE TABLE IF NOT EXISTS research_workflow.industry_notes (
    note_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    topic text NOT NULL,
    sealed_note text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS research_industry_note_topic
    ON research_workflow.industry_notes(owner_id,topic,created_at DESC,note_id);
ALTER TABLE research_workflow.industry_notes ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_workflow.industry_notes FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='research_workflow' AND tablename='industry_notes'
                   AND policyname='session_owner') THEN
        CREATE POLICY session_owner ON research_workflow.industry_notes
            USING (owner_id=current_setting('trade.research_owner',true))
            WITH CHECK (owner_id=current_setting('trade.research_owner',true));
    END IF;
END $$;
