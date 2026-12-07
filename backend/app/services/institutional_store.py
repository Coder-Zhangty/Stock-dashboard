"""Authorized point-in-time PostgreSQL data for institutional research."""
import asyncio
from pathlib import Path

import httpx
from psycopg.types.json import Jsonb

from app.core.config import settings
from app.services import knowledge_store, research_center_finance as finance


MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "002_institutional_research.sql"


def approved():
    return sorted(finance.sources() - {""})


def model_approved():
    return sorted((finance.sources() - {""}) & set(settings.research_center_model_sources.lower().replace(" ", "").split(",")))


def migrate():
    with knowledge_store.connection() as connection:
        connection.execute(MIGRATION.read_text(encoding="utf-8"))


def insert_records(records):
    with knowledge_store.connection() as connection, connection.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO institutional_observations VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING
        """, [(row.dataset, row.scope, row.source, row.record_id, row.available_at, Jsonb(row.model_dump(mode="json"))) for row in records])


def records(dataset, scope, cutoff, limit=100, history=False, *, since=None, allowed_sources=None):
    allowed = approved()
    if allowed_sources is not None:
        allowed = sorted(set(allowed) & set(allowed_sources))
    if not settings.knowledge_database_url or not allowed:
        return []
    distinct = "" if history else "DISTINCT ON (source,record_id)"
    order = "available_at DESC" if history else "source,record_id,available_at DESC"
    with knowledge_store.connection() as connection:
        rows = connection.execute(f"""
            SELECT payload FROM (
                SELECT {distinct} payload,available_at FROM institutional_observations
                WHERE dataset=%s AND scope=%s AND source=ANY(%s) AND available_at<=%s
                  AND available_at >= COALESCE(%s, '-infinity'::timestamptz)
                ORDER BY {order}
            ) AS versions ORDER BY available_at DESC LIMIT %s
        """, (dataset, scope, allowed, cutoff, since, limit)).fetchall()
    return [row["payload"] for row in rows]


def upcoming_unlocks(scope, cutoff, end, limit):
    if not settings.knowledge_database_url or not approved():
        return []
    with knowledge_store.connection() as connection:
        rows = connection.execute("""
            SELECT payload FROM (
                SELECT DISTINCT ON (source,record_id) payload, available_at
                FROM institutional_observations
                WHERE dataset='lockups' AND scope=%s AND source=ANY(%s) AND available_at<=%s
                ORDER BY source,record_id,available_at DESC
            ) AS current
            WHERE payload->>'event_date' BETWEEN %s AND %s
            ORDER BY payload->>'event_date', available_at DESC LIMIT %s
        """, (scope, approved(), cutoff, cutoff.date().isoformat(), end.isoformat(), limit)).fetchall()
    return [row["payload"] for row in rows]


def next_earnings(scope, cutoff):
    rows = records("earnings_schedule", scope, cutoff, 30)
    candidates = [item for item in rows if item["labels"].get("status") in {"confirmed", "rescheduled"}
                  and item.get("event_date") and item["event_date"] >= cutoff.date().isoformat()]
    return min(candidates, key=lambda item: item["event_date"], default=None)


def classified_peers(scope, cutoff):
    candidates = records("classifications", scope, cutoff, 40)
    selected = next((row for row in candidates if row["labels"].get("system") in {"GICS", "SW"}
                     and row["labels"].get("industry_id")), None)
    if not selected:
        return None, []
    labels = selected["labels"]
    with knowledge_store.connection() as conn:
        rows = conn.execute("""
            WITH latest AS (
              SELECT DISTINCT ON (scope) scope,payload FROM institutional_observations
              WHERE dataset='classifications' AND source=%s AND available_at<=%s
                AND payload #>> '{labels,system}'=%s
              ORDER BY scope,available_at DESC
            )
            SELECT scope,payload FROM latest WHERE scope<>%s AND payload #>> '{labels,industry_id}'=%s
            ORDER BY scope LIMIT 20
        """, (selected["source"], cutoff, labels["system"], scope, labels["industry_id"])).fetchall()
    return selected, [{"scope": row["scope"], "name": row["payload"]["name"]} for row in rows]


def insert_edges(edges):
    with knowledge_store.connection() as connection, connection.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO supply_chain_edges VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING
        """, [(e.source_symbol, e.target_symbol, e.relation, e.segment, e.source, e.url, e.available_at,
               e.evidence, e.dependency) for e in edges])


