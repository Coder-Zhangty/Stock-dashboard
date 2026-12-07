from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, HttpUrl, StringConstraints, field_validator, model_serializer, model_validator

from app.schemas.cloud_workspace import Contract
from app.schemas.research_center import Target

Stage = Literal["profile", "financials", "estimates", "valuation", "risk", "report"]
Status = Literal["queued", "running", "cancel_requested", "cancelled", "complete", "incomplete", "failed"]
STAGES = ("profile", "financials", "estimates", "valuation", "risk", "report")
ArchiveKind = Literal["company", "debate", "event_study", "backtest", "note", "criterion"]
ArchiveTag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32,
                                              pattern=r"^[^\x00-\x1f\x7f,]+$")]


class ArchiveQuery(Contract):
    instrument: Target | None = None
    kind: ArchiveKind | None = None
    status: Status | Literal["pending", "met", "broken", "dropped", "saved"] | None = None
    start: date | None = None
    end: date | None = None
    tag: ArchiveTag | None = None
    cursor: str | None = Field(default=None, max_length=1000)
    limit: int = Field(default=20, ge=1, le=50)


class ArchiveTags(Contract):
    kind: ArchiveKind
    record_id: UUID
    tags: list[ArchiveTag] = Field(max_length=12)


class RunRequest(Contract):
    instrument: Target
    as_of: AwareDatetime | None = None
    snapshot_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    include_model_analysis: bool = False
    include_debate: bool = False
    locale: Literal["zh", "en"] = "zh"
    baseline_run_id: UUID | None = None


class EventStudyRequest(Contract):
    instrument: Target
    start: date | None = None
    event_type: Literal["earnings", "repurchase", "unlock"] = "earnings"


class BacktestSpec(Contract):
    instrument: Target
    start: date
    end: date
    strategy: Literal["buy_hold", "ma_cross", "rsi_reversion", "rsrs"]
    capital: Decimal = Field(default=Decimal(100_000), gt=0, max_digits=16, decimal_places=2)
    fee_bps: Decimal = Field(default=Decimal("2.5"), ge=0, le=500)
    slippage_bps: Decimal = Field(default=Decimal(5), ge=0, le=500)
    fast: int = Field(default=20, ge=2, le=80)
    slow: int = Field(default=60, ge=3, le=240)


class BacktestRunRequest(Contract):
    spec: BacktestSpec
    plan_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ResearchModelRoute(Contract):
    profileId: UUID
    revision: int
    protocol: str
    model: str


class BacktestDraftRequest(Contract):
    instrument: Target
    instructions: str = Field(min_length=10, max_length=1200)
    route: ResearchModelRoute
    confirm_external: Literal[True]


class BacktestDraft(Contract):
    start: date | None
    end: date | None
    strategy: Literal["buy_hold", "ma_cross", "rsi_reversion", "rsrs"] | None
    capital: Decimal | None = None
    fee_bps: Decimal | None = None
    slippage_bps: Decimal | None = None
    fast: int | None = None
    slow: int | None = None
    unsupported: list[Literal["instrument_or_pool", "short_or_leverage", "non_daily", "market_rules",
                              "strategy_or_parameters", "benchmark", "price_basis", "other"]] = Field(max_length=8)


QuietTime = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class CriterionInput(Contract):
    instrument: Target
    kind: Literal["decision_point", "falsifier", "task"]
    title: str = Field(min_length=1, max_length=120)
    statement: str = Field(min_length=1, max_length=1500)
    due_on: date
    timezone: Literal["Asia/Shanghai", "Asia/Hong_Kong", "America/New_York", "UTC"]
    origin_run_id: UUID | None = None
    notify_push: bool = False
    quiet_start: QuietTime = "22:00"
    quiet_end: QuietTime = "08:00"


class CriterionUpdate(Contract):
    revision: int = Field(ge=1)
    due_on: date
    timezone: Literal["Asia/Shanghai", "Asia/Hong_Kong", "America/New_York", "UTC"]
    notify_push: bool | None = None
    quiet_start: QuietTime | None = None
    quiet_end: QuietTime | None = None

    @model_validator(mode="after")
    def quiet_window(self):
        if (self.quiet_start is None) != (self.quiet_end is None):
            raise ValueError("Supply both quiet hours together")
        return self


class CriterionReview(Contract):
    revision: int = Field(ge=1)
    outcome: Literal["met", "broken", "dropped", "pending"]
    note: str = Field(default="", max_length=1500)


class Gap(Contract):
    stage: Stage
    code: str
    metric_id: str | None = None


class Evidence(Contract):
    evidence_id: str
    metric_id: str
    value: Decimal
    unit: str
    currency: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    valuation_date: date | None = None
    published_at: AwareDatetime | None = None
    published_date: date | None = None
    available_at: AwareDatetime
    observed_at: AwareDatetime
    standard: str | None = None
    revision: str | None = None
    source_id: str
    source_ref: str | None = None
    record_url: HttpUrl | None = None
    record_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("record_url")
    @classmethod
    def https_record(cls, value):
        if value and (value.scheme != "https" or value.username or value.password):
            raise ValueError("Evidence links must use HTTPS without credentials")
        return value

    @model_serializer(mode="wrap")
    def preserve_legacy_digest(self, serialize):
        data = serialize(self)
        for key in ("record_url", "record_sha256"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class Calculation(Contract):
    calculation_id: str
    formula: str
    metric_id: str
    input_ids: list[str]
    value: Decimal
    unit: str
    currency: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    valuation_date: date | None = None


class ResearchSnapshot(Contract):
    instrument: Target
    name: str
    currency: str
    as_of: AwareDatetime
    policy_revision: str
    sources: list[str]
    evidence: list[Evidence]
    calculations: list[Calculation]
    gaps: list[Gap]


class StageResult(Contract):
    stage: Stage
    status: Literal["complete", "incomplete"]
    references: list[str]
    gaps: list[Gap]


class RunView(Contract):
    run_id: UUID
    instrument: Target
    as_of: AwareDatetime
    status: Status
    last_seq: int
    created_at: AwareDatetime
    finished_at: AwareDatetime | None
    evidence_snapshot_id: UUID | None
    report_available: bool
    parent_run_id: UUID | None = None
    archive_removed_reason: str | None = None
    archive_removal_pending: bool = False
    stages: list[StageResult] = Field(default_factory=list)
