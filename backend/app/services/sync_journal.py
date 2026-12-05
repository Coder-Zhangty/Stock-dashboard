"""Revision metadata and delta projection of the existing workspace tables."""
import json
from time import time

from app.core.database import get_db
from app.schemas.cloud_workspace import WorkspaceAssets
from app.schemas.delta_sync import Entity


def now_ms():
    return int(time() * 1000)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def clock(conn, owner):
    row = conn.execute("SELECT cursor FROM sync_accounts WHERE user_id=?", (owner,)).fetchone()
    return row[0] if row else 0


def user_clock(owner):
    with get_db() as conn:
        return clock(conn, owner)


def entity(row):
    if row is None:
        return None
    payload = row["payload_json"]
    return Entity(entity_type=row["entity_type"], entity_id=row["entity_id"], revision=row["revision"],
                  cursor=row["cursor"], updated_at=row["updated_at"], updated_by_device=row["updated_by_device"],
                  is_deleted=payload is None, payload=json.loads(payload) if payload is not None else None)


def current(conn, owner, kind, key):
    return conn.execute("SELECT * FROM sync_entities WHERE user_id=? AND entity_type=? AND entity_id=?",
                        (owner, kind, key)).fetchone()


def record(conn, owner, kind, key, payload, *, device=None, stamp=None):
    row = current(conn, owner, kind, key)
    data = encode(payload) if payload is not None else None
    if row is not None and row["payload_json"] == data:
        return
    revision = row["revision"] + 1 if row else 1
    fields = json.loads(row["field_revisions_json"]) if row else {}
    before = json.loads(row["payload_json"]) if row and row["payload_json"] is not None else None
    lifecycle = revision if (before is None or payload is None) else row["lifecycle_revision"]
    if payload is not None:
        for field in (before or {}).keys() | payload.keys():
            if before is None or field not in before or field not in payload or encode(before[field]) != encode(payload[field]):
                fields[field] = revision
    cursor = conn.execute(
        """INSERT INTO sync_accounts(user_id,cursor) VALUES(?,1)
           ON CONFLICT(user_id) DO UPDATE SET cursor=cursor+1 RETURNING cursor""", (owner,),
    ).fetchone()[0]
    conn.execute(
        """INSERT INTO sync_entities VALUES(?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(user_id,entity_type,entity_id) DO UPDATE SET revision=excluded.revision,
             cursor=excluded.cursor,updated_at=excluded.updated_at,updated_by_device=excluded.updated_by_device,
             payload_json=excluded.payload_json,field_revisions_json=excluded.field_revisions_json,
             lifecycle_revision=excluded.lifecycle_revision""",
        (owner, kind, key, revision, cursor, stamp if stamp is not None else now_ms(), device, data, encode(fields), lifecycle),
    )


def asset_entities(assets: WorkspaceAssets):
    result = {("PREFERENCES", "workspace"): {"trading_broker": assets.trading.broker,
              "risk_percent": assets.trading.risk_percent, "favorite_indicators": assets.favorite_indicators}}
    for group in assets.watch_groups:
        result["WATCH_GROUP", group.id] = group.model_dump(exclude={"id", "items"}) | {
            "watch_order": [f"{item.market}:{item.code}" for item in group.items]
        }
        for item in group.items:
            result["WATCHLIST", f"{group.id}:{item.market}:{item.code}"] = item.model_dump() | {"group_id": group.id}
    return result


def record_assets(conn, owner, before, after, device=None):
    old, new = asset_entities(before), asset_entities(after)
    for (kind, key), value in new.items():
        if old.get((kind, key)) != value:
            record(conn, owner, kind, key, value, device=device)
    for kind, key in old.keys() - new.keys():
        record(conn, owner, kind, key, None, device=device)


def seed(conn, owner):
    existing = conn.execute("SELECT initialized FROM sync_accounts WHERE user_id=?", (owner,)).fetchone()
    if existing and existing[0]:
        return

    def add(kind, key, value, stamp=None):
        if current(conn, owner, kind, key) is None:
            record(conn, owner, kind, key, value, stamp=stamp)

    assets = WorkspaceAssets()
    for row in conn.execute("SELECT * FROM cloud_workspaces WHERE user_id=?", (owner,)):
        if row["workspace_id"] == "_assets":
            assets = WorkspaceAssets.model_validate_json(row["snapshot_json"])
        else:
            add("WORKSPACE", row["workspace_id"], json.loads(row["snapshot_json"]) | {"workspace_name": row["name"]},
                row["updated_at"])
    for (kind, key), value in asset_entities(assets).items():
        add(kind, key, value)
    for row in conn.execute("SELECT * FROM chart_drawings WHERE user_id=?", (owner,)):
        add("DRAWING", f'{row["market"]}:{row["symbol"]}:{row["drawing_id"]}',
            json.loads(row["drawing_json"]) if row["drawing_json"] else None)
    for row in conn.execute("SELECT * FROM generated_indicators WHERE user_id=?", (owner,)):
        add("SCRIPT", row["indicator_id"], json.loads(row["definition_json"]))
    for row in conn.execute(
        """SELECT DISTINCT resource FROM cloud_object_versions WHERE user_id=? AND kind='scripts'
           AND resource NOT IN (SELECT indicator_id FROM generated_indicators WHERE user_id=?)""", (owner, owner),
    ):
        add("SCRIPT", row["resource"], None)
    conn.execute("UPDATE sync_accounts SET initialized=1 WHERE user_id=?", (owner,))
