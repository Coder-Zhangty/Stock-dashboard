from decimal import Decimal
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, FiniteFloat, model_validator

from app.schemas.cloud_workspace import Contract, Slug, UserWorkspaceSnapshot, WorkspaceLayout, WorkspacePane
from app.schemas.drawings import DrawingObject
from app.schemas.market_series import Market
from app.schemas.trading import Broker, RiskRequest
from app.schemas.workspace_alert import AlertCreate

CONSENT = "TD-AUTOPILOT-L3-2026-12-04-v1"
CONSENT_TEXT = (
    "L3 风险提示：确定性规则即使通过历史回测，也可能在行情跳空、流动性不足或通道中断时产生损失。"
    "止损、风险预算与熔断不保证成交价格或亏损上限。授权仅适用于此账户及确认的策略；大模型不能直接下单。"
)
Level = Literal["L1", "L2", "L3"]
Account = Literal["GLOBAL", "PAPER", "IBKR", "FUTU", "CCXT", "TIGER", "QMT", "PTRADE"]
Owner = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Module = Literal["PRE_MARKET", "INTRADAY_ANOMALY", "THESIS_GUARDIAN", "WEEKLY_BIAS"]
Price = Annotated[Decimal, Field(gt=0, le=Decimal("1e12"))]


class Policy(Contract):
    autonomy_level: Level = "L2"
    max_risk_per_trade_pct: Decimal = Field(default=Decimal(".01"), gt=0, le=Decimal(".05"))
    daily_max_drawdown_pct: Decimal = Field(default=Decimal(".03"), gt=0, le=Decimal(".05"))
    max_correlation_threshold: Decimal = Field(default=Decimal(".75"), ge=0, le=Decimal(".95"))
    cooldown_after_loss_minutes: int = Field(default=0, ge=0, le=1440)
    enabled_daemons: list[Module] = Field(
        default_factory=lambda: ["PRE_MARKET", "INTRADAY_ANOMALY", "THESIS_GUARDIAN", "WEEKLY_BIAS"], max_length=4)


class PolicyWrite(Policy):
    version: int = Field(ge=0)


class Difficulty(Contract):
    weight: FiniteFloat = Field(ge=0)
    correlation: FiniteFloat | None = Field(default=None, ge=-1, le=1)
    sessions: int = Field(ge=0, le=60)


class GuardInput(Contract):
    owner: Owner
    broker: Broker
    account_key: Slug
    currency: Annotated[str, Field(pattern=r"^[A-Z0-9]{2,10}$")]
    equity: Decimal = Field(gt=0, le=Decimal("1e20"))
    buying_power: Decimal = Field(ge=0, le=Decimal("1e20"))
    entry: Price
    stop: Price
    target: Price | None = None
    quantity: Decimal | None = Field(default=None, gt=0, le=Decimal("1e9"))
    risk_per_trade_pct: Decimal = Field(default=Decimal(".01"), gt=0, le=Decimal(".05"))
    lot: Price
    atr: Price | None = None
    exposures: list[Difficulty] = Field(default_factory=list, max_length=128)
    autonomous: bool = True
    reduce_only: bool = False
    fear_greed: FiniteFloat | None = Field(default=None, ge=0, le=100)
    latest_large_loss_at: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def distinct(self):
        if self.entry == self.stop:
            raise ValueError("Entry and stop must differ")
        return self


class RiskEvent(Contract):
    owner: Owner
    broker: Broker
    account_key: Slug
    currency: Annotated[str, Field(pattern=r"^[A-Z0-9]{2,10}$")]
    heartbeat_at: int = Field(gt=0)
    observed_at: int = Field(gt=0)
    opening_equity: Decimal = Field(gt=0, le=Decimal("1e20"))
    realized_pnl: Decimal = Field(ge=Decimal("-1e20"), le=Decimal("1e20"))
    unrealized_pnl: Decimal = Field(ge=Decimal("-1e20"), le=Decimal("1e20"))
    last_loss_at: int | None = Field(default=None, gt=0)


class DraftInput(RiskRequest):
    take_profit_price: FiniteFloat = Field(gt=0)


class DraftEdit(Contract):
    revision: int = Field(ge=0)
    entry_price: Price
    stop_loss_price: Price
    take_profit_price: Price


class PlanRequest(Contract):
    prompt: str = Field(min_length=2, max_length=1500)
    market: Literal["CN", "HK", "US", "CRYPTO"]
    symbol: str = Field(min_length=1, max_length=40)
    workspace_id: Slug | None = None
    workspace_version: int | None = Field(default=None, ge=1)
    broker: Broker = "PAPER"
    model: str | None = Field(default=None, max_length=180)

    @model_validator(mode="after")
    def workspace_reference(self):
        if (self.workspace_id is None) != (self.workspace_version is None):
            raise ValueError("A saved workspace ID and version must be provided together")
        return self


