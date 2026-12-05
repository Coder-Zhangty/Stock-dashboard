from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.schemas.drawings import DrawingObject, DrawingPoint, DrawingStyle, DrawingTool
from app.schemas.indicator import Color, Param, PlotPayload
from app.schemas.indicator_studio import GeneratedSummary
from app.schemas.market_series import Market, OHLCVBar, Timeframe

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
Params = Annotated[dict[Identifier, Param], Field(max_length=12)]
Colors = Annotated[dict[Identifier, Color], Field(max_length=32)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CanvasView(Contract):
    symbol: str = Field(min_length=1, max_length=160)
    market: Market
    timeframe: Timeframe


class MountedIndicator(Contract):
    instance_id: Identifier
    indicator_id: Identifier
    params: Params = Field(default_factory=dict)
    colors: Colors = Field(default_factory=dict)
    timestamps: list[int] = Field(default_factory=list, max_length=10)
    plots: list[PlotPayload] = Field(default_factory=list, max_length=32)
    status: Literal["ready", "pending", "unavailable"]

    @model_validator(mode="after")
    def alignment(self):
        if any(left >= right for left, right in zip(self.timestamps, self.timestamps[1:])):
            raise ValueError("Indicator times must increase")
        if any(len(plot.data) != len(self.timestamps) for plot in self.plots):
            raise ValueError("Indicator output is not aligned")
        return self


class SwingPoint(Contract):
    timestamp: int = Field(ge=0)
    confirmed_at: int = Field(ge=0)
    price: FiniteFloat
    kind: Literal["high", "low"]


class IndicatorSummary(Contract):
    instance_id: Identifier
    events: list[Identifier] = Field(max_length=32)
    directions: dict[Identifier, Literal["rising", "falling", "flat", "turning_up", "turning_down", "unavailable"]] = Field(max_length=32)


class SemanticChart(Contract):
    swings: list[SwingPoint] = Field(max_length=16)
    indicators: list[IndicatorSummary] = Field(max_length=60)


class CanvasContext(CanvasView):
    pane: int = Field(ge=0, le=7)
    source: str = Field(min_length=1, max_length=120)
    adjustment: Literal["forward", "unadjusted", "provider", "synthetic"]
    volume_unit: Literal["shares", "base_asset", "provider", "none"]
    visible: tuple[int, int]
    bars: list[OHLCVBar] = Field(min_length=1, max_length=120)
    indicators: list[MountedIndicator] = Field(max_length=60)
    drawings: list[DrawingObject] = Field(max_length=100)
    drawings_truncated: bool = False
    semantic: SemanticChart | None = None

    @model_validator(mode="after")
    def alignment(self):
        if self.visible[0] < 0 or self.visible[0] > self.visible[1]:
            raise ValueError("Invalid visible window")
        if any(left.timestamp >= right.timestamp for left, right in zip(self.bars, self.bars[1:])):
            raise ValueError("Chart bar times must strictly increase")
        if len({item.instance_id for item in self.indicators}) != len(self.indicators):
            raise ValueError("Indicator instances must be unique")
        timestamps = {bar.timestamp for bar in self.bars}
        if any(not timestamps.issuperset(item.timestamps) for item in self.indicators):
            raise ValueError("Indicator evidence must align with the supplied chart bars")
        if any(point is not None and not point.start <= point.end <= stamp
               for item in self.indicators for plot in item.plots if plot.type in {"segments", "zones"}
               for stamp, point in zip(item.timestamps, plot.data)):
            raise ValueError("Chart structures cannot extend past their confirmation")
        if any(item.symbol != self.symbol or item.market != self.market for item in self.drawings):
            raise ValueError("Drawings must belong to the chart")
        if self.semantic and (any(not self.visible[0] <= point.timestamp < point.confirmed_at <= min(self.visible[1], self.bars[-1].timestamp)
                                  for point in self.semantic.swings)
                              or not {item.instance_id for item in self.indicators}.issuperset(
                                  item.instance_id for item in self.semantic.indicators)):
            raise ValueError("Semantic evidence is outside the chart snapshot")
        return self


class AgentTurn(Contract):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1800)


class CanvasAgentRequest(Contract):
    profile_backup: bool = False
    chart: CanvasContext
    prompt: str = Field(min_length=1, max_length=1800)
    model: str | None = Field(default=None, max_length=100)
    locale: str = Field(default="zh-CN", max_length=12)
    diagnose_only: bool = False
    report_style: Literal["standard", "brief", "structured"] = "standard"
    debate_depth: Literal[0, 1, 2] = 0
    device_preferences: bool = False
    inject_personal_playbook: bool = True
    history: list[AgentTurn] = Field(default_factory=list, max_length=8)


class DeviceAnalysis(Contract):
    request: CanvasAgentRequest
    content: str = Field(default="", max_length=18_000)
    tool_calls: list[dict] = Field(default_factory=list, max_length=16)


class ToggleIndicator(Contract):
    action: Literal["add", "remove"]
    indicator_id: Identifier
    instance_id: Identifier | None = None
    params: Params = Field(default_factory=dict)
    colors: Colors = Field(default_factory=dict)


class UpdateIndicator(Contract):
    instance_id: Identifier
    new_params: Params = Field(default_factory=dict)
    colors: Colors = Field(default_factory=dict)


class ShapePoint(DrawingPoint):
    snap: Literal["exact", "high", "low"] = "exact"


class Shape(Contract):
    tool_type: DrawingTool
    points: list[ShapePoint] = Field(min_length=1, max_length=3)
    label: str = Field(default="", max_length=100)
    style: DrawingStyle = Field(default_factory=DrawingStyle)


class DrawShapes(Contract):
    shapes: list[Shape] = Field(min_length=1, max_length=10)


class CompileIndicator(Contract):
    natural_language_spec: str = Field(min_length=5, max_length=1800)


class SetIndicator(Contract):
    action_type: Literal["ADD_INDICATOR", "UPDATE_INDICATOR"]
    instance_id: Identifier
    indicator_id: Identifier
    params: Params
    colors: Colors
    title: str
    script: GeneratedSummary | None = None


class RemoveIndicator(Contract):
    action_type: Literal["REMOVE_INDICATOR"] = "REMOVE_INDICATOR"
    instance_id: Identifier
    indicator_id: Identifier
    title: str


class DrawShape(Contract):
    action_type: Literal["DRAW_SHAPE"] = "DRAW_SHAPE"
    drawing: DrawingObject


class SwitchView(Contract):
    action_type: Literal["SWITCH_VIEW"] = "SWITCH_VIEW"
    view: CanvasView


CanvasAction = Annotated[SetIndicator | RemoveIndicator | DrawShape | SwitchView, Field(discriminator="action_type")]


class ChartEvidence(Contract):
    data_cutoff: int
    last_confirmed_open: int | None
    last_confirmed_close: int | None
    latest_is_confirmed: bool
    gaps: list[str]


class AgentChartResponse(Contract):
    route_notice: str | None = None
    auto_apply_drawings: bool | None = None
    message_id: Identifier
    analysis_markdown: str
    evidence: ChartEvidence
    transaction_id: Identifier | None = None
    undoable: bool = False
    canvas_actions: list[CanvasAction] = Field(default_factory=list, max_length=20)
    offline: bool = False


class TransactionState(Contract):
    active: bool
