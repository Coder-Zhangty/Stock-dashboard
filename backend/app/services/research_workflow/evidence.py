"""Freeze qualified observations and construct reproducible financial calculations."""
import asyncio
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from statistics import median
from zoneinfo import ZoneInfo

from app.schemas.research_center import Company, Coverage
from app.schemas.research_workflow import Calculation, Evidence, Gap, ResearchSnapshot, StageResult, STAGES, Target
from app.services import indicator_clock, institutional_store as institution, knowledge_store
from app.services import research_center as center, research_center_finance as finance, research_center_store as cache
from app.services.research_workflow import policy, store

FLOW = ("revenue", "net_income_attributable", "operating_cash_flow")
FINANCIAL_SOURCE = {"SEC EDGAR": "sec", finance.CN_SOURCE: "eastmoney"}
RANGE = timedelta(days=900)
ISSUER_PE_METHOD = "issuer_cap_over_attributable_ttm_v1"
PE_HISTORY_MINIMUM = 30
PE_HISTORY_MONTHS = 36


class InvalidEvidence(ValueError):
    pass


InputRevoked = policy.InputRevoked


def qualified(snapshot):
    market = snapshot.instrument.market
    policy.lifetime(market, policy.company_requirements(snapshot.model_dump(mode="json"), market))


def select_slice(rows, cutoff):
    return [row for row in finance.latest_versions(rows, cutoff) if row.period_end and row.value is not None
            and row.period_end >= cutoff.date() - RANGE and row.method == "reported"
            and row.metric_id in {*FLOW, "equity_attributable", "diluted_eps", "book_per_share", "shares"}]


def formulas(name, args):
    """Closed calculation set; callers bind financial roles and periods separately."""
    with localcontext() as context:
        context.prec = 28
        amounts = [item.value for item in args]
        if name == "cumulative_difference_v1" and len(amounts) == 2:
            return amounts[0] - amounts[1]
        if name == "trailing_sum_v1" and len(amounts) in {2, 4}:
            return sum(amounts, Decimal(0))
        if name == "consensus_median_v1" and len(amounts) >= 2:
            return median(amounts)
        if name == "convert_issuer_cap_v1" and len(amounts) == 2 and amounts[1] > 0:
            base, _ = args[1].unit.removeprefix("fx:").split("/")
            return amounts[0] * amounts[1] if base == args[0].currency else amounts[0] / amounts[1]
        if name == "verified_issuer_pe_v1" and len(amounts) in {2, 3} and amounts[1] > 0:
            return amounts[0] / amounts[1]
        if name == "issuer_pe_percentile_v1" and PE_HISTORY_MINIMUM <= len(amounts)-1 <= PE_HISTORY_MONTHS:
            current, *history = amounts
            # Midrank accounts for exact ties without counting the current point as history.
            return Decimal(100 * (2 * sum(prior < current for prior in history) + history.count(current))) / (2 * len(history))
        if name in {"pe_per_share_v1", "pb_per_share_v1", "cash_to_profit_v1"} and len(amounts) == 2 and amounts[1] > 0:
            return amounts[0] / amounts[1] * (100 if name == "cash_to_profit_v1" else 1)
    raise InvalidEvidence("invalid_formula_inputs")


def duration(item):
    return finance.duration(item.period_start, item.period_end)


def month_index(day):
    return day.year * 12 + day.month


