from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.api.routes.indicator_studio import resolve
from app.schemas.canvas_agent import AgentChartResponse, CanvasAgentRequest, TransactionState
from app.services import canvas_agent

router = APIRouter(prefix="/api/canvas-agent", tags=["chart agent"], dependencies=[Depends(require_workspace_header)])
User = Annotated[SessionUser, Depends(get_current_user)]


@router.post("/analyze", response_model=AgentChartResponse, response_model_exclude_none=True)
async def analyze(body: CanvasAgentRequest, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await resolve(canvas_agent.analyze(user, body))


@router.put("/transactions/{transaction_id}", status_code=204)
def change_state(transaction_id: Annotated[str, Path(pattern=r"^tx_[0-9a-f]{32}$")], body: TransactionState, user: User):
    try:
        canvas_agent.set_active(user.id, transaction_id, body.active, device=user.session_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (canvas_agent.Conflict, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)
