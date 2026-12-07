"""Explicit archival permission independent of the existing display and model allowlists."""
from datetime import timedelta
from functools import lru_cache
import logging
from typing import Literal

from pydantic import Field, TypeAdapter

from app.core.config import settings
from app.schemas.cloud_workspace import Contract
from app.schemas.research_center import ResearchMarket
from app.services import research_center as center, research_center_finance as finance

REVISION = "normalized-evidence-v1"
PRIMARY = {"CN": "eastmoney", "US": "sec", "HK": "hkex"}
PRICE_SOURCES = {"CN": {"tencent", "eastmoney"}, "US": {"yahoo"}, "HK": set()}
Dataset = Literal["identity", "financials", "consensus", "daily_prices", "filings",
                  "index_prices", "breadth_quotes", "limit_pools", "industry_news", "lockups",
                  "session_review", "industry_flows", "dragon_tiger", "valuation_inputs", "valuation_history"]
DATASETS_REQUIRING_RULES = {"lockups", "session_review", "industry_flows", "dragon_tiger",
                           "valuation_inputs", "valuation_history"}


class SourceRule(Contract):
    source: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    market: ResearchMarket
    dataset: Dataset
    retain_days: int = Field(ge=1, le=3650)
    model_send: bool = False
    export: bool = False


RULES = TypeAdapter(list[SourceRule])
logger = logging.getLogger(__name__)


class InputRevoked(RuntimeError):
    pass


class ArchiveExpired(RuntimeError):
    pass


def csv(value):
    return {item.strip().lower() for item in value.split(",") if item.strip()}


@lru_cache(maxsize=4)
def source_rules(value):
    if not value.strip():
        return None
    try:
        rows = RULES.validate_json(value)
        index = {(row.source, row.market, row.dataset): row for row in rows}
        if len(index) == len(rows):
            return index
    except ValueError:
        pass
    logger.error("RESEARCH_WORKFLOW_SOURCE_RULES is invalid; dataset access is unavailable.")
    return {}


def retained_sources(market=None, dataset=None):
    sources = csv(settings.research_workflow_retained_sources) & finance.sources()
    rules = source_rules(settings.research_workflow_source_rules)
    if rules is None:
        return set() if dataset in DATASETS_REQUIRING_RULES else sources
    return sources & {source for source, region, name in rules
                      if (market is None or region == market) and (dataset is None or name == dataset)}


def model_sources(market=None, dataset=None):
    sources = retained_sources(market, dataset) & center.model_sources()
    rules = source_rules(settings.research_workflow_source_rules)
    if rules is None:
        return sources
    return sources & {source for (source, region, name), rule in rules.items()
                      if rule.model_send and (market is None or region == market) and (dataset is None or name == dataset)}


def export_sources(market=None, dataset=None):
    sources = retained_sources(market, dataset) & csv(settings.research_workflow_export_sources)
    rules = source_rules(settings.research_workflow_source_rules)
    if rules is None:
        return sources
    return sources & {source for (source, region, name), rule in rules.items()
                      if rule.export and (market is None or region == market) and (dataset is None or name == dataset)}


def evidence_dataset(metric):
    if metric == "close_per_share":
        return "daily_prices"
    if metric == "consensus_eps_contribution":
        return "consensus"
    if metric in {"verified_issuer_market_cap", "verified_issuer_profit_ttm", "verified_fx_rate"}:
        return "valuation_inputs"
    if metric == "verified_historical_issuer_pe":
        return "valuation_history"
    return "financials"


def company_requirements(payload, market):
    used = {(PRIMARY[market], "identity")}
    for item in payload["evidence"]:
        used.add((item["source_id"], evidence_dataset(item["metric_id"])))
    if payload["calculations"] and market == "CN" and any(
        item["formula"] in {"pe_per_share_v1", "pb_per_share_v1"} for item in payload["calculations"]
    ):
        used.add(("eastmoney", "filings"))  # The valuation's split history comes from the distributions feed.
    return used


def archive_requirements(payload, market):
    if "evidence" in payload:
        return company_requirements(payload, market)
    used = {(PRIMARY[market], "identity"), (payload["stock"]["source"], "daily_prices"),
            (payload["benchmark"]["source"], "index_prices")}
    if payload.get("kind") == "event_study_input_v1":
        if payload.get("event_type") == "unlock":
            used.update((item["source"], "lockups") for item in payload["items"])
        else:
            used.add((PRIMARY[market], "filings"))
    return used


def lifetime(market, requirements):
    rules = source_rules(settings.research_workflow_source_rules)
    days = settings.research_workflow_retention_days
    for source, dataset in requirements:
        if source not in retained_sources(market, dataset):
            raise InputRevoked
        if rules is not None:
            days = min(days, rules[source, market, dataset].retain_days)
    return timedelta(days=days)


def markets():
    selected = csv(settings.research_workflow_markets)
    return [market for market, source in PRIMARY.items() if market.lower() in selected
            and source in retained_sources(market, "identity")]


def enabled():
    return "workflow" in finance.features() and bool(settings.research_workflow_database_url)