def graph(scope, depth, as_of):
    if not settings.knowledge_database_url or not approved():
        return []
    with knowledge_store.connection() as connection:
        return connection.execute("""
            WITH RECURSIVE edges AS (
                SELECT DISTINCT ON (source_symbol,target_symbol,relation_type,segment_name,source) *
                FROM supply_chain_edges WHERE source=ANY(%s) AND published_at<=%s
                ORDER BY source_symbol,target_symbol,relation_type,segment_name,source,published_at DESC
            ),
            reachable(symbol, trail, distance) AS (
                SELECT %s::text, ARRAY[%s]::text[], 0
                UNION ALL
                SELECT next.symbol, reachable.trail || next.symbol, reachable.distance+1
                FROM reachable
                JOIN LATERAL (
                    SELECT DISTINCT CASE WHEN e.source_symbol=reachable.symbol THEN e.target_symbol ELSE e.source_symbol END AS symbol
                    FROM edges e WHERE reachable.symbol IN (e.source_symbol,e.target_symbol)
                    ORDER BY symbol LIMIT 16
                ) next ON NOT next.symbol=ANY(reachable.trail)
                WHERE reachable.distance<%s
            )
            SELECT e.*, LEAST(a.distance,b.distance)+1 AS distance FROM edges e
            JOIN (SELECT symbol,min(distance) distance FROM reachable GROUP BY symbol) a ON a.symbol=e.source_symbol
            JOIN (SELECT symbol,min(distance) distance FROM reachable GROUP BY symbol) b ON b.symbol=e.target_symbol
            ORDER BY distance, dependency_score DESC NULLS LAST, e.source_symbol,e.target_symbol LIMIT 80
        """, (approved(), as_of, scope, scope, depth)).fetchall()


def industry_graph(keyword, as_of):
    if not settings.knowledge_database_url or not approved():
        return []
    with knowledge_store.connection() as connection:
        return connection.execute("""
            SELECT * FROM (
                SELECT DISTINCT ON (source_symbol,target_symbol,relation_type,segment_name,source) *
                FROM supply_chain_edges WHERE source=ANY(%s) AND published_at<=%s
                    AND strpos(lower(segment_name),lower(%s))>0 AND relation_type IN ('SUPPLIER','CUSTOMER')
                ORDER BY source_symbol,target_symbol,relation_type,segment_name,source,published_at DESC
            ) e ORDER BY dependency_score DESC NULLS LAST, source_symbol,target_symbol LIMIT 80
        """, (approved(), as_of, keyword)).fetchall()


