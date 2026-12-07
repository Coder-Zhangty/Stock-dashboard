from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.cloud_workspace import Contract
from app.schemas.research_center import Target

Currency = Literal["CNY", "USD", "HKD"]
Action = Literal["opening", "buy", "sell", "deposit", "withdraw", "dividend", "split", "fee"]
Number = Annotated[Decimal, Field(max_digits=23, decimal_places=8, gt=0)]
Fee = Annotated[Decimal, Field(max_digits=23, decimal_places=8, ge=0)]
CostMethod = Literal["fifo", "average"]


class PortfolioInput(Contract):
    name: str = Field(min_length=1, max_length=80)
    cost_method: CostMethod = "fifo"


class Entry(Contract):
    trade_date: date
    action: Action
    currency: Currency
    instrument: Target | None = None
    quantity: Number | None = None
    price: Number | None = None
    amount: Number | None = None
    ratio: Number | None = None
    fee: Fee = Decimal(0)
    external_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def shapes(self):
        columns = {key for key in ("instrument", "quantity", "price", "amount", "ratio") if getattr(self, key) is not None}
        expected = ({"instrument", "quantity", "price"} if self.action in {"opening", "buy", "sell"}
                    else {"instrument", "ratio"} if self.action == "split" else {"instrument", "amount"} if self.action == "dividend"
                    else {"amount"})
        if columns != expected or self.fee and self.action not in {"buy", "sell"}:
            raise ValueError("entry_fields_do_not_match_action")
        if self.instrument and {"CN": "CNY", "HK": "HKD", "US": "USD"}[self.instrument.market] != self.currency:
            raise ValueError("instrument_currency_mismatch")
        return self


class ManualEntry(Contract):
    revision: int = Field(ge=0)
    entry_id: UUID
    entry: Entry


class LedgerCorrection(Contract):
    revision: int = Field(ge=0)
    correction_id: UUID
    reason: str = Field(min_length=1, max_length=240)
    replacement: Entry | None = None


class ImportInput(Contract):
    csv_text: str = Field(min_length=1, max_length=180_000)


class ImportCommit(Contract):
    plan_id: UUID
    rows: list[int] = Field(min_length=1, max_length=500)
