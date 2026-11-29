from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from app.schemas.market_series import Market, Timeframe

DrawingTool = Literal["horizontal_line", "trend_line", "rectangle", "ray", "parallel_channel",
                       "fib_retracement", "long_position", "short_position", "signal_marker"]


class DrawingPoint(BaseModel):
    timestamp: int = Field(ge=0, le=253402300799000)
    price: FiniteFloat


class DrawingStyle(BaseModel):
    color: str = Field(default="#60a5fa", pattern=r"^#[a-fA-F0-9]{6}$")
    lineWidth: float = Field(default=1.5, ge=0.5, le=5)
    lineStyle: Literal["solid", "dashed", "dotted"] = "solid"


class DrawingObject(BaseModel):
    drawing_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    symbol: str = Field(min_length=1, max_length=160)
    market: Market
    tool_type: DrawingTool
    points: list[DrawingPoint] = Field(min_length=1, max_length=3)
    style: DrawingStyle = Field(default_factory=DrawingStyle)
    label: str = Field(default="", max_length=100)
    visible_timeframes: list[Timeframe] = Field(default_factory=list, max_length=7)
    alert_enabled: bool = False

    @model_validator(mode="after")
    def validate_points(self):
        required = {"horizontal_line": 1, "signal_marker": 1, "parallel_channel": 3, "long_position": 3, "short_position": 3}
        if len(self.points) != required.get(self.tool_type, 2):
            raise ValueError("Wrong number of points for the tool")
        if self.tool_type in {"long_position", "short_position"}:
            entry, stop, target = (point.price for point in self.points)
            valid = stop < entry < target if self.tool_type == "long_position" else target < entry < stop
            if not valid:
                raise ValueError("Stop and target must be on opposite sides of the entry")
        return self
