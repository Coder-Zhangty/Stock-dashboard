"""PostgreSQL knowledge persistence and reciprocal-rank fusion."""
import asyncio
import hashlib
import math
import re
from contextlib import asynccontextmanager, contextmanager
from functools import lru_cache
from pathlib import Path
from threading import Lock

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from app.core.config import settings
from app.schemas.knowledge import CatalogPage, KnowledgeCard, KnowledgeSummary

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "001_knowledge_cards.sql"
SUMMARY = ", ".join(KnowledgeSummary.model_fields)
FULL = SUMMARY + ", intuitive_guide, quant_rag_spec, provenance"
RAG = SUMMARY + ", quant_rag_spec, provenance"
POOL = None
DIMENSIONS = 1536
LOCAL_INIT = Lock()


class KnowledgeUnavailable(RuntimeError):
    pass


@asynccontextmanager
async def lifespan():
    global POOL
    if not settings.knowledge_database_url:
        yield
        return
    pool = ConnectionPool(settings.knowledge_database_url, min_size=0, max_size=6, timeout=4,
                          kwargs={"row_factory": dict_row, "connect_timeout": 4}, open=False)
    pool.open()
    POOL = pool
    try:
        yield
    finally:
        POOL = None
        await asyncio.to_thread(pool.close)


@contextmanager
def connection():
    try:
        if POOL is not None:
            with POOL.connection() as conn:
                yield conn
        elif settings.knowledge_database_url:
            with psycopg.connect(settings.knowledge_database_url, row_factory=dict_row, connect_timeout=4) as conn:
                yield conn
        else:
            raise KnowledgeUnavailable("PostgreSQL knowledge store is not configured.")
    except (psycopg.Error, PoolTimeout) as exc:
        raise KnowledgeUnavailable("PostgreSQL knowledge store is unavailable; check the configured database and migration.") from exc


def words(value):
    """Latin tokens plus CJK bigrams for reproducible local PostgreSQL FTS."""
    tokens = []
    for token in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", value.casefold()):
        if "\u3400" <= token[0] <= "\u9fff":
            tokens.extend(f"c{ord(char):04x}" for char in token)
            tokens.extend(f"b{ord(a):04x}{ord(b):04x}" for a, b in zip(token, token[1:]))
        else:
            tokens.append(token)
    return tokens


def query_terms(query):
    tokens = words(query)
    specific = [token for token in tokens if token not in {"and", "the", "is", "of", "what", "for", "a", "to", "in"}
                and not re.fullmatch(r"c[a-f0-9]{4}", token)]
    return list(dict.fromkeys(specific or tokens))[:64]


def phrase_terms(query):
    phrases = re.findall(r"[\u3400-\u9fff]{2,}", query)
    return [" & ".join(item for item in words(phrase) if item.startswith("b")) for phrase in phrases]


def search_text(card):
    spec = card.quant_rag_spec
    return " ".join([card.name_zh, card.name_en, card.category, card.subcategory, *card.tags,
                     *card.indicator_ids, card.pattern_id or "", card.trend_context or "",
                     spec.formula or spec.geometric_rules or "", *spec.synergy_indicators, *spec.pitfalls,
                     spec.entry_and_stop.entry_trigger, spec.entry_and_stop.invalidation_stop,
                     card.intuitive_guide.analogy, card.intuitive_guide.why_it_works])


def vector_value(items):
    if not isinstance(items, list) or len(items) != DIMENSIONS or any(
        isinstance(item, bool) or not isinstance(item, (float, int)) or not math.isfinite(item) or abs(item) > 1e10
        for item in items
    ) or not any(abs(item) > 1e-30 for item in items):
        raise ValueError("Expected a nonzero finite 1536-dimensional embedding.")
    return "[" + ",".join(f"{item:.9g}" for item in items) + "]"


def embedding_model():
    if settings.knowledge_embedding_local_model.strip():
        return f"local:{settings.knowledge_embedding_local_model.strip()}"
    return settings.knowledge_embedding_model.strip() if settings.knowledge_embedding_base_url.strip() else ""


@lru_cache(maxsize=2)
def _local_model(model, cache_dir):
    from fastembed import TextEmbedding

    return TextEmbedding(model, cache_dir=cache_dir or None, threads=4)


def _local_embeddings(model, texts, query):
    try:
        with LOCAL_INIT:
            encoder = _local_model(model, settings.knowledge_embedding_cache_dir)
        inputs = ["为这个句子生成表示以用于检索相关文章：" + value for value in texts] if query and "bge-" in model.lower() else texts
        rows = []
        for values in encoder.embed(inputs, batch_size=24):
            row = values.tolist()
            if len(row) > DIMENSIONS:
                raise ValueError("Local embedding width exceeds database vector dimensions.")
            rows.append(vector_value(row + [0.] * (DIMENSIONS - len(row))))
        if len(rows) != len(texts):
            raise ValueError("Embedding model returned an incomplete batch.")
        return rows
    except (ImportError, ValueError, RuntimeError, OSError, TypeError) as exc:
        raise KnowledgeUnavailable("Local embeddings are unavailable; check the model cache and optional dependency.") from exc


