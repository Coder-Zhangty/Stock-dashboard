CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS edb_indicators (
    indicator_code TEXT PRIMARY KEY, name_zh TEXT NOT NULL, name_en TEXT NOT NULL,
    category TEXT NOT NULL, unit TEXT NOT NULL, frequency TEXT NOT NULL, source TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edb_series_data (
    indicator_code TEXT NOT NULL REFERENCES edb_indicators(indicator_code),
    obs_date DATE NOT NULL, available_at TIMESTAMPTZ NOT NULL, revision TEXT NOT NULL,
    value NUMERIC NOT NULL,
    PRIMARY KEY (indicator_code, obs_date, available_at, revision)
);
ALTER TABLE edb_series_data ADD COLUMN IF NOT EXISTS yoy_pct NUMERIC;
ALTER TABLE edb_series_data ADD COLUMN IF NOT EXISTS mom_pct NUMERIC;

CREATE TABLE IF NOT EXISTS supply_chain_edges (
    source_symbol TEXT NOT NULL, target_symbol TEXT NOT NULL,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('SUPPLIER','CUSTOMER','COMPETITOR','SUBSTITUTE')),
    segment_name TEXT NOT NULL, source TEXT NOT NULL, reference_url TEXT NOT NULL,
    published_at TIMESTAMPTZ NOT NULL, evidence_summary TEXT NOT NULL,
    dependency_score NUMERIC CHECK (dependency_score BETWEEN 0 AND 1),
    PRIMARY KEY (source_symbol,target_symbol,relation_type,segment_name,source,published_at)
);
CREATE INDEX IF NOT EXISTS supply_chain_reverse ON supply_chain_edges (target_symbol,published_at);

CREATE TABLE IF NOT EXISTS institutional_report_chunks (
    source TEXT NOT NULL, document_id TEXT NOT NULL, position INTEGER NOT NULL,
    symbol TEXT NOT NULL, firm TEXT NOT NULL, published_at TIMESTAMPTZ NOT NULL,
    reference_url TEXT NOT NULL, body TEXT NOT NULL, search_terms TSVECTOR NOT NULL,
    embedding vector(1536), PRIMARY KEY (source,document_id,position)
);
CREATE INDEX IF NOT EXISTS institutional_report_search ON institutional_report_chunks USING GIN (search_terms);
CREATE INDEX IF NOT EXISTS institutional_report_symbol ON institutional_report_chunks (symbol,published_at DESC);

CREATE TABLE IF NOT EXISTS market_sentiment_snapshots (
    scope_key TEXT NOT NULL, ts_bucket TIMESTAMPTZ NOT NULL, methodology TEXT NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL,
    PRIMARY KEY (scope_key, ts_bucket, methodology)
);

CREATE TABLE IF NOT EXISTS institutional_observations (
    dataset TEXT NOT NULL, scope TEXT NOT NULL, source TEXT NOT NULL, record_id TEXT NOT NULL,
    available_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL,
    PRIMARY KEY (dataset,scope,source,record_id,available_at)
);
CREATE INDEX IF NOT EXISTS institutional_observations_scope ON institutional_observations (dataset,scope,available_at DESC);