def valid_binding(calc, args):
    if calc.formula == "issuer_pe_percentile_v1" and PE_HISTORY_MINIMUM <= len(args)-1 <= PE_HISTORY_MONTHS:
        current, *history = args
        dates = [row.valuation_date for row in history]
        if (not isinstance(current, Calculation) or current.formula != "verified_issuer_pe_v1"
                or current.valuation_date is None or any(day is None for day in dates)):
            return False
        months = [month_index(day) for day in dates]
        anchor = month_index(current.valuation_date)
        return (calc.metric_id == "pe_issuer_percentile_3y" and calc.unit == "percent" and calc.currency is None
                and calc.valuation_date == current.valuation_date and calc.period_start == min(dates)
                and calc.period_end == max(dates) and len(set(months)) == len(months)
                and all(1 <= anchor - period <= PE_HISTORY_MONTHS for period in months)
                and all(isinstance(row, Evidence) and row.metric_id == "verified_historical_issuer_pe"
                        and row.unit == "multiple" and row.currency is None and row.value > 0
                        and row.source_id == history[0].source_id and row.standard == history[0].standard
                        for row in history))
    if calc.formula == "convert_issuer_cap_v1" and len(args) == 2:
        cap, quote = args
        return (isinstance(cap, Evidence) and isinstance(quote, Evidence) and cap.metric_id == "verified_issuer_market_cap"
                and cap.value > 0 and cap.unit == calc.unit == "currency" and quote.currency is None
                and quote.metric_id == "verified_fx_rate" and calc.metric_id == "verified_cap_in_profit_currency"
                and cap.currency is not None and calc.currency is not None and cap.currency != calc.currency
                and quote.unit in {f"fx:{cap.currency}/{calc.currency}", f"fx:{calc.currency}/{cap.currency}"}
                and calc.valuation_date is not None and calc.valuation_date == cap.valuation_date == quote.valuation_date)
    if calc.formula == "verified_issuer_pe_v1" and len(args) in {2, 3}:
        amount, profit = args[:2]
        cap = args[-1] if len(args) == 3 else amount
        return (isinstance(cap, Evidence) and isinstance(profit, Evidence) and cap.metric_id == "verified_issuer_market_cap"
                and profit.metric_id == "verified_issuer_profit_ttm" and cap.standard is not None and cap.standard == profit.standard
                and (len(args) == 2 or isinstance(amount, Calculation) and amount.formula == "convert_issuer_cap_v1"
                     and amount.input_ids[0] == cap.evidence_id)
                and amount.value > 0 and cap.available_at >= profit.available_at
                and amount.unit == profit.unit == "currency" and amount.currency == profit.currency is not None
                and 325 <= duration(profit) <= 390 and calc.valuation_date == amount.valuation_date == cap.valuation_date
                and calc.valuation_date is not None and calc.period_end == profit.period_end <= calc.valuation_date
                and calc.period_start == profit.period_start and calc.metric_id == "pe_issuer_cap_ttm"
                and calc.unit == "multiple" and calc.currency is None)
    if not args or len({(item.currency, item.unit) for item in args}) != 1:
        return False
    first = args[0]
    if calc.formula == "cumulative_difference_v1" and len(args) == 2:
        current, prior = args
        return (current.metric_id == prior.metric_id == calc.metric_id in FLOW and current.period_start is not None
                and current.period_start == prior.period_start and duration(current) <= 390
                and current.period_end is not None and prior.period_end is not None
                and calc.period_start == prior.period_end + timedelta(days=1) and calc.period_end == current.period_end
                and 65 <= duration(calc) <= 122 and calc.currency == first.currency and calc.unit == first.unit)
    if calc.formula == "trailing_sum_v1" and len(args) in {2, 4}:
        bounds = (65, 122) if len(args) == 4 else (150, 210)
        return (first.metric_id in {"revenue", "net_income_attributable", "operating_cash_flow", "diluted_eps"}
                and calc.metric_id == f"{first.metric_id}_ttm"
                and all(item.metric_id == first.metric_id and bounds[0] <= duration(item) <= bounds[1] for item in args)
                and all(b.period_start == a.period_end + timedelta(days=1) for a, b in zip(args, args[1:]))
                and calc.period_start == first.period_start and calc.period_end == args[-1].period_end
                and calc.currency == first.currency and calc.unit == first.unit)
    if calc.formula == "consensus_median_v1":
        return (first.unit == "per_share" and bool(first.period_end) and calc.metric_id == "consensus_eps"
                and calc.period_end == first.period_end and calc.currency == first.currency and calc.unit == first.unit
                and all(item.metric_id == "consensus_eps_contribution" and item.period_end == first.period_end for item in args))
    if calc.formula in {"pe_per_share_v1", "pb_per_share_v1"} and len(args) == 2:
        price, denominator = args
        expected = ({"diluted_eps", "diluted_eps_ttm"}, "pe_ttm") if calc.formula == "pe_per_share_v1" else ({"book_per_share"}, "pb")
        return (price.metric_id == "close_per_share" and denominator.metric_id in expected[0]
                and bool(first.currency) and calc.currency is None and first.unit == "per_share"
                and calc.metric_id == expected[1] and calc.unit == "multiple" and price.value > 0
                and calc.valuation_date is not None and calc.valuation_date == price.valuation_date
                and calc.period_end is not None and calc.period_end == denominator.period_end
                and denominator.period_end <= price.valuation_date
                and (calc.formula != "pe_per_share_v1" or 325 <= duration(denominator) <= 400))
    if calc.formula == "cash_to_profit_v1" and len(args) == 2:
        cash, profit = args
        return (cash.metric_id in {"operating_cash_flow", "operating_cash_flow_ttm"}
                and profit.metric_id in {"net_income_attributable", "net_income_attributable_ttm"}
                and (calc.period_start, calc.period_end) == (cash.period_start, cash.period_end)
                == (profit.period_start, profit.period_end) and bool(first.period_end) and bool(first.currency)
                and first.unit == "currency" and calc.currency is None
                and calc.metric_id == "cash_to_profit" and calc.unit == "percent")
    return False


