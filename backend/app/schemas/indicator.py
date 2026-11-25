from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.schemas.market_series import Adjustment, Market, Timeframe

Param = str | int | float | bool
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]


class IndicatorInput(BaseModel):
    id: str
    label: str
    label_en: str
    type: Literal["int", "float", "bool", "select", "source"]
    default: Param
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: list[str] | None = None


class PlotSpec(BaseModel):
    id: str
    title: str
    type: Literal["line", "histogram", "area", "band", "marker"]
    pane: str = Field(pattern=r"^(main|sub_[a-zA-Z0-9_]+)$")
    color: Color
    negative_color: Color | None = None
    graduated: bool = False
    lineWidth: float = Field(default=1.5, ge=0.5, le=4)
    lineStyle: Literal["solid", "dotted", "dashed"] = "solid"
    position: Literal["aboveBar", "belowBar"] | None = None
    shape: Literal["arrowUp", "arrowDown", "circle", "square"] | None = None
    text: str | None = None


class IndicatorManifest(BaseModel):
    indicator_id: str
    name: str
    name_en: str
    overlay: bool
    inputs: list[IndicatorInput]
    plots: list[PlotSpec]
    execution: Literal["worker", "server"] = "worker"
    needs_volume: bool = False

    @model_validator(mode="after")
    def validate_definition(self):
        if len({field.id for field in self.inputs}) != len(self.inputs) or len({plot.id for plot in self.plots}) != len(self.plots):
            raise ValueError("Indicator input and plot IDs must be unique")
        if any(plot.pane == "main" and not self.overlay or plot.type == "marker" and plot.pane != "main" for plot in self.plots):
            raise ValueError("Price markers belong on the main chart, and non-overlay plots require a sub-pane")
        return self


class BandValue(BaseModel):
    upper: FiniteFloat
    lower: FiniteFloat

    @model_validator(mode="after")
    def validate_band(self):
        if self.upper < self.lower:
            raise ValueError("Upper band must be at or above the lower band")
        return self


class PlotPayload(PlotSpec):
    data: list[FiniteFloat | bool | BandValue | None]
    colors: list[Color | None] | None = None

    @model_validator(mode="after")
    def validate_data(self):
        expected = BandValue if self.type == "band" else bool if self.type == "marker" else float
        if any(item is not None and type(item) is not expected for item in self.data):
            raise ValueError("Plot values do not match the plot type")
        if self.colors is not None and len(self.colors) != len(self.data):
            raise ValueError("Point colors must align with plot data")
        return self


class IndicatorPayload(BaseModel):
    indicator_id: str
    name: str
    overlay: bool
    inputs: list[IndicatorInput]
    timestamps: list[int]
    plots: list[PlotPayload]

    @model_validator(mode="after")
    def validate_alignment(self):
        if any(a >= b for a, b in zip(self.timestamps, self.timestamps[1:])):
            raise ValueError("Timestamps must be strictly increasing")
        if any(len(plot.data) != len(self.timestamps) for plot in self.plots):
            raise ValueError("Plot lengths must match the timestamps")
        return self


class IndicatorCalculation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    indicator_id: str = Field(max_length=40)
    symbol: str = Field(min_length=1, max_length=160)
    market: Market
    timeframe: Timeframe
    adjustment: Adjustment | None = None
    count: int = Field(default=390, ge=1, le=500)
    params: dict[str, Param] = Field(default_factory=dict, max_length=12)
