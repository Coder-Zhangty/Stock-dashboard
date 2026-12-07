ALTER TABLE research_workflow.queue ADD COLUMN IF NOT EXISTS is_backtest boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS research_queue_lane_due
    ON research_workflow.queue(is_backtest,available_at,run_id);

ALTER TABLE research_workflow.criteria
    ADD COLUMN IF NOT EXISTS quiet_start text NOT NULL DEFAULT '22:00'
        CHECK (quiet_start ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    ADD COLUMN IF NOT EXISTS quiet_end text NOT NULL DEFAULT '08:00'
        CHECK (quiet_end ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$');