def verify(snapshot):
    values = {}
    available = {}
    for item in snapshot.evidence:
        if (item.evidence_id in values or item.source_id not in snapshot.sources
                or item.available_at > snapshot.as_of or not item.value.is_finite()):
            raise InvalidEvidence("invalid_fact")
        values[item.evidence_id] = item
        available[item.evidence_id] = item.available_at
    for item in snapshot.calculations:
        if item.calculation_id in values or len(set(item.input_ids)) != len(item.input_ids) or not set(item.input_ids) <= values.keys():
            raise InvalidEvidence("invalid_reference")
        args = [values[key] for key in item.input_ids]
        if not valid_binding(item, args) or item.value != formulas(item.formula, args):
            raise InvalidEvidence("calculation_mismatch")
        if item.formula in {"pe_per_share_v1", "pb_per_share_v1"} and available[item.input_ids[1]] > available[item.input_ids[0]]:
            raise InvalidEvidence("valuation_lookahead")
        if item.formula == "issuer_pe_percentile_v1":
            current, *history = args
            cap = values[current.input_ids[-1 if len(current.input_ids) == 3 else 0]]
            if any(row.standard != cap.standard or row.available_at > available[current.calculation_id] for row in history):
                raise InvalidEvidence("valuation_history_basis_mismatch")
        values[item.calculation_id] = item
        available[item.calculation_id] = max(available[key] for key in item.input_ids)
    return values


class Builder:
    def __init__(self):
        self.facts = {}
        self.calculations = {}

    def fact(self, **fields):
        body = Evidence(evidence_id="", **fields)
        key = "e:" + store.digest(body.model_dump(mode="json"))[:32]
        self.facts[key] = body.model_copy(update={"evidence_id": key})
        return self.facts[key]

    def calc(self, formula, metric, args, **fields):
        body = Calculation(calculation_id="", formula=formula, metric_id=metric,
                           input_ids=[item.evidence_id if isinstance(item, Evidence) else item.calculation_id for item in args],
                           value=formulas(formula, args), **fields)
        if not valid_binding(body, args):
            raise InvalidEvidence("invalid_calculation_binding")
        key = "c:" + store.digest(body.model_dump(mode="json"))[:32]
        self.calculations[key] = body.model_copy(update={"calculation_id": key})
        return self.calculations[key]


def add_financials(builder, rows, cutoff, observed_at):
    by_basis = {}
    for row in select_slice(rows, cutoff):
        data = row.model_dump(exclude={"method", "state", "reason", "source"})
        if row.metric_id == "shares":
            data["unit"] = "shares"
        fact = builder.fact(**data, source_id=FINANCIAL_SOURCE[row.source], observed_at=observed_at,
                            source_ref=row.revision)
        group = (row.metric_id, row.currency, row.standard, row.source)
        by_basis.setdefault(group, []).append(fact)
    trailing = {}
    for (metric, _, _, _), items in by_basis.items():
        if metric not in {*FLOW, "diluted_eps"}:
            continue
        annual = {row.period_end: row for row in items if 325 <= duration(row) <= 390}
        quarter = {row.period_end: row for row in items if 65 <= duration(row) <= 122}
        if metric in FLOW:
            for current in sorted((row for row in items if row.period_start), key=lambda row: row.period_end):
                if current.period_end in quarter:
                    continue
                preceding = [row for row in items if row.period_start == current.period_start
                             and 65 <= (current.period_end - row.period_end).days <= 122]
                if len(preceding) == 1 and duration(current) <= 390:
                    prior = preceding[0]
                    quarter[current.period_end] = builder.calc("cumulative_difference_v1", metric, [current, prior],
                        period_start=prior.period_end + timedelta(days=1), period_end=current.period_end,
                        currency=current.currency, unit=current.unit)
        half = {row.period_end: row for row in items if 150 <= duration(row) <= 210}
        for count, values in ((4, quarter), (2, half)):
            ordered = sorted(values.values(), key=lambda row: row.period_end)
            for i in range(count, len(ordered) + 1):
                tail = ordered[i-count:i]
                end = tail[-1].period_end
                if end in annual or not all(right.period_start == left.period_end + timedelta(days=1)
                                            for left, right in zip(tail, tail[1:])):
                    continue
                annual[end] = builder.calc("trailing_sum_v1", f"{metric}_ttm", tail,
                    period_start=tail[0].period_start, period_end=end, currency=tail[0].currency, unit=tail[0].unit)
        trailing.setdefault(metric, []).extend(annual.values())
    return trailing


