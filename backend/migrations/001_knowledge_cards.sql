CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS knowledge_cards (
    card_id varchar(64) PRIMARY KEY,
    card_type varchar(20) NOT NULL CHECK (card_type IN ('INDICATOR', 'PATTERN')),
    name_zh varchar(128) NOT NULL,
    name_en varchar(128) NOT NULL,
    category varchar(64) NOT NULL,
    subcategory varchar(64) NOT NULL,
    difficulty varchar(20) NOT NULL CHECK (difficulty IN ('BEGINNER', 'INTERMEDIATE', 'ADVANCED')),
    tags jsonb NOT NULL,
    indicator_ids text[] NOT NULL,
    pattern_id varchar(64),
    trend_context varchar(64),
    intuitive_guide jsonb NOT NULL,
    quant_rag_spec jsonb NOT NULL,
    provenance jsonb NOT NULL,
    rag_search_text text NOT NULL,
    search_document tsvector GENERATED ALWAYS AS (to_tsvector('simple', rag_search_text)) STORED,
    content_hash char(64) NOT NULL,
    embedding vector(1536),
    embedding_model text,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((embedding IS NULL) = (embedding_model IS NULL))
);

CREATE INDEX IF NOT EXISTS knowledge_full_text ON knowledge_cards USING gin(search_document);
CREATE INDEX IF NOT EXISTS knowledge_tags ON knowledge_cards USING gin(tags);
CREATE INDEX IF NOT EXISTS knowledge_indicator_refs ON knowledge_cards USING gin(indicator_ids);
CREATE INDEX IF NOT EXISTS knowledge_pattern_ref ON knowledge_cards(pattern_id);
CREATE INDEX IF NOT EXISTS knowledge_trend_context ON knowledge_cards(trend_context);
CREATE INDEX IF NOT EXISTS knowledge_category ON knowledge_cards(card_type, category, card_id);
CREATE INDEX IF NOT EXISTS knowledge_embedding ON knowledge_cards USING hnsw(embedding vector_cosine_ops);

ALTER TABLE knowledge_cards ADD COLUMN IF NOT EXISTS title_search_text text NOT NULL DEFAULT '';
ALTER TABLE knowledge_cards ADD COLUMN IF NOT EXISTS title_document tsvector
    GENERATED ALWAYS AS (to_tsvector('simple', title_search_text)) STORED;
CREATE INDEX IF NOT EXISTS knowledge_title_text ON knowledge_cards USING gin(title_document);
