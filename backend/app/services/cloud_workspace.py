import json
from datetime import datetime, timezone
from time import time
from app.core.config import settings

from fastapi import HTTPException

from app.core.database import get_db
from app.schemas.cloud_workspace import (
    GRID_SIZE, HistoryEntry, LayoutSummary, ObjectVersion, UserWorkspaceSnapshot, VersionedAssets, WorkspaceAssets,
    WorkspaceDelta, WorkspaceLayout, WorkspaceState,
)
from app.schemas.market_series import CALENDAR_TIMEFRAMES
from app.services.market_gateway import ADAPTERS, series_markets
from app.services.workspace_quota import LAYOUT_LIMIT, quota_for
from app.services import sync_journal

ASSETS = "_assets"


def now_ms():
    return int(time() * 1000)


def publish(conn, owner, kind, resource=""):
    conn.execute("INSERT INTO cloud_changes(user_id,kind,resource,created_at) VALUES(?,?,?,?)",
                 (owner, kind, resource, now_ms()))


def changes(owner, cursor):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT cursor,kind,resource FROM cloud_changes WHERE user_id=? AND cursor>? ORDER BY cursor LIMIT 100",
            (owner, cursor),
        ).fetchall()
    return [WorkspaceDelta.model_validate(dict(row)) for row in rows]


def record_object(conn, owner, kind, resource, previous, current, *, device=None):
    if previous == current:
        return
    version = conn.execute(
        "SELECT COALESCE(MAX(version),0) FROM cloud_object_versions WHERE user_id=? AND kind=? AND resource=?",
        (owner, kind, resource),
    ).fetchone()[0]
    stamp = now_ms()
    if version == 0 and previous is not None:
        version = 1
        conn.execute("INSERT INTO cloud_object_versions VALUES(?,?,?,?,?,?)", (owner, kind, resource, version, stamp, previous))
    conn.execute("INSERT INTO cloud_object_versions VALUES(?,?,?,?,?,?)", (owner, kind, resource, version + 1, stamp, current))
    conn.execute("DELETE FROM cloud_object_versions WHERE user_id=? AND kind=? AND resource=? AND version<=?",
                 (owner, kind, resource, version - 29))
    publish(conn, owner, kind, resource.rsplit(":", 1)[0] if kind == "drawings" else resource)
    sync_journal.record(conn, owner, "DRAWING" if kind == "drawings" else "SCRIPT", resource,
                         json.loads(current) if current is not None else None, device=device, stamp=stamp)
    drawing_id = resource.rsplit(":", 1)[-1]
    if kind == "drawings" and previous is not None and drawing_id.startswith("auto_plan_"):
        from app.services import autopilot_events

        if current is None:
            data = {"type": "DRAWING_OUTCOME", "resource": drawing_id, "accepted": False}
        else:
            original, updated = json.loads(previous), json.loads(current)
            old_price, price = original["points"][0]["price"], updated["points"][0]["price"]
            data = {"type": "DRAWING_EDIT", "resource": drawing_id, "price_delta_pct": price / old_price - 1 if old_price else None,
                    "style_changed": original.get("style") != updated.get("style")}
        autopilot_events.enqueue(conn, "FEEDBACK", f"{drawing_id}:object:{version + 1}", stamp, data, owner=owner)


