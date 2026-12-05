from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import AwareDatetime, Field, field_validator, model_validator

from app.schemas.cloud_workspace import Contract

Source = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]
Scope = Annotated[str, Field(pattern=r"^(?:US|CN|HK|CRYPTO)(?::[A-Z0-9][A-Z0-9.-]{0,20})?$")]
Dataset = Literal["segments", "ownership", "pledges", "lockups", "consensus", "ratings", "classifications",
                  "etf_flows", "convertibles", "option_sweeps", "dragon_tiger", "positioning", "sentiment_factors",
                  "social", "financial_extras", "earnings_schedule"]


class Evidence(Contract):
    source: Source
    available_at: AwareDatetime
    url: str = Field(max_length=1000)

    @field_validator("url")
    @classmethod
    def https_url(cls, value):
        url = urlparse(value)
        if url.scheme != "https" or not url.hostname or url.username or url.password or any(x.isspace() for x in value):
            raise ValueError("Evidence requires an HTTPS source URL")
        return value


class Record(Evidence):
    dataset: Dataset
    scope: Scope
    record_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")
    name: str = Field(min_length=1, max_length=160)
    period: date | None = None
    event_date: date | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    numbers: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")], Decimal] = Field(default_factory=dict, max_length=32)
    labels: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")], Annotated[str, Field(max_length=180)]] = Field(default_factory=dict, max_length=12)

    @model_validator(mode="after")
    def validate_record(self):
        for key, value in self.numbers.items():
            if not value.is_finite() or abs(value) > Decimal("1e30"):
                raise ValueError("Invalid observed number")
            if key in {"prob_positive", "prob_neutral", "prob_negative", "float_fraction", "ownership_fraction", "risk_fraction"} and not 0 <= value <= 1:
                raise ValueError(f"{key} must be a fraction")
        if self.dataset == "sentiment_factors" and (self.period is None or set(self.numbers) != {"value"}):
            raise ValueError("Factors require one raw value and an observation date")
        if self.dataset == "earnings_schedule" and (self.event_date is None or self.labels.get("status") not in
                {"confirmed", "rescheduled", "cancelled"}):
            raise ValueError("An earnings schedule requires an event date and confirmed status")
        if self.dataset == "social":
            probabilities = {"prob_positive", "prob_neutral", "prob_negative"}
            if probabilities - self.numbers.keys() or abs(sum(self.numbers[key] for key in probabilities) - 1) > Decimal("0.001"):
                raise ValueError("Class probabilities must sum to one")
            if self.numbers.get("weight", Decimal(1)) not in (0,) and not 0 < self.numbers.get("weight", Decimal(1)) <= 10:
                raise ValueError("Invalid influence weight")
        return self


class Edge(Evidence):
    source_symbol: Scope
    target_symbol: Scope
    relation: Literal["SUPPLIER", "CUSTOMER", "COMPETITOR", "SUBSTITUTE"]
    segment: str = Field(min_length=1, max_length=128)
    evidence: str = Field(min_length=12, max_length=1400)
    dependency: Decimal | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def no_self_edge(self):
        if self.source_symbol == self.target_symbol or ":" not in self.source_symbol or ":" not in self.target_symbol:
            raise ValueError("Distinct instrument identifiers are required")
        return self


class Report(Evidence):
    symbol: Scope
    document_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")
    firm: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=30, max_length=100_000)


class EDBPoint(Evidence):
    indicator_code: str = Field(pattern=r"^[A-Z0-9._-]{1,64}$")
    obs_date: date
    revision: str = Field(min_length=1, max_length=80)
    value: Decimal = Field(ge=Decimal("-1e30"), le=Decimal("1e30"))
    yoy_pct: Decimal | None = Field(default=None, ge=Decimal("-1e10"), le=Decimal("1e10"))
    mom_pct: Decimal | None = Field(default=None, ge=Decimal("-1e10"), le=Decimal("1e10"))

    @model_validator(mode="after")
    def point_in_time(self):
        if self.available_at.date() < self.obs_date:
            raise ValueError("Observation cannot be available before its date")
        return self
