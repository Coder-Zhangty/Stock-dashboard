from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from app.schemas.indicator import Param
from app.schemas.indicator_studio import ChartContext
from app.schemas.market_series import Market

Pool = Literal["custom", "cn_all", "sp500", "nasdaq100", "crypto_usd"]


class Factor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    indicator_id: str
    plot_id: str = Field(min_length=1, max_length=40)
    params: dict[str, Param] = Field(default_factory=dict, max_length=12)
    operator: Literal["gt", "gte", "lt", "lte", "true", "false"]
    threshold: FiniteFloat = 0


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pool: Pool = "custom"
    symbols: list[ChartContext] = Field(default_factory=list, max_length=100)
    timeframe: Literal["5m", "15m", "30m", "1H", "1D"] = "1D"
    factors: list[Factor] = Field(min_length=1, max_length=6)
    min_float_cap_cny: FiniteFloat | None = Field(default=None, gt=0)
    refresh_missing: bool = True


class ScanMatch(BaseModel):
    market: Market
    symbol: str
    name: str
    confirmed_at: int
    values: list[FiniteFloat | bool]


class ScanUpdate(BaseModel):
    status: Literal["running", "done", "error"]
    total: int
    processed: int
    unavailable: int
    matches: list[ScanMatch]
    message: str | None = None


class RadarEvent(BaseModel):
    market: Market
    symbol: str
    timestamp: int
    kind: Literal["volume", "velocity", "breakout"]
    close: FiniteFloat
    volume_ratio: FiniteFloat | None
    return_pct: FiniteFloat
    level: FiniteFloat | None = None


class SectorPeer(BaseModel):
    symbol: str
    name: str
    change_pct: FiniteFloat
    amount: FiniteFloat
    float_cap_cny: FiniteFloat | None


class SectorPulse(BaseModel):
    sector: str
    category: Literal["industry", "concept"] = "industry"
    leader: SectorPeer
    average_pct: FiniteFloat
    advancing_pct: FiniteFloat
    sample_size: int
    laggards: list[SectorPeer]


class RadarFeed(BaseModel):
    updated_at: int | None = None
    sectors_updated_at: int | None = None
    requested: int = 0
    available: int = 0
    events: list[RadarEvent] = Field(default_factory=list)
    sectors: list[SectorPulse] = Field(default_factory=list)


class TimelineEvent(BaseModel):
    id: str
    timestamp: int
    precision: Literal["minute", "date"]
    kind: Literal["earnings", "dividend", "split", "announcement", "macro"]
    title: str
    importance: Literal["high", "medium", "low"]
    source: str
    url: str | None = None
    actual: FiniteFloat | None = None
    estimate: FiniteFloat | None = None
    revenue_actual: FiniteFloat | None = None
    revenue_estimate: FiniteFloat | None = None
    bar_timestamp: int | None = None


class EventStudy(BaseModel):
    kind: str
    completed: int
    average_gap: FiniteFloat | None = None
    fade_rate: FiniteFloat | None = None
    median_five_day_return: FiniteFloat | None = None


class Timeline(BaseModel):
    events: list[TimelineEvent]
    studies: list[EventStudy]
    sources: list[str]


class AttributionRequest(ChartContext):
    timestamp: int = Field(ge=0, le=4_102_444_800_000)


class Attribution(BaseModel):
    status: Literal["ok", "no_evidence", "unavailable"]
    summary: str
    evidence: list[TimelineEvent]
