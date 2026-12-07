"""Guided research templates, permission-filtered news leads, and private notes."""
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.core.database import get_db
from app.services import research_center_finance as finance
from app.services.research_workflow import criteria, policy, store

TOPICS = {
    "semiconductors": ("半导体与先进封装", "Semiconductors & advanced packaging", ("半导体", "先进封装", "晶圆", "chipmaking")),
    "ai_infrastructure": ("AI 算力与光互联", "AI infrastructure & optical connectivity", ("算力", "光模块", "光互联", "AI infrastructure", "GPU")),
    "energy_storage": ("电池与储能", "Batteries & energy storage", ("储能", "固态电池", "电池", "energy storage")),
    "robotics": ("工业与人形机器人", "Industrial & humanoid robotics", ("机器人", "工业自动化", "robotics")),
    "healthcare": ("医疗技术与器械", "Medical technology & devices", ("医疗器械", "高值耗材", "medical device")),
}
STEPS = [
    ("sources", "资料核对", "Source inventory", "列明官方资料、研报及可验证时间。", "Inventory official disclosures, research and verifiable publication dates."),
    ("technology", "技术路线", "Technology", "区分已量产、试验及计划，标注技术、成本和产能口径。", "Distinguish production, trials and plans. State technology, cost and capacity definitions."),
    ("supply_chain", "产业链与价值量", "Supply chain and value", "按上中下游画出关系；区分供应、竞争、客户及证据缺口。", "Map suppliers, customers and competitors, with evidence gaps."),
    ("structure", "格局与产业信号", "Structure and signals", "对照定量信号及来源日期，披露样本、单位和代表性。", "Compare numeric signals with dates, units, sample sizes and representativeness."),
    ("review", "风险与复核判据", "Risk and checkpoints", "分别列支持证据、反证、缺口以及下次要核对的公开事实。", "List support, counterevidence, gaps and publicly verifiable checkpoints."),
]


def catalog():
    return [{"id": key, "zh": name, "en": english} for key, (name, english, _) in TOPICS.items()]


def context(topic):
    if topic not in TOPICS:
        raise LookupError
    zone = ZoneInfo("Asia/Shanghai")
    cutoff = finance.utcnow().astimezone(zone)
    words = [word.casefold() for word in TOPICS[topic][2]]
    news = []
    permitted = policy.retained_sources("CN", "industry_news")
    if permitted:
        start = (cutoff-timedelta(days=3)).strftime("%Y-%m-%d %H:%M")
        with get_db() as conn:
            rows = conn.execute("""SELECT source,title,url,published_at FROM news_cache
                WHERE published_at>=? ORDER BY published_at DESC LIMIT 500""", (start,)).fetchall()
        seen = set()
        for row in rows:
            title, link = row["title"], row["url"]
            if row["source"] not in permitted or not any(word in title.casefold() for word in words):
                continue
            url = urlsplit(link)
            if url.scheme != "https" or not url.hostname or url.username or url.password or link in seen:
                continue
            try:
                published = datetime.fromisoformat(row["published_at"])
            except ValueError:
                continue
            if published.tzinfo is None:
                published = published.replace(tzinfo=zone)
            if not cutoff-timedelta(days=3) <= published <= cutoff:
                continue
            seen.add(link)
            news.append({"source": row["source"], "title": title, "url": link, "published_at": published})
    steps = [{"id": key, "zh": zh, "en": en, "prompt_zh": prompt, "prompt_en": english}
             for key, zh, en, prompt, english in STEPS]
    return {"topic": topic, "template_version": "industry-research-v1", "as_of": cutoff,
            "steps": steps, "news": news[:35], "coverage": "approved_keyword_matches_only"}


def save(owner, topic, headline, note):
    if topic not in TOPICS:
        raise LookupError
    key = uuid4()
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 210049))", (owner,))
        if conn.execute("SELECT count(*) AS count FROM research_workflow.industry_notes WHERE owner_id=%s",
                        (owner,)).fetchone()["count"] >= 250:
            raise store.QuotaExceeded
        # Both the working title and the body belong only in the encrypted payload.
        row = conn.execute("""INSERT INTO research_workflow.industry_notes(note_id,owner_id,topic,sealed_note)
            VALUES(%s,%s,%s,%s) RETURNING note_id,created_at""",
                           (key, owner, topic, criteria.seal(owner, key, {"headline": headline, "note": note}))).fetchone()
        return row


def notes(owner, topic, note_id=None):
    if topic not in TOPICS:
        raise LookupError
    with store.connection() as conn:
        store.set_owner(conn, owner)
        rows = conn.execute("""SELECT note_id,created_at,sealed_note FROM research_workflow.industry_notes
            WHERE owner_id=%s AND topic=%s AND (%s::uuid IS NULL OR note_id=%s)
            ORDER BY created_at DESC,note_id LIMIT 50""", (owner, topic, note_id, note_id)).fetchall()
        if note_id and not rows:
            raise LookupError
        return [{"note_id": row["note_id"], "created_at": row["created_at"],
                 **criteria.unseal(owner, row["note_id"], row["sealed_note"])} for row in rows]
