from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response

from app.api.deps import SessionUser, get_current_user
from app.core.database import get_db
from app.schemas.drawings import DrawingObject
from app.schemas.market_series import Market
from app.services.cloud_workspace import record_object

router = APIRouter(prefix="/api/drawings", tags=["drawings"])
User = Annotated[SessionUser, Depends(get_current_user)]


def require_workspace_header(x_workspace_request: Annotated[str | None, Header()] = None):
    # A credentialed cross-origin write must pass the application's CORS preflight.
    if x_workspace_request != "1":
        raise HTTPException(403, "Missing workspace request header.")


@router.get("", response_model=list[DrawingObject])
def list_drawings(user: User, market: Market, symbol: str = Query(min_length=1, max_length=160)):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT d.drawing_json, EXISTS (
                   SELECT 1 FROM workspace_alerts a WHERE a.user_id=d.user_id AND a.market=d.market
                   AND a.symbol=d.symbol AND a.enabled=1 AND json_extract(a.condition_json, '$.kind')='drawing'
                   AND json_extract(a.condition_json, '$.drawing_id')=d.drawing_id
               ) AS has_alert FROM chart_drawings d
               WHERE d.user_id=? AND d.market=? AND d.symbol=? AND d.drawing_json IS NOT NULL ORDER BY d.rowid""",
            (user.id, market, symbol),
        ).fetchall()
    return [DrawingObject.model_validate_json(row["drawing_json"]).model_copy(update={"alert_enabled": bool(row["has_alert"])})
            for row in rows]


@router.put("", status_code=204, dependencies=[Depends(require_workspace_header)])
def put_drawing(drawing: DrawingObject, user: User, create_only: bool = False):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT drawing_json FROM chart_drawings WHERE user_id=? AND market=? AND symbol=? AND drawing_id=?",
                           (user.id, drawing.market, drawing.symbol, drawing.drawing_id)).fetchone()
        if create_only:
            result = conn.execute(
                """INSERT OR IGNORE INTO chart_drawings (user_id, market, symbol, drawing_id, drawing_json)
                   VALUES (?, ?, ?, ?, ?)""",
                (user.id, drawing.market, drawing.symbol, drawing.drawing_id, drawing.model_dump_json()),
            )
        else:
            result = conn.execute(
                """INSERT INTO chart_drawings (user_id, market, symbol, drawing_id, drawing_json) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(user_id, market, symbol, drawing_id) DO UPDATE SET drawing_json=excluded.drawing_json
                   WHERE chart_drawings.drawing_json IS NOT NULL""",
                (user.id, drawing.market, drawing.symbol, drawing.drawing_id, drawing.model_dump_json()),
            )
        if result.rowcount:
            record_object(conn, user.id, "drawings", f"{drawing.market}:{drawing.symbol}:{drawing.drawing_id}",
                          old["drawing_json"] if old else None, drawing.model_dump_json(), device=user.session_id)
    return Response(status_code=204)


@router.delete("/{drawing_id}", status_code=204, dependencies=[Depends(require_workspace_header)])
def delete_drawing(drawing_id: str, user: User, market: Market, symbol: str = Query(min_length=1, max_length=160)):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT drawing_json FROM chart_drawings WHERE user_id=? AND market=? AND symbol=? AND drawing_id=?",
            (user.id, market, symbol, drawing_id),
        ).fetchone()
        if row and row["drawing_json"] is not None:
            conn.execute(
                "UPDATE chart_drawings SET drawing_json=NULL WHERE user_id=? AND market=? AND symbol=? AND drawing_id=?",
                (user.id, market, symbol, drawing_id),
            )
            record_object(conn, user.id, "drawings", f"{market}:{symbol}:{drawing_id}", row["drawing_json"], None, device=user.session_id)
    return Response(status_code=204)