def add_estimates(builder, rows, info, cutoff, observed_at, allowed):
    groups = {}
    for row in sorted(rows, key=lambda item: item["available_at"], reverse=True):
        tags = row["labels"]
        if (row["source"] not in allowed or row.get("currency") != info.currency
                or tags.get("period_kind") != "annual" or tags.get("eps_basis") != "diluted"
                or not tags.get("firm") or not row.get("period") or "eps" not in row["numbers"]):
            continue
        end = datetime.fromisoformat(row["period"]).date()
        available = datetime.fromisoformat(row["available_at"])
        if cutoff.date() <= end <= cutoff.date() + timedelta(days=730) and available <= cutoff:
            groups.setdefault(end, {}).setdefault(tags["firm"], row)
    for end, records in sorted(groups.items())[:3]:
        if len(records) < 2:
            continue
        args = [builder.fact(metric_id="consensus_eps_contribution", value=row["numbers"]["eps"], unit="per_share",
                             currency=info.currency, period_end=end, available_at=row["available_at"],
                              observed_at=observed_at, source_id=row["source"], **record_provenance(row))
                for row in records.values()]
        builder.calc("consensus_median_v1", "consensus_eps", args, period_end=end, currency=info.currency, unit="per_share")


def add_price(builder, info, quotes, cutoff, allowed, gaps):
    data = quotes.data or {}
    source = data.get("source")
    if source not in policy.PRICE_SOURCES[info.market] or source not in allowed or not quotes.coverage.data_as_of:
        gaps.append(Gap(stage="profile", code=quotes.coverage.reason or "no_approved_quote", metric_id="close_per_share"))
        return None
    last = max((row for row in data.get("quotes", ()) if row[1] <= finance.millis(cutoff)), key=lambda row: row[1], default=None)
    if not last:
        gaps.append(Gap(stage="profile", code="no_confirmed_quote", metric_id="close_per_share"))
        return None
    stamp = datetime.fromtimestamp(last[1] / 1000, UTC)
    day = stamp.astimezone(ZoneInfo(finance.TZ[info.market])).date()
    if quotes.coverage.state == "stale" or cutoff - stamp > timedelta(days=8):
        gaps.append(Gap(stage="profile", code="stale_quote", metric_id="close_per_share"))
    amount = Decimal(last[2])
    if not amount.is_finite() or amount <= 0:
        gaps.append(Gap(stage="profile", code="invalid_quote", metric_id="close_per_share"))
        return None
    if source == "yahoo" and (data.get("splits") is None or any(
        at > stamp.timestamp() and Decimal(ratio) != 1 for at, ratio in data["splits"]
    )):
        gaps.append(Gap(stage="profile", code="quote_split_basis_unverified", metric_id="close_per_share"))
        return None
    return builder.fact(metric_id="close_per_share", value=amount, unit="per_share", currency=info.currency,
                         valuation_date=day, available_at=stamp, observed_at=quotes.coverage.data_as_of, source_id=source)


def issuer_conflict(rows, value):
    latest = {}
    for row in sorted(rows, key=lambda item: item["available_at"], reverse=True):
        latest.setdefault(row["source_id"], row)
    readings = [value(row) for row in latest.values()]
    return len(readings) > 1 and max(readings) - min(readings) > max(map(abs, readings)) * Decimal("0.001")


def record_provenance(row):
    # This digest confirms the normalized source row, not the upstream raw document bytes.
    return {"source_ref": row["record_id"], "record_url": row.get("url"), "record_sha256": store.digest(row)}


