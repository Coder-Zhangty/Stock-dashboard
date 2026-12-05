from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, FiniteFloat, model_validator

from app.schemas.autopilot import Owner
from app.schemas.cloud_workspace import Contract
from app.schemas.market_series import Market
from app.schemas.trading import Broker, Side

EventType = Literal["PRE_MARKET", "RADAR", "RADAR_ENRICH", "RELEASE", "MARK", "FILL", "WEEKLY", "FEEDBACK"]
MemoryType = Literal["IRON_RULE", "WINNING_SETUP", "LOSING_LESSON", "PREFERENCE"]
TagKind = Literal["WINNING_SETUP", "LOSING_LESSON"]
Severity = Literal[1, 2, 3, 4]


class DaemonEvent(Contract):
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    kind: EventType
    market: Market | None = None
    symbol: str | None = Field(default=None, max_length=40)
    owner: Owner | None = None
    occurred_at: int = Field(gt=0)
    data: dict


class Release(Contract):
    event_id: str = Field(min_length=1, max_length=128)
    kind: Literal["EARNINGS", "CPI", "FOMC"]
    market: Literal["CN", "HK", "US"]
    symbol: str | None = Field(default=None, max_length=40)
    title: str = Field(min_length=2, max_length=200)
    source: str = Field(min_length=2, max_length=100)
    occurred_at: AwareDatetime
    actual: FiniteFloat | None = None
    consensus: FiniteFloat | None = None
    previous: FiniteFloat | None = None
    unit: str | None = Field(default=None, max_length=24)

    @model_validator(mode="after")
    def earnings_symbol(self):
        if self.kind == "EARNINGS" and not self.symbol:
            raise ValueError("An earnings release needs an instrument")
        return self


class BrokerFill(Contract):
    user_id: Owner
    broker: Broker
    market: Market
    symbol: str = Field(min_length=1, max_length=40)
    execution_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")
    order_reference: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,100}$")
    timestamp: AwareDatetime
    side: Side
    quantity: FiniteFloat = Field(gt=0, le=1e9)
    price: FiniteFloat = Field(gt=0, le=1e12)
    fee: FiniteFloat | None = Field(default=None, ge=0)
    initial_stop: FiniteFloat | None = Field(default=None, gt=0)
    target: FiniteFloat | None = Field(default=None, gt=0)
    reduce_only: bool = False


class PlaybookRule(Contract):
    title: str = Field(min_length=2, max_length=128)
    content_markdown: str = Field(min_length=3, max_length=2_000)


class PlaybookTag(Contract):
    memory_type: TagKind
    comments: str = Field(default="", max_length=1_500)


class GuardianAction(Contract):
    kind: Literal["ADJUST_STOP_LOSS", "PARTIAL_CLOSE"]
    confirmed: Literal[True]


class BiasAction(Contract):
    kind: Literal["OVERHEAT_HALF", "LARGE_LOSS_COOLDOWN"]
    confirmed: Literal[True]
