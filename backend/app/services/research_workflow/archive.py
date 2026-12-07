"""Private archive over existing research, note and checkpoint records."""
from datetime import UTC, datetime, time
import unicodedata

from app.services import research_center_finance as finance
from app.services.research_workflow import criteria, narrative, store

RUN_KIND = """CASE WHEN plan->'analysis'->>'version' = %s THEN 'debate'
                   ELSE COALESCE(plan->>'kind', 'company') END"""


def visible_kinds():
    features = finance.features()
    return {"company", "debate", "event_study", "backtest"} | {
        kind for kind, flag in (("note", "industry_workflow"), ("criterion", "research_criteria"))
        if flag in features
    }


def normalize_tag(tag):
    cleaned = unicodedata.normalize("NFC", tag.strip()).casefold()
    if len(cleaned) > 32:
        raise ValueError("archive_tag_too_long")
    return cleaned


def search(owner, query, before, kinds):
    start = datetime.combine(query.start, time.min, UTC) if query.start else None
    end = datetime.combine(query.end, time.min, UTC) if query.end else None
    market, code = (query.instrument.market, query.instrument.code) if query.instrument else (None, None)
    tag = normalize_tag(query.tag) if query.tag else None
    with store.connection() as conn:
        store.set_owner(conn, owner)
        rows = conn.execute(f"""
            WITH records AS (
                SELECT run_id AS record_id,{RUN_KIND} AS kind,r.created_at,r.status,r.market,r.code,r.tags,
                       NULL::text AS sealed, NULL::text AS topic,
                       COALESCE(archive_removed_reason, CASE WHEN s.retain_until<=now() THEN 'retention_expired' END)
                           AS archive_removed_reason
                FROM research_workflow.runs r LEFT JOIN research_workflow.snapshots s USING(owner_id,run_id)
                WHERE owner_id=%s
                UNION ALL
                SELECT note_id,'note',created_at,'saved',NULL,NULL,tags,sealed_note,topic,NULL
                FROM research_workflow.industry_notes WHERE owner_id=%s AND 'note'=ANY(%s)
                UNION ALL
                SELECT criterion_id,'criterion',created_at,status,market,code,tags,sealed_content,NULL,NULL
                FROM research_workflow.criteria WHERE owner_id=%s AND 'criterion'=ANY(%s)
            )
            SELECT * FROM records
            WHERE kind=ANY(%s)
              AND (%s::text IS NULL OR market=%s AND code=%s)
              AND (%s::text IS NULL OR status=%s)
              AND (%s::text IS NULL OR %s = ANY(tags))
              AND (%s::timestamptz IS NULL OR created_at >= %s)
              AND (%s::timestamptz IS NULL OR created_at < %s)
              AND (%s::timestamptz IS NULL OR (created_at,record_id,kind) < (%s,%s,%s))
            ORDER BY created_at DESC,record_id DESC,kind DESC LIMIT %s
        """, (narrative.DEBATE_VERSION, owner, owner, kinds, owner, kinds, kinds, market, market, code,
              query.status, query.status, tag, tag, start, start, end, end, before[0], *before, query.limit + 1)).fetchall()
        for row in rows[:query.limit]:
            sealed = row.pop("sealed")
            row["title"] = None
            if sealed:
                content = criteria.unseal(owner, row["record_id"], sealed)
                row["title"] = content["headline" if row["kind"] == "note" else "title"]
        return rows


def set_tags(owner, command):
    if command.kind not in visible_kinds():
        raise LookupError
    tags = list(dict.fromkeys(normalize_tag(tag) for tag in command.tags))
    with store.connection() as conn:
        store.set_owner(conn, owner)
        if command.kind == "note":
            sql = "UPDATE research_workflow.industry_notes SET tags=%s WHERE owner_id=%s AND note_id=%s RETURNING tags"
            params = (tags, owner, command.record_id)
        elif command.kind == "criterion":
            sql = "UPDATE research_workflow.criteria SET tags=%s WHERE owner_id=%s AND criterion_id=%s RETURNING tags"
            params = (tags, owner, command.record_id)
        else:
            sql = f"""UPDATE research_workflow.runs SET tags=%s
                     WHERE owner_id=%s AND run_id=%s AND {RUN_KIND}=%s RETURNING tags"""
            params = (tags, owner, command.record_id, narrative.DEBATE_VERSION, command.kind)
        row = conn.execute(sql, params).fetchone()
        if not row:
            raise LookupError
        return row
