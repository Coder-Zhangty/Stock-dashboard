from typing import Literal

from pydantic import Field, FiniteFloat, model_validator

from app.schemas.cloud_workspace import Contract

CardType = Literal["INDICATOR", "PATTERN"]
CardId = str
ScenarioId = Literal["bullish_success", "false_breakout_trap"]


class AnimationBar(Contract):
    t: int = Field(ge=0)
    o: FiniteFloat
    h: FiniteFloat
    l: FiniteFloat
    c: FiniteFloat
    v: FiniteFloat = Field(ge=0)
    rsi: FiniteFloat | None = Field(default=None, ge=0, le=100)
    studies: dict[str, FiniteFloat | None] = Field(default_factory=dict, max_length=5)

    @model_validator(mode="after")
    def ohlc(self):
        if self.l > min(self.o, self.c) or self.h < max(self.o, self.c):
            raise ValueError("Candle body must lie inside its high-low range")
        return self


class Annotation(Contract):
    bar_index: int = Field(ge=0)
    type: Literal["callout", "warning"]
    text: str = Field(min_length=1, max_length=300)


class KeyLevel(Contract):
    type: Literal["entry", "stop_loss"]
    price: FiniteFloat
    label: str = Field(min_length=1, max_length=90)
    bar_index: int | None = Field(default=None, ge=0)


class Scenario(Contract):
    title: str = Field(min_length=1, max_length=96)
    step_interval_ms: int = Field(default=600, ge=100, le=5_000)
    bars: list[AnimationBar] = Field(min_length=2, max_length=60)
    annotations: list[Annotation] = Field(max_length=24)
    key_levels: list[KeyLevel] = Field(max_length=8)

    @model_validator(mode="after")
    def align(self):
        if any(a.t >= b.t for a, b in zip(self.bars, self.bars[1:])):
            raise ValueError("Animation times must increase")
        if any(item.bar_index is not None and item.bar_index >= len(self.bars)
               for item in [*self.annotations, *self.key_levels]):
            raise ValueError("Animation marker is outside the scenario")
        return self


class AnimationMicroScript(Contract):
    default_scenario: ScenarioId = "bullish_success"
    scenarios: dict[ScenarioId, Scenario]

    @model_validator(mode="after")
    def both_examples(self):
        if set(self.scenarios) != {"bullish_success", "false_breakout_trap"}:
            raise ValueError("A success and a counterexample scenario are required")
        return self


class IntuitiveGuide(Contract):
    analogy: str = Field(min_length=8, max_length=800)
    why_it_works: str = Field(min_length=8, max_length=1400)
    animation_script: AnimationMicroScript


class EntryAndStop(Contract):
    entry_trigger: str = Field(min_length=4, max_length=600)
    invalidation_stop: str = Field(min_length=4, max_length=600)


class QuantSpec(Contract):
    formula: str | None = Field(default=None, min_length=4, max_length=1300)
    geometric_rules: str | None = Field(default=None, min_length=4, max_length=1300)
    synergy_indicators: list[str] = Field(min_length=1, max_length=12)
    entry_and_stop: EntryAndStop
    pitfalls: list[str] = Field(default_factory=list, max_length=12)


class KnowledgeSummary(Contract):
    card_id: CardId = Field(pattern=r"^[a-z0-9_]{1,64}$")
    card_type: CardType
    name_zh: str = Field(min_length=1, max_length=128)
    name_en: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=64)
    subcategory: str = Field(min_length=1, max_length=64)
    difficulty: Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"] = "BEGINNER"
    tags: list[str] = Field(default_factory=list, max_length=40)
    indicator_ids: list[str] = Field(default_factory=list, max_length=24)
    pattern_id: str | None = Field(default=None, max_length=64)
    trend_context: str | None = Field(default=None, max_length=64)


class KnowledgeCard(KnowledgeSummary):
    intuitive_guide: IntuitiveGuide
    quant_rag_spec: QuantSpec
    provenance: list[str] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def reference_integrity(self):
        if self.card_type == "INDICATOR" and (not self.indicator_ids or not self.quant_rag_spec.formula or self.pattern_id):
            raise ValueError("An indicator card needs an engine ID and calculation definition")
        if self.card_type == "PATTERN" and (not self.pattern_id or not self.quant_rag_spec.geometric_rules):
            raise ValueError("A pattern card needs a family ID and geometric definition")
        return self


class CatalogPage(Contract):
    source: Literal["postgresql", "built_in"]
    total: int
    counts: dict[CardType, int]
    items: list[KnowledgeSummary]
