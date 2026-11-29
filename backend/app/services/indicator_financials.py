"""Point-in-time financial series aligned to market bars, never to statement end dates."""
import asyncio
from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timezone
from urllib.parse import urlencode

import httpx
import numpy as np

from app.services.indicator_catalog import curve, definition
from app.services.indicator_clock import bar_bounds
from app.services.market_gateway import Instrument, parse_expression
from app.services.research_events import cached, official_data

# Candidate XBRL tags are sorted by accounting preference, with issuer-specific gaps left empty.
TAGS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "Revenue"),
    "cost": ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfSales"),
    "gross": ("GrossProfit",),
    "operating": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "income": ("NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "ProfitLoss"),
    "interest": ("InterestExpenseNonOperating", "InterestExpense", "InterestAndDebtExpense"),
    "tax": ("IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"),
    "pre_tax": ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments", "ProfitLossBeforeTax"),
    "research": ("ResearchAndDevelopmentExpense",),
    "sga": ("SellingGeneralAndAdministrativeExpense",),
    "depreciation": ("DepreciationDepletionAndAmortization", "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment"),
    "ocf": ("NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"),
    "investing": ("NetCashProvidedByUsedInInvestingActivities", "CashFlowsFromUsedInInvestingActivities"),
    "financing": ("NetCashProvidedByUsedInFinancingActivities", "CashFlowsFromUsedInFinancingActivities"),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "dividends": ("PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "DividendsPaid"),
    "buybacks": ("PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"),
    "stock_comp": ("ShareBasedCompensation",),
    "eps": ("EarningsPerShareDiluted", "EarningsPerShareBasic", "DilutedEarningsLossPerShare", "BasicEarningsLossPerShare"),
    "assets": ("Assets",),
    "current_assets": ("AssetsCurrent", "CurrentAssets"),
    "liabilities": ("Liabilities",),
    "current_liab": ("LiabilitiesCurrent", "CurrentLiabilities"),
    "equity": ("StockholdersEquity", "EquityAttributableToOwnersOfParent", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"),
    "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"),
    "inventory": ("InventoryNet", "Inventories"),
    "receivables": ("AccountsReceivableNetCurrent", "TradeAndOtherCurrentReceivables"),
    "payables": ("AccountsPayableCurrent", "TradeAndOtherCurrentPayables"),
    "ppe": ("PropertyPlantAndEquipmentNet", "PropertyPlantAndEquipment"),
    "goodwill": ("Goodwill",),
    "short_debt": ("LongTermDebtCurrent", "ShortTermBorrowings", "CurrentBorrowings"),
    "long_debt": ("LongTermDebtNoncurrent", "NoncurrentBorrowings", "LongTermDebtAndFinanceLeaseObligationsNoncurrent"),
    "shares": ("EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding", "NumberOfSharesOutstanding"),
}
BALANCE = {"assets", "current_assets", "liabilities", "current_liab", "equity", "cash", "inventory", "receivables",
           "payables", "ppe", "goodwill", "short_debt", "long_debt", "shares"}

METRICS = {
    "Valuation": [
        ("pe_ttm", "市盈率 TTM", "P/E TTM", "市值 ÷ 最近四季归母净利润，或股价 ÷ 最近四季 EPS。"),
        ("pb", "市净率", "Price-to-Book", "市值 ÷ 最新归母权益，或股价 ÷ 每股净资产。"),
        ("ps_ttm", "市销率 TTM", "Price-to-Sales TTM", "市值 ÷ 最近四季营业收入。"),
        ("pocf", "市现率 TTM", "Price-to-Operating Cash Flow", "市值 ÷ 最近四季经营现金流。"),
        ("pfcf", "市价／自由现金流", "Price-to-Free Cash Flow", "市值 ÷ 最近四季自由现金流。"),
        ("ev_sales", "企业价值／营收", "EV-to-Sales", "企业价值 ÷ 最近四季营业收入。"),
        ("ev_ebit", "企业价值／息税前利润", "EV-to-EBIT", "企业价值 ÷ 最近四季经营利润。"),
        ("ev_ebitda", "企业价值／EBITDA", "EV-to-EBITDA", "企业价值 ÷ 最近四季（经营利润＋折旧摊销）。"),
        ("earnings_yield", "盈利收益率", "Earnings Yield", "最近四季归母盈利占市值比例。"),
        ("fcf_yield", "自由现金流收益率", "Free Cash Flow Yield", "最近四季自由现金流占市值比例。"),
        ("dividend_yield", "股息率 TTM", "Dividend Yield TTM", "最近四季派发普通股现金股利占市值的比例。"),
        ("buyback_yield", "股票回购收益率", "Share Buyback Yield", "最近四季股权回购支出占市值比例。"),
        ("market_cap", "历史市值", "Historical Market Capitalization", "当时股价乘当时已披露股本。"),
        ("enterprise_value", "历史企业价值", "Enterprise Value", "市值＋有息债务－现金及现金等价物。"),
    ],
    "Profitability": [
        ("gross_margin", "毛利率 TTM", "Gross Margin TTM", "毛利润占营业收入的比例。"),
        ("operating_margin", "营业利润率 TTM", "Operating Margin TTM", "经营利润占收入的比例。"),
        ("net_margin", "净利润率 TTM", "Net Profit Margin", "归母净利润占营业收入的比例。"),
        ("ebitda_margin", "EBITDA 利润率", "EBITDA Margin", "折旧摊销前经营利润占收入的比例。"),
        ("roe", "净资产收益率", "Return on Equity", "年度利润除以期初、期末权益平均值。"),
        ("roa", "总资产收益率", "Return on Assets", "年度净利润除以平均总资产。"),
        ("roic", "投入资本回报率", "Return on Invested Capital", "税后经营利润除以权益、有息债务减现金后的资本。"),
        ("asset_turnover", "总资产周转率", "Asset Turnover", "年度收入相对两期平均总资产。"),
        ("inventory_turnover", "存货周转率", "Inventory Turnover", "年度营业成本除以平均存货。"),
        ("receivables_turnover", "应收账款周转率", "Receivables Turnover", "年度收入相对平均应收账款。"),
        ("payables_turnover", "应付账款周转率", "Payables Turnover", "年度成本相对平均应付账款。"),
        ("fixed_turnover", "固定资产周转率", "Fixed Asset Turnover", "年度营业收入除以平均固定资产。"),
        ("interest_cover", "利息保障倍数", "Interest Coverage", "年度经营利润可覆盖利息费用的倍数。"),
        ("effective_tax", "实际税率", "Effective Tax Rate", "所得税支出占税前利润比例。"),
        ("research_ratio", "研发费用率", "R&D Intensity", "年度研发支出占营业收入比例。"),
        ("sga_ratio", "销售管理费用率", "SG&A Intensity", "销售和管理费用相对总体营业收入。"),
    ],
    "Growth": [
        ("revenue_yoy", "单季营收同比", "Quarterly Revenue YoY", "单季收入相对上年同季的变化。"),
        ("income_yoy", "单季归母净利同比", "Quarterly Net Income YoY", "归母净利润相对上年同季的变化。"),
        ("eps_yoy", "单季 EPS 同比", "Quarterly EPS YoY", "每股盈利相对上年同季的变化。"),
        ("gross_yoy", "单季毛利同比", "Quarterly Gross Profit YoY", "毛利相对上年同季的变化。"),
        ("operating_yoy", "单季营业利润同比", "Quarterly Operating Income YoY", "经营利润相对上年同季的变化。"),
        ("ocf_yoy", "单季经营现金流同比", "Quarterly Operating Cash Flow YoY", "经营现金流相对上年同季的变化。"),
        ("fcf_yoy", "单季自由现金流同比", "Quarterly Free Cash Flow YoY", "经营现金流扣减资本开支后的当季值相对去年。"),
        ("revenue_qoq", "营收环比", "Quarterly Revenue QoQ", "本季收入相对前一披露季度的变化。"),
        ("income_qoq", "净利润环比", "Quarterly Income QoQ", "本季归母净利润相对前一披露季度。"),
        ("assets_yoy", "资产同比", "Total Assets YoY", "报告期资产相对同年周期的上年数值变化。"),
        ("equity_yoy", "股东权益同比", "Equity YoY", "报告期权益相对上年同季度变化。"),
        ("inventory_yoy", "存货同比", "Inventory YoY", "存货相对上年同季度的增长幅度。"),
        ("dilution_yoy", "股本稀释率", "Shares Outstanding YoY", "公开股本相对上年同期变化。"),
    ],
    "Cash Flow": [
        ("ocf", "经营现金流 TTM", "Operating Cash Flow TTM", "已披露最近四季经营现金流总和。"),
         ("fcf", "自由现金流 TTM", "Free Cash Flow TTM", "经营现金流扣除已披露的资本开支。"),
         ("capex", "资本开支 TTM", "Capital Expenditure TTM", "近四季购建生产性长期资产的现金支出。"),
        ("investing", "投资现金流 TTM", "Investing Cash Flow TTM", "最近四季度投资活动产生的净现金流。"),
        ("financing", "筹资现金流 TTM", "Financing Cash Flow TTM", "最近四季度筹资产生的净现金流。"),
        ("dividends", "现金分红 TTM", "Cash Dividends TTM", "最近四季度的普通股分红现金支出。"),
        ("cash", "现金及等价物", "Cash and Equivalents", "最新公开资产负债表上的现金及等价物。"),
        ("operating_cash_margin", "经营现金流利润率", "Operating Cash Flow Margin", "经营活动现金流占年度收入比例。"),
        ("fcf_margin", "自由现金流利润率", "Free Cash Flow Margin", "自由现金流占年度收入比例。"),
        ("capex_intensity", "资本开支强度", "Capex-to-Revenue", "年度资本开支占收入比例。"),
        ("cash_conversion", "利润现金转化", "Operating Cash-to-Income", "经营现金流相对已披露净利润的倍数。"),
        ("dividend_payout", "现金分红支付率", "Dividend Payout Ratio", "已支付股利相对年度盈利的比例。"),
        ("capex_cover", "资本开支覆盖率", "Capex Coverage Ratio", "经营活动现金流相对资本开支的倍数。"),
        ("sbc_ratio", "股权激励费用率", "Stock Compensation to Sales", "股份支付费用占最近四季收入比例。"),
    ],
    "Balance Sheet": [
        ("current_ratio", "流动比率", "Current Ratio", "流动资产除以流动负债。"),
        ("quick_ratio", "速动比率", "Quick Ratio", "流动资产扣除存货后除以流动负债。"),
        ("cash_ratio", "现金比率", "Cash Ratio", "现金及等价物相对流动负债。"),
        ("debt_equity", "有息债务／权益", "Interest-Bearing Debt to Equity", "短期及长期有息债务除以当前权益。"),
        ("liability_ratio", "资产负债率", "Liabilities to Assets", "总负债占总资产比例。"),
        ("net_debt", "净债务", "Net Debt", "有息债务减现金及等价物。"),
        ("working_capital", "营运资本", "Working Capital", "流动资产减流动负债。"),
        ("tangible_equity", "有形权益（扣除商誉）", "Equity Net of Goodwill", "股东权益扣除最新披露商誉。"),
        ("cash_assets", "现金占总资产比重", "Cash-to-Assets", "现金及等价物除以披露的总资产。"),
        ("inventory_days", "存货周转天数", "Days Inventory Outstanding", "365 天除以存货周转率。"),
        ("receivable_days", "应收账款天数", "Days Sales Outstanding", "365 天除以应收账款周转率。"),
        ("payable_days", "应付账款天数", "Days Payables Outstanding", "365 天除以应付账款周转率。"),
        ("cash_cycle", "现金转换周期", "Cash Conversion Cycle", "存货天数＋应收天数－应付天数。"),
        ("book_per_share", "每股净资产", "Book Value per Share", "股东权益除以已披露普通股股本。"),
    ],
}


def manifests():
    for kind, entries in METRICS.items():
        for key, zh, en, desc in entries:
            yield definition(f"fin_{key}", zh, en, kind, desc + " 按披露日生效，缺失保留为空。", [],
                             [curve("value", en, lineStyle="solid")], provider="Statements", category="Financials",
                             markets=["US", "CN"], timeframes=["1D", "1W", "1M"], description_en=f"{en}; available only after disclosure.",
                             aliases=[key.replace("_", " "), {"pe_ttm": "PE", "pb": "PB", "ps_ttm": "PS"}.get(key, en)])


def safe_ratio(a, b, positive=False):
    if a is None or b is None or b == 0 or positive and b < 0:
        return None
    return float(a / b)


def scale(value, amount):
    return None if value is None else value * amount


def difference(*values):
    return values[0] - sum(values[1:]) if all(x is not None for x in values) else None


def aggregate(*values):
    return sum(values) if all(x is not None for x in values) else None


def growth(current, previous):
    return scale(safe_ratio(difference(current, previous), abs(previous) if previous is not None else None), 100)


def bar_day(bar, market, timeframe):
    stamp = bar.timestamp
    if timeframe != "1D" and (bounds := bar_bounds((market,), timeframe, stamp)):
        stamp = min(bounds[1], int(datetime.now(timezone.utc).timestamp() * 1000))
    return date.fromordinal(date(1970, 1, 1).toordinal() + stamp // 86_400_000)


def sec_observations(facts):
    releases = defaultdict(list)
    for field, tags in TAGS.items():
        candidates = {}
        for source in ("us-gaap", "ifrs-full", "dei"):
            namespace = facts.get(source, {})
            for tag in tags:
                units = namespace.get(tag, {}).get("units", {})
                unit = "shares" if field == "shares" else "USD/shares" if field == "eps" else "USD"
                for entry in units.get(unit, ()):
                    if entry.get("form") not in {"10-Q", "10-K", "10-K/A", "10-Q/A", "20-F", "40-F", "6-K"}:
                        continue
                    try:
                        end, known = date.fromisoformat(entry["end"]), date.fromisoformat(entry["filed"])
                        start = date.fromisoformat(entry["start"]) if field not in BALANCE else None
                        if known < end or start and (end - start).days not in range(45, 391):
                            continue
                        value = float(entry["val"])
                        if not np.isfinite(value):
                            continue
                        candidates.setdefault((known, end, start), value)
                    except (KeyError, ValueError, TypeError):
                        continue
        for (known, end, start), value in candidates.items():
            releases[known].append((field, end, start, value))
    return releases


def _trailing(periods, end, field, calendar_year=False):
    by_end = defaultdict(list)
    for (last, first), value in periods.items():
        if last <= end and first is not None and (end - last).days <= 480:
            by_end[last].append(((last-first).days, first, value))
    quarter = {}
    for last, options in sorted(by_end.items()):
        short = [item for item in options if 55 <= item[0] <= 122]
        if short:
            quarter[last] = min(short, key=lambda item: abs(item[0] - 90))[2]
        elif field != "eps" or calendar_year:
            prior = [date_ for date_ in by_end if 65 <= (last - date_).days <= 125]
            if prior:
                prev = max(prior)
                possible = [(size, value - periods[(prev, first)]) for size, first, value in options if (prev, first) in periods]
                if possible:
                    quarter[last] = min(possible)[1]
    annual = [(end - last, value) for last, options in by_end.items() for size, _, value in options if 325 <= size <= 385]
    closes = [key for key in sorted(quarter) if (end-key).days <= 385]
    last_four = closes[-4:]
    if calendar_year and end.month != 12:
        first = end.replace(month=1, day=1)
        prior = end.replace(year=end.year - 1)
        previous_first = first.replace(year=prior.year)
        ttm = aggregate(periods.get((end, first)),
                        difference(periods.get((prior.replace(month=12, day=31), previous_first)),
                                   periods.get((prior, previous_first))))
    elif (len(last_four) == 4 and (end - last_four[-1]).days <= 25
            and all(65 <= (right-left).days <= 125 for left, right in zip(last_four, last_four[1:]))):
        ttm = sum(quarter[key] for key in last_four)
    else:
        closest = min(annual, default=None)
        ttm = closest[1] if closest and closest[0].days <= 25 else None
    current = quarter.get(max(closes)) if closes and (end-max(closes)).days <= 25 else None
    previous = next((quarter[key] for key in reversed(closes) if 60 <= (end-key).days <= 125), None)
    year_ago = next((quarter[key] for key in reversed(closes) if 340 <= (end-key).days <= 385), None)
    return current, previous, year_ago, ttm


def _statement_snapshot(seen, end, *, calendar_year=False):
    balance = {}
    average = {}
    growths = {}
    for field in BALANCE:
        history = {last: value for (last, _), value in seen[field].items() if last <= end}
        if field == "shares":
            # A 10-Q cover page often gives a more recent share count than the balance sheet.
            history = {last: value for (last, _), value in seen[field].items() if (last-end).days <= 100}
        known = [key for key in history if (end-key).days <= 145]
        current = history[max(known)] if known else None
        year = next((history[key] for key in sorted(history, reverse=True) if 340 <= (end-key).days <= 385), None)
        balance[field] = current
        average[field] = scale(aggregate(current, year), .5)
        growths[field] = growth(current, year)
    quarterly = {field: _trailing(seen[field], end, field, calendar_year) for field in TAGS.keys() - BALANCE}
    account = {field: item[3] for field, item in quarterly.items()}
    if account["gross"] is None:
        account["gross"] = difference(account["revenue"], account["cost"])
    return account, balance, average, quarterly, growths


def _snapshot_metrics(snapshot, price):
    a, b, avg, q, growths = snapshot
    ratio = lambda x, y: safe_ratio(x, y, positive=True)
    pct = lambda x, y: scale(safe_ratio(x, y, positive=True), 100)
    mcap = price * b["shares"] if b["shares"] is not None else None
    debt = aggregate(b["short_debt"], b["long_debt"])
    net_debt = difference(debt, b["cash"])
    ev = aggregate(mcap, net_debt)
    ebitda = aggregate(a["operating"], a["depreciation"])
    fcf = difference(a["ocf"], a["capex"])
    rev, net = a["revenue"], a["income"]
    inventory_turn, receivable_turn, payable_turn = ratio(a["cost"], avg["inventory"]), ratio(rev, avg["receivables"]), ratio(a["cost"], avg["payables"])
    inv_days, recv_days, pay_days = ratio(365, inventory_turn), ratio(365, receivable_turn), ratio(365, payable_turn)
    tax = safe_ratio(a["tax"], a["pre_tax"], positive=True)
    return {
        "pe_ttm": ratio(mcap, net) if mcap is not None and net is not None else ratio(price, a["eps"]),
        "pb": ratio(mcap, b["equity"]), "ps_ttm": ratio(mcap, rev), "pocf": ratio(mcap, a["ocf"]),
        "pfcf": ratio(mcap, fcf), "ev_sales": ratio(ev, rev), "ev_ebit": ratio(ev, a["operating"]), "ev_ebitda": ratio(ev, ebitda),
        "earnings_yield": pct(net, mcap), "fcf_yield": pct(fcf, mcap), "dividend_yield": pct(a["dividends"], mcap),
        "buyback_yield": pct(a["buybacks"], mcap), "market_cap": mcap, "enterprise_value": ev,
        "gross_margin": pct(a["gross"], rev), "operating_margin": pct(a["operating"], rev), "net_margin": pct(net, rev),
        "ebitda_margin": pct(ebitda, rev), "roe": pct(net, avg["equity"]), "roa": pct(net, avg["assets"]),
        "roic": pct(scale(a["operating"], 1-tax) if tax is not None else None, aggregate(b["equity"], net_debt)),
        "asset_turnover": ratio(rev, avg["assets"]), "inventory_turnover": inventory_turn,
        "receivables_turnover": receivable_turn, "payables_turnover": payable_turn, "fixed_turnover": ratio(rev, avg["ppe"]),
        "interest_cover": ratio(a["operating"], a["interest"]), "effective_tax": scale(tax, 100),
        "research_ratio": pct(a["research"], rev), "sga_ratio": pct(a["sga"], rev),
        **{f"{field}_yoy": growth(q[field][0], q[field][2]) for field in ("revenue", "income", "eps", "gross", "operating", "ocf")},
        "fcf_yoy": growth(difference(q["ocf"][0], q["capex"][0]), difference(q["ocf"][2], q["capex"][2])),
        "revenue_qoq": growth(q["revenue"][0], q["revenue"][1]), "income_qoq": growth(q["income"][0], q["income"][1]),
        "assets_yoy": growths["assets"], "equity_yoy": growths["equity"], "inventory_yoy": growths["inventory"], "dilution_yoy": growths["shares"],
        **{key: a[key] for key in ("ocf", "capex", "investing", "financing", "dividends")},
        "cash": b["cash"], "fcf": fcf, "operating_cash_margin": pct(a["ocf"], rev), "fcf_margin": pct(fcf, rev),
        "capex_intensity": pct(a["capex"], rev), "cash_conversion": ratio(a["ocf"], net), "dividend_payout": pct(a["dividends"], net),
        "capex_cover": ratio(a["ocf"], a["capex"]), "sbc_ratio": pct(a["stock_comp"], rev),
        "current_ratio": ratio(b["current_assets"], b["current_liab"]), "quick_ratio": ratio(difference(b["current_assets"], b["inventory"]), b["current_liab"]),
        "cash_ratio": ratio(b["cash"], b["current_liab"]), "debt_equity": ratio(debt, b["equity"]),
        "liability_ratio": pct(b["liabilities"], b["assets"]), "net_debt": net_debt,
        "working_capital": difference(b["current_assets"], b["current_liab"]), "tangible_equity": difference(b["equity"], b["goodwill"]),
        "cash_assets": pct(b["cash"], b["assets"]), "inventory_days": inv_days, "receivable_days": recv_days,
        "payable_days": pay_days, "cash_cycle": difference(aggregate(inv_days, recv_days), pay_days),
        "book_per_share": ratio(b["equity"], b["shares"]),
    }


def point_in_time_series(releases, bars, split_rows=None, *, timeframe="1D"):
    keys = [key for rows in METRICS.values() for key, *_ in rows]
    seen = defaultdict(dict)
    ordered = sorted(releases)
    observations = {key: [] for key in keys}
    event_index, latest_end = 0, None
    statement, share_date = None, None
    for bar in bars:
        day = bar_day(bar, "US", timeframe)
        position = bisect_left(ordered, day)
        if position > event_index:
            for known in ordered[event_index:position]:
                for key, end, start, value in releases[known]:
                    seen[key][end, start] = value
                    latest_end = max(end, latest_end) if latest_end else end
            event_index = position
            anchor_end = max((end for end, start in seen["revenue"] if start is not None), default=latest_end)
            statement = _statement_snapshot(seen, anchor_end)
            share_date = max((end for end, _ in seen["shares"] if -100 <= (anchor_end-end).days <= 145), default=None)
        price = bar.close
        share_multiplier = 1.
        for split_day, factor in split_rows or ():
            if day < split_day:
                price *= factor  # Yahoo OHLC is split-normalized even when price adjustment is disabled.
            elif share_date and share_date < split_day:
                share_multiplier *= factor
        if statement and share_multiplier != 1.:
            account, balance, average, quarterly, growths = statement
            metrics = _snapshot_metrics((account, {**balance, "shares": balance["shares"] * share_multiplier},
                                         average, quarterly, growths), price)
        else:
            metrics = _snapshot_metrics(statement, price) if statement else {}
        for key in keys:
            observations[key].append(metrics.get(key))
    return observations


CN_COLUMNS = {
    "book_per_share": "BPS", "revenue_yoy": "DJD_TOI_YOY", "income_yoy": "DJD_DPNP_YOY",
    "revenue_qoq": "DJD_TOI_QOQ", "income_qoq": "DJD_DPNP_QOQ",
    "assets_yoy": "TA_YOYRATIO_PK", "equity_yoy": "EQUITY_YOYRATIO_PK", "roe": "ROEJQ", "roa": "ZZCJLL",
    "roic": "ROIC", "gross_margin": "XSMLL", "net_margin": "XSJLL",
    "effective_tax": "TAXRATE", "current_ratio": "LD", "quick_ratio": "SD", "cash_ratio": "XJLLB",
    "interest_cover": "INTSTCOVRATE", "liability_ratio": "ZCFZL", "inventory_turnover": "CHZZL",
    "receivables_turnover": "YSZKZZL", "payables_turnover": "ACCOUNTS_PAYABLE_TR", "asset_turnover": "TOAZZL",
    "fixed_turnover": "FIXED_ASSET_TR", "inventory_days": "CHZZTS", "receivable_days": "YSZKZZTS",
    "payable_days": "PAYABLE_TDAYS",
}

CN_STATEMENTS = {
    "RPT_F10_FINANCE_MAINFINADATA": {
        "revenue": "TOTALOPERATEREVE", "gross": "MLR", "income": "PARENTNETPROFIT", "operating": "OPERATE_PROFIT_PK",
        "ocf": "NETCASH_OPERATE_PK", "investing": "NETCASH_INVEST_PK", "financing": "NETCASH_FINANCE_PK",
        "eps": "EPSJB", "assets": "TOTAL_ASSETS_PK", "shares": "TOTAL_SHARE", "liabilities": "LIABILITY",
    },
    "RPT_DMSK_FN_INCOME": {
        "revenue": "TOTAL_OPERATE_INCOME", "cost": "OPERATE_COST", "operating": "OPERATE_PROFIT",
        "income": "PARENT_NETPROFIT", "pre_tax": "TOTAL_PROFIT", "tax": "INCOME_TAX", "research": "RESEARCH_EXPENSE",
        "interest": "FE_INTEREST_EXPENSE",
    },
    "RPT_DMSK_FN_BALANCE": {
        "assets": "TOTAL_ASSETS", "liabilities": "TOTAL_LIABILITIES", "inventory": "INVENTORY",
        "receivables": "ACCOUNTS_RECE", "payables": "ACCOUNTS_PAYABLE", "ppe": "FIXED_ASSET",
        "current_assets": "TOTAL_CURRENT_ASSETS", "current_liab": "TOTAL_CURRENT_LIAB", "equity": "TOTAL_PARENT_EQUITY",
        "goodwill": "GOODWILL", "short_debt": "SHORT_LOAN", "long_debt": "LONG_LOAN",
    },
    "RPT_DMSK_FN_CASHFLOW": {
        "ocf": "NETCASH_OPERATE", "investing": "NETCASH_INVEST", "financing": "NETCASH_FINANCE",
        "capex": "CONSTRUCT_LONG_ASSET", "cash": "END_CCE",
    },
}
CN_SUMMARY = next(iter(CN_STATEMENTS))


def _number(row, key):
    try:
        result = float(row.get(key))
        return result if np.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def china_point_in_time(reports, bars, *, timeframe="1D", dividends=()):
    eligible = defaultdict(list)
    for report, mapping in CN_STATEMENTS.items():
        for row in reports.get(report, ()):
            try:
                release = date.fromisoformat(row["NOTICE_DATE"][:10])
                end = date.fromisoformat(row["REPORT_DATE"][:10])
                revision = date.fromisoformat((row.get("UPDATE_DATE") or row["NOTICE_DATE"])[:10])
                if release >= end:
                    eligible[max(release, revision)].append((end, mapping, row))
            except (KeyError, TypeError, ValueError):
                continue
    ordered = sorted(eligible)
    result = {key: [] for series in METRICS.values() for key, *_ in series}
    seen = defaultdict(dict)
    summary = {}
    cursor = 0
    statement, direct = None, {}
    for bar in bars:
        day = bar_day(bar, "CN", timeframe)
        position = bisect_left(ordered, day)
        if position > cursor:
            for release in ordered[cursor:position]:
                for end, mapping, row in eligible[release]:
                    if mapping is CN_STATEMENTS[CN_SUMMARY]:
                        summary[end] = row
                    for field, column in mapping.items():
                        value = _number(row, column)
                        if value is not None:
                            first = None if field in BALANCE else end.replace(month=1, day=1)
                            seen[field][end, first] = value
            cursor = position
            active = max((end for end, _ in seen["revenue"]), default=None)
            statement = _statement_snapshot(seen, active, calendar_year=True) if active else None
            direct = {key: _number(summary.get(active, {}), column) for key, column in CN_COLUMNS.items()}
        readings = _snapshot_metrics(statement, bar.close) if statement else {}
        readings.update({key: value for key, value in direct.items() if value is not None and readings.get(key) is None})
        if readings.get("pb") is None:
            readings["pb"] = safe_ratio(bar.close, readings.get("book_per_share"), positive=True)
        payout = [(per_share, total) for ex_date, per_share, total in dividends if 0 <= (day-ex_date).days < 365]
        if payout:
            readings["dividend_yield"] = scale(safe_ratio(sum(per_share for per_share, _ in payout), bar.close, positive=True), 100)
            readings["dividends"] = aggregate(*(total for _, total in payout))
            if statement:
                readings["dividend_payout"] = scale(safe_ratio(readings["dividends"], statement[0]["income"], positive=True), 100)
        for key in result:
            result[key].append(readings.get(key))
    return result


async def china_source_data(symbol):
    async def fetch(report, column):
        params = urlencode({"reportName": report, "columns": "ALL", "filter": f'(SECURITY_CODE="{symbol}")',
                            "pageSize": 100, "sortColumns": column, "sortTypes": "-1"})
        url = f"https://datacenter-web.eastmoney.com/api/data/v1/get?{params}"
        try:
            response = await cached(url, 3600, lambda: official_data(url))
            return (response.get("result") or {}).get("data") or []
        except httpx.HTTPError:
            if report == CN_SUMMARY:
                raise
            return []

    requests = {report: fetch(report, "REPORT_DATE") for report in CN_STATEMENTS}
    dividend_report = "RPT_SHAREBONUS_DET"
    requests[dividend_report] = fetch(dividend_report, "EX_DIVIDEND_DATE")
    reports = dict(zip(requests, await asyncio.gather(*requests.values()), strict=True))
    dividends = {}
    for row in reports.pop(dividend_report):
        try:
            ex = date.fromisoformat(row["EX_DIVIDEND_DATE"][:10])
            released = date.fromisoformat(row["NOTICE_DATE"][:10])
        except (TypeError, KeyError, ValueError):
            continue
        amount = _number(row, "PRETAX_BONUS_RMB")
        if row.get("ASSIGN_PROGRESS") == "实施分配" and released < ex and amount is not None and amount > 0:
            dividends[ex] = (amount / 10, scale(_number(row, "TOTAL_SHARES"), amount / 10))
    if not any(reports.values()):
        raise ValueError("No dated financial statements available for this company.")
    return "EastMoney dated filings", reports, [(ex, amount, total) for ex, (amount, total) in dividends.items()]


async def source_data(market, symbol):
    instrument = parse_expression(symbol, market)
    if not isinstance(instrument, Instrument) or instrument.market != market or instrument.symbol.startswith("^"):
        raise ValueError("Financial indicators require an individual listed company.")
    symbol = instrument.symbol
    if market == "CN":
        return await china_source_data(symbol)
    if market != "US":
        raise ValueError("Financial series currently require an SEC or mainland China reporting company.")
    url = "https://www.sec.gov/files/company_tickers.json"
    tickers = await cached(url, 86_400, lambda: official_data(url))
    found = next((item["cik_str"] for item in tickers.values() if item["ticker"].replace("-", ".") == symbol), None)
    if not found:
        raise ValueError("No SEC filing company matches this symbol.")
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{found:010}.json"
    facts = await cached(url, 3600, lambda: official_data(url))
    ticker = symbol.replace(".", "-")
    yahoo = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=10y&interval=1mo&events=splits"
    splits = []
    adjusted_source = True
    try:
        chart = (await cached(yahoo, 3000, lambda: official_data(yahoo)))["chart"]["result"][0]
        for split in chart.get("events", {}).get("splits", {}).values():
            factor = split["numerator"] / split["denominator"]
            if factor > 0:
                splits.append((date.fromordinal(date(1970, 1, 1).toordinal() + split["date"] // 86_400), factor))
    except (httpx.HTTPError, TypeError, ValueError, KeyError, IndexError, ZeroDivisionError):
        adjusted_source = False
    return "SEC EDGAR" + ("" if adjusted_source else " (split data unavailable)"), facts.get("facts", {}), splits if adjusted_source else None
