from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from app.schemas.indicator_studio import ChartContext
from app.schemas.market_series import Adjustment, Market
from app.schemas.trading import Broker


class FlowBar(BaseModel):
    timestamp: int
    buy_vol: FiniteFloat = Field(ge=0)
    sell_vol: FiniteFloat = Field(ge=0)
    delta: FiniteFloat
    cvd: FiniteFloat
    divergence: Literal["bearish", "bullish"] | None = None


class FlowPoint(BaseModel):
    timestamp: int
    bar_timestamp: int | None = None
    price: FiniteFloat = Field(gt=0)
    buy_vol: FiniteFloat = Field(ge=0)
    sell_vol: FiniteFloat = Field(ge=0)


class OrderFlow(ChartContext):
    source: str
    method: Literal["aggressor", "quote_estimate", "minute_estimate", "minute_taker"]
    partial: bool
    bars: list[FlowBar]
    points: list[FlowPoint]


class StrikeExposure(BaseModel):
    strike: FiniteFloat
    call_oi: FiniteFloat
    put_oi: FiniteFloat
    call_gex: FiniteFloat
    put_gex: FiniteFloat


class OptionWall(BaseModel):
    expiration: str
    call_wall: FiniteFloat | None
    put_wall: FiniteFloat | None
    zero_gamma: FiniteFloat | None
    max_pain: FiniteFloat
    atm_iv: FiniteFloat | None = None
    net_gex: FiniteFloat
    strikes: list[StrikeExposure]


class OptionWalls(BaseModel):
    symbol: str
    market: Market
    source: str
    observed_at: int
    spot: FiniteFloat
    expirations: list[OptionWall]


class AnalogsRequest(ChartContext):
    lookback_bars: int = Field(default=30, ge=12, le=80)
    top_k: int = Field(default=20, ge=3, le=30)
    as_of: int | None = Field(default=None, ge=0, le=4_102_444_800_000)
    adjustment: Adjustment | None = None
    history_years: int | None = Field(default=None, ge=1, le=10)


class AnalogMatch(BaseModel):
    symbol: str
    market: Market
    start: int
    end: int
    outcome_end: int
    similarity: FiniteFloat
    forward_return: FiniteFloat


class ConePoint(BaseModel):
    step: int
    p25: FiniteFloat
    p50_median: FiniteFloat
    p75: FiniteFloat


class AnalogHorizon(BaseModel):
    forward_bars: int
    win_rate_forward: FiniteFloat
    median_return: FiniteFloat


class PatternMatching(BaseModel):
    lookback_bars: int
    forward_bars: int = 20
    top_matches_count: int
    universe_size: int
    query_end: int
    last_price: FiniteFloat
    projection_cone: list[ConePoint]
    horizons: list[AnalogHorizon]
    matches: list[AnalogMatch]
    earliest_sample: int | None = None
    requested_history_years: int | None = None


class ReviewRequest(ChartContext):
    model: str | None = Field(default=None, max_length=100)
    adjustment: Adjustment | None = None
    profile: dict[str, FiniteFloat] = Field(default_factory=dict, max_length=8)
    indicators: dict[str, FiniteFloat | bool] = Field(default_factory=dict, max_length=35)
    options: dict[str, FiniteFloat] = Field(default_factory=dict, max_length=8)
    locale: str = Field(default="zh-CN", max_length=10)
    broker: Broker = "PAPER"


class AgentReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["technical_agent", "fundamental_macro_agent", "red_team_risk_agent"]
    bias: Literal["BULLISH", "BEARISH", "NEUTRAL", "NEUTRAL_BULLISH", "NEUTRAL_BEARISH"]
    score: int | None = Field(default=None, ge=0, le=100)
    summary: str = Field(min_length=1, max_length=1800)
    invalidation_price: FiniteFloat | None = Field(default=None, gt=0)
    key_risks: list[str] = Field(default_factory=list, max_length=8)


class AgentUpdate(BaseModel):
    role: Literal["technical_agent", "fundamental_macro_agent", "red_team_risk_agent"]
    review: AgentReview | None = None
    error: str | None = None
