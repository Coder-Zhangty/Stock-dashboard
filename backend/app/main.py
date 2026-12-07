from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.database import ensure_storage, init_db
from app.core.logging_config import setup_logging
from app.core.scheduler import init_scheduler, shutdown_scheduler
from app.api.deps import access_user
from app.api.routes import llm_profiles as llm_profile_routes
from app.api.routes import client_gateway
from app.api.routes import market, news, watchlist, ws as ws_routes
from app.api.routes import cross_market, analysis, market_series, drawings, indicator, indicator_studio, replay, workspace_alerts, canvas_agent
from app.api.routes import cloud_workspace, delta_sync, futu_market, grounded_report, knowledge, realtime_market, research, microstructure, trading
from app.api.routes import autopilot, institutional, portfolio_ledger, research_center, research_criteria, research_library, research_workflow
from app.api.routes import auth, chat, conversations, library
from app.services import market_service, hk_market_service, us_market_service
from app.services.auth_service import AuthService
from app.services.ws_manager import ws_manager

setup_logging("INFO")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runtime security validation
    settings.validate_runtime()

    # Init database (all tables)
    ensure_storage()
    init_db()
    defaults = type(settings).model_fields
    if settings.admin_email != defaults["admin_email"].default and settings.admin_password != defaults["admin_password"].default:
        AuthService(settings)
    logger.info("Database initialized")

    # Init data provider framework (multi-source with circuit breakers)
    from app.services.data_provider import init_providers
    init_providers()
    logger.info("Data providers initialized")

    # Load trading strategies
    from app.services.strategy_loader import strategy_loader
    strategies_dir = Path(__file__).parent.parent / "strategies"
    strategy_loader.load(str(strategies_dir))
    logger.info("Trading strategies loaded: %d", len(strategy_loader.strategies))

    # Scheduler for news refresh
    init_scheduler()
    logger.info("Scheduler initialized")

    # Initialize stock lists in background
    from app.services.indicator_process import indicator_workers
    from app.services.autopilot_risk import lifespan as autopilot_lifespan
    from app.services.autopilot_daemon import lifespan as daemon_lifespan
    from app.services.knowledge_store import lifespan as knowledge_lifespan
    from app.services.knowledge_store import KnowledgeUnavailable
    from app.services.llm_profiles import migrate as migrate_ai_profiles
    from app.services.realtime_market import Gateway
    from app.services.realtime_studies import StudyPool
    from app.services.research_workflow.store import lifespan as research_lifespan
    app.state.market_stream = Gateway()
    app.state.market_stream.futu_data = futu_market.MarketData(app.state.market_stream.futu_quotes)
    app.state.live_studies = StudyPool()
    stock_lists = asyncio.create_task(_init_stock_list_bg())
    try:
        async with indicator_workers(), knowledge_lifespan(), autopilot_lifespan(), daemon_lifespan(), research_lifespan():
            try:
                await asyncio.to_thread(migrate_ai_profiles)
            except KnowledgeUnavailable:
                logger.error("Cloud AI profile storage is unavailable")
            yield
    finally:
        await app.state.market_stream.close()
        stock_lists.cancel()
        await asyncio.gather(stock_lists, return_exceptions=True)
        await ws_manager.shutdown()
        shutdown_scheduler()


async def _init_stock_list_bg():
    # A-share
    try:
        count = await market_service.init_stock_list()
        logger.info("Stock list ready: %s stocks", count)
    except Exception as e:
        logger.error("Stock list init failed: %s", e)

    # HK stock list
    try:
        count = await hk_market_service.refresh_hk_stock_list()
        logger.info("HK stock list ready: %s new stocks", count)
    except Exception as e:
        logger.error("HK stock list init failed: %s", e)

    # US stock list
    try:
        count = await us_market_service.refresh_us_stock_list()
        logger.info("US stock list ready: %s new stocks", count)
    except Exception as e:
        logger.error("US stock list init failed: %s", e)


