from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import SecretStr

from app.api.deps import SessionUser, get_current_user
from app.api.routes.auth import browser_write
from app.api.routes.drawings import require_workspace_header
from app.core.config import settings
from app.schemas.trading import (
    AccountSnapshot, AmendRequest, Broker, ChartOrder, CorrelationMatrix, MatrixRequest, OrderRequest,
    RiskCheck, RiskRequest, TradeConfirm, TradePreview,
)
from app.schemas.cloud_workspace import Contract
from app.services import auth_identity, autopilot_risk, broker_adapters, terminal_connections, trading_gateway, trading_risk

router = APIRouter(prefix="/api/trading", tags=["trading"])
User = Annotated[SessionUser, Depends(get_current_user)]
OrderId = Annotated[str, Path(pattern=r"^ord_[a-f0-9]{32}(-(SL|TP))?$")]
write = [Depends(require_workspace_header)]


class ConnectionsWrite(Contract):
    finnhub_token: SecretStr | None = None
    webhook_url: SecretStr | None = None


@router.get("/connections")
def connections(user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return terminal_connections.overview(user.id)


@router.put("/connections", dependencies=browser_write)
def update_connections(body: ConnectionsWrite, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        values = {key: (value.get_secret_value() if value is not None else None)
                  for key, value in body.model_dump(exclude_unset=True).items()}
        return terminal_connections.write(user.id, values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/connections/finnhub/quote")
async def side_quote(user: User, request: Request, response: Response,
                     symbol: str = Query(pattern=r"^[A-Z][A-Z0-9.-]{0,11}$")):
    response.headers["Cache-Control"] = "no-store"
    auth_identity.throttle(request, "finnhub_settings_quote", 15, target=user.id)
    return await resolve(terminal_connections.quote(user.id, symbol))


async def resolve(operation):
    try:
        return await operation
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (httpx.HTTPError, RuntimeError, OSError) as exc:
        raise HTTPException(503, "The selected broker or market data source is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def account_for(user, broker):
    return await broker_adapters.adapter(user, broker).account(user.id)


@router.get("/brokers", response_model=list[Broker])
def brokers(user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return broker_adapters.enabled_brokers(user)


@router.get("/account", response_model=AccountSnapshot)
async def account(user: User, response: Response, broker: Broker = "PAPER"):
    response.headers["Cache-Control"] = "no-store"
    return await resolve(account_for(user, broker))


@router.get("/orders", response_model=list[ChartOrder])
async def orders(user: User, response: Response, broker: Broker = "PAPER"):
    response.headers["Cache-Control"] = "no-store"
    return await resolve(trading_gateway.sync_orders(user, broker))


@router.post("/risk", response_model=RiskCheck, dependencies=write)
async def check(request: RiskRequest, user: User):
    async def evaluate():
        account = await account_for(user, request.broker)
        if settings.autopilot_enabled:
            return (await autopilot_risk.assess(user.id, request, account, autonomous=False))["sizing"]
        return await trading_risk.risk_check(request, account)
    return await resolve(evaluate())


@router.post("/correlation", response_model=CorrelationMatrix, dependencies=write)
async def correlation(request: MatrixRequest, user: User):
    async def evaluate():
        for asset in request.assets:
            if trading_risk.instrument(asset).symbol != asset.symbol:
                raise ValueError("Use canonical instrument symbols")
        return await trading_risk.correlation(await account_for(user, request.broker), request, user.id)
    return await resolve(evaluate())


@router.post("/preview", response_model=TradePreview, dependencies=write)
async def preview(request: OrderRequest, user: User):
    return await resolve(trading_gateway.preview(user, request))


@router.post("/orders", response_model=ChartOrder, dependencies=write)
async def submit(request: TradeConfirm, user: User):
    return await resolve(trading_gateway.place(user, request))


@router.patch("/orders/{order_id}", response_model=ChartOrder, dependencies=write)
async def amend(order_id: OrderId, request: AmendRequest, user: User, broker: Broker = "PAPER"):
    return await resolve(trading_gateway.change_order(user, broker, order_id, request.revision, price=request.price))


@router.delete("/orders/{order_id}", response_model=ChartOrder, dependencies=write)
async def cancel(order_id: OrderId, user: User, revision: int = Query(ge=0), broker: Broker = "PAPER"):
    return await resolve(trading_gateway.change_order(user, broker, order_id, revision))


@router.post("/orders/{order_id}/acknowledge", response_model=ChartOrder, dependencies=write)
async def acknowledge(order_id: OrderId, user: User, revision: int = Query(ge=0), broker: Broker = "PAPER"):
    order = await resolve(trading_gateway.change_order(user, broker, order_id, revision, acknowledge=True))
    return order
