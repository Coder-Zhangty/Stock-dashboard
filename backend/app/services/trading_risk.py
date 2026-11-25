"""Independent sizing and correlation checks over confirmed closes."""
import asyncio
import math
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR
from time import time

import httpx
import numpy as np
import pandas as pd

from app.core.database import get_db
from app.schemas.trading import Asset, CorrelationMatrix, RiskCheck
from app.services import ta
from app.services.indicator_clock import confirmed_bars
from app.services.market_gateway import Instrument, load_series, parse_expression
from app.services.paper_trading import currency


def instrument(asset):
    value = parse_expression(asset.symbol, asset.market)
    if not isinstance(value, Instrument) or value.symbol.startswith("^"):
        raise ValueError("Trading requires an individual tradable symbol")
    return value


def lot(market):
    return .000001 if market == "CRYPTO" else 100 if market == "CN" else 1


def floor_lot(quantity, step):
    tick = Decimal(str(step))
    return float((Decimal(str(max(0, quantity))) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick)


def close_returns(history, cutoff):
    bars = [bar for bar, _ in confirmed_bars(history, (history.market,), cutoff) if bar.close > 0]
    closes = pd.Series({datetime.fromtimestamp(bar.timestamp / 1000, timezone.utc).date(): bar.close for bar in bars}, dtype=float)
    return closes.pct_change().dropna().tail(60)


async def histories(assets, count=100):
    slots = asyncio.Semaphore(7)

    async def load(asset):
        async with slots:
            try:
                async with asyncio.timeout(12):
                    return await load_series(asset.symbol, asset.market, "1D", count)
            except (httpx.HTTPError, TimeoutError, RuntimeError, ValueError):
                return None
    return await asyncio.gather(*(load(asset) for asset in assets))


def matrix_for(assets, histories, method, cutoff):
    columns = {index: close_returns(item, cutoff) for index, item in enumerate(histories) if item is not None}
    returns = pd.DataFrame(columns)
    numbers, sizes = [], []
    for i in range(len(assets)):
        coeffs, counts = [], []
        for j in range(len(assets)):
            aligned = returns[[i, j]].dropna().tail(60) if i != j and i in returns and j in returns else None
            size = len(aligned) if aligned is not None else len(returns[i].dropna()) if i == j and i in returns else 0
            corr = None
            if size >= 20:
                if i == j:
                    corr = 1.0
                else:
                    pair = aligned.rank() if method == "spearman" else aligned
                    x, y = pair.iloc[:, 0], pair.iloc[:, 1]
                    if x.std() > 0 and y.std() > 0:
                        corr = float(np.clip(x.corr(y), -1, 1))
            coeffs.append(corr)
            counts.append(size)
        numbers.append(coeffs)
        sizes.append(counts)
    return CorrelationMatrix(method=method, assets=assets, coefficients=numbers, samples=sizes)


def watch_assets():
    with get_db() as connection:
        rows = connection.execute("SELECT code,market FROM watchlist ORDER BY rowid DESC LIMIT 24").fetchall()
    markets = {"SZ": "CN", "SH": "CN", "BJ": "CN", "CN": "CN", "HK": "HK", "US": "US", "CRYPTO": "CRYPTO"}
    assets = []
    for row in rows:
        if row["market"] not in markets:
            continue
        asset = Asset(market=markets[row["market"]], symbol=row["code"])
        try:
            parsed = instrument(asset)
        except ValueError:
            continue
        assets.append(Asset(market=parsed.market, symbol=parsed.symbol))
    return assets


async def correlation(account, request):
    choices = [*account.positions, *request.assets, *watch_assets()]
    keys = dict.fromkeys((row.market, row.symbol) for row in choices)
    assets = [Asset(market=m, symbol=s) for m, s in keys]
    barsets = await histories(assets)
    return await asyncio.to_thread(matrix_for, assets, barsets, request.method, int(time() * 1000) - 60_000)


def compute_risk(request, account, assets, barsets, cutoff):
    denom = currency(request.market, request.symbol)
    balance = next((balance for balance in account.balances if balance.currency == denom), None)
    if balance is None or balance.equity <= 0:
        raise ValueError(f"No positive {denom} account equity is available")
    risk_budget = balance.equity * request.risk_per_trade_pct
    price_gap = abs(request.entry_price - request.stop_loss_price)
    size_step = request.lot_size or lot(request.market)
    commissions_and_slippage = request.entry_price * .003
    qty = floor_lot(min(risk_budget / (price_gap + commissions_and_slippage),
                         balance.buying_power / (request.entry_price * 1.002)), size_step)
    warnings = []
    atr_value = None
    target = None if request.take_profit_price is None else abs(request.take_profit_price - request.entry_price) / price_gap
    if barsets[0]:
        bars = [bar for bar, _ in confirmed_bars(barsets[0], (request.market,), cutoff)]
        if len(bars) >= 14:
            last = ta.atr([x.high for x in bars], [x.low for x in bars], [x.close for x in bars], 14)[-1]
            if math.isfinite(last):
                atr_value = float(last)
    if atr_value is None:
        warnings.append("ATR_UNAVAILABLE")
    elif price_gap < atr_value:
        warnings.append("STOP_NARROWER_THAN_ATR")
    if qty == 0:
        warnings.append("NO_AFFORDABLE_LOT")
    matrix = matrix_for(assets, barsets, "pearson", cutoff)
    existing = {(item.market, item.symbol): item for item in account.positions}
    balance_map = {item.currency: item.equity for item in account.balances}
    concentration = []
    missing = False
    request_sign = 1 if request.side == "BUY" else -1
    for i, asset in enumerate(assets):
        position = existing.get((asset.market, asset.symbol))
        if not position or not position.quantity:
            continue
        value = position.mark or position.average_price
        equity = balance_map.get(position.currency)
        if not value or not equity or equity <= 0:
            missing = True
            continue
        if abs(position.quantity) * value / equity < .1:
            continue
        corr = matrix.coefficients[0][i]
        if corr is None:
            missing = True
        else:
            exposure = corr * request_sign * (1 if position.quantity > 0 else -1)
            concentration.append(exposure)
    max_corr = max(concentration, default=None)
    blocked = max_corr is not None and max_corr > request.correlation_threshold
    if blocked:
        warnings.append("CORRELATED_CONCENTRATION")
    if missing:
        warnings.append("POSITION_CORRELATION_UNAVAILABLE")
    return RiskCheck(currency=denom, account_equity=balance.equity, risk_per_trade_pct=request.risk_per_trade_pct,
                     max_loss_amount=risk_budget, atr_14=atr_value, recommended_qty=qty, lot_size=size_step,
                     nominal_weight=qty * request.entry_price / balance.equity, risk_reward_ratio=target,
                     portfolio_max_correlation=max_corr, correlation_block=blocked,
                     data_complete=not missing and atr_value is not None, risk_warnings=warnings)


async def risk_check(request, account):
    normalized = instrument(request)
    keys = dict.fromkeys([(normalized.market, normalized.symbol), *((p.market, p.symbol) for p in account.positions if p.quantity)])
    assets = [Asset(market=m, symbol=s) for m, s in keys]
    barsets = await histories(assets)
    return await asyncio.to_thread(compute_risk, request, account, assets, barsets, int(time() * 1000) - 60_000)
