"""Confirmed daily marks, multi-currency P&L and historical portfolio risk."""
import asyncio
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import numpy as np

from app.schemas.portfolio_ledger import Entry
from app.services import indicator_clock, market_gateway, research_center_finance as finance
from app.services.research_workflow import events, policy, portfolios

READ_LIMIT = 20


async def available_history(market, code, adjustment, cutoff, sem):
    candidate = "yahoo" if market == "US" else "tencent"
    if candidate not in policy.retained_sources(market, "daily_prices"):
        return None
    try:
        async with sem, asyncio.timeout(10):
            series = await market_gateway.load_series(code, market, "1D", 502, adjustment=adjustment)
    except (market_gateway.MarketUnavailable, httpx.HTTPError, TimeoutError, ValueError):
        return None
    if series.source not in policy.retained_sources(market, "daily_prices") or series.adjustment != adjustment:
        return None
    values = {datetime.fromtimestamp(row.timestamp / 1000, UTC).date(): Decimal(str(row.close))
              for row, _ in indicator_clock.confirmed_bars(series, (market,), finance.millis(cutoff))
              if row.close > 0 and row.volume > 0}
    return {"source": series.source, "values": values}


def xirr(flows):
    amounts = [float(amount) for _, amount in flows]
    if len(flows) < 2 or not any(a < 0 for a in amounts) or not any(a > 0 for a in amounts):
        return None
    # More than one sign change can have multiple IRRs; do not silently choose a root.
    signs = [amount > 0 for amount in amounts if amount]
    if sum(a != b for a, b in zip(signs, signs[1:])) != 1:
        return None
    days = [(stamp-flows[0][0]).days / 365 for stamp, _ in flows]

    def npv(rate):
        return sum(amount / (1 + rate)**day for amount, day in zip(amounts, days, strict=True))

    low, high = -.999, 100
    if npv(low) * npv(high) >= 0:
        return None
    for _ in range(90):
        mid = (low + high) / 2
        if npv(low) * npv(mid) > 0:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def risk_summary(positions, adjusted):
    histories = [adjusted.get((row["market"], row["code"])) for row in positions]
    if not positions or not all(histories) or any(row["market_value"] is None for row in positions):
        return {"reason": "risk_prices_unavailable"}
    values = [meta["values"] for meta in histories]
    common = sorted(set.intersection(*(set(history) for history in values)))
    if len(common) < 61:
        return {"reason": "risk_insufficient_common_sessions", "observations": len(common)}
    market = positions[0]["market"]
    # Avoid treating returns across missing trading days as a single daily return.
    consecutive = [(a, b) for a, b in zip(common, common[1:]) if not any(
        indicator_clock.session(market, a + timedelta(days=days)) for days in range(1, (b-a).days))]
    if len(consecutive) < 60:
        return {"reason": "risk_insufficient_common_sessions", "observations": len(consecutive)}
    returns = np.asarray([[float(history[b] / history[a] - 1) for history in values] for a, b in consecutive])
    weights = np.asarray([float(row["market_value"]) for row in positions])
    weights = weights / weights.sum()
    portfolio = returns @ weights
    covariance = np.atleast_2d(np.cov(returns, rowvar=False))
    variance = float(weights @ covariance @ weights)
    deviation = np.sqrt(max(0, variance))
    corr = np.full_like(covariance, np.nan)
    denominator = np.sqrt(np.outer(np.diag(covariance), np.diag(covariance)))
    np.divide(covariance, denominator, out=corr, where=denominator > 0)
    loss = -portfolio
    var = max(0.0, float(np.quantile(loss, .95))) if len(portfolio) >= 120 else None
    es = max(0.0, float(np.mean(loss[loss >= np.quantile(loss, .95)]))) if var is not None else None
    return {"method": "current_weights_forward_adjusted_returns_v1", "observations": len(portfolio),
            "start": consecutive[0][0], "end": consecutive[-1][-1],
            "annualized_volatility": float(deviation * np.sqrt(252)), "var95_daily": var, "es95_daily": es,
            "concentration_hhi": float(weights @ weights),
            "risk_contribution": ((weights * (covariance @ weights)) / variance).tolist() if variance > 0 else None,
            "correlation": [[float(item) if np.isfinite(item) else None for item in row] for row in corr]}