app = FastAPI(title="Trade Dashboard", version="0.2.0", lifespan=lifespan)


@app.middleware("http")
async def verify_workspace_owner(request: Request, call_next):
    owner = request.headers.get("x-workspace-user")
    path = request.url.path
    private = research_workflow.is_private_path(path) or (
        path == "/api/v1/research-center/events" and ("portfolio_id" in request.query_params
                                                       or request.query_params.get("watchlist_only") not in (None, "false")))
    private_headers = research_workflow.PRIVATE if private else None
    if request.headers.get("early-data") == "1" and (request.method not in {"GET", "HEAD"} or path.startswith("/api/auth/")):
        return JSONResponse({"detail": "Retry after the secure connection is established."},
                            status_code=425, headers={"Cache-Control": "no-store"})
    if owner and path.startswith("/api/"):
        user = await asyncio.to_thread(access_user, request)
        if user is None:
            return JSONResponse({"detail": "Authentication required."}, status_code=401, headers=private_headers)
        if user.id != owner:
            return JSONResponse({"detail": "The browser account changed."}, status_code=409,
                                headers={"X-Workspace-Account-Changed": "1", **(private_headers or {})})
    response = await call_next(request)
    if settings.auth_web_memory_enabled and path in {"/", "/index.html"}:
        ws_origin = settings.auth_public_url.replace("https://", "wss://", 1).rstrip("/")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
            "script-src 'self' 'wasm-unsafe-eval' https://challenges.cloudflare.com; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' https: data: blob:; "
            f"connect-src 'self' {ws_origin} https://challenges.cloudflare.com; "
            "frame-src 'self' https://challenges.cloudflare.com; form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "same-origin"
    if settings.realtime_isolate_web and (path in {"/", "/index.html", "/realtime_core.wasm", "/workspace-offline.js"}
                                          or path.startswith(("/assets/", "/intro"))):
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
    if private:
        response.headers.update(research_workflow.PRIVATE)
    elif owner or path.startswith(("/api/cloud-workspace", "/api/v1/sync", "/api/v1/ai/providers", "/api/drawings", "/api/watchlist")):
        response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.client_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Workspace-Account-Changed"],
)

# Market routes (already prefixed with /api/...)
app.include_router(market.router)
app.include_router(client_gateway.router)
app.include_router(news.router)
app.include_router(watchlist.router)
app.include_router(ws_routes.router)
app.include_router(cross_market.router)
app.include_router(analysis.router)
app.include_router(market_series.router)
app.include_router(drawings.router)
app.include_router(indicator.router)
app.include_router(indicator_studio.router)
app.include_router(canvas_agent.router)
app.include_router(replay.router)
app.include_router(workspace_alerts.router)
app.include_router(research.router)
app.include_router(research_center.router)
app.include_router(research_workflow.router)
app.include_router(research_workflow.event_router)
app.include_router(research_workflow.backtest_router)
app.include_router(research_criteria.router)
app.include_router(research_criteria.notes_router)
app.include_router(portfolio_ledger.router)
app.include_router(institutional.router)
app.include_router(microstructure.router)
app.include_router(trading.router)
app.include_router(autopilot.router)
app.include_router(llm_profile_routes.router)
app.include_router(cloud_workspace.router)
app.include_router(delta_sync.router)
app.include_router(knowledge.router)
app.include_router(grounded_report.router)
app.include_router(realtime_market.router)
app.include_router(futu_market.router)

# Chat / Auth routes
app.include_router(auth.router, prefix="/api", tags=["auth"])
app.include_router(chat.router, prefix="/api", tags=["chat"])
app.include_router(conversations.router, prefix="/api", tags=["conversations"])
app.include_router(library.router, prefix="/api", tags=["library"])
app.include_router(research_library.router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "trade-dashboard"}


if settings.frontend_dist_dir:
    app.mount("/", StaticFiles(directory=settings.frontend_dist_dir, html=True), name="frontend")
