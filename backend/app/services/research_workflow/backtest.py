"""Closed long-only daily strategies. Current plan is restricted to verified US equity quotes."""
import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from statistics import mean, stdev

import numpy as np

from app.schemas.market_series import StandardOHLCV
from app.services import indicator_clock, market_gateway, research_center_finance as finance
from app.services.research_workflow import events, policy, store
from app.services.research_workflow.evidence import InputRevoked

VERSION = "equity-daily-long-v1"
MIN_DAYS = 50
RSRS_LENGTH, RSRS_REFERENCE = 18, 600
BOOTSTRAP_SEED, BOOTSTRAP_BLOCK, BOOTSTRAP_TRIALS = 44129, 5, 1000


def permitted(market):
    return (market == "US" and "sec" in policy.retained_sources(market, "identity")
            and "yahoo" in policy.retained_sources(market, "daily_prices")
            and "yahoo" in policy.retained_sources(market, "index_prices"))


def plan(spec):
    if not permitted(spec.instrument.market):
        raise ValueError("strict_execution_rules_not_enabled")
    if spec.end >= finance.utcnow().date() or not 10 <= (spec.end-spec.start).days <= 730:
        raise ValueError("backtest_date_range_invalid")
    if spec.strategy == "ma_cross" and spec.fast >= spec.slow:
        raise ValueError("invalid_ma_windows")
    sessions = [spec.start + timedelta(days=i) for i in range((spec.end-spec.start).days+1)]
    if sum(bool(indicator_clock.session("US", day)) for day in sessions) < MIN_DAYS:
        raise ValueError("insufficient_strategy_sessions")
    if spec.strategy == "rsrs" and (finance.utcnow().date()-spec.start).days > 4 * 366:
        raise ValueError("rsrs_warmup_unavailable")
    data = spec.model_dump(mode="json")
    return {"spec": data, "digest": store.digest({"spec": data, "version": VERSION}),
            "rules_version": VERSION, "currency": "USD", "benchmark": "S&P 500",
            "assumptions": ["daily_confirmed_signal_next_open", "long_only_cash", "fractional_shares",
                            "forward_adjusted_normalized_prices", "open_position_marked_to_last_close",
                            "no_intrabar_fills"]}


def targets(bars, spec):
    closes = [Decimal(str(row.close)) for row in bars]
    if spec.strategy == "buy_hold":
        return [True] * len(closes), 1
    if spec.strategy == "ma_cross":
        return [mean(closes[i+1-spec.fast:i+1]) > mean(closes[i+1-spec.slow:i+1]) if i+1 >= spec.slow else None
                for i in range(len(closes))], spec.slow
    if spec.strategy == "rsi_reversion":
        results = [None] * 14
        position = False
        ups, downs = Decimal(0), Decimal(0)
        for i, (previous, current) in enumerate(zip(closes, closes[1:]), start=1):
            change = current - previous
            up, down = max(Decimal(0), change), max(Decimal(0), -change)
            if i <= 14:
                ups += up
                downs += down
            else:
                ups = ups*Decimal(13)/14 + up
                downs = downs*Decimal(13)/14 + down
            if i < 14:
                continue
            level = 100*ups/(ups+downs) if ups+downs else Decimal(50)
            if level <= 30:
                position = True
            elif level >= 55:
                position = False
            results.append(position)
        return results[:len(closes)], 15
    results = [None] * (RSRS_LENGTH-1)
    slopes = []
    position = False
    for i in range(RSRS_LENGTH-1, len(bars)):
        window = bars[i+1-RSRS_LENGTH:i+1]
        lx, hy = mean(row.low for row in window), mean(row.high for row in window)
        denom = sum((row.low-lx)**2 for row in window)
        slopes.append(sum((row.low-lx)*(row.high-hy) for row in window)/denom if denom else None)
        recent = slopes[-RSRS_REFERENCE:]
        if len(recent) < RSRS_REFERENCE or None in recent or not (deviation := stdev(recent)):
            results.append(None)
            continue
        z = (recent[-1]-mean(recent))/deviation
        if z > .7:
            position = True
        elif z < -.7:
            position = False
        results.append(position)
    return results[:len(closes)], RSRS_LENGTH + RSRS_REFERENCE - 1


