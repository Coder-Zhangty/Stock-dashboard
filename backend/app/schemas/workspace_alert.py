from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.schemas.indicator import Param
from app.schemas.indicator_studio import ChartContext


class PriceRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["price"]
    operator: Literal["cross_up", "cross_down", "enter_channel", "leave_channel"]
    level: FiniteFloat
    upper: FiniteFloat | None = None

    @model_validator(mode="after")
    def channel_bounds(self):
        if self.operator in {"enter_channel", "leave_channel"} and (self.upper is None or self.upper <= self.level):
            raise ValueError("The upper channel bound must exceed the lower bound")
        return self


class DrawingRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["drawing"]
    operator: Literal["cross_up", "cross_down", "touch"]
    drawing_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")


class IndicatorRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["indicator"]
    indicator_id: str = Field(pattern=r"^[a-zA-Z0-9_]{1,40}$")
    signal: str = Field(pattern=r"^[a-zA-Z0-9_]{1,40}$")
    params: dict[str, Param] = Field(default_factory=dict, max_length=12)


Condition = Annotated[PriceRule | DrawingRule | IndicatorRule, Field(discriminator="kind")]


class AlertCreate(ChartContext):
    name: str = Field(min_length=1, max_length=100)
    condition: Condition
    message: str = Field(default="", max_length=500)
    webhook_url: str | None = Field(default=None, min_length=1, max_length=1800)
    use_account_webhook: bool = False


class AlertRecord(ChartContext):
    id: str
    name: str
    condition: Condition
    message: str
    enabled: bool
    webhook_host: str | None
    last_error: str | None
    last_triggered_at: int | None


class AlertCreated(AlertRecord):
    webhook_secret: str | None = None


class AlertToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class AlertEvent(BaseModel):
    id: str
    alert_id: str
    timestamp: int
    symbol: str
    timeframe: str
    condition_name: str
    message: str
    price: FiniteFloat
    status: Literal["local", "pending", "sending", "delivered", "failed", "cancelled"]
    attempts: int
    error: str | None