def add_issuer_valuation(builder, info, records, cutoff, observed_at, allowed, gaps):
    if not info.issuer_id:
        return
    candidates, profits, rates = [], [], []
    market, scope = info.market, f"{info.market}:{info.code}"
    current_day = cutoff.astimezone(ZoneInfo(finance.TZ[market])).date()
    for row in records:
        tags = row["labels"]
        if row["source"] not in allowed or tags.get("kind") not in {"market_cap", "net_income_ttm", "fx"}:
            continue
        kind = tags["kind"]
        if row["scope"] not in ({market, scope} if kind == "fx" else {scope}):
            continue
        available = datetime.fromisoformat(row["available_at"])
        value = finance.num(row["numbers"].get("value"))
        if available > cutoff or value is None or (kind != "net_income_ttm" and value <= 0):
            continue
        common = dict(value=value, available_at=available, observed_at=observed_at, source_id=row["source"],
                      **record_provenance(row))
        if kind == "fx":
            pair = tags.get("base"), tags.get("quote")
            if row.get("event_date") and None not in pair:
                rates.append(dict(common, metric_id="verified_fx_rate", unit=f"fx:{pair[0]}/{pair[1]}",
                                  valuation_date=date.fromisoformat(row["event_date"])))
            continue
        if tags.get("issuer") != info.issuer_id or tags.get("basis") != "issuer_total" or not row.get("currency"):
            continue
        common.update(unit="currency", currency=row["currency"], standard=info.issuer_id)
        if kind == "market_cap" and row.get("event_date"):
            day = date.fromisoformat(row["event_date"])
            bounds = indicator_clock.session(market, day)
            if 0 <= (current_day-day).days <= 8 and bounds and bounds[-1][1] <= finance.millis(available):
                candidates.append(dict(common, metric_id="verified_issuer_market_cap", valuation_date=day))
        elif kind == "net_income_ttm" and row.get("period") and tags.get("period_start"):
            period_start, period_end = date.fromisoformat(tags["period_start"]), date.fromisoformat(row["period"])
            if 325 <= finance.duration(period_start, period_end) <= 390 and period_end < available.date():
                profits.append(dict(common, metric_id="verified_issuer_profit_ttm", period_start=period_start, period_end=period_end))
    cap = max(candidates, key=lambda row: (row["valuation_date"], row["available_at"]), default=None)
    if cap is None:
        return
    comparable_caps = [row for row in candidates if (row["valuation_date"], row["currency"]) ==
                       (cap["valuation_date"], cap["currency"])]
    if issuer_conflict(comparable_caps, lambda row: row["value"]):
        for row in comparable_caps:
            builder.fact(**row)
        gaps.append(Gap(stage="valuation", code="issuer_valuation_source_conflict", metric_id=cap["metric_id"]))
        return
    profit = max((entry for entry in profits if entry["available_at"] <= cap["available_at"]
                  and 0 <= (cap["valuation_date"]-entry["period_end"]).days <= 365),
                 key=lambda row: (row["period_end"], row["available_at"]), default=None)
    if profit is None:
        return
    comparable_profits = [row for row in profits if (row["period_start"], row["period_end"], row["currency"]) ==
                          (profit["period_start"], profit["period_end"], profit["currency"]) and row["available_at"] <= cap["available_at"]]
    if issuer_conflict(comparable_profits, lambda row: row["value"]):
        for row in comparable_profits:
            builder.fact(**row)
        gaps.append(Gap(stage="valuation", code="issuer_valuation_source_conflict", metric_id=profit["metric_id"]))
        return
    if profit["value"] <= 0:
        builder.fact(**cap)
        builder.fact(**profit)
        gaps.append(Gap(stage="valuation", code="issuer_valuation_nonpositive_profit", metric_id="pe_issuer_cap_ttm"))
        return
    rate = None
    if cap["currency"] != profit["currency"]:
        pairs = {f'fx:{cap["currency"]}/{profit["currency"]}', f'fx:{profit["currency"]}/{cap["currency"]}'}
        comparable_rates = [entry for entry in rates if entry["valuation_date"] == cap["valuation_date"] and entry["unit"] in pairs]
        rate = max(comparable_rates, key=lambda row: row["available_at"], default=None)
        if rate is None:
            return
        direct = f'fx:{cap["currency"]}/{profit["currency"]}'
        if issuer_conflict(comparable_rates, lambda row: row["value"] if row["unit"] == direct else 1/row["value"]):
            for row in comparable_rates:
                builder.fact(**row)
            gaps.append(Gap(stage="valuation", code="issuer_valuation_source_conflict", metric_id=rate["metric_id"]))
            return
    cap_fact, earnings = builder.fact(**cap), builder.fact(**profit)
    args = [cap_fact, earnings]
    if rate:
        converted = builder.calc("convert_issuer_cap_v1", "verified_cap_in_profit_currency", [cap_fact, builder.fact(**rate)],
                                 unit="currency", currency=earnings.currency, valuation_date=cap_fact.valuation_date)
        args = [converted, earnings, cap_fact]
    return builder.calc("verified_issuer_pe_v1", "pe_issuer_cap_ttm", args, unit="multiple", valuation_date=cap_fact.valuation_date,
                        period_start=earnings.period_start, period_end=earnings.period_end)


