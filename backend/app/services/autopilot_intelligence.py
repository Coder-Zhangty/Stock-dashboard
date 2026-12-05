"""Per-user intelligence cards and durable, transactional throttling."""
import json
from uuid import NAMESPACE_URL, uuid5

from fastapi.encoders import jsonable_encoder

from app.core.database import get_db
from app.services.autopilot_events import enqueue, now_ms
from app.services.alert_routing import desktop_foreground, FOREGROUND_GRACE_MS

COOLDOWN = 30 * 60_000
LABELS = {1: "LOW", 2: "MEDIUM", 3: "HIGH", 4: "CRITICAL"}


def allowed(previous, stamp, severity, price, cooldown):
    if not previous:
        return True
    elapsed = stamp - previous["occurred_at"]
    breakout = price is not None and previous["price"] and abs(price / previous["price"] - 1) > .03
    return elapsed > 0 and (not cooldown or elapsed >= COOLDOWN or severity > previous["severity"] or breakout)


def due(owner, event, topic, scope, severity, price):
    with get_db() as conn:
        previous = conn.execute("SELECT * FROM autopilot_event_cooldowns WHERE user_id=? AND topic=? AND scope=?",
                                (owner, topic, scope)).fetchone()
    return allowed(previous, event.occurred_at, severity, price, True)


def publish(owner, event, topic, scope, severity, payload, *, price=None, cooldown=True, enrich=False):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("""SELECT * FROM autopilot_event_cooldowns WHERE user_id=? AND topic=? AND scope=?""",
                                (owner, topic, scope)).fetchone()
        if not allowed(previous, event.occurred_at, severity, price, cooldown):
            return False
        identifier = str(uuid5(NAMESPACE_URL, f"trade-autopilot:{owner}:{event.id}:{topic}"))
        payload = jsonable_encoder(payload)
        stamp = now_ms()
        push_at = None
        if severity >= 3:
            push_at = stamp + FOREGROUND_GRACE_MS if desktop_foreground(conn, owner, stamp) else stamp
        added = conn.execute("""INSERT OR IGNORE INTO autopilot_intelligence
            (id,user_id,event_id,kind,severity,occurred_at,payload_json,push_next_at) VALUES(?,?,?,?,?,?,?,?)""",
            (identifier, owner, f"{event.id}:{topic}", topic, severity, event.occurred_at,
             json.dumps(payload, ensure_ascii=False), push_at)).rowcount
        if not added:
            return False
        conn.execute("""INSERT INTO autopilot_event_cooldowns VALUES(?,?,?,?,?,?)
            ON CONFLICT(user_id,topic,scope) DO UPDATE SET occurred_at=excluded.occurred_at,
            severity=excluded.severity,price=excluded.price""", (owner, topic, scope, event.occurred_at, severity, price))
        if enrich:
            enqueue(conn, "RADAR_ENRICH", identifier, event.occurred_at, {"card_id": identifier, **event.data},
                    market=event.market, symbol=event.symbol, owner=owner)
        return True


def read(owner, key=None, limit=50):
    with get_db() as conn:
        return [dict(id=row["id"], kind=row["kind"], priority=LABELS[row["severity"]], occurred_at=row["occurred_at"],
                     **json.loads(row["payload_json"])) for row in conn.execute("""SELECT * FROM autopilot_intelligence
            WHERE user_id=? AND (? IS NULL OR id=?) ORDER BY occurred_at DESC,severity DESC LIMIT ?""", (owner, key, key, limit))]


def amend(owner, key, fields):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT payload_json FROM autopilot_intelligence WHERE user_id=? AND id=?", (owner, key)).fetchone()
        if row:
            body = json.loads(row["payload_json"]) | jsonable_encoder(fields)
            conn.execute("UPDATE autopilot_intelligence SET payload_json=? WHERE user_id=? AND id=?",
                         (json.dumps(body, ensure_ascii=False), owner, key))
