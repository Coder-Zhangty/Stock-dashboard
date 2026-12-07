ALTER TABLE research_workflow.document_index_requests
    DROP CONSTRAINT IF EXISTS document_index_requests_mode_check;
ALTER TABLE research_workflow.document_index_requests
    ADD CONSTRAINT document_index_requests_mode_check CHECK (mode IN ('text','ocr','embedding')),
    ADD COLUMN IF NOT EXISTS embedding_model text;

ALTER TABLE research_workflow.library_versions ADD COLUMN IF NOT EXISTS embedding_model text;
ALTER TABLE research_workflow.library_chunks ADD COLUMN IF NOT EXISTS embedding real[]
    CHECK (cardinality(embedding) BETWEEN 1 AND 1536);