async def embeddings(client, texts, *, query=False):
    model = embedding_model()
    if not model:
        raise KnowledgeUnavailable("No semantic embedding model is configured.")
    if model.startswith("local:"):
        return await asyncio.to_thread(_local_embeddings, model.removeprefix("local:"), texts, query)
    headers = {"Authorization": f"Bearer {settings.knowledge_embedding_api_key}"} if settings.knowledge_embedding_api_key else {}
    response = await client.post(f"{settings.knowledge_embedding_base_url.rstrip('/')}/embeddings",
                                 json={"model": model, "input": texts, "dimensions": DIMENSIONS}, headers=headers)
    response.raise_for_status()
    indexed = sorted(response.json()["data"], key=lambda row: row["index"])
    if [row["index"] for row in indexed] != list(range(len(texts))):
        raise ValueError("The embedding provider returned an incomplete batch.")
    return [vector_value(row["embedding"]) for row in indexed]


def _record(card):
    data = card.model_dump(mode="json", exclude_none=True)
    text = search_text(card)
    title = " ".join(words(f"{card.name_zh} {card.name_en} {card.subcategory} {' '.join(card.tags)}"))
    search = " ".join(words(text))
    encoded = card.model_dump_json(exclude_none=True).encode() + b"\0" + f"{title}\0{search}".encode()
    return (card, hashlib.sha256(encoded).hexdigest(), title, search,
            data["intuitive_guide"], data["quant_rag_spec"])


async def migrate():
    def execute():
        with connection() as conn:
            conn.execute(MIGRATION.read_text(encoding="utf-8"), prepare=False)

    await asyncio.to_thread(execute)


def _existing(ids):
    with connection() as conn:
        return conn.execute("SELECT card_id,content_hash,embedding_model FROM knowledge_cards WHERE card_id=ANY(%s)", (ids,)).fetchall()


def _upsert(query, rows):
    with connection() as conn, conn.cursor() as cursor:
        cursor.executemany(query, rows)


async def import_cards(cards, *, embed=False, min_coverage=False):
    entries = [_record(card) for card in cards]
    if not entries or len({card.card_id for card, *_ in entries}) != len(entries):
        raise ValueError("Import requires unique card IDs.")
    from app.services.indicator_engine import REGISTRY
    unknown = {item for card, *_ in entries for item in card.indicator_ids if item not in REGISTRY}
    if unknown:
        raise ValueError(f"Unknown engine identifiers: {', '.join(sorted(unknown))}")
    if min_coverage and any(sum(card.card_type == kind for card, *_ in entries) < 500 for kind in ("INDICATOR", "PATTERN")):
        raise ValueError("Seed corpus requires at least 500 indicators and 500 patterns.")
    # Separate vector I/O from the transaction; a failed embedding batch cannot partially replace a corpus.
    ids = [card.card_id for card, *_ in entries]
    old = await asyncio.to_thread(_existing, ids)
    model = embedding_model() if embed else None
    if embed and not model:
        raise KnowledgeUnavailable("Configure an embedding provider before importing vectors.")
    keyed = {row["card_id"]: (row["content_hash"], row["embedding_model"]) for row in old}
    pending = [(card.card_id, search_text(card)) for card, digest, *_ in entries
               if embed and keyed.get(card.card_id) != (digest, model)]
    vectors = {}
    if pending:
        async with httpx.AsyncClient(timeout=45) as client:
            for start in range(0, len(pending), 24):
                batch = pending[start:start + 24]
                values = await embeddings(client, [text for _, text in batch])
                vectors.update(zip((id_ for id_, _ in batch), values, strict=True))
    query = f"""
        INSERT INTO knowledge_cards({FULL},title_search_text,rag_search_text,content_hash,embedding,embedding_model)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s)
        ON CONFLICT(card_id) DO UPDATE SET
          card_type=excluded.card_type, name_zh=excluded.name_zh, name_en=excluded.name_en,
          category=excluded.category, subcategory=excluded.subcategory, difficulty=excluded.difficulty,
          tags=excluded.tags, indicator_ids=excluded.indicator_ids, pattern_id=excluded.pattern_id,
          trend_context=excluded.trend_context, intuitive_guide=excluded.intuitive_guide, quant_rag_spec=excluded.quant_rag_spec,
          provenance=excluded.provenance, title_search_text=excluded.title_search_text, rag_search_text=excluded.rag_search_text,
          embedding=CASE WHEN excluded.embedding IS NOT NULL THEN excluded.embedding
                         WHEN knowledge_cards.content_hash=excluded.content_hash THEN knowledge_cards.embedding END,
          embedding_model=CASE WHEN excluded.embedding IS NOT NULL THEN excluded.embedding_model
                               WHEN knowledge_cards.content_hash=excluded.content_hash THEN knowledge_cards.embedding_model END,
          content_hash=excluded.content_hash, updated_at=now()
        WHERE knowledge_cards.content_hash <> excluded.content_hash
           OR (excluded.embedding IS NOT NULL AND knowledge_cards.embedding_model IS DISTINCT FROM excluded.embedding_model)
    """
    rows = []
    for card, digest, title, search, guide, spec in entries:
        vector = vectors.get(card.card_id)
        rows.append((card.card_id, card.card_type, card.name_zh, card.name_en, card.category, card.subcategory, card.difficulty,
                     Jsonb(card.tags), card.indicator_ids, card.pattern_id, card.trend_context, Jsonb(guide), Jsonb(spec),
                     Jsonb(card.provenance), title, search, digest, vector, model if vector else None))
    await asyncio.to_thread(_upsert, query, rows)
    return len(rows)


