CREATE TABLE IF NOT EXISTS research_workflow.criteria (
    criterion_id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    market text NOT NULL CHECK (market IN ('CN', 'HK', 'US')),
    code text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('decision_point', 'falsifier', 'task')),
    due_on date NOT NULL,
    timezone text NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'met', 'broken', 'dropped')),
    revision integer NOT NULL DEFAULT 1,
    sealed_content text NOT NULL,
    origin_run_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(owner_id,criterion_id),
    FOREIGN KEY(owner_id,origin_run_id) REFERENCES research_workflow.runs(owner_id,run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_criteria_owner_due ON research_workflow.criteria(owner_id,due_on,criterion_id);

CREATE TABLE IF NOT EXISTS research_workflow.criterion_activity (
    owner_id text NOT NULL,
    criterion_id uuid NOT NULL,
    revision integer NOT NULL,
    change_type text NOT NULL,
    sealed_content text NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (criterion_id,revision),
    FOREIGN KEY(owner_id,criterion_id) REFERENCES research_workflow.criteria(owner_id,criterion_id) ON DELETE CASCADE
);

-- Dispatch metadata intentionally leaves the instrument, statement and outcome in private tables.
CREATE TABLE IF NOT EXISTS research_workflow.criterion_schedule (
    owner_id text NOT NULL,
    criterion_id uuid PRIMARY KEY,
    revision integer NOT NULL,
    notify_at timestamptz NOT NULL,
    FOREIGN KEY(owner_id,criterion_id) REFERENCES research_workflow.criteria(owner_id,criterion_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS research_criterion_schedule_due
    ON research_workflow.criterion_schedule(notify_at,criterion_id);

CREATE TABLE IF NOT EXISTS research_workflow.criterion_inbox (
    owner_id text NOT NULL,
    criterion_id uuid NOT NULL,
    revision integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    read_at timestamptz,
    PRIMARY KEY(criterion_id,revision),
    FOREIGN KEY(owner_id,criterion_id) REFERENCES research_workflow.criteria(owner_id,criterion_id) ON DELETE CASCADE
);

DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['criteria', 'criterion_activity', 'criterion_inbox'] LOOP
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