def evaluate(bars, days, spec, benchmark, *, sensitivity=True):
    expected, warmup = targets(bars, spec)
    window = [i for i, day in enumerate(days) if spec.start <= day <= spec.end]
    if len(window) < MIN_DAYS or window[0] < warmup or expected[window[0]-1] is None:
        raise ValueError("confirmed_strategy_warmup_missing")
    if any(expected[index-1] is None for index in window):
        raise ValueError("confirmed_strategy_signal_missing")
    if any(days[i] not in benchmark for i in window):
        raise ValueError("benchmark_coverage_missing")
    for i in range(window[0]-warmup, window[-1]):
        if any(indicator_clock.session("US", days[i]+timedelta(days=k)) for k in range(1, (days[i+1]-days[i]).days)):
            raise ValueError("price_history_has_missing_sessions")

    def run(fee_bps, slip_bps):
        fee_rate, slippage = fee_bps/10_000, slip_bps/10_000
        cash, held, peak, max_dd = spec.capital, Decimal(0), spec.capital, Decimal(0)
        points, fills = [], []
        for index in window:
            day, bar = days[index], bars[index]
            opening, close = Decimal(str(bar.open)), Decimal(str(bar.close))
            signal = expected[index-1]
            if bool(held) != signal:
                if bar.volume <= 0 or min(opening, close) <= 0:
                    raise ValueError("strict_open_execution_not_confirmed")
                price = opening * (1 + slippage if signal else 1 - slippage)
                qty = cash/(price*(1+fee_rate)) if signal else held
                fee = qty*price*fee_rate
                cash, held = (Decimal(0), qty) if signal else (qty*price-fee, Decimal(0))
                fills.append({"date": day, "side": "buy" if signal else "sell", "price": str(price),
                              "quantity": str(qty), "fee": str(fee), "signal_date": days[index-1]})
            nav = cash + held*close
            peak = max(peak, nav)
            max_dd = max(max_dd, 1 - nav/peak)
            points.append({"date": day, "equity": str(nav), "benchmark_equity":
                           str(spec.capital*benchmark[day]/benchmark[days[window[0]]]), "drawdown": str(1-nav/peak)})
        final = Decimal(points[-1]["equity"])
        return {"total_return": str(final/spec.capital-1), "max_drawdown": str(max_dd), "points": points,
                "fills": fills, "open_position": bool(held), "ending_equity": str(final)}

    result = run(spec.fee_bps, spec.slippage_bps)
    without = run(Decimal(0), Decimal(0))
    monthly = {}
    yearly = {}
    for point in result["points"]:
        monthly[point["date"].strftime("%Y-%m")] = Decimal(point["equity"])
        yearly[point["date"].strftime("%Y")] = Decimal(point["equity"])

    def group_returns(closes):
        balances = [spec.capital, *closes.values()]
        return {key: str(current/previous - 1) for key, previous, current in
                zip(closes, balances[:-1], balances[1:], strict=True)}
    result.update({"monthly": group_returns(monthly), "annual": group_returns(yearly),
                   "zero_cost_total_return": without["total_return"],
                   "net_cost_drag": str(Decimal(without["total_return"])-Decimal(result["total_return"])),
                   "benchmark_return": str(benchmark[days[window[-1]]]/benchmark[days[window[0]]]-1)})
    if sensitivity:
        result["robustness"] = robustness(bars, days, spec, benchmark, result["points"])
    return result


