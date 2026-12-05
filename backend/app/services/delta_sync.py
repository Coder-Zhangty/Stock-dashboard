"""Apply typed field patches through the canonical workspace stores."""
import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.database import get_db
from app.core.config import settings
from app.schemas.autopilot_daemon import PlaybookRule
from app.schemas.cloud_workspace import LayoutWrite, TradePreferences, WatchGroup, WatchSymbol, WorkspaceAssets, WorkspaceLayout
from app.schemas.delta_sync import OperationResult, PullResult, PushResult
from app.schemas.drawings import DrawingObject
from app.schemas.indicator import IndicatorManifest
from app.schemas.indicator_studio import GENERATED_ID, GeneratedDraft, GeneratedIndicator
from app.services import cloud_workspace as cloud, indicator_studio, personal_playbook, sync_journal as journal
from app.services.indicator_engine import validate_params
from app.services.indicator_sandbox import SandboxError, validate_program


def _asset_write(conn, user, kind, key, value):
    owner = user.id
    assets = cloud.assets_for(conn, owner)
    data = assets.model_dump(exclude={"version"})
    groups = data["watch_groups"]
    if kind == "PREFERENCES":
        if key != "workspace" or value is None or set(value) != {"trading_broker", "risk_percent", "favorite_indicators"}:
            raise ValueError("Invalid preference fields")
        data.update(trading=TradePreferences(broker=value["trading_broker"], risk_percent=value["risk_percent"]).model_dump(),
                    favorite_indicators=value["favorite_indicators"])
    elif kind == "WATCH_GROUP":
        index = next((i for i, group in enumerate(groups) if group["id"] == key), None)
        if value is None:
            if index is not None and groups[index]["items"]:
                raise HTTPException(409, "Remove the group's items before deleting it.")
            if index is not None:
                groups.pop(index)
        else:
            fields = dict(value)
            order = fields.pop("watch_order", None)
            group = WatchGroup.model_validate(fields | {"id": key, "items": []}).model_dump()
            if set(fields) - {"name", "color"}:
                raise ValueError("Invalid watch group fields")
            if index is None:
                groups.append(group)
            else:
                items = groups[index]["items"]
                if order is not None:
                    if (not isinstance(order, list) or len(order) > 260 or any(not isinstance(item, str) for item in order)
                            or len(order) != len(set(order))):
                        raise ValueError("Invalid watchlist order")
                    by_key = {f"{item['market']}:{item['code']}": item for item in items}
                    items = [by_key.pop(item) for item in order if item in by_key] + list(by_key.values())
                groups[index] = group | {"items": items}
    else:
        group_id, market, code = key.split(":", 2)
        group = next((group for group in groups if group["id"] == group_id), None)
        if group is None:
            raise HTTPException(409, "The watch group no longer exists.")
        items = group["items"]
        index = next((i for i, item in enumerate(items) if (item["market"], item["code"]) == (market, code)), None)
        if value is None:
            if index is not None:
                items.pop(index)
        else:
            fields = dict(value)
            if fields.pop("group_id", None) != group_id:
                raise ValueError("Watch group does not match the entity ID")
            item = WatchSymbol.model_validate(fields)
            if (item.market, item.code) != (market, code):
                raise ValueError("Watch symbol does not match the entity ID")
            if index is None:
                items.insert(0, item.model_dump())
            else:
                items[index] = item.model_dump()
    data = WorkspaceAssets.model_validate(data)
    cloud._write(conn, owner, cloud.ASSETS, "Workspace assets", assets.version, data.model_dump_json(),
                 device=user.session_id)


