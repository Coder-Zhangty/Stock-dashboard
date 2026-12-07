ALTER TABLE research_workflow.library_chunks ADD COLUMN IF NOT EXISTS extraction text NOT NULL DEFAULT 'text';
ALTER TABLE research_workflow.library_chunks ADD COLUMN IF NOT EXISTS confidence smallint CHECK (confidence BETWEEN 0 AND 100);
ALTER TABLE research_workflow.library_chunks ADD COLUMN IF NOT EXISTS start_offset integer;
ALTER TABLE research_workflow.library_chunks ADD COLUMN IF NOT EXISTS end_offset integer;
ALTER TABLE research_workflow.library_versions ADD COLUMN IF NOT EXISTS extraction text NOT NULL DEFAULT 'text';

CREATE TABLE IF NOT EXISTS research_workflow.document_index_requests (
    owner_id text NOT NULL,
    item_id text NOT NULL,
    attempt_id uuid NOT NULL UNIQUE,
    content_sha256 text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('text','ocr')),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','complete','failed')),
    error text,
    PRIMARY KEY (owner_id,item_id),
    UNIQUE (owner_id,item_id,attempt_id)
);
ALTER TABLE research_workflow.document_index_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_workflow.document_index_requests FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='research_workflow'
        AND tablename='document_index_requests' AND policyname='session_owner') THEN
        CREATE POLICY session_owner ON research_workflow.document_index_requests
            USING (owner_id=current_setting('trade.research_owner',true))
            WITH CHECK (owner_id=current_setting('trade.research_owner',true));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS research_workflow.document_index_queue (
    attempt_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    item_id text NOT NULL,
    available_at timestamptz NOT NULL DEFAULT now(),
    generation integer NOT NULL DEFAULT 0,
    FOREIGN KEY(owner_id,item_id,attempt_id)
        REFERENCES research_workflow.document_index_requests(owner_id,item_id,attempt_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_document_index_due ON research_workflow.document_index_queue(available_at,attempt_id);