class ScanIntent(Contract):
    universe: Literal["anchor", "watchlist", "supply_chain", "sp500", "nasdaq100", "cn_all", "hk_listed"]
    direction: Literal["upstream", "downstream", "both"] = "both"
    industry: str | None = Field(default=None, min_length=2, max_length=48)
    market_filter: Market | None = None
    asset_filter: Literal["any", "bullish_breakout"] = "any"
    minimum_volume_ratio: FiniteFloat | None = Field(default=None, ge=1, le=10)
    clean_f10: bool = False
    minimum_call_wall_pct: FiniteFloat | None = Field(default=None, ge=0, le=.5)
    sentiment: bool = False
    analogs: bool = False
    top: int = Field(default=2, ge=1, le=4)
    layout: bool = False
    drawings: bool = False
    alerts: bool = False
    drafts: bool = False


class Member(Contract):
    market: Market
    symbol: str = Field(min_length=1, max_length=40)
    name: str | None = None
    dependency_score: FiniteFloat | None = None
    source: str | None = None
    available_at: str | None = None
    url: str | None = None
    segment: str | None = None


class MarketLevels(Contract):
    poc: FiniteFloat | None = None
    vah: FiniteFloat | None = None
    val: FiniteFloat | None = None
    call_wall: FiniteFloat | None = None
    put_wall: FiniteFloat | None = None
    max_pain: FiniteFloat | None = None
    options_source: str | None = None
    expiration: str | None = None
    observed_at: int | None = None


class FinancialHealth(Contract):
    flags: list[dict]
    valuation: dict
    complete: bool
    surprise: dict | None = None


class Candidate(Member):
    confirmed_at: int
    volume_ratio: FiniteFloat = Field(ge=0)
    close: FiniteFloat = Field(gt=0)
    timestamp: int
    resistance: FiniteFloat = Field(gt=0)
    support: FiniteFloat = Field(gt=0)
    resistance_at: int | None = None
    support_at: int | None = None
    f10: FinancialHealth | None = None
    levels: MarketLevels | None = None
    call_wall_space_pct: FiniteFloat | None = None
    rank_score: FiniteFloat | None = None


class HealthResult(Member):
    f10: FinancialHealth | None


class LevelsResult(Member):
    levels: MarketLevels | None


class ReconstructedPane(WorkspacePane):
    indicators: list[Slug]
    drawings: list[DrawingObject]


class WorkspaceReconstructionPayload(Contract):
    transaction_id: Slug | None = None
    undoable: bool = True
    layout_grid: Literal["1x1", "2x1", "2x2", "3x2", "4x2"]
    panes: list[ReconstructedPane]
    layout: WorkspaceLayout
    drawings: list[DrawingObject]
    alerts: list[AlertCreate]
    snapshot: UserWorkspaceSnapshot | None = None


class DraftSpec(Contract):
    market: Market
    symbol: str
    broker: Broker
    side: Literal["BUY", "SELL"]
    order_type: Literal["LIMIT"] = "LIMIT"
    entry_price: Price
    stop_loss_price: Price
    take_profit_price: Price
    thesis_summary: str = Field(max_length=500)
    recommended_qty: Decimal = Field(ge=0)
    max_loss_amount: Decimal = Field(ge=0)
    risk_reward_ratio: Decimal | None
    risk_check_passed: bool
    risk_warnings: list[str]
    currency: str
    risk_budget: FiniteFloat | None = Field(default=None, gt=0)
    buying_power: FiniteFloat | None = Field(default=None, ge=0)
    lot_size: FiniteFloat | None = Field(default=None, gt=0)
    atr_14: FiniteFloat | None = Field(default=None, gt=0)


class StagedDraftOrder(DraftSpec):
    draft_id: Slug
    transaction_id: Slug | None
    status: Literal["STAGED_PENDING", "RULE_ARMED", "CONFIRMED_SENT", "REJECTED", "EXPIRED"]
    revision: int = Field(ge=0)
    order_id: str | None
    created_at: int
    expires_at: int
    requires_user_confirmation: Literal[True] = True
    max_loss_usd: Decimal | None


class ExecutionStep(Contract):
    step: int
    tool: str
    depends_on: tuple[str, ...]
    status: Literal["SUCCESS", "UNAVAILABLE"]
    result_count: int
    reason: str | None = None
    coverage: dict


class MetaAgentAutopilotResponse(Contract):
    plan_id: Slug
    applied: bool
    autonomy_level_applied: Level
    intent_summary: str
    intent: ScanIntent
    planner: Literal["deterministic", "model"]
    as_of_timestamp: int
    execution_steps_trace: list[ExecutionStep]
    candidates: list[Candidate]
    workspace_reconstruction: WorkspaceReconstructionPayload | None
    draft_specs: list[DraftSpec]
    staged_draft_orders: list[StagedDraftOrder]
    playbook_alignment_note: str | None
    sentiment: list[dict]
    historical_analogs: list[dict]
    playbook_matches: list[dict] = Field(default_factory=list)
    empty_reasons: dict[str, int]
    suggested_relaxations: list[str]


Row = TypeVar("Row")


class ToolResult(Contract, Generic[Row]):
    items: list[Row] = Field(default_factory=list)
    reason: str | None = None
    count: int | None = None
    unavailable: int | None = None
    excluded: dict[str, int] | None = None
    shortlisted: int | None = None
    fanout_limit: int | None = None
    edges: int | None = None


class WorkspaceResult(ToolResult[dict]):
    workspace: WorkspaceReconstructionPayload | None = None
