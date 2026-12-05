-- Identity remains in SQLite. The API binds this transaction to the authenticated
-- SQLite owner before reading or writing PostgreSQL.
CREATE TABLE IF NOT EXISTS user_llm_profiles (
    profile_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    profile_name VARCHAR(64) NOT NULL,
    color VARCHAR(7) NOT NULL,
    protocol VARCHAR(32) NOT NULL CHECK(protocol IN ('openai_compatible','anthropic_messages','gemini_native','openai_responses')),
    base_url TEXT NOT NULL,
    encrypted_api_keys TEXT NOT NULL,
    api_key_mask VARCHAR(32) NOT NULL,
    key_count INTEGER NOT NULL,
    custom_headers_encrypted TEXT NOT NULL,
    available_models JSONB NOT NULL,
    route_mode VARCHAR(16) NOT NULL CHECK(route_mode IN ('AUTO','SERVER_PROXY','CLIENT_DIRECT')),
    timeout_seconds INTEGER NOT NULL DEFAULT 30 CHECK(timeout_seconds BETWEEN 2 AND 90),
    last_latency_ms INTEGER,
    supports_tool_calling BOOLEAN,
    health_status JSONB,
    revision BIGINT NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_llm_profiles_user ON user_llm_profiles (user_id);
CREATE TABLE IF NOT EXISTS user_ai_preferences (
    user_id UUID PRIMARY KEY,
    routing_mode VARCHAR(16) NOT NULL DEFAULT 'SINGLE',
    default_profile_id UUID,
    default_model_id VARCHAR(128),
    fallback_profile_id UUID,
    fallback_model_id VARCHAR(128),
    role_routing_map JSONB NOT NULL DEFAULT '{}',
    debate_depth VARCHAR(24) NOT NULL DEFAULT 'SINGLE',
    report_structure VARCHAR(24) NOT NULL DEFAULT 'STANDARD',
    auto_apply_drawings BOOLEAN NOT NULL DEFAULT TRUE,
    inject_personal_playbook BOOLEAN NOT NULL DEFAULT TRUE,
    analysis_configured BOOLEAN NOT NULL DEFAULT FALSE,
    revision BIGINT NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE user_ai_preferences ADD COLUMN IF NOT EXISTS analysis_configured BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE user_llm_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_llm_profiles FORCE ROW LEVEL SECURITY;
ALTER TABLE user_ai_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_ai_preferences FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    CREATE POLICY llm_profile_owner ON user_llm_profiles
      USING (user_id::text = current_setting('trade.ai_owner', true))
      WITH CHECK (user_id::text = current_setting('trade.ai_owner', true));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
DO $$
BEGIN
    CREATE POLICY ai_preference_owner ON user_ai_preferences
      USING (user_id::text = current_setting('trade.ai_owner', true))
      WITH CHECK (user_id::text = current_setting('trade.ai_owner', true));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
