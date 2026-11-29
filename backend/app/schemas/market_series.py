from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

Market = Literal["CN", "HK", "US", "CRYPTO"]
Timeframe = Literal["5m", "15m", "30m", "1H", "1D", "1W", "1M"]
Adjustment = Literal["forward", "unadjusted"]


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
    market: Literal["CN", "HK", "US", "CRYPTO", "SYNTHETIC"]
    timeframe: Timeframe
    bars: list[OHLCVBar]
    adjustment: Literal["forward", "unadjusted", "provider", "synthetic"]
    source: str
    volume_unit: Literal["shares", "base_asset", "provider", "none"]
    indicators: dict[str, list[FiniteFloat | None]] | None = None
    breaks: list[int] = Field(default_factory=list, description="First real bar after a discontinuity; no filled bars are fabricated.")
