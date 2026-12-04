from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

Market = Literal["CN", "HK", "US", "CRYPTO"]
Timeframe = Literal[
    "1m", "2m", "3m", "5m", "10m", "15m", "30m", "45m",
    "1H", "2H", "3H", "4H", "1D", "1W", "1M", "3M", "6M", "12M",
]
Adjustment = Literal["forward", "unadjusted"]

MINUTES = {
    "1m": 1, "2m": 2, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "45m": 45,
    "1H": 60, "2H": 120, "3H": 180, "4H": 240,
}
MONTHS = {"1M": 1, "3M": 3, "6M": 6, "12M": 12}
CALENDAR_TIMEFRAMES = ("1D", "1W", *MONTHS)

class OHLCVBar(BaseModel):
    timestamp: int = Field(ge=0, description="UTC epoch milliseconds; calendar periods use UTC date labels.")
    open: FiniteFloat
    high: FiniteFloat
    low: FiniteFloat
    close: FiniteFloat
    volume: FiniteFloat = Field(ge=0)

    @model_validator(mode="after")
    def validate_range(self):
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("OHLC prices must lie within the high-low interval")
        return self


class StandardOHLCV(BaseModel):
    symbol: str
    market: Literal["CN", "HK", "US", "CRYPTO", "FUTU", "SYNTHETIC"]
    timeframe: Timeframe
    bars: list[OHLCVBar]
    adjustment: Literal["forward", "unadjusted", "provider", "synthetic"]
    source: str
    volume_unit: Literal["shares", "base_asset", "provider", "none"]
    aggregated_from: Timeframe | None = None
    indicators: dict[str, list[FiniteFloat | None]] | None = None
    breaks: list[int] = Field(default_factory=list, description="First real bar after a discontinuity; no filled bars are fabricated.")