def _write(conn, user, kind, key, value, previous):
    owner, device = user.id, user.session_id
    if kind == "AI_PROFILE":
        raise ValueError("Use the protected AI profile endpoint")
    if kind == "PLAYBOOK":
        if not settings.autopilot_enabled or not personal_playbook.available():
            raise HTTPException(503, "Playbook is unavailable")
        if value is None or previous:
            raise ValueError("Use sync to add a new Playbook rule")
        memory = UUID(key)
        body = PlaybookRule.model_validate(value)
        personal_playbook.save(owner, "IRON_RULE", body.title, body.content_markdown,
            tags=personal_playbook.conditions(body.content_markdown), origin=f"device-rule:{memory}", memory_id=memory)
        journal.record(conn, owner, kind, key, {"memory_id": key}, device=device)
        return
    if kind == "WORKSPACE":
        if not re.fullmatch(r"[A-Za-z0-9-]{1,72}", key):
            raise ValueError("Invalid layout ID")
        if value is None:
            cloud.remove_layout(conn, owner, key, device)
        else:
            row = cloud._row(conn, owner, key)
            layout = LayoutWrite.model_validate(value | {"version": row["version"] if row else 0})
            if "version" in value:
                raise ValueError("Use base_revision for conditional writes")
            cloud._validate_layout(user, layout)
            data = WorkspaceLayout.model_validate(layout.model_dump(exclude={"workspace_name", "version"}))
            cloud._write(conn, owner, key, layout.workspace_name, layout.version, data.model_dump_json(), device=device)
    elif kind == "DRAWING":
        market, symbol_part = key.split(":", 1)
        symbol, drawing_id = symbol_part.rsplit(":", 1)
        old = conn.execute("SELECT drawing_json FROM chart_drawings WHERE user_id=? AND market=? AND symbol=? AND drawing_id=?",
                           (owner, market, symbol, drawing_id)).fetchone()
        data = None
        if value is not None:
            if set(value) - DrawingObject.model_fields.keys():
                raise ValueError("Invalid drawing fields")
            drawing = DrawingObject.model_validate(value)
            if (drawing.market, drawing.symbol, drawing.drawing_id) != (market, symbol, drawing_id):
                raise ValueError("Drawing does not match the entity ID")
            # Alert activity is derived from the alert rules, not written by the sync client.
            drawing.alert_enabled = bool(previous and previous.get("alert_enabled"))
            data = drawing.model_dump_json()
        conn.execute(
            """INSERT INTO chart_drawings(user_id,market,symbol,drawing_id,drawing_json) VALUES(?,?,?,?,?)
               ON CONFLICT(user_id,market,symbol,drawing_id) DO UPDATE SET drawing_json=excluded.drawing_json""",
            (owner, market, symbol, drawing_id, data),
        )
        cloud.record_object(conn, owner, "drawings", key, old[0] if old else None, data, device=device)
    elif kind == "SCRIPT":
        if not re.fullmatch(GENERATED_ID, key):
            raise ValueError("Invalid script ID")
        old = conn.execute("SELECT definition_json FROM generated_indicators WHERE user_id=? AND indicator_id=?",
                           (owner, key)).fetchone()
        data = None
        if value is None:
            conn.execute("DELETE FROM generated_indicators WHERE user_id=? AND indicator_id=?", (owner, key))
        else:
            if set(value) - GeneratedIndicator.model_fields.keys():
                raise ValueError("Invalid script fields")
            definition = GeneratedIndicator.model_validate(value)
            manifest = definition.manifest
            if manifest.indicator_id != key:
                raise ValueError("Script does not match the entity ID")
            draft = GeneratedDraft.model_validate(manifest.model_dump(include={"name", "name_en", "overlay", "inputs", "plots"})
                                                  | definition.model_dump(include={"description", "has_strategy", "code"}))
            outputs = indicator_studio._output_types(draft.plots, draft.has_strategy)
            _, needs_volume = validate_program(draft.code, {field.id for field in draft.inputs}, set(outputs))
            definition.manifest = IndicatorManifest(
                indicator_id=key, name=draft.name, name_en=draft.name_en, overlay=draft.overlay, inputs=draft.inputs,
                plots=draft.plots, execution="server",
                needs_volume=needs_volume or any("volume" in (field.options or []) for field in draft.inputs),
            )
            definition.provider_model = previous["provider_model"] if previous else "manual"
            validate_params(definition.manifest, {})
            if not old and conn.execute("SELECT COUNT(*) FROM generated_indicators WHERE user_id=?", (owner,)).fetchone()[0] >= indicator_studio.MAX_SAVED:
                raise HTTPException(429, "Saved script limit reached.")
            data = definition.model_dump_json()
            conn.execute(
                """INSERT INTO generated_indicators(user_id,indicator_id,definition_json,created_at) VALUES(?,?,?,?)
                   ON CONFLICT(user_id,indicator_id) DO UPDATE SET definition_json=excluded.definition_json""",
                (owner, key, data, datetime.now(timezone.utc).isoformat()),
            )
        cloud.record_object(conn, owner, "scripts", key, old[0] if old else None, data, device=device)
    else:
        _asset_write(conn, user, kind, key, value)


