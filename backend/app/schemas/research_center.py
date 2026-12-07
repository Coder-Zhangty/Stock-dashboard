from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from app.schemas.cloud_workspace import Contract
from app.schemas.research import Factor

ResearchMarket = Literal["CN", "HK", "US"]
State = Literal["ready", "partial", "no_data", "unsupported", "permission_denied", "unavailable", "stale"]
Period = Literal["quarter", "semiannual", "annual"]
FinancialPeriod = Literal["quarter", "semiannual", "annual", "ttm"]
Statement = Literal["income", "balance", "cash_flow"]
FilingKind = Literal["periodic", "earnings", "dividend", "other"]
EventKind = Literal["earnings", "dividend", "macro", "ipo"]

STATEMENTS = {
    "income": ("revenue", "gross_profit", "operating_income", "net_income_attributable", "diluted_eps"),
    "balance": ("total_assets", "total_liabilities", "equity_attributable", "cash_and_equivalents"),
    "cash_flow": ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "capital_expenditure"),
}
VALUATION = ("pe_ttm", "pb", "dividend_yield", "market_cap")
COMPARISON = ("revenue_yoy", "net_income_yoy", "roe", *VALUATION, "revenue", "net_income_attributable")


class Target(Contract):
    market: ResearchMarket
    code: str = Field(min_length=1, max_length=20)


class Company(Target):
    name: str
    currency: str
    industry_id: str | None = None
    industry: str | None = None
    industry_system: str | None = None
    description: str | None = None
    issuer_id: str | None = None


class Coverage(Contract):
    state: State
    source: str
    data_as_of: datetime | None = None
    reason: str | None = None


class Observation(Contract):
    metric_id: str
    value: Decimal | None = None
    unit: Literal["currency", "per_share", "percent", "multiple"] = "currency"
    currency: str | None = None
    state: State = "ready"
    period_start: date | None = None
    period_end: date | None = None
    published_at: datetime | None = None
    published_date: date | None = None
    available_at: datetime | None = None
    valuation_date: date | None = None
    standard: str | None = None
    revision: str | None = None
    method: str | None = None
    source: str
    reason: str | None = None


class Filing(Contract):
    id: str
    title: str
    kind: FilingKind
    source: str
    url: str
    published_date: date
    published_at: datetime | None = None
    period_end: date | None = None
    amended: bool = False
    category: Literal["periodic", "earnings", "payout", "ownership", "other"] | None = None


class CompareRequest(Contract):
    instruments: list[Target] = Field(min_length=2, max_length=4)
    period: Period = "quarter"
    metric_ids: list[str] = Field(default_factory=lambda: list(COMPARISON), min_length=1, max_length=len(COMPARISON))
    as_of: AwareDatetime | None = None


class Event(Contract):
    event_id: str
    kind: EventKind
    title: str
    region: ResearchMarket
    instrument: Target | None = None
    source: str
    url: str | None = None
    timezone: str
    scheduled_date: date | None = None
    scheduled_at: datetime | None = None
    previous_scheduled_date: date | None = None
    previous_scheduled_at: datetime | None = None
    occurred_date: date | None = None
    occurred_at: datetime | None = None
    status: Literal["tentative", "confirmed", "rescheduled", "cancelled", "released"]
    report_period: str | None = None
    actual: Decimal | None = None
    estimate: Decimal | None = None
    previous: Decimal | None = None
    unit: str | None = None


class FundamentalFilter(Contract):
    metric_id: Literal["pe_ttm", "pb", "dividend_yield", "roe", "revenue_yoy", "net_income_yoy"]
    operator: Literal["gt", "gte", "lt", "lte"]
    value: Decimal = Field(max_digits=14, decimal_places=6)


class ScreenRequest(Contract):
    universes: list[Literal["cn_all", "hk_listed", "sp500", "nasdaq100", "custom", "watchlist", "holdings"]] = Field(min_length=1, max_length=7)
    symbols: list[Target] = Field(default_factory=list, max_length=100)
    industry_ids: list[str] = Field(default_factory=list, max_length=20)
    fundamental_filters: list[FundamentalFilter] = Field(default_factory=list, max_length=12)
    technical_factors: list[Factor] = Field(default_factory=list, max_length=6)
    timeframe: Literal["5m", "15m", "30m", "1H", "1D"] = "1D"
    sort: Literal["symbol", "pe_ttm", "pb", "dividend_yield", "roe", "revenue_yoy", "net_income_yoy"] = "symbol"
    descending: bool = False
    explain: bool = False
    portfolio_id: UUID | None = None
