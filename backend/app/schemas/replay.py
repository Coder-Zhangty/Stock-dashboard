from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from app.schemas.indicator_studio import BacktestFill, BacktestReport, ChartContext
from app.schemas.market_series import Adjustment, OHLCVBar

Side = Literal["buy", "sell"]


class ReplayStart(ChartContext):
    cutoff: int = Field(ge=0, le=253402300799000)
    adjustment: Adjustment | None = None
    initial_cash: FiniteFloat = Field(default=100_000, ge=100, le=100_000_000)
    fee_bps: FiniteFloat = Field(default=10, ge=0, le=500)
    slippage_bps: FiniteFloat = Field(default=5, ge=0, le=500)


class ReplayAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replay_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: int = Field(ge=0)
    action: Literal["step", "reset", "finish", "cancel", "buy_close", "sell_close", "buy_open", "sell_open", "risk"]
    stop: FiniteFloat | None = Field(default=None, gt=0)
    target: FiniteFloat | None = Field(default=None, gt=0)


class ReplayUpdate(BaseModel):
    replay_id: str
    revision: int
    replace: bool = False
    bars: list[OHLCVBar]
    cutoff: int
    can_step: bool
    tradable: bool
    volume_unit: str
    cash: FiniteFloat
    quantity: FiniteFloat
    equity: FiniteFloat
    pending: Side | None
    stop: FiniteFloat | None
    target: FiniteFloat | None
    fills: list[BacktestFill]
    report: BacktestReport | None = None
