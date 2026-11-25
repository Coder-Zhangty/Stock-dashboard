"""Long-only strategy simulation against confirmed market bars."""
from app.schemas.indicator_studio import BacktestFill, BacktestReport, BacktestRequest, EquityPoint
from app.schemas.market_series import StandardOHLCV


class PaperAccount:
    def __init__(self, cash: float, fee_bps: float, slippage_bps: float):
        self.starting_cash = self.cash = cash
        self.quantity = self.cost_basis = 0.0
        self.fee_rate = fee_bps / 10_000
        self.slippage = slippage_bps / 10_000
        self.points: list[EquityPoint] = []
        self.fills: list[BacktestFill] = []
        self.profits: list[float] = []

    def fill(self, side, price: float, timestamp: int, executed_at: int, reason=None):
        if side == "buy":
            price *= 1 + self.slippage
            quantity = self.cash / (price * (1 + self.fee_rate))
            fee = quantity * price * self.fee_rate
            self.quantity, self.cost_basis, self.cash = quantity, self.cash, 0.0
        else:
            price *= 1 - self.slippage
            quantity = self.quantity
            proceeds = quantity * price
            fee = proceeds * self.fee_rate
            self.cash = proceeds - fee
            self.profits.append(self.cash - self.cost_basis)
            self.quantity = 0.0
        self.fills.append(BacktestFill(timestamp=timestamp, executed_at=executed_at, side=side,
                                      price=price, quantity=quantity, fee=fee, reason=reason))

    def mark(self, timestamp: int, close: float):
        point = EquityPoint(timestamp=timestamp, equity=self.cash + self.quantity * close)
        if self.points and self.points[-1].timestamp == timestamp:
            self.points[-1] = point
        else:
            self.points.append(point)

    def report(self, series: StandardOHLCV) -> BacktestReport:
        winners = [profit for profit in self.profits if profit > 0]
        losers = [-profit for profit in self.profits if profit < 0]
        peak, drawdown = self.starting_cash, 0.0
        for point in self.points:
            peak = max(peak, point.equity)
            drawdown = max(drawdown, 1 - point.equity / peak)
        end = self.points[-1].equity
        return BacktestReport(
            symbol=series.symbol, timeframe=series.timeframe, source=series.source, adjustment=series.adjustment,
            starting_cash=self.starting_cash, ending_equity=end, total_return=end / self.starting_cash - 1,
            win_rate=len(winners) / len(self.profits) if self.profits else None, max_drawdown=drawdown,
            payoff_ratio=(sum(winners) / len(winners)) / (sum(losers) / len(losers)) if winners and losers else None,
            closed_trades=len(self.profits), has_open_position=bool(self.quantity), points=self.points, fills=self.fills,
        )


def simulate(request: BacktestRequest, series: StandardOHLCV, bounds: list[tuple[int, int]], signals: dict) -> BacktestReport:
    account = PaperAccount(request.initial_cash, request.fee_bps, request.slippage_bps)
    for index, (bar, (opening, _)) in enumerate(zip(series.bars, bounds, strict=True)):
        if index and bounds[index - 1][1] <= opening:
            entry, exit = signals["entry"][index - 1], signals["exit"][index - 1]
            if account.quantity and exit == 1:
                account.fill("sell", bar.open, bar.timestamp, opening)
            elif not account.quantity and entry == 1 and exit != 1 and account.cash > 0:
                account.fill("buy", bar.open, bar.timestamp, opening)
        account.mark(bar.timestamp, bar.close)
    return account.report(series)
