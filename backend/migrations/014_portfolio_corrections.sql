CREATE TABLE IF NOT EXISTS research_workflow.portfolio_corrections (
    owner_id text NOT NULL,
    portfolio_id uuid NOT NULL,
    correction_id uuid NOT NULL,
    entry_id uuid NOT NULL,
    revision integer NOT NULL,
    reason text NOT NULL,
    before jsonb NOT NULL,
    replacement jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (portfolio_id, correction_id),
    UNIQUE (portfolio_id, revision),
    FOREIGN KEY (owner_id,portfolio_id) REFERENCES research_workflow.portfolios(owner_id,portfolio_id) ON DELETE CASCADE,
    FOREIGN KEY (portfolio_id,entry_id) REFERENCES research_workflow.portfolio_ledger(portfolio_id,entry_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_portfolio_correction_entry
    ON research_workflow.portfolio_corrections(portfolio_id, entry_id, revision DESC);
ALTER TABLE research_workflow.portfolio_corrections ENABLE ROW LEVEL SECURITY;
ALTER TABLE research_workflow.portfolio_corrections FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='research_workflow' AND tablename='portfolio_corrections'
                   AND policyname='session_owner') THEN
        CREATE POLICY session_owner ON research_workflow.portfolio_corrections
            USING (owner_id=current_setting('trade.research_owner',true))
            WITH CHECK (owner_id=current_setting('trade.research_owner',true));
    END IF;
END $$;
