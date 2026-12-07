from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

from app.core.config import settings
from app.services import news_service, market_service
from app.services import alert_routing, option_walls, research_radar, trading_gateway
from app.services.workspace_alerts import dispatch_alerts, poll_alerts

logger = logging.getLogger(__name__)

BEIJING_TZ = timezone(timedelta(hours=8))

scheduler = AsyncIOScheduler(timezone=BEIJING_TZ)


def _run_async_report(coro_name):
    """Wrap async report generation for APScheduler, with push notification."""
    def wrapper():
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            from app.services import report_service
            from app.services.notification_service import get_notification_service
            coro = getattr(report_service, coro_name)
            result = loop.run_until_complete(coro())
            if result.get("status") == "generated":
                ns = get_notification_service()
                loop.run_until_complete(
                    ns.broadcast(result["title"], result["content"])
                )
            loop.close()
        except Exception as exc:
            logger.error("Report generation '%s' failed: %s", coro_name, exc)
    return wrapper


def init_scheduler():
    from app.services.research_center_finance import features
    from app.services.research_center_screen import refresh_financial_audits, refresh_symbols
    from app.services.market_sentiment import refresh_markets
    from app.services.autopilot_risk import monitor
    from app.services.research_workflow import daily

    if features() - {""}:
        scheduler.add_job(refresh_symbols, IntervalTrigger(minutes=15), id="research_center_refresh",
                          next_run_time=datetime.now(timezone.utc) + timedelta(seconds=30), replace_existing=True, max_instances=1)
    if "sentiment" in features():
        scheduler.add_job(refresh_markets, IntervalTrigger(hours=1), id="market_sentiment_refresh",
                          replace_existing=True, max_instances=1, coalesce=True)
    if daily.enabled():
        scheduler.add_job(daily.refresh, IntervalTrigger(minutes=5), id="daily_research_review",
                          replace_existing=True, max_instances=1, coalesce=True)
    if "institutional" in features() and settings.research_center_auto_audit:
        scheduler.add_job(refresh_financial_audits, IntervalTrigger(minutes=15), id="financial_audit_refresh",
                          replace_existing=True, max_instances=1, coalesce=True)
    scheduler.add_job(trading_gateway.tick_paper, IntervalTrigger(seconds=30), id="paper_trade_fills",
                      replace_existing=True, max_instances=1)
    if settings.autopilot_enabled:
        scheduler.add_job(monitor, IntervalTrigger(seconds=1), id="autopilot_risk_telemetry",
                          next_run_time=datetime.now(timezone.utc), replace_existing=True, max_instances=1, coalesce=True)
        if settings.autopilot_events_redis_url:
            from app.services import autopilot_daemon

            for job, seconds in ((autopilot_daemon.scheduled, 30), (autopilot_daemon.scan_watch, 35),
                                 (autopilot_daemon.scan_releases, 45), (autopilot_daemon.enrich_releases, 120),
                                 (autopilot_daemon.reconcile_live, 25)):
                scheduler.add_job(job, IntervalTrigger(seconds=seconds), id=f"autopilot_{job.__name__}",
                                  replace_existing=True, max_instances=1, coalesce=True,
                                  next_run_time=datetime.now(timezone.utc) + timedelta(seconds=4))
    scheduler.add_job(option_walls.refresh_walls, IntervalTrigger(minutes=5), id="option_walls", replace_existing=True, max_instances=1)
    scheduler.add_job(research_radar.refresh, IntervalTrigger(seconds=60), id="research_radar",
                      next_run_time=datetime.now(timezone.utc) + timedelta(seconds=8), replace_existing=True, max_instances=1)
    for job, seconds in ((poll_alerts, 60), (dispatch_alerts, 5)):
        scheduler.add_job(job, IntervalTrigger(seconds=seconds), id=job.__name__, replace_existing=True, max_instances=1)
    scheduler.add_job(alert_routing.dispatch, IntervalTrigger(seconds=2), id="alert_notifications",
                      replace_existing=True, max_instances=1)

    # Refresh all news sources every 3 minutes
    scheduler.add_job(
        news_service.refresh_news,
        IntervalTrigger(minutes=3),
        id="refresh_news",
        name="Refresh financial news (all sources)",
        replace_existing=True,
        max_instances=1,
    )

    # ── Market data refresh ──
    # Individual stock prices are refreshed on-demand per page via get_spot_list
    # background tasks (async per-page batch_quotes). No full-list refresh needed.

    # Refresh news AI summary every 10 minutes
    scheduler.add_job(
        news_service.refresh_news_summary,
        IntervalTrigger(minutes=10),
        id="refresh_news_summary",
        name="Refresh AI news summary",
        replace_existing=True,
        max_instances=1,
    )

    # Pre-market: fetch news at 9:25 AM on trading days (Mon-Fri)
    scheduler.add_job(
        news_service.refresh_news,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=25),
        id="pre_market_news",
        name="Pre-market news fetch (all sources)",
        replace_existing=True,
        max_instances=1,
    )

    # Pre-market brief: 9:15 AM Mon-Fri
    scheduler.add_job(
        _run_async_report("generate_pre_market_brief"),
        CronTrigger(day_of_week="mon-fri", hour=9, minute=15),
        id="pre_market_brief",
        name="Generate pre-market brief",
        replace_existing=True,
        max_instances=1,
    )

    # Daily market report: 15:30 PM Mon-Fri (after market close)
    scheduler.add_job(
        _run_async_report("generate_daily_report"),
        CronTrigger(day_of_week="mon-fri", hour=15, minute=30),
        id="daily_report",
        name="Generate daily market report",
        replace_existing=True,
        max_instances=1,
    )

    # Weekly report: 16:00 Friday
    scheduler.add_job(
        _run_async_report("generate_weekly_report"),
        CronTrigger(day_of_week="fri", hour=16, minute=0),
        id="weekly_report",
        name="Generate weekly market summary",
        replace_existing=True,
        max_instances=1,
    )

    scheduler.start()
    logger.info(
        "Scheduler started: news every 3min, pre-market 9:15/9:25, "
        "daily report 15:30, weekly report Fri 16:00"
    )


def shutdown_scheduler():
    scheduler.shutdown(wait=False)
    logger.info("Scheduler shutdown")
