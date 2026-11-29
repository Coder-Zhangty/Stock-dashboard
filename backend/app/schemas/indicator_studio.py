import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.schemas.indicator import IndicatorCalculation, IndicatorInput, IndicatorManifest, PlotSpec
from app.schemas.market_series import Market, Timeframe

GENERATED_ID = r"^ai_[a-f0-9]{32}$"
SAFE_FIELD = re.compile(r"[a-z][a-z0-9_]{0,29}")
SOURCES = {"open", "high", "low", "close", "volume", "hl2", "hlc3"}


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=5, max_length=1800)
    symbol: str = Field(min_length=1, max_length=160)
    market: Market
    timeframe: Timeframe
    model: str | None = Field(default=None, max_length=100)
    parent_id: str | None = Field(default=None, pattern=GENERATED_ID)


class ChartContext(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    symbol: str = Field(min_length=1, max_length=160)
    market: Market
    timeframe: Timeframe


class GeneratedDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=70)
    name_en: str = Field(min_length=1, max_length=70)
    description: str = Field(min_length=1, max_length=420)
    overlay: bool
    inputs: list[IndicatorInput] = Field(max_length=10)
    plots: list[PlotSpec] = Field(min_length=1, max_length=7)
    has_strategy: bool = False
    code: str = Field(min_length=1, max_length=6000)

    @model_validator(mode="after")
    def validate_fields(self):
        for field in self.inputs:
            if not SAFE_FIELD.fullmatch(field.id) or field.id == "timeframe" or max(len(field.label), len(field.label_en)) > 60:
                raise ValueError("Invalid input identifier or label")
            if field.type in {"select", "source"}:
                if not field.options or len(field.options) > 7 or set(field.options) - SOURCES:
                    raise ValueError("Generated select and source inputs can select OHLCV price/volume fields only")
            elif field.type != "bool":
                bounds = (field.min, field.max, field.step)
                if any(value is None or not math.isfinite(value) or abs(value) > 1e9 for value in bounds) \
                        or field.min > field.max or field.step <= 0:
                    raise ValueError("Generated numeric inputs require bounded min, max and positive step")
        for plot in self.plots:
            if plot.type in {"segments", "zones"}:
                raise ValueError("Generated scripts do not emit chart structure geometry")
            if not SAFE_FIELD.fullmatch(plot.id) or plot.id in {"entry", "exit"} or len(plot.title) > 70 \
                    or len(plot.pane) > 34 or len(plot.text or "") > 24:
                raise ValueError("Invalid plot identifier or label")
        return self


class ManualScriptRequest(ChartContext):
    draft: GeneratedDraft


class GeneratedSummary(BaseModel):
    manifest: IndicatorManifest
    description: str
    has_strategy: bool
    provider_model: str


class GeneratedIndicator(GeneratedSummary):
    code: str


class BacktestRequest(IndicatorCalculation):
    initial_cash: FiniteFloat = Field(default=100_000, ge=100, le=100_000_000)
    fee_bps: FiniteFloat = Field(default=10, ge=0, le=500)
    slippage_bps: FiniteFloat = Field(default=5, ge=0, le=500)


class EquityPoint(BaseModel):
    timestamp: int
    equity: FiniteFloat


class BacktestFill(BaseModel):
    timestamp: int
    executed_at: int
    side: Literal["buy", "sell"]
    price: FiniteFloat
    quantity: FiniteFloat
    fee: FiniteFloat
    reason: Literal["close", "open", "stop", "target"] | None = None


class BacktestReport(BaseModel):
    symbol: str
    timeframe: Timeframe
    source: str
    adjustment: str
    starting_cash: FiniteFloat
    ending_equity: FiniteFloat
    total_return: FiniteFloat
    win_rate: FiniteFloat | None
    max_drawdown: FiniteFloat
    payoff_ratio: FiniteFloat | None
    closed_trades: int
    has_open_position: bool
    points: list[EquityPoint]
    fills: list[BacktestFill]
