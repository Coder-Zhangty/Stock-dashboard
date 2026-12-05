from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from app.schemas.market_series import Market

Broker = Literal["PAPER", "IBKR", "FUTU", "CCXT", "TIGER", "QMT", "PTRADE"]
Side = Literal["BUY", "SELL"]
OrderType = Literal["LIMIT", "MARKET", "STOP"]
OrderStatus = Literal["OPEN", "PARTIAL", "FILLED", "CANCELLED", "REJECTED", "NEEDS_CONFIRMATION", "CANCEL_PENDING", "SENDING", "UNKNOWN"]


class Asset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    market: Market
    symbol: str = Field(min_length=1, max_length=40)


class Position(Asset):
    quantity: FiniteFloat
    average_price: FiniteFloat
    mark: FiniteFloat | None = None
    unrealized_pnl: FiniteFloat | None = None
    pnl_pct: FiniteFloat | None = None
    currency: str


class AccountBalance(BaseModel):
    currency: str
    equity: FiniteFloat
    cash: FiniteFloat
    buying_power: FiniteFloat
    margin_used: FiniteFloat | None = None


class AccountSnapshot(BaseModel):
    broker: Broker
    balances: list[AccountBalance]
    positions: list[Position]


class ChartOrder(Asset):
    broker: Broker
    order_id: str
    client_id: str
    side: Side
    order_type: OrderType
    quantity: FiniteFloat = Field(gt=0)
    filled_qty: FiniteFloat = Field(default=0, ge=0)
    entry_price: FiniteFloat | None = Field(default=None, gt=0)
    reference_price: FiniteFloat | None = Field(default=None, gt=0)
    stop_loss_price: FiniteFloat | None = None
    take_profit_price: FiniteFloat | None = None
    reduce_only: bool = False
    status: OrderStatus
    revision: int = 0
    created_at: int
    filled_price: FiniteFloat | None = None
    filled_at: int | None = None
    bracket: Literal["SL", "TP"] | None = None
    parent_id: str | None = None
    provider_order_id: str | None = None
    confirmation: str | None = None
    venue_notice: str | None = None
    read_only: bool = False
    risk_sizing: "RiskCheck | None" = None


class RiskRequest(Asset):
    broker: Broker = "PAPER"
    side: Side
    entry_price: FiniteFloat = Field(gt=0)
    stop_loss_price: FiniteFloat = Field(gt=0)
    take_profit_price: FiniteFloat | None = Field(default=None, gt=0)
    risk_per_trade_pct: FiniteFloat = Field(default=.01, gt=0, le=.05)
    lot_size: FiniteFloat | None = Field(default=None, gt=0, le=100_000)
    correlation_threshold: FiniteFloat = Field(default=.75, ge=.5, le=.95)

    @model_validator(mode="after")
    def geometry(self):
        if (self.stop_loss_price < self.entry_price) != (self.side == "BUY") or self.stop_loss_price == self.entry_price:
            raise ValueError("Stop is on the wrong side of the entry")
        if self.take_profit_price is not None and (self.take_profit_price > self.entry_price) != (self.side == "BUY"):
            raise ValueError("Target is on the wrong side of the entry")
        if self.take_profit_price == self.entry_price:
            raise ValueError("Target must differ from entry")
        return self


class RiskCheck(BaseModel):
    currency: str
    account_equity: FiniteFloat
    risk_per_trade_pct: FiniteFloat
    max_loss_amount: FiniteFloat
    atr_14: FiniteFloat | None
    recommended_qty: FiniteFloat
    lot_size: FiniteFloat
    nominal_weight: FiniteFloat
    risk_reward_ratio: FiniteFloat | None
    portfolio_max_correlation: FiniteFloat | None
    correlation_block: bool
    data_complete: bool
    risk_warnings: list[str]


class OrderRequest(Asset):
    broker: Broker = "PAPER"
    side: Side
    order_type: OrderType = "LIMIT"
    quantity: FiniteFloat = Field(gt=0, le=1_000_000_000)
    entry_price: FiniteFloat | None = Field(default=None, gt=0)
    stop_loss_price: FiniteFloat | None = Field(default=None, gt=0)
    take_profit_price: FiniteFloat | None = Field(default=None, gt=0)
    reduce_only: bool = False
    risk_per_trade_pct: FiniteFloat = Field(default=.01, gt=0, le=.05)
    client_id: str = Field(pattern=r"^[A-Za-z0-9_-]{12,48}$")

    @model_validator(mode="after")
    def check_order(self):
        if self.order_type != "MARKET" and self.entry_price is None:
            raise ValueError("Limit and stop orders require a price")
        if not self.reduce_only and self.stop_loss_price is None:
            raise ValueError("Opening orders require a protective stop")
        if self.reduce_only and (self.stop_loss_price is not None or self.take_profit_price is not None):
            raise ValueError("Closing orders cannot create a new bracket")
        return self


class AmendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    price: FiniteFloat = Field(gt=0)


class MatrixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    broker: Broker = "PAPER"
    method: Literal["pearson", "spearman"] = "pearson"
    assets: list[Asset] = Field(default_factory=list, max_length=24)


class CorrelationMatrix(BaseModel):
    method: Literal["pearson", "spearman"]
    assets: list[Asset]
    coefficients: list[list[FiniteFloat | None]]
    samples: list[list[int]]


class TradePreview(BaseModel):
    token: str
    expires_at: int
    estimated_price: FiniteFloat
    risk: RiskCheck | None
    live: bool


class TradeConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    confirm_live: bool = False