def _filters(kind=None, category=None, indicator=None, pattern=None, trend=None):
    clauses, args = [], []
    for key, value in (("card_type", kind), ("category", category), ("pattern_id", pattern), ("trend_context", trend)):
        if value:
            clauses.append(f"{key}=%s")
            args.append(value)
    if indicator:
        clauses.append("indicator_ids @> ARRAY[%s]::text[]")
        args.append(indicator)
    return (" AND ".join(clauses) or "TRUE"), args


async def list_cards(*, kind=None, category=None, q="", indicator=None, pattern=None, trend=None, offset=0, limit=24):
    terms = query_terms(q)

    def fallback():
        from app.services.knowledge_catalog import built_in, search_index, summary

        cards = list(built_in().values())
        filtered = [card for card in cards if (not kind or card.card_type == kind) and (not category or card.category == category)
                    and (not indicator or indicator in card.indicator_ids) and (not pattern or card.pattern_id == pattern)
                    and (not trend or card.trend_context == trend)]
        if terms:
            scores = []
            terms_set, index = set(terms), search_index()
            for card in filtered:
                match = terms_set & index[card.card_id]
                if match:
                    scores.append((-len(match), card.card_id, card))
            filtered = [card for _, _, card in sorted(scores)]
        return CatalogPage(source="built_in", total=len(filtered),
                           counts={key: sum(card.card_type == key for card in cards) for key in ("INDICATOR", "PATTERN")},
                           items=[summary(card) for card in filtered[offset:offset + limit]])

    if not settings.knowledge_database_url:
        return await asyncio.to_thread(fallback)
    where, args = _filters(kind, category, indicator, pattern, trend)
    rank = "card_id"
    select_args = args
    if terms:
        sparse = " | ".join(terms)
        phrases = phrase_terms(q[:160])
        if phrases:
            stricter = " | ".join(f"({item})" for item in phrases)
            # Query the title first when all terms of a Chinese phrase exist on a card; rank partial matches otherwise.
            where += " AND search_document @@ to_tsquery('simple',%s)"
            args += [sparse]
            rank = """(title_document @@ to_tsquery('simple',%s)) DESC,
                      ts_rank_cd(title_document,to_tsquery('simple',%s)) DESC,
                      ts_rank_cd(search_document,to_tsquery('simple',%s)) DESC,card_id"""
            select_args = [*args, stricter, sparse, sparse]
        else:
            where += " AND search_document @@ to_tsquery('simple',%s)"
            args += [sparse]
            rank = """ts_rank_cd(title_document,to_tsquery('simple',%s)) DESC,
                      ts_rank_cd(search_document,to_tsquery('simple',%s)) DESC,card_id"""
            select_args = [*args, sparse, sparse]
    def execute():
        with connection() as conn:
            total = conn.execute(f"SELECT count(*) AS n FROM knowledge_cards WHERE {where}", args).fetchone()["n"]
            counts = conn.execute("SELECT card_type,count(*) AS n FROM knowledge_cards GROUP BY card_type").fetchall()
            rows = conn.execute(f"SELECT {SUMMARY} FROM knowledge_cards WHERE {where} ORDER BY {rank} LIMIT %s OFFSET %s",
                                (*select_args, limit, offset)).fetchall()
            return total, counts, rows

    try:
        total, counts, rows = await asyncio.to_thread(execute)
    except KnowledgeUnavailable:
        return await asyncio.to_thread(fallback)
    if not counts:
        return await asyncio.to_thread(fallback)
    return CatalogPage(source="postgresql", total=total, counts={row["card_type"]: row["n"] for row in counts},
                       items=[KnowledgeSummary.model_validate(row) for row in rows])


