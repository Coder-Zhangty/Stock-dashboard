CREATE TABLE IF NOT EXISTS research_workflow.library_versions (
    owner_id text NOT NULL,
    item_id text NOT NULL,
    version text NOT NULL,
    status text NOT NULL CHECK (status IN ('ready','partial','needs_ocr','unsupported')),
    name text NOT NULL,
    indexed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(owner_id,item_id,version),
    UNIQUE(owner_id,item_id)
);

CREATE TABLE IF NOT EXISTS research_workflow.library_chunks (
    owner_id text NOT NULL,
    item_id text NOT NULL,
    version text NOT NULL,
    locator_id uuid NOT NULL,
    label text NOT NULL,
    body text NOT NULL,
    terms tsvector NOT NULL,
    PRIMARY KEY(owner_id,locator_id),
    FOREIGN KEY(owner_id,item_id,version) REFERENCES research_workflow.library_versions(owner_id,item_id,version) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_library_scope ON research_workflow.library_chunks(owner_id,item_id,version);
CREATE INDEX IF NOT EXISTS research_library_words ON research_workflow.library_chunks USING gin(terms);

DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['library_versions','library_chunks'] LOOP
        EXECUTE format('ALTER TABLE research_workflow.%I ENABLE ROW LEVEL SECURITY', target);
        EXECUTE format('ALTER TABLE research_workflow.%I FORCE ROW LEVEL SECURITY', target);
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname='research_workflow' AND tablename=target AND policyname='session_owner'
        ) THEN
            EXECUTE format('CREATE POLICY session_owner ON research_workflow.%I USING '
                || '(owner_id = current_setting(''trade.research_owner'', true)) '
                || 'WITH CHECK (owner_id = current_setting(''trade.research_owner'', true))', target);
        END IF;
    END LOOP;
END $$;
