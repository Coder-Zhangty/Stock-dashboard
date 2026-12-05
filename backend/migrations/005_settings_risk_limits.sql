DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'autopilot_policies'::regclass AND conname = 'autopilot_settings_trade_limit') THEN
        ALTER TABLE autopilot_policies
            DROP CONSTRAINT IF EXISTS autopilot_policies_max_risk_per_trade_pct_check,
            DROP CONSTRAINT IF EXISTS autopilot_policies_daily_max_drawdown_pct_check,
            DROP CONSTRAINT IF EXISTS autopilot_policies_max_correlation_threshold_check,
            ADD CONSTRAINT autopilot_settings_trade_limit CHECK (max_risk_per_trade_pct > 0 AND max_risk_per_trade_pct <= .05),
            ADD CONSTRAINT autopilot_settings_daily_limit CHECK (daily_max_drawdown_pct > 0 AND daily_max_drawdown_pct <= .05),
            ADD CONSTRAINT autopilot_settings_correlation CHECK (max_correlation_threshold BETWEEN 0 AND .95),
            ALTER COLUMN enabled_daemons SET DEFAULT '["PRE_MARKET","INTRADAY_ANOMALY","THESIS_GUARDIAN","WEEKLY_BIAS"]';
        UPDATE autopilot_policies SET enabled_daemons = enabled_daemons || '["WEEKLY_BIAS"]'::jsonb
            WHERE NOT enabled_daemons ? 'WEEKLY_BIAS';
    END IF;
END $$;
