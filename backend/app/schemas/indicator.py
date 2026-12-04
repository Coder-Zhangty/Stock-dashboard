from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.schemas.market_series import Adjustment, Market, OHLCVBar, Timeframe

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
    type: Literal["line", "histogram", "area", "band", "marker", "segments", "zones"]
    pane: str = Field(pattern=r"^(main|sub_[a-zA-Z0-9_]+)$")
    color: Color
    negative_color: Color | None = None
    graduated: bool = False
    lineWidth: float = Field(default=1.5, ge=0.5, le=4)
    lineStyle: Literal["solid", "dotted", "dashed"] = "solid"
    position: Literal["aboveBar", "belowBar"] | None = None
    shape: Literal["arrowUp", "arrowDown", "circle", "square"] | None = None
    text: str | None = None
    separate_scale: bool | None = None


class IndicatorManifest(BaseModel):
    indicator_id: str
    name: str
    name_en: str
    overlay: bool
    inputs: list[IndicatorInput]
    plots: list[PlotSpec]
    execution: Literal["worker", "server"] = "worker"
    needs_volume: bool = False
    short_name: str = ""
    aliases: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    category: Literal["Technicals", "Financials", "My Scripts", "Macro & EDB", "Sentiment"] = "Technicals"
    subcategory: str = "Trend"
    provider: str = "Workspace"
    description: str = ""
    description_en: str = ""
    has_signals: bool = False
    markets: list[Market] | None = None
    timeframes: list[Timeframe] | None = None

    @model_validator(mode="after")
    def validate_definition(self):
        if len({field.id for field in self.inputs}) != len(self.inputs) or len({plot.id for plot in self.plots}) != len(self.plots):
            raise ValueError("Indicator input and plot IDs must be unique")
        if any(plot.pane == "main" and not self.overlay or plot.type == "marker" and plot.pane != "main" for plot in self.plots):
            raise ValueError("Price markers belong on the main chart, and non-overlay plots require a sub-pane")
        return self


class IndicatorCatalogItem(IndicatorManifest):
    name_zh: str
    inputs_schema: list[IndicatorInput]


class BandValue(BaseModel):
    upper: FiniteFloat
    lower: FiniteFloat

    @model_validator(mode="after")
    def validate_band(self):
        if self.upper < self.lower:
            raise ValueError("Upper band must be at or above the lower band")
        return self


class StructureValue(BaseModel):
    start: int
    first: FiniteFloat
    second: FiniteFloat
    # The endpoint is historical; this event is only emitted on its confirmation bar.
    end: int


class PlotPayload(PlotSpec):
    data: list[FiniteFloat | bool | BandValue | StructureValue | None]
    colors: list[Color | None] | None = None

    @model_validator(mode="after")
    def validate_data(self):
        expected = {"band": BandValue, "marker": bool, "segments": StructureValue, "zones": StructureValue}.get(self.type, float)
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
    source: str | None = None

    @model_validator(mode="after")
    def validate_alignment(self):
        if any(a >= b for a, b in zip(self.timestamps, self.timestamps[1:])):
            raise ValueError("Timestamps must be strictly increasing")
        if any(len(plot.data) != len(self.timestamps) for plot in self.plots):
            raise ValueError("Plot lengths must match the timestamps")
        for plot in self.plots:
            if plot.type in {"segments", "zones"} and any(
                point is not None and not point.start <= point.end <= stamp
                for stamp, point in zip(self.timestamps, plot.data)
            ):
                raise ValueError("Structure geometry cannot extend past its confirmation")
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


class InlineStudy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,90}$")
    indicator_id: str = Field(max_length=40)
    params: dict[str, Param] = Field(default_factory=dict, max_length=12)


class InlineIndicatorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    market: Market
    symbol: str = Field(min_length=1, max_length=160)
    timeframe: Timeframe
    volume_unit: Literal["shares", "base_asset", "provider", "none"]
    bars: list[OHLCVBar] = Field(min_length=1, max_length=500)
    studies: list[InlineStudy] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def validate_input(self):
        if any(a.timestamp >= b.timestamp for a, b in zip(self.bars, self.bars[1:])):
            raise ValueError("Timestamps must strictly increase")
        if len({study.instance_id for study in self.studies}) != len(self.studies):
            raise ValueError("Instances must have unique IDs in a request")
        return self


class InlineIndicatorResult(BaseModel):
    instance_id: str
    payload: IndicatorPayload | None = None
    error: str | None = None


class PopularityRequest(BaseModel):
    indicator_id: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
