CREATE TABLE IF NOT EXISTS research_workflow.portfolio_migration_receipts (
    source_key text NOT NULL,
    legacy_id bigint NOT NULL,
    version text NOT NULL,
    owner_id text NOT NULL,
    portfolio_id uuid NOT NULL,
    digest text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_key, legacy_id, version),
    FOREIGN KEY(owner_id,portfolio_id) REFERENCES research_workflow.portfolios(owner_id,portfolio_id) ON DELETE CASCADE
);
ALTER TABLE research_workflow.portfolio_migration_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_workflow.portfolio_migration_receipts FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='research_workflow'
        AND tablename='portfolio_migration_receipts' AND policyname='session_owner') THEN
        CREATE POLICY session_owner ON research_workflow.portfolio_migration_receipts
            USING (owner_id=current_setting('trade.research_owner',true))
            WITH CHECK (owner_id=current_setting('trade.research_owner',true));
    END IF;
END $$;
