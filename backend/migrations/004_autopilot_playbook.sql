CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS personal_playbook_memories (
    memory_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    memory_type TEXT NOT NULL CHECK(memory_type IN ('IRON_RULE','WINNING_SETUP','LOSING_LESSON','PREFERENCE')),
    sealed_payload TEXT NOT NULL,
    embedding vector(1536),
    embedding_version TEXT NOT NULL,
    origin_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(user_id,memory_type,origin_id)
);
CREATE INDEX IF NOT EXISTS idx_playbook_user ON personal_playbook_memories(user_id,memory_type);
CREATE INDEX IF NOT EXISTS idx_playbook_embedding ON personal_playbook_memories USING hnsw (embedding vector_cosine_ops);
ALTER TABLE personal_playbook_memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE personal_playbook_memories FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    CREATE POLICY playbook_owner ON personal_playbook_memories
        USING (user_id::text = current_setting('trade.playbook_owner', true))
        WITH CHECK (user_id::text = current_setting('trade.playbook_owner', true));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

CREATE TABLE IF NOT EXISTS in_trade_thesis_guardians (
    guardian_id UUID PRIMARY KEY,
    user_id UUID NOT NULL,
    position_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    entry_price NUMERIC NOT NULL,
    entry_thesis_snapshot JSONB NOT NULL,
    invalidation_price NUMERIC,
    invalidation_rules JSONB NOT NULL,
    guardian_status TEXT NOT NULL CHECK(guardian_status IN ('ACTIVE','WARNING_TRIGGERED','CLOSED')),
    last_evaluated_at BIGINT
);
CREATE INDEX IF NOT EXISTS idx_thesis_guardian_owner ON in_trade_thesis_guardians(user_id,guardian_status);