def add_pe_percentile(builder, info, current, records, observed_at, allowed, gaps):
    cap = builder.facts[current.input_ids[-1 if len(current.input_ids) == 3 else 0]]
    known_by = max(builder.facts[key].available_at for key in current.input_ids if key in builder.facts)
    if len(current.input_ids) == 3:
        exchange = builder.calculations[current.input_ids[0]]
        known_by = max(known_by, builder.facts[exchange.input_ids[1]].available_at)
    groups = {}
    for row in records:
        tags = row["labels"]
        if (row["source"] not in allowed or row["scope"] != f"{info.market}:{info.code}" or row.get("currency") is not None
                or tags.get("issuer") != cap.standard or tags.get("basis") != "issuer_total"
                or tags.get("method") != ISSUER_PE_METHOD or tags.get("timing") != "as_published" or not row.get("event_date")):
            continue
        day = date.fromisoformat(row["event_date"])
        period = month_index(day)
        if not 1 <= month_index(current.valuation_date) - period <= PE_HISTORY_MONTHS:
            continue
        bounds = indicator_clock.session(info.market, day)
        available = datetime.fromisoformat(row["available_at"])
        value = finance.num(row["numbers"].get("value"))
        if not bounds or available > known_by or bounds[-1][1] > finance.millis(available) or value is None or value <= 0:
            continue
        if any(indicator_clock.session(info.market, day + timedelta(days=i))
               for i in range(1, monthrange(day.year, day.month)[1]-day.day+1)):
            continue
        cohort = groups.setdefault(row["source"], {})
        old = cohort.get(period)
        if old is None or available > old["available_at"]:
            cohort[period] = dict(metric_id="verified_historical_issuer_pe", unit="multiple", standard=cap.standard,
                                  valuation_date=day, value=value, available_at=available, observed_at=observed_at,
                                  source_id=row["source"], **record_provenance(row))
    if not groups or max(map(len, groups.values())) < PE_HISTORY_MINIMUM:
        gaps.append(Gap(stage="valuation", code="issuer_valuation_history_insufficient", metric_id="pe_issuer_percentile_3y"))
        return
    # Keep a single provider series; no splicing when any month is missing.
    chosen = min(groups, key=lambda source: (-len(groups[source]), source))
    history = [builder.fact(**entry) for _, entry in sorted(groups[chosen].items())]
    builder.calc("issuer_pe_percentile_v1", "pe_issuer_percentile_3y", [current, *history], unit="percent",
                 valuation_date=current.valuation_date, period_start=history[0].valuation_date, period_end=history[-1].valuation_date)