def _apply(conn, user, op):
    owner, kind, key = user.id, op.entity_type, op.entity_id
    row = journal.current(conn, owner, kind, key)
    current = journal.entity(row)
    result = {"operation_id": op.operation_id, "entity": current}
    revision = current.revision if current else 0
    previous = current.payload if current else None
    base = op.base_revision
    if base > revision:
        return OperationResult(**result, status="conflict", conflicting_fields=["revision"])
    if op.delete and previous is None:
        return OperationResult(**result, status="applied")
    if not op.delete and previous is not None and all(
        field in previous and journal.encode(previous[field]) == journal.encode(value) for field, value in op.changes.items()
    ):
        return OperationResult(**result, status="applied")
    if base < revision:
        changes = json.loads(row["field_revisions_json"])
        if op.delete or row["lifecycle_revision"] > base:
            conflicts = ["is_deleted"]
        else:
            conflicts = [field for field, value in op.changes.items() if changes.get(field, 0) > base
                         and (field not in previous or journal.encode(previous[field]) != journal.encode(value))]
        if conflicts:
            return OperationResult(**result, status="conflict", conflicting_fields=conflicts)
    if op.delete:
        merged = None
    else:
        merged = (previous or {}) | op.changes
    _write(conn, user, kind, key, merged, previous)
    return OperationResult(operation_id=op.operation_id, status="applied",
                           entity=journal.entity(journal.current(conn, owner, kind, key)))


def push(user, batch):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        journal.seed(conn, user.id)
        results = []
        for op in batch.operations:
            try:
                digest = sha256(journal.encode(op.model_dump()).encode()).hexdigest()
            except (ValueError, RecursionError):
                results.append(OperationResult(operation_id=op.operation_id, status="rejected", reason="Invalid JSON value"))
                continue
            old = conn.execute("SELECT digest,result_json FROM sync_operations WHERE user_id=? AND operation_id=?",
                               (user.id, op.operation_id)).fetchone()
            if old:
                result = (OperationResult.model_validate_json(old["result_json"]) if old["digest"] == digest else
                          OperationResult(operation_id=op.operation_id, status="rejected", reason="Operation ID already used"))
            else:
                conn.execute("SAVEPOINT sync_operation")
                try:
                    result = _apply(conn, user, op)
                except (HTTPException, ValidationError, SandboxError, ValueError, RecursionError) as exc:
                    if isinstance(exc, HTTPException) and exc.status_code == 503:
                        raise
                    conn.execute("ROLLBACK TO sync_operation")
                    reason = exc.detail if isinstance(exc, HTTPException) else (
                        exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc))
                    result = OperationResult(operation_id=op.operation_id, status="conflict" if
                                             isinstance(exc, HTTPException) and exc.status_code == 409 else "rejected",
                                             reason=reason[:240], entity=journal.entity(
                                                 journal.current(conn, user.id, op.entity_type, op.entity_id)))
                conn.execute("RELEASE sync_operation")
                conn.execute("INSERT INTO sync_operations VALUES(?,?,?,?)",
                             (user.id, op.operation_id, digest, result.model_dump_json()))
            results.append(result)
        return PushResult(cursor=journal.clock(conn, user.id), results=results)


def pull(owner, after, limit):
    with get_db() as conn:
        initialized = conn.execute("SELECT initialized FROM sync_accounts WHERE user_id=?", (owner,)).fetchone()
        if not initialized or not initialized[0]:
            conn.execute("BEGIN IMMEDIATE")
            journal.seed(conn, owner)
        else:
            conn.execute("BEGIN")
        latest = journal.clock(conn, owner)
        if after > latest:
            raise HTTPException(409, "Cursor is ahead of the account. Rebuild from cursor 0.")
        rows = conn.execute(
            "SELECT * FROM sync_entities WHERE user_id=? AND cursor>? ORDER BY cursor LIMIT ?",
            (owner, after, limit + 1),
        ).fetchall()
        more = len(rows) > limit
        return PullResult(cursor=rows[limit - 1]["cursor"] if more else latest, has_more=more,
                          entities=[journal.entity(row) for row in rows[:limit]])