def insert_edb(points, descriptors):
    with knowledge_store.connection() as connection, connection.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO edb_indicators VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(indicator_code) DO NOTHING
        """, descriptors)
        for row in points:
            saved = connection.execute("SELECT source FROM edb_indicators WHERE indicator_code=%s", (row.indicator_code,)).fetchone()
            if not saved or saved["source"] != row.source:
                raise ValueError("EDB source must match the configured indicator")
        cursor.executemany("""
            INSERT INTO edb_series_data (indicator_code,obs_date,available_at,revision,value,yoy_pct,mom_pct)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
        """, [(row.indicator_code, row.obs_date, row.available_at, row.revision, row.value, row.yoy_pct, row.mom_pct)
              for row in points])


def vintage(code, cutoff):
    if not settings.knowledge_database_url or not approved():
        return []
    with knowledge_store.connection() as connection:
        return connection.execute("""
            SELECT p.obs_date,p.available_at,p.value,p.revision,p.yoy_pct,p.mom_pct,m.source FROM edb_series_data p
            JOIN edb_indicators m USING(indicator_code)
            WHERE p.indicator_code=%s AND p.available_at<=%s AND m.source=ANY(%s)
            ORDER BY p.available_at,p.obs_date,p.revision
        """, (code, cutoff, approved())).fetchall()


async def insert_reports(reports, embed):
    chunks = [(doc, at // 850, doc.body[at:at + 1000]) for doc in reports for at in range(0, len(doc.body), 850)]
    vectors = [None] * len(chunks)
    if embed:
        if any(doc.source not in model_approved() for doc in reports):
            raise PermissionError("Report source is not approved for embedding")
        async with httpx.AsyncClient(timeout=20) as client:
            for start in range(0, len(chunks), 24):
                vectors[start:start + 24] = await knowledge_store.embeddings(client, [body for _, _, body in chunks[start:start + 24]])

    def write():
        with knowledge_store.connection() as connection, connection.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO institutional_report_chunks VALUES (%s,%s,%s,%s,%s,%s,%s,%s,to_tsvector('simple',%s),%s::vector)
                ON CONFLICT (source,document_id,position) DO UPDATE SET embedding=excluded.embedding
                WHERE institutional_report_chunks.embedding IS NULL AND excluded.embedding IS NOT NULL
                  AND institutional_report_chunks.symbol=excluded.symbol
                  AND institutional_report_chunks.published_at=excluded.published_at
                  AND institutional_report_chunks.reference_url=excluded.reference_url
                  AND institutional_report_chunks.body=excluded.body
            """, [(doc.source, doc.document_id, position, doc.symbol, doc.firm, doc.available_at, doc.url, body,
                   " ".join(knowledge_store.words(body)), knowledge_store.vector_value(vector) if vector is not None else None)
                  for (doc, position, body), vector in zip(chunks, vectors, strict=True)])
    await asyncio.to_thread(write)


def search_reports(scope, query, start, cutoff, vector, permitted):
    if not settings.knowledge_database_url or not permitted:
        return []
    with knowledge_store.connection() as connection:
        fields = "source,document_id,position,firm,published_at,reference_url,body"
        criteria = "symbol=%s AND published_at BETWEEN %s AND %s AND source=ANY(%s)"
        basic = (scope, start, cutoff, permitted)
        terms = " | ".join(knowledge_store.query_terms(query))
        lexical = connection.execute(f"""
            SELECT {fields} FROM institutional_report_chunks WHERE {criteria}
            AND search_terms @@ to_tsquery('simple',%s)
            ORDER BY ts_rank(search_terms,to_tsquery('simple',%s)) DESC,published_at DESC LIMIT 18
        """, (*basic, terms, terms)).fetchall() if terms else []
        dense = connection.execute(f"""
            SELECT {fields} FROM institutional_report_chunks WHERE {criteria} AND embedding IS NOT NULL
            ORDER BY embedding <=> %s::vector LIMIT 18
        """, (*basic, knowledge_store.vector_value(vector))).fetchall() if vector is not None else []
        scores, rows = {}, {}
        for ranking in (lexical, dense):
            for rank, row in enumerate(ranking, 1):
                key = (row["source"], row["document_id"], row["position"])
                scores[key] = scores.get(key, 0) + 1 / (60 + rank)
                rows[key] = row
        return [rows[key] for key in sorted(scores, key=scores.get, reverse=True)[:8]]


def save_sentiment(scope, timestamp, methodology, payload):
    if not settings.knowledge_database_url:
        return
    with knowledge_store.connection() as connection:
        connection.execute("""
            INSERT INTO market_sentiment_snapshots VALUES (%s,%s,%s,now(),%s)
            ON CONFLICT(scope_key,ts_bucket,methodology) DO UPDATE
            SET computed_at=excluded.computed_at,payload=excluded.payload
        """, (scope,timestamp,methodology,Jsonb(payload)))


def latest_sentiment(scope, cutoff, methodology):
    if not settings.knowledge_database_url:
        return None
    with knowledge_store.connection() as connection:
        row = connection.execute("""
            SELECT payload FROM market_sentiment_snapshots WHERE scope_key=%s AND ts_bucket<=%s
            AND computed_at<=%s AND methodology=%s ORDER BY ts_bucket DESC LIMIT 1
        """, (scope, cutoff, cutoff, methodology)).fetchone()
    return row["payload"] if row else None