def object_history(owner, kind):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT resource,version,updated_at,object_json IS NULL AS deleted FROM cloud_object_versions
               WHERE user_id=? AND kind=? ORDER BY updated_at DESC, version DESC LIMIT 100""", (owner, kind),
        ).fetchall()
    return [ObjectVersion(kind=kind, name=row["resource"], **dict(row)) for row in rows]


def restore_object(owner, kind, resource, request, *, device=None):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        versions = conn.execute(
            """SELECT version,object_json FROM cloud_object_versions WHERE user_id=? AND kind=? AND resource=?
               ORDER BY version DESC""", (owner, kind, resource),
        ).fetchall()
        if not versions or versions[0]["version"] != request.version:
            raise HTTPException(409, "This item changed on another device.")
        target = next((row for row in versions if row["version"] == request.target_version), None)
        if not target:
            raise HTTPException(404, "This revision is unavailable.")
        data = target["object_json"]
        if kind == "drawings":
            market, _, tail = resource.partition(":")
            symbol, _, drawing_id = tail.rpartition(":")
            conn.execute("""INSERT INTO chart_drawings(user_id,market,symbol,drawing_id,drawing_json) VALUES(?,?,?,?,?)
                            ON CONFLICT(user_id,market,symbol,drawing_id) DO UPDATE SET drawing_json=excluded.drawing_json""",
                         (owner, market, symbol, drawing_id, data))
        elif data is None:
            conn.execute("DELETE FROM generated_indicators WHERE user_id=? AND indicator_id=?", (owner, resource))
        else:
            from app.services.indicator_studio import MAX_SAVED

            count = conn.execute("SELECT COUNT(*) FROM generated_indicators WHERE user_id=? AND indicator_id!=?",
                                 (owner, resource)).fetchone()[0]
            if count >= MAX_SAVED:
                raise HTTPException(429, "Saved script limit reached.")
            conn.execute("""INSERT INTO generated_indicators(user_id,indicator_id,definition_json,created_at) VALUES(?,?,?,?)
                            ON CONFLICT(user_id,indicator_id) DO UPDATE SET definition_json=excluded.definition_json""",
                         (owner, resource, data, datetime.now(timezone.utc).isoformat()))
        record_object(conn, owner, kind, resource, versions[0]["object_json"], data, device=device)


def _summary(row):
    return LayoutSummary(workspace_id=row["workspace_id"], workspace_name=row["name"], version=row["version"], updated_at=row["updated_at"])


def _row(conn, owner, key):
    return conn.execute("SELECT * FROM cloud_workspaces WHERE user_id=? AND workspace_id=?", (owner, key)).fetchone()


def assets_for(conn, owner):
    row = _row(conn, owner, ASSETS)
    if row is None:
        return VersionedAssets(version=0)
    return VersionedAssets(version=row["version"], **WorkspaceAssets.model_validate_json(row["snapshot_json"]).model_dump())


def state(user):
    with get_db() as conn:
        conn.execute("BEGIN")
        cursor = conn.execute("SELECT COALESCE(MAX(cursor),0) FROM cloud_changes WHERE user_id=?", (user.id,)).fetchone()[0]
        layouts = conn.execute("SELECT * FROM cloud_workspaces WHERE user_id=? AND workspace_id!=? ORDER BY updated_at DESC",
                               (user.id, ASSETS)).fetchall()
        assets = assets_for(conn, user.id)
    return WorkspaceState(cursor=cursor, tier=user.tier, quota=quota_for(user.tier), layouts=[_summary(row) for row in layouts],
                          assets=assets, delta_sync=True, sync_region=settings.workspace_sync_region.strip() or None)


def _snapshot(user, row):
    return UserWorkspaceSnapshot(user_id=user.id, tier=user.tier, **_summary(row).model_dump(),
                                 **WorkspaceLayout.model_validate_json(row["snapshot_json"]).model_dump())


def get_layout(user, key):
    if key == ASSETS:
        raise HTTPException(404, "Layout not found.")
    with get_db() as conn:
        row = _row(conn, user.id, key)
    if not row:
        raise HTTPException(404, "Layout not found.")
    return _snapshot(user, row)


def _validate_layout(user, layout):
    if GRID_SIZE[layout.layout_grid] > quota_for(user.tier).panes:
        raise HTTPException(403, "This layout exceeds your pane quota.")
    try:
        for pane in layout.panes:
            markets = series_markets(pane.symbol, pane.market) if pane.symbol else (pane.market,)
            if any(pane.timeframe not in ADAPTERS[market].timeframes for market in markets):
                raise ValueError("A pane uses an unsupported timeframe.")
            if pane.adjustment and (pane.market == "CRYPTO" or pane.timeframe not in CALENDAR_TIMEFRAMES):
                raise ValueError("Adjustment only applies to stock calendar bars.")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _write(conn, owner, key, name, base, data, *, device=None):
    row = _row(conn, owner, key)
    current = row["version"] if row else 0
    if current != base:
        raise HTTPException(409, "Another device updated this workspace. Reload or save your draft as a new layout.")
    if row and row["name"] == name and row["snapshot_json"] == data:
        return row
    if not row and key != ASSETS and conn.execute(
        "SELECT COUNT(*) FROM cloud_workspaces WHERE user_id=? AND workspace_id!=?", (owner, ASSETS),
    ).fetchone()[0] >= LAYOUT_LIMIT:
        raise HTTPException(429, f"Layout limit reached ({LAYOUT_LIMIT}).")
    version, stamp = current + 1, now_ms()
    written = conn.execute(
        """INSERT INTO cloud_workspaces VALUES(?,?,?,?,?,?)
           ON CONFLICT(user_id,workspace_id) DO UPDATE SET name=excluded.name,version=excluded.version,
             updated_at=excluded.updated_at,snapshot_json=excluded.snapshot_json RETURNING *""",
        (owner, key, name, version, stamp, data),
    ).fetchone()
    conn.execute("INSERT INTO cloud_workspace_versions VALUES(?,?,?,?,?,?)", (owner, key, version, name, stamp, data))
    conn.execute("DELETE FROM cloud_workspace_versions WHERE user_id=? AND workspace_id=? AND version<=?", (owner, key, version - 80))
    publish(conn, owner, "assets" if key == ASSETS else "layout", key)
    if key == ASSETS:
        previous = WorkspaceAssets.model_validate_json(row["snapshot_json"]) if row else WorkspaceAssets()
        sync_journal.record_assets(conn, owner, previous, WorkspaceAssets.model_validate_json(data), device)
    else:
        sync_journal.record(conn, owner, "WORKSPACE", key, json.loads(data) | {"workspace_name": name}, device=device, stamp=stamp)
    return written


def put_layout(user, key, request):
    if key == ASSETS:
        raise HTTPException(404, "Layout not found.")
    _validate_layout(user, request)
    data = WorkspaceLayout.model_validate(request.model_dump(exclude={"workspace_name", "version"}))
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _snapshot(user, _write(conn, user.id, key, request.workspace_name, request.version, data.model_dump_json(),
                                     device=user.session_id))


def delete_layout(user, key, version):
    if key == ASSETS:
        raise HTTPException(404, "Layout not found.")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _row(conn, user.id, key)
        if not row:
            return
        if row["version"] != version:
            raise HTTPException(409, "The layout changed on another device.")
        remove_layout(conn, user.id, key, user.session_id)


def remove_layout(conn, owner, key, device=None):
    conn.execute("DELETE FROM cloud_workspaces WHERE user_id=? AND workspace_id=?", (owner, key))
    publish(conn, owner, "layout", key)
    sync_journal.record(conn, owner, "WORKSPACE", key, None, device=device)


def put_assets(user, request):
    data = WorkspaceAssets.model_validate(request.model_dump(exclude={"version"}))
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _write(conn, user.id, ASSETS, "Workspace assets", request.version, data.model_dump_json(), device=user.session_id)
        return VersionedAssets(version=row["version"], **data.model_dump())


def history(user, key):
    with get_db() as conn:
        return [HistoryEntry.model_validate(dict(row)) for row in conn.execute(
            "SELECT version,updated_at,name FROM cloud_workspace_versions WHERE user_id=? AND workspace_id=? ORDER BY version DESC",
            (user.id, key),
        )]


def restore(user, key, request):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        saved = conn.execute("SELECT * FROM cloud_workspace_versions WHERE user_id=? AND workspace_id=? AND version=?",
                             (user.id, key, request.target_version)).fetchone()
        if not saved:
            raise HTTPException(404, "This revision is unavailable.")
        if key != ASSETS:
            _validate_layout(user, WorkspaceLayout.model_validate_json(saved["snapshot_json"]))
        row = _write(conn, user.id, key, saved["name"], request.version, saved["snapshot_json"], device=user.session_id)
        if key == ASSETS:
            return assets_for(conn, user.id)
        return _snapshot(user, row)


def flatten_watchlist(owner):
    with get_db() as conn:
        assets = assets_for(conn, owner)
    return list({(item.market, item.code): item.model_dump() for group in assets.watch_groups for item in group.items}.values())


def update_watchlist(user, group_id, *, item=None, code=None, market=None):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        assets = assets_for(conn, user.id)
        selected = next((group for group in assets.watch_groups if group.id == group_id), None) if group_id else assets.watch_groups[0]
        if selected is None:
            raise HTTPException(404, "Watch group not found.")
        if item:
            if not any(old.code == item.code and old.market == item.market for old in selected.items):
                selected.items.insert(0, item.model_copy(update={"added_at": datetime.now(timezone.utc).isoformat()}))
        else:
            groups = [selected] if group_id else assets.watch_groups
            for group in groups:
                group.items = [old for old in group.items if not (old.code == code and (not market or old.market == market))]
        data = WorkspaceAssets.model_validate(assets.model_dump(exclude={"version"}))
        _write(conn, user.id, ASSETS, "Workspace assets", assets.version, data.model_dump_json(), device=user.session_id)