def robustness(bars, days, spec, benchmark, points):
    balances = [spec.capital, *(Decimal(point["equity"]) for point in points)]
    middle = len(points)//2
    segments = [{"start": points[left]["date"].isoformat(), "end": points[right-1]["date"].isoformat(),
                 "return": str(balances[right]/balances[left]-1)}
                for left, right in ((0, middle), (middle, len(points)))]
    changes = np.diff(np.log(np.array(balances, dtype=float)))
    generator = np.random.default_rng(BOOTSTRAP_SEED)
    offsets = generator.integers(0, len(changes)-BOOTSTRAP_BLOCK+1,
                                size=(BOOTSTRAP_TRIALS, (len(changes)+BOOTSTRAP_BLOCK-1)//BOOTSTRAP_BLOCK))
    sampled = changes[offsets[:, :, None] + np.arange(BOOTSTRAP_BLOCK)].reshape(BOOTSTRAP_TRIALS, -1)[:, :len(changes)]
    lower, upper = np.quantile(np.expm1(sampled.sum(axis=1)), [.025, .975])
    neighborhood = []
    if spec.strategy == "ma_cross":
        for fast, slow in [(spec.fast-2, spec.slow), (spec.fast+2, spec.slow),
                           (spec.fast, spec.slow-5), (spec.fast, spec.slow+5)]:
            if not 2 <= fast <= 80 or not 3 <= slow <= 240 or fast >= slow:
                continue
            try:
                result = evaluate(bars, days, spec.model_copy(update={"fast": fast, "slow": slow}),
                                  benchmark, sensitivity=False)
                neighborhood.append({"fast": fast, "slow": slow, "return": result["total_return"]})
            except ValueError as exc:
                neighborhood.append({"fast": fast, "slow": slow, "return": None, "reason": str(exc)})
    return {"segments": segments, "neighborhood": neighborhood,
            "bootstrap": {"method": "moving_block_daily_log_return_v1", "lower": float(lower), "upper": float(upper),
                          "seed": BOOTSTRAP_SEED, "block_days": BOOTSTRAP_BLOCK, "trials": BOOTSTRAP_TRIALS}}


async def collect(spec, cutoff):
    market, code = spec.instrument.market, spec.instrument.code
    await finance.company(market, code)
    stock, index = await asyncio.gather(market_gateway.load_series(code, market, "1D", 1400, adjustment="forward"),
                                       events.benchmark_history(market, 1400))
    sources = {stock.source, index.source, "sec"}
    if (stock.adjustment != "forward" or index.adjustment != "unadjusted"
            or stock.source not in policy.retained_sources(market, "daily_prices")
            or index.source not in policy.retained_sources(market, "index_prices")):
        raise InputRevoked
    def closed(series):
        bars = indicator_clock.confirmed_bars(series, (market,), finance.millis(cutoff))
        return series.model_copy(update={"bars": [bar for bar, _ in bars]}).model_dump(mode="json")

    return {"sources": sorted(sources), "stock": closed(stock), "benchmark": closed(index)}


def run(spec, cutoff, snapshot):
    prepared = plan(spec)
    market = spec.instrument.market
    policy.lifetime(market, policy.archive_requirements(snapshot, market))
    stock = StandardOHLCV.model_validate(snapshot["stock"])
    index = StandardOHLCV.model_validate(snapshot["benchmark"])
    confirmed = indicator_clock.confirmed_bars(stock, (market,), finance.millis(cutoff))
    bars = [bar for bar, _ in confirmed]
    days = [datetime.fromtimestamp(bar.timestamp/1000, UTC).date() for bar in bars]
    if any(bar.close <= 0 or bar.open <= 0 for bar in bars):
        raise ValueError("invalid_historical_price")
    benchmark = events.session_prices(index, cutoff, traded=False)
    observed = set(days)
    required = {day for i in range((spec.end-spec.start).days+1)
                if indicator_clock.session(market, day := spec.start+timedelta(days=i))}
    if not required <= observed:
        raise ValueError("required_sessions_unavailable")
    result = evaluate(bars, days, spec, benchmark)
    serial = {**result, "points": [{**row, "date": row["date"].isoformat()} for row in result["points"]],
              "fills": [{**row, "date": row["date"].isoformat(), "signal_date": row["signal_date"].isoformat()}
                        for row in result["fills"]]}
    return {"kind": "backtest", "sources": snapshot["sources"], "plan": prepared, "as_of": cutoff.isoformat(), "result": serial,
            "price_digest": store.digest(snapshot)}