def performance(entries, histories, currency, market, available, method):
    rows = [row for row in entries if row.currency == currency]
    if not rows or any(row.action == "opening" for row in rows):
        return {"reason": "opening_valuation_unverified"}
    first = min(row.trade_date for row in rows)
    if (available - first).days > 720:
        return {"reason": "ledger_predates_price_coverage"}
    symbols = {(row.instrument.market, row.instrument.code) for row in rows if row.instrument}
    if not symbols or any(not histories.get(symbol) for symbol in symbols):
        return {"reason": "performance_prices_unavailable"}
    stamps = sorted({day for symbol in symbols for day in histories[symbol]["values"] if first <= day <= available})
    if not stamps or stamps[0] - first > timedelta(days=7):
        return {"reason": "ledger_predates_price_coverage"}
    sequence = [first + timedelta(days=i) for i in range((available - first).days + 1)]
    sessions = [day for day in sequence if indicator_clock.session(market, day)]
    previous = None
    combined = Decimal(1)
    nav = []
    flows = defaultdict(Decimal)
    consumed = []
    for day in sessions:
        known = [row for row in rows if row.trade_date <= day]
        pending = known[len(consumed):]
        consumed = known
        state = portfolios.replay(known, method)
        equity = Decimal(state["cash"].get(currency, "0"))
        for row in state["positions"]:
            price = histories[(row["market"], row["code"])]["values"].get(day)
            if price is None:
                return {"reason": "performance_session_missing", "date": day}
            equity += Decimal(row["quantity"]) * price
        net_flow = sum((row.amount if row.action == "deposit" else -row.amount
                        for row in pending if row.action in {"deposit", "withdraw"}), Decimal(0))
        for flow in pending:
            if flow.action in {"deposit", "withdraw"}:
                flows[flow.trade_date] += -flow.amount if flow.action == "deposit" else flow.amount
        if previous is not None and previous > 0:
            combined *= (equity - net_flow) / previous
        if equity > 0 or nav:
            nav.append({"date": day, "nav": str(equity)})
        previous = equity
    if not nav or len(nav) < 2 or len(consumed) != len(rows):
        return {"reason": "insufficient_performance_sessions"}
    final = Decimal(nav[-1]["nav"])
    flows[nav[-1]["date"]] += final
    if (nav[-1]["date"] - nav[0]["date"]).days >= 365:
        irr = xirr(sorted(flows.items()))
        irr_reason = None if irr is not None else "xirr_not_unique_or_undefined"
    else:
        irr, irr_reason = None, "less_than_one_year"
    peak, drawdown = Decimal(0), Decimal(0)
    for point in nav:
        level = Decimal(point["nav"])
        peak = max(level, peak)
        if peak > 0:
            drawdown = max(drawdown, 1 - level / peak)
    return {"method": "close_valuation_end_of_day_external_flows_v1", "twr": str(combined-1),
            "xirr": irr, "xirr_reason": irr_reason, "drawdown_unadjusted_for_cash_flow": str(drawdown), "nav": nav}


def scenario(market, positions, adjusted, benchmark, start, end):
    if not positions or any(row["market_value"] is None for row in positions):
        return {"reason": "current_weights_unverified"}
    days = [day for i in range((end-start).days+1) if indicator_clock.session(market, day := start+timedelta(days=i))]
    if len(days) < 2 or not all(day in benchmark for day in days):
        return {"reason": "scenario_benchmark_incomplete"}
    total = sum(Decimal(row["market_value"]) for row in positions)
    included, missing = [], []
    for row in positions:
        history = adjusted.get((market, row["code"]))
        if not history or not all(day in history["values"] for day in days):
            missing.append(row["code"])
        else:
            included.append((row["code"], Decimal(row["market_value"]), history["values"]))
    covered = sum((weight for _, weight, _ in included), Decimal(0))
    coverage = covered / total if total else Decimal(0)
    if coverage < Decimal(".5"):
        return {"reason": "scenario_under_half_covered", "covered_weight": str(coverage), "missing": missing}
    base, finish = days[0], days[-1]
    series = [sum(weight/covered * prices[day]/prices[base] for _, weight, prices in included) for day in days]
    peak, drawdown = Decimal(1), Decimal(0)
    for value in series:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value/peak)
    return {"method": "fixed_start_weights_buy_hold_v1", "start": base, "end": finish, "covered_weight": str(coverage),
            "benchmark": events.BENCHMARKS[market][1], "benchmark_return": str(benchmark[finish]/benchmark[base]-1),
            "portfolio_return": str(series[-1]-1), "max_drawdown": str(drawdown), "missing": missing,
            "worst_session_return": str(min(b/a-1 for a, b in zip(series, series[1:]))),
            "contribution": [{"code": code, "return_contribution": str(weight/covered*(prices[finish]/prices[base]-1))}
                             for code, weight, prices in included]}