def build(info, financial, quotes, estimates, cutoff, allowed, observed_at, *, verified_per_share=False,
          valuation_records=(), valuation_history=()):
    builder = Builder()
    gaps = []
    rows = [row for row in finance.observations(financial)
            if FINANCIAL_SOURCE.get(row.source) in allowed and row.available_at and row.period_end]
    trailing = add_financials(builder, rows, cutoff, financial.coverage.data_as_of) if financial.coverage.data_as_of else {}
    for metric in FLOW:
        if not trailing.get(metric):
            gaps.append(Gap(stage="financials", code=financial.coverage.reason or "verified_period_missing", metric_id=metric))
    if financial.coverage.state == "stale":
        gaps.append(Gap(stage="financials", code="stale_financials"))
    add_estimates(builder, estimates, info, cutoff, observed_at, allowed)
    if not any(row.metric_id == "consensus_eps" for row in builder.calculations.values()):
        gaps.append(Gap(stage="estimates", code="no_comparable_approved_consensus", metric_id="consensus_eps"))
    price = add_price(builder, info, quotes, cutoff, allowed, gaps)
    # Valuation must use EPS already available at the close, with no split across the EPS and price basis.
    if price and not verified_per_share:
        gaps.append(Gap(stage="valuation", code="instrument_per_share_basis_unverified"))
    actions_permitted = info.market != "CN" or "eastmoney" in policy.retained_sources("CN", "filings")
    if (price and verified_per_share and actions_permitted and quotes.data.get("splits") is not None
            and not any(item.metric_id == "close_per_share" for item in gaps)):
        at_close = add_financials(builder, rows, price.available_at, financial.coverage.data_as_of)
        zone = ZoneInfo(finance.TZ[info.market])
        splits = [datetime.fromtimestamp(at, zone).date() for at, _ in quotes.data["splits"]]
        possible = [row for row in at_close.get("diluted_eps", ()) if row.value > 0 and row.currency == price.currency
                    and row.period_end <= price.valuation_date and (price.valuation_date - row.period_end).days <= 180
                    and not any(row.period_start <= when <= price.valuation_date for when in splits)]
        if possible:
            eps = max(possible, key=lambda item: item.period_end)
            builder.calc("pe_per_share_v1", "pe_ttm", [price, eps], unit="multiple",
                         period_end=eps.period_end, valuation_date=price.valuation_date)
        book = max((row for row in builder.facts.values() if row.metric_id == "book_per_share" and row.value > 0
                    and row.currency == price.currency and row.available_at <= price.available_at
                    and row.period_end <= price.valuation_date and (price.valuation_date-row.period_end).days <= 365
                    and not any(row.period_end < when <= price.valuation_date for when in splits)),
                   key=lambda item: (item.period_end, item.available_at), default=None)
        if book:
            builder.calc("pb_per_share_v1", "pb", [price, book], unit="multiple",
                         period_end=book.period_end, valuation_date=price.valuation_date)
    for metric, reason in (("pe_ttm", "pe_inputs_unverified"), ("pb", "pb_inputs_unverified")):
        if not any(item.metric_id == metric for item in builder.calculations.values()):
            gaps.append(Gap(stage="valuation", code=reason, metric_id=metric))
    issuer_pe = add_issuer_valuation(builder, info, valuation_records, cutoff, observed_at,
                                     allowed & policy.retained_sources(info.market, "valuation_inputs"), gaps)
    if issuer_pe:
        add_pe_percentile(builder, info, issuer_pe, valuation_history, observed_at,
                          allowed & policy.retained_sources(info.market, "valuation_history"), gaps)
    profit = max(trailing.get("net_income_attributable", ()), key=lambda row: row.period_end, default=None)
    cash = max(trailing.get("operating_cash_flow", ()), key=lambda row: row.period_end, default=None)
    if (cash and profit and profit.value > 0 and cash.currency == profit.currency
            and (cash.period_start, cash.period_end) == (profit.period_start, profit.period_end)):
        builder.calc("cash_to_profit_v1", "cash_to_profit", [cash, profit], unit="percent",
                     period_start=cash.period_start, period_end=cash.period_end)
    else:
        gaps.append(Gap(stage="risk", code="cash_profit_basis_unverified", metric_id="cash_to_profit"))
    sources = {policy.PRIMARY[info.market], *(item.source_id for item in builder.facts.values())}
    snapshot = ResearchSnapshot(instrument=Target(market=info.market, code=info.code), name=info.name, currency=info.currency,
        as_of=cutoff, policy_revision=policy.REVISION, sources=sorted(sources),
        evidence=list(builder.facts.values()), calculations=list(builder.calculations.values()), gaps=gaps)
    verify(snapshot)
    return snapshot


async def freeze_inputs(target, as_of, key):
    def finances_allowed():
        return policy.PRIMARY[target.market] in policy.retained_sources(target.market, "financials")

    def prices_allowed():
        return bool(policy.PRICE_SOURCES[target.market] & policy.retained_sources(target.market, "daily_prices"))

    if key:
        data = await center.f10_snapshot(target.market, target.code, key)
        if "instrument" not in data or "quote_scope" not in data:
            raise cache.ExpiredSnapshot
        info = Company.model_validate(data["instrument"])
        cutoff = datetime.fromisoformat(data["as_of"])
        if as_of and as_of != cutoff:
            raise InvalidEvidence("snapshot_time_mismatch")

        async def bound(id_field, coverage_field, dataset, scope):
            status = Coverage.model_validate(data[coverage_field])
            if not data[id_field]:
                return cache.Batch(None, status)
            docs = await asyncio.to_thread(cache.snapshot, data[id_field], dataset, scope)
            return cache.Batch(docs, status, data[id_field])

        financial, quotes = await asyncio.gather(
            bound("financials", "financial_coverage", data["financial_dataset"], info.code) if finances_allowed()
            else asyncio.sleep(0, result=cache.missing("Financials", "permission_denied", "source_not_enabled")),
            bound("quotes", "valuation_coverage", "valuation", data["quote_scope"]) if prices_allowed()
            else asyncio.sleep(0, result=cache.missing("Daily prices", "permission_denied", "source_not_enabled")),
        )
        return info, financial, quotes, cutoff, data.get("verified_per_share_basis", False)
    info, metadata = await finance.company(target.market, target.code)
    financial, quotes = await asyncio.gather(
        finance.financials(info, metadata) if finances_allowed()
        else asyncio.sleep(0, result=cache.missing("Financials", "permission_denied", "source_not_enabled")),
        finance.quote_data(info) if prices_allowed()
        else asyncio.sleep(0, result=cache.missing("Daily prices", "permission_denied", "source_not_enabled")),
    )
    return info, financial, quotes, as_of, finance.verified_per_share_basis(info.market, metadata)


