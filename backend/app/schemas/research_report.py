from datetime import date
from typing import Literal

from pydantic import Field, FiniteFloat, model_validator

from app.schemas.cloud_workspace import Contract, Slug
from app.schemas.indicator import Param
from app.schemas.knowledge import KnowledgeSummary, QuantSpec
from app.schemas.market_series import Adjustment, Market, Timeframe

BarStatus = Literal["CONFIRMED_CLOSED", "PENDING_CLOSE", "UNVERIFIED"]
Comparison = Literal["ABOVE", "BELOW", "EQUAL"]


class ActiveStudy(Contract):
    instance_id: Slug
    indicator_id: Slug
    params: dict[str, Param] = Field(default_factory=dict, max_length=32)


class FactRequest(Contract):
    symbol: str = Field(min_length=1, max_length=160)
    market: Market
    timeframe: Timeframe
    adjustment: Adjustment | None = None
    indicators: list[ActiveStudy] = Field(default_factory=list, max_length=60)
    visible: tuple[int, int] | None = None
    research_snapshot_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def unique(self):
        if len({study.instance_id for study in self.indicators}) != len(self.indicators):
            raise ValueError("Indicator instance IDs must be unique")
        if self.visible and not 0 <= self.visible[0] <= self.visible[1] <= 9_007_199_254_740_991:
            raise ValueError("Invalid visible range")
        return self


class ReportRequest(FactRequest):
    question: str = Field(min_length=2, max_length=1200)
    model: str | None = Field(default=None, max_length=180)
    locale: Literal["zh-CN", "zh-TW", "en-US", "ja-JP", "es-ES"] = "zh-CN"


class NumericAnchor(Contract):
    id: str
    label: str
    value: FiniteFloat
    timestamp: int
    status: BarStatus
    source: str
    comparison_group: str | None = None
    invalidation_trigger: Literal["CLOSE_BELOW", "CLOSE_ABOVE"] | None = None
    period_end: date | None = None
    currency: str | None = None
    unit: str | None = None
    method: str | None = None


class PriceSummary(Contract):
    open: FiniteFloat
    high: FiniteFloat
    low: FiniteFloat
    close: FiniteFloat
    volume: FiniteFloat | None
    average_volume_20: FiniteFloat | None
    volume_ratio_20: FiniteFloat | None


class PlotFacts(Contract):
    plot_id: str
    title: str
    plot_type: str
    # Key to the authoritative numeric anchor; nulls retain bar alignment.
    reads: list[dict[str, str | bool] | None]
    slope: Literal["RISING", "FLAT", "FALLING", "TURNING_UP", "TURNING_DOWN", "UNAVAILABLE"]
    relation_to_price: Literal["PRICE_ABOVE", "PRICE_BELOW", "PRICE_EQUAL"] | None = None


class IndicatorFacts(ActiveStudy):
    name: str
    status: Literal["READY", "UNAVAILABLE"]
    timestamps: list[int]
    plots: list[PlotFacts]
    issue: str | None = None
    source: str | None = None


class SignalEvent(Contract):
    kind: str
    instance_id: str
    timestamp: int
    status: BarStatus
    anchor_ids: list[str] = Field(default_factory=list)


class PatternFact(Contract):
    card_id: str
    pattern_id: str
    trend_context: str
    status: BarStatus
    anchor_bar_timestamp: int
    invalidation_price: FiniteFloat | None
    anchor_ids: list[str]


class StructuralLevels(Contract):
    vpvr_poc: FiniteFloat | None = None
    vpvr_vah: FiniteFloat | None = None
    vpvr_val: FiniteFloat | None = None
    profile_method: Literal["bar_estimate"] | None = None
    profile_window: tuple[int, int] | None = None
    nearest_resistance: FiniteFloat | None = None
    nearest_support: FiniteFloat | None = None


class DeterministicFactSheet(Contract):
    symbol: str
    market: Literal["CN", "US", "HK", "CRYPTO", "SYNTHETIC"]
    timeframe: Timeframe
    source: str
    adjustment: str
    volume_unit: str
    computed_at: int
    as_of_timestamp: int
    latest_bar_status: BarStatus
    latest_bar_close_at: int | None
    last_confirmed_timestamp: int | None
    price_summary: PriceSummary
    active_indicators: list[IndicatorFacts]
    detected_patterns: list[PatternFact]
    moving_average_alignment: Literal["BULLISH", "BEARISH", "MIXED", "UNAVAILABLE"]
    moving_average_anchor_ids: list[str]
    recent_events: list[SignalEvent]
    structural_levels: StructuralLevels
    anchors: dict[str, NumericAnchor]
    gaps: list[str]


class KnowledgeEvidence(KnowledgeSummary):
    quant_rag_spec: QuantSpec
    provenance: list[str]
    retrieval: list[Literal["metadata", "keyword", "semantic"]]
    rank_score: FiniteFloat


class ComparisonDraft(Contract):
    left: str = Field(max_length=180)
    operator: Comparison
    right: str = Field(max_length=180)


class ClaimDraft(Contract):
    text: str = Field(min_length=4, max_length=550)
    anchor_ids: list[str] = Field(min_length=1, max_length=6)
    card_ids: list[str] = Field(default_factory=list, max_length=5)
    comparisons: list[ComparisonDraft] = Field(default_factory=list, max_length=4)


class InvalidationDraft(ClaimDraft):
    level_id: str | None = None
    trigger: Literal["CLOSE_BELOW", "CLOSE_ABOVE"] | None = None

    @model_validator(mode="after")
    def paired(self):
        if (self.level_id is None) != (self.trigger is None):
            raise ValueError("A price invalidation needs both a threshold reference and a direction")
        return self


class ModelReport(Contract):
    diagnosis: list[ClaimDraft] = Field(min_length=1, max_length=5)
    confluence: list[ClaimDraft] = Field(min_length=1, max_length=5)
    invalidation: list[InvalidationDraft] = Field(min_length=1, max_length=4)


class Freshness(Contract):
    computed_at: int
    as_of_timestamp: int
    latest_bar_status: BarStatus
    last_confirmed_timestamp: int | None
    latest_bar_close_at: int | None
    source: str
    adjustment: str
    gaps: list[str]


class ResearchReport(ModelReport):
    freshness: Freshness
    fact_sheet: DeterministicFactSheet
    knowledge: list[KnowledgeEvidence]
    retrieval: Literal["hybrid", "keyword_metadata", "built_in", "unavailable"]
    mode: Literal["model", "deterministic"]
    model: str | None
    note: str | None