async def get_card(card_id):
    def fallback():
        from app.services.knowledge_catalog import built_in

        return built_in().get(card_id)

    def execute():
        with connection() as conn:
            row = conn.execute(f"SELECT {FULL} FROM knowledge_cards WHERE card_id=%s", (card_id,)).fetchone()
            return row, row is not None or conn.execute("SELECT EXISTS (SELECT 1 FROM knowledge_cards) AS populated").fetchone()["populated"]

    if not settings.knowledge_database_url:
        return await asyncio.to_thread(fallback)
    try:
        row, populated = await asyncio.to_thread(execute)
    except KnowledgeUnavailable:
        return await asyncio.to_thread(fallback)
    if not populated:
        return await asyncio.to_thread(fallback)

    return KnowledgeCard.model_validate(row) if row else None


def fuse(lists, limit):
    scores, rows, lanes = {}, {}, {}
    for name, weight, hits in lists:
        for rank, row in enumerate(hits, 1):
            id_ = row["card_id"]
            rows[id_] = row
            scores[id_] = scores.get(id_, 0) + weight / (12 + rank)
            lanes.setdefault(id_, []).append(name)
    ranked = sorted(scores, key=lambda id_: (-scores[id_], id_))
    selected = []
    for _, _, hits in lists:
        if hits and len(selected) < limit:
            choice = next((row["card_id"] for row in hits if row["card_id"] not in selected), None)
            if choice:
                selected.append(choice)
    selected += [id_ for id_ in ranked if id_ not in selected]
    return [rows[id_] | {"retrieval": lanes[id_], "rank_score": round(scores[id_], 8)} for id_ in selected[:limit]]


async def retrieve(query, *, pattern_cards, pattern_ids, indicator_ids, trends, vector=None, limit=8):
    terms = query_terms(query)

    def fallback():
        from app.services.knowledge_catalog import built_in, search_index

        corpus = built_in()
        ordered = list(dict.fromkeys([*pattern_cards, *indicator_ids]))
        exact = [corpus[id_] for id_ in ordered if id_ in corpus]
        ranked = []
        if terms:
            terms_set, index = set(terms), search_index()
            for card in corpus.values():
                common = len(terms_set & index[card.card_id])
                ranked.append((-common, card.card_id, card))

        def docs(cards):
            return [card.model_dump(exclude={"intuitive_guide"}) for card in cards]

        hits = fuse([("metadata", 3, docs(exact)), ("keyword", 1, docs(row[2] for row in sorted(ranked)[:32] if row[0] < 0))], limit)
        return hits, "built_in", False

    def execute():
        with connection() as conn:
            exact = conn.execute(
                f"""SELECT {RAG} FROM knowledge_cards
                    WHERE card_id=ANY(%s::text[]) OR (pattern_id=ANY(%s::text[]) AND trend_context=ANY(%s::text[]))
                          OR (card_type='INDICATOR' AND indicator_ids && %s::text[])
                    ORDER BY CASE WHEN card_id=ANY(%s::text[]) THEN 0 WHEN card_type='INDICATOR' THEN 1 ELSE 2 END,
                             array_position(%s::text[],card_id) NULLS LAST,card_id LIMIT 28""",
                (pattern_cards, pattern_ids, trends, indicator_ids, pattern_cards, pattern_cards),
            ).fetchall()
            sparse = []
            if terms:
                expr = " | ".join(terms)
                sparse = conn.execute(
                    f"""SELECT {RAG} FROM knowledge_cards WHERE search_document @@ to_tsquery('simple',%s)
                        ORDER BY ts_rank_cd(title_document,to_tsquery('simple',%s)) DESC,
                                 ts_rank_cd(search_document,to_tsquery('simple',%s)) DESC,card_id LIMIT 32""", (expr, expr, expr),
                ).fetchall()
            dense = []
            if vector is not None:
                dense = conn.execute(
                    f"""SELECT {RAG} FROM knowledge_cards WHERE embedding IS NOT NULL AND embedding_model=%s
                        ORDER BY embedding <=> %s::vector LIMIT 32""", (embedding_model(), vector),
                ).fetchall()
            populated = bool(exact or sparse or dense) or conn.execute(
                "SELECT EXISTS (SELECT 1 FROM knowledge_cards) AS populated").fetchone()["populated"]
            return exact, sparse, dense, populated

    if not settings.knowledge_database_url:
        return await asyncio.to_thread(fallback)
    try:
        exact, sparse, dense, populated = await asyncio.to_thread(execute)
    except KnowledgeUnavailable:
        return await asyncio.to_thread(fallback)
    if not populated:
        return await asyncio.to_thread(fallback)
    return fuse([("metadata", 2.6, exact), ("keyword", 1, sparse), ("semantic", 1.35, dense)], limit), "postgresql", bool(dense)