async def collect(target, as_of, allowed, key=None):
    if policy.PRIMARY[target.market] not in (allowed & policy.retained_sources(target.market, "identity")):
        raise InputRevoked
    info, financial, quotes, cutoff, share_basis = await freeze_inputs(target, as_of, key)
    market = target.market
    scope = f"{market}:{info.code}"

    async def approved_records(dataset, scope, limit, *, history=False):
        eligible = allowed & policy.retained_sources(market, dataset)
        if not eligible:
            return []
        try:
            return await asyncio.to_thread(institution.records, dataset, scope, cutoff, limit, history,
                                           allowed_sources=eligible)
        except knowledge_store.KnowledgeUnavailable:
            return []

    estimates, valuations, fx, valuation_history = await asyncio.gather(
        approved_records("consensus", scope, 250, history=True),
        approved_records("valuation_inputs", scope, 200),
        approved_records("valuation_inputs", market, 200),
        approved_records("valuation_history", scope, 500),
    )
    if quotes.data and quotes.data.get("source") not in policy.retained_sources(market, "daily_prices"):
        quotes = cache.missing("Daily prices", "permission_denied", "source_not_enabled")
    return await asyncio.to_thread(build, info, financial, quotes, estimates, cutoff, allowed, finance.utcnow(),
                                   verified_per_share=share_basis, valuation_records=[*valuations, *fx],
                                   valuation_history=valuation_history)


def sections(snapshot):
    facts = verify(snapshot)
    groups = {
        "profile": {"close_per_share"}, "financials": {*FLOW, "diluted_eps", "equity_attributable", *(f"{key}_ttm" for key in FLOW)},
        "estimates": {"consensus_eps"}, "valuation": {"pe_ttm", "pb", "pe_issuer_cap_ttm", "pe_issuer_percentile_3y",
                                                    "verified_issuer_market_cap", "verified_issuer_profit_ttm", "verified_fx_rate"},
        "risk": {"cash_to_profit"},
    }
    results = []
    for stage in STAGES:
        gaps = [gap for gap in snapshot.gaps if gap.stage == stage or stage == "report"]
        selected = [key for key, item in facts.items() if item.metric_id in groups.get(stage, ())]
        results.append(StageResult(stage=stage, status="incomplete" if gaps else "complete",
                                   gaps=gaps, references=selected if stage != "report" else []))
    return results


def highlights(snapshot, stages):
    values = verify(snapshot)
    summary = {}
    for stage in stages:
        latest = {}
        for key in stage.references:
            item = values[key]
            anchor = (item.valuation_date or date.min, item.period_end or date.min)
            length = duration(item)
            period = "quarter" if 65 <= length <= 122 else "half" if 150 <= length <= 210 else "year" if length >= 325 else "point"
            source = getattr(item, "source_id", "") if policy.evidence_dataset(item.metric_id) == "valuation_inputs" else ""
            group = item.metric_id, item.currency, getattr(item, "formula", ""), item.unit, period, source
            known = latest.get(group)
            if known is None or anchor > known[0]:
                latest[group] = (anchor, key, item)
        if latest:
            summary[stage.stage] = [{"reference": key, "metric_id": item.metric_id, "value": str(item.value),
                                     "unit": item.unit, "currency": item.currency,
                                     "period_end": item.period_end.isoformat() if item.period_end else None,
                                     "valuation_date": item.valuation_date.isoformat() if item.valuation_date else None}
                                    for _, key, item in latest.values()]
    return summary
