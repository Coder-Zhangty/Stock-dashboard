from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.workspace_alert import AlertCreate, AlertCreated, AlertEvent, AlertRecord, AlertToggle
from app.services import workspace_alerts as alerts

router = APIRouter(prefix="/api/workspace-alerts", tags=["workspace alerts"])
User = Annotated[SessionUser, Depends(get_current_user)]
AlertId = Annotated[str, Path(pattern=r"^alt_[a-f0-9]{32}$")]
write = [Depends(require_workspace_header)]


@router.get("", response_model=list[AlertRecord])
def list_rules(user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return alerts.list_rules(user.id)


@router.get("/events", response_model=list[AlertEvent])
def list_events(user: User, response: Response, limit: int = Query(default=50, ge=1, le=200)):
    response.headers["Cache-Control"] = "no-store"
    return alerts.list_events(user.id, limit)


@router.post("", response_model=AlertCreated, status_code=201, dependencies=write)
def create_rule(request: AlertCreate, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return alerts.create_rule(user.id, request)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("/{alert_id}", response_model=AlertRecord, dependencies=write)
def toggle_rule(alert_id: AlertId, request: AlertToggle, user: User):
    try:
        return alerts.toggle_rule(user.id, alert_id, request.enabled)
    except alerts.AlertNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/{alert_id}", status_code=204, dependencies=write)
def delete_rule(alert_id: AlertId, user: User):
    try:
        alerts.delete_rule(user.id, alert_id)
    except alerts.AlertNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(status_code=204)
