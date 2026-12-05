CREATE TABLE IF NOT EXISTS autopilot_policies (
    user_id UUID NOT NULL,
    account TEXT NOT NULL CHECK (account IN ('GLOBAL','PAPER','IBKR','FUTU','CCXT','TIGER','QMT','PTRADE')),
    autonomy_level TEXT NOT NULL DEFAULT 'L2' CHECK (autonomy_level IN ('L1','L2','L3')),
    max_risk_per_trade_pct NUMERIC NOT NULL DEFAULT .01 CHECK (max_risk_per_trade_pct > 0 AND max_risk_per_trade_pct <= .01),
    daily_max_drawdown_pct NUMERIC NOT NULL DEFAULT .03 CHECK (daily_max_drawdown_pct > 0 AND daily_max_drawdown_pct <= .03),
    max_correlation_threshold NUMERIC NOT NULL DEFAULT .75 CHECK (max_correlation_threshold BETWEEN 0 AND .75),
    cooldown_after_loss_minutes INTEGER NOT NULL DEFAULT 0 CHECK (cooldown_after_loss_minutes BETWEEN 0 AND 1440),
    enabled_daemons JSONB NOT NULL DEFAULT '["PRE_MARKET","INTRADAY_ANOMALY","THESIS_GUARDIAN"]',
    version INTEGER NOT NULL DEFAULT 1,
    consent_digest TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account)
);

CREATE TABLE IF NOT EXISTS autopilot_risk_days (
    user_id UUID NOT NULL, broker TEXT NOT NULL, account_key TEXT NOT NULL, trade_day DATE NOT NULL,
    currency TEXT NOT NULL, opening_equity NUMERIC NOT NULL CHECK (opening_equity > 0),
    realized_pnl NUMERIC NOT NULL, unrealized_pnl NUMERIC NOT NULL,
    observed_at BIGINT NOT NULL, heartbeat_at BIGINT NOT NULL, last_loss_at BIGINT,
    tripped_at BIGINT,
    PRIMARY KEY (user_id, broker, account_key, trade_day)
);

CREATE TABLE IF NOT EXISTS autopilot_policy_audit (
    user_id UUID NOT NULL, account TEXT NOT NULL, version INTEGER NOT NULL,
    policy JSONB NOT NULL, consent_digest TEXT, consent_session UUID,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account, version),
    FOREIGN KEY (user_id, account) REFERENCES autopilot_policies(user_id, account) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS autopilot_kill_outbox (
    event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id UUID NOT NULL, broker TEXT NOT NULL, account_key TEXT NOT NULL, trade_day DATE NOT NULL,
    tripped_at BIGINT NOT NULL, acknowledged_at BIGINT,
    UNIQUE (user_id, broker, account_key, trade_day)
);
CREATE INDEX IF NOT EXISTS autopilot_pending_kills ON autopilot_kill_outbox (event_id) WHERE acknowledged_at IS NULL;
CREATE TABLE IF NOT EXISTS autopilot_bias_controls (
    user_id UUID NOT NULL,
    control TEXT NOT NULL CHECK(control IN ('OVERHEAT_HALF','LARGE_LOSS_COOLDOWN')),
    enabled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,control)
);
