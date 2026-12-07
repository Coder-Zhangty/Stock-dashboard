CREATE TABLE IF NOT EXISTS research_workflow.portfolios (
    portfolio_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    name text NOT NULL,
    cost_method text NOT NULL CHECK (cost_method IN ('fifo','average')),
    revision integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(owner_id,portfolio_id)
);
CREATE INDEX IF NOT EXISTS research_portfolio_owner ON research_workflow.portfolios(owner_id, created_at);

CREATE TABLE IF NOT EXISTS research_workflow.portfolio_ledger (
    owner_id text NOT NULL,
    portfolio_id uuid NOT NULL,
    entry_id uuid NOT NULL,
    entry_order bigint GENERATED ALWAYS AS IDENTITY,
    trade_date date NOT NULL,
    external_id text,
    payload jsonb NOT NULL,
    PRIMARY KEY(portfolio_id,entry_id),
    UNIQUE(portfolio_id,external_id),
    FOREIGN KEY(owner_id,portfolio_id) REFERENCES research_workflow.portfolios(owner_id,portfolio_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_portfolio_ledger_date
    ON research_workflow.portfolio_ledger(portfolio_id,trade_date,entry_order);

CREATE TABLE IF NOT EXISTS research_workflow.portfolio_imports (
    owner_id text NOT NULL,
    portfolio_id uuid NOT NULL,
    plan_id uuid PRIMARY KEY,
    base_revision integer NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '15 minutes',
    payload jsonb NOT NULL,
    receipt jsonb,
    FOREIGN KEY(owner_id,portfolio_id) REFERENCES research_workflow.portfolios(owner_id,portfolio_id) ON DELETE CASCADE
);

DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['portfolios', 'portfolio_ledger', 'portfolio_imports'] LOOP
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
