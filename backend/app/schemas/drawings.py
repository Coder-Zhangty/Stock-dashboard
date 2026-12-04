from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from app.schemas.market_series import Market, Timeframe

DrawingMarket = Market | Literal["FUTU"]

DrawingTool = Literal["horizontal_line", "trend_line", "rectangle", "ray", "parallel_channel",
                      "fib_retracement", "long_position", "short_position", "signal_marker", "vertical_line",
                      "horizontal_ray", "cross_line", "text_label", "chart_note", "price_label", "arrow_up",
                      "arrow_down", "chart_icon", "arrow_line", "extended_line", "info_line", "trend_angle",
                      "circle", "ellipse", "triangle", "polyline", "brush", "highlighter", "fib_extension",
                      "fib_channel", "fib_time_zone", "fib_speed_fan", "pitchfork", "disjoint_channel",
                      "flat_channel", "rectangle_range", "price_range", "date_range", "date_price_range",
                      "forecast", "elliott_impulse", "elliott_correction", "xabcd", "abcd", "head_shoulders",
                      "gann_box", "gann_fan", "regression_trend", "anchored_vwap"]

_ONE_POINT = {"horizontal_line", "signal_marker", "vertical_line", "horizontal_ray", "cross_line", "text_label",
              "chart_note", "price_label", "arrow_up", "arrow_down", "chart_icon", "anchored_vwap"}
_THREE_POINTS = {"parallel_channel", "long_position", "short_position", "triangle", "polyline", "fib_extension",
                 "fib_channel", "pitchfork", "disjoint_channel", "flat_channel"}
_POINT_COUNT = {"elliott_impulse": 6, "elliott_correction": 4, "xabcd": 5, "abcd": 4, "head_shoulders": 5}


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
    market: DrawingMarket
    tool_type: DrawingTool
    points: list[DrawingPoint] = Field(min_length=1, max_length=96)
    style: DrawingStyle = Field(default_factory=DrawingStyle)
    label: str = Field(default="", max_length=100)
    visible_timeframes: list[Timeframe] = Field(default_factory=list, max_length=96)
    alert_enabled: bool = False

    @model_validator(mode="after")
    def validate_points(self):
        required = 1 if self.tool_type in _ONE_POINT else 3 if self.tool_type in _THREE_POINTS else _POINT_COUNT.get(self.tool_type, 2)
        if self.tool_type in {"brush", "highlighter"}:
            if len(self.points) < 2:
                raise ValueError("Freehand drawing requires at least two points")
        elif len(self.points) != required:
            raise ValueError("Wrong number of points for the tool")
        if self.tool_type in {"long_position", "short_position"}:
            entry, stop, target = (point.price for point in self.points)
            valid = stop < entry < target if self.tool_type == "long_position" else target < entry < stop
            if not valid:
                raise ValueError("Stop and target must be on opposite sides of the entry")
        return self