async def calculate(book, start=None, end=None):
    cutoff = finance.utcnow()
    entries = [Entry.model_validate({key: value for key, value in row.items() if key != "entry_id"}) for row in book["items"]]
    symbols = sorted({(row.instrument.market, row.instrument.code) for row in entries if row.instrument})
    if len(symbols) > READ_LIMIT:
        return {"currencies": [], "gaps": ["analytics_position_limit"], "as_of": cutoff,
                "revision": book["portfolio"]["revision"]}
    semaphore = asyncio.Semaphore(4)
    results = await asyncio.gather(*(available_history(*symbol, adjustment, cutoff, semaphore)
                                    for adjustment in ("unadjusted", "forward") for symbol in symbols))
    plain = dict(zip(symbols, results[:len(symbols)], strict=True))
    adjusted = dict(zip(symbols, results[len(symbols):], strict=True))
    benchmarks = {}
    if start is not None:
        async def load(market):
            if events.BENCHMARKS[market][2] not in policy.retained_sources(market, "index_prices"):
                return {}
            try:
                async with asyncio.timeout(10):
                    series = await events.benchmark_history(market, 502)
                return events.session_prices(series, cutoff, traded=False)
            except (ValueError, market_gateway.MarketUnavailable, httpx.HTTPError, TimeoutError):
                return {}
        markets = sorted({position["market"] for position in book["positions"]})
        benchmarks = dict(zip(markets, await asyncio.gather(*(load(market) for market in markets)), strict=True))
    return await asyncio.to_thread(summarize, book, entries, plain, adjusted, cutoff, start, end, benchmarks)


def summarize(book, entries, plain, adjusted, cutoff, start, scenario_end, benchmarks):
    outputs = []
    for currency, market in (("CNY", "CN"), ("HKD", "HK"), ("USD", "US")):
        positions = [dict(row) for row in book["positions"] if row["currency"] == currency]
        cash = book["cash"].get(currency)
        if cash is None and not positions:
            continue
        end = cutoff.date()
        last = next((day for i in range(10) if (bounds := indicator_clock.session(market, day := end-timedelta(days=i)))
                     and bounds[-1][1] <= finance.millis(cutoff)), None)
        for row in positions:
            data = plain.get((market, row["code"]))
            price = data["values"].get(last) if data and last else None
            value = price * Decimal(row["quantity"]) if price is not None else None
            row.update({"market_value": str(value) if value is not None else None, "last_price": str(price) if price else None,
                        "unrealized": str(value-Decimal(row["basis"])) if value is not None else None,
                        "date": last if price else None, "source": data["source"] if price else None})
        total = (str(Decimal(cash or "0") + sum(Decimal(row["market_value"]) for row in positions))
                 if all(row["market_value"] is not None for row in positions) else None)
        outputs.append({"market": market, "currency": currency, "cash": cash, "total_value": total, "positions": positions,
                        "risk": risk_summary(positions, adjusted),
                        "scenario": scenario(market, positions, adjusted, benchmarks.get(market, {}), start, scenario_end)
                        if start is not None else None,
                        "performance": performance(entries, plain, currency, market, last, book["portfolio"]["cost_method"])
                        if last else {"reason": "calendar_unavailable"}})
    return {"currencies": outputs, "gaps": [], "as_of": cutoff, "revision": book["portfolio"]["revision"]}
