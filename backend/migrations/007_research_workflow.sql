CREATE SCHEMA IF NOT EXISTS research_workflow;

CREATE TABLE IF NOT EXISTS research_workflow.runs (
    run_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    market text NOT NULL CHECK (market IN ('CN', 'HK', 'US')),
    code text NOT NULL,
    as_of timestamptz NOT NULL,
    status text NOT NULL CHECK (status IN ('queued', 'running', 'cancel_requested', 'cancelled',
                                           'complete', 'incomplete', 'failed')),
    request_hash text NOT NULL,
    idempotency_key text NOT NULL,
    plan jsonb NOT NULL,
    last_seq bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (owner_id, run_id),
    UNIQUE (owner_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS research_runs_owner_symbol
    ON research_workflow.runs(owner_id, market, code, created_at DESC, run_id DESC);

-- This dispatch table deliberately carries no instrument, policy, prompt or report content.
CREATE TABLE IF NOT EXISTS research_workflow.queue (
    run_id uuid PRIMARY KEY REFERENCES research_workflow.runs(run_id) ON DELETE CASCADE,
    owner_id text NOT NULL,
    available_at timestamptz NOT NULL DEFAULT now(),
    generation integer NOT NULL DEFAULT 0,
    FOREIGN KEY (owner_id, run_id) REFERENCES research_workflow.runs(owner_id, run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_queue_available ON research_workflow.queue(available_at, run_id);

CREATE TABLE IF NOT EXISTS research_workflow.snapshots (
    run_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    snapshot_id uuid NOT NULL UNIQUE,
    digest text NOT NULL,
    payload jsonb NOT NULL,
    FOREIGN KEY (owner_id, run_id) REFERENCES research_workflow.runs(owner_id, run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_workflow.stages (
    owner_id text NOT NULL,
    run_id uuid NOT NULL,
    position integer NOT NULL CHECK (position BETWEEN 0 AND 5),
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, position),
    FOREIGN KEY (owner_id, run_id) REFERENCES research_workflow.runs(owner_id, run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_workflow.events (
    owner_id text NOT NULL,
    run_id uuid NOT NULL,
    seq bigint NOT NULL,
    kind text NOT NULL,
    details jsonb NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (owner_id, run_id) REFERENCES research_workflow.runs(owner_id, run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_workflow.reports (
    run_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    payload jsonb NOT NULL,
    digest text NOT NULL,
    FOREIGN KEY (owner_id, run_id) REFERENCES research_workflow.runs(owner_id, run_id) ON DELETE CASCADE
);

DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['runs', 'snapshots', 'stages', 'events', 'reports'] LOOP
        EXECUTE format('ALTER TABLE research_workflow.%I ENABLE ROW LEVEL SECURITY', target);
        EXECUTE format('ALTER TABLE research_workflow.%I FORCE ROW LEVEL SECURITY', target);
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname = 'research_workflow' AND tablename = target
                AND policyname = 'session_owner'
        ) THEN
            EXECUTE format(
                'CREATE POLICY session_owner ON research_workflow.%I USING '
                || '(owner_id = current_setting(''trade.research_owner'', true)) '
                || 'WITH CHECK (owner_id = current_setting(''trade.research_owner'', true))',
                target
            );
        END IF;
    END LOOP;
END $$;
