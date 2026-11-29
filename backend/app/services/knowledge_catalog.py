"""Build educational cards from live registry metadata and deterministic examples."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache, partial

import numpy as np

from app.schemas.knowledge import KnowledgeCard, KnowledgeSummary
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services import indicator_financials as financials, knowledge_patterns
from app.services.indicator_catalog import probe_frame
from app.services.indicator_engine import REGISTRY, STUDIES, compute_builtin, validate_params

GUIDES = {
    "Trend": ("像隔着磨砂玻璃观察路线：保留大方向，压低逐步的颠簸。", "平滑或趋势规则用连续价格确认方向，横盘时容易不断换边。", "与 ATR 或区间结构一起区分趋势和来回穿越。"),
    "Momentum": ("像看汽车加速度：它与所在位置不同，描述近期变化如何加强或减弱。", "连续同向收盘扩大动量；反弹不必然代表价格结构已反转。", "比较同一已确认高低点的价格与振荡器；趋势环境下极值可持续。"),
    "Volatility": ("像看河道宽度：宽窄告诉你波动空间，未给出水流方向。", "高低跨度、跳空或离散程度扩大时，固定止损幅度更容易被噪声触及。", "先区别波动扩张与价格方向，再用确认收盘判断突破。"),
    "Volume": ("像集市的成交清单：人声大小不同于实际交换的数量。", "成交量反映双方配对成交；价量指标以价格位置估计主动方向，不代表资金身份。", "使用单位明确、口径相同的量，并与价格关键位确认。"),
    "Candlesticks": ("像逐页看比赛录像：形态记录的是这几帧内的攻守变化。", "实体与影线反映盘中试探与收盘结果；独立几何不蕴含方向或胜率。", "位置和可比量能另行确认，模式仅在收盘后采信。"),
    "Structure": ("像走楼梯时识别台阶：要看到下一步，才能确认刚才的拐点。", "多个端点形成区间；确认柱和历史锚点不是同一时刻。", "把结构位与后续收盘、成交参与度联合观察。"),
    "Cycles": ("像沿海测潮：涨落常有节奏，但节奏会移动。", "相位或周期估计依赖历史窗，突发趋势下估计可能漂移。", "用波动宽度和市场阶段交叉核对；周期外推不当作因果。"),
    "Statistics": ("像用多把尺子测同一个样本：每把尺子回答不同问题。", "样本窗、基期和分母影响统计读数；市场状态变化会改变分布。", "相同样本频率和窗口下比较，并留意极端值及缺失。"),
    "Math": ("像在地图上换坐标：变换改变尺度，不能凭空增加信息。", "输入的定义域和单位决定输出；不能把数学变换当成独立交易信号。", "先复核输入定义域、基期与空值；再与未变换的价格核对。"),
    "Price": ("像同一段影像的不同摘要：只保留某几种价格信息。", "开高低收汇总了盘中交易，不同价格变换对影线和收盘的权重不同。", "和原始 K 线及同口径复权价格对照。"),
}
FIN_GUIDES = {
    "Valuation": ("像比较整家店的标价与它一年挣到的钱。", "价格和股本先决定估值分子，披露和利润改变分母；分母无效时无法比较。", "用同一日期可知报表、币种和行业口径比较；亏损时倍数可能留空。"),
    "Profitability": ("像看每笔生意留下多少利润，或每份投入带来多少回报。", "利润、收入和投入资本是不同口径，一次性事项可扭曲比较。", "复核现金流和行业基准，区分收益率与增速。"),
    "Growth": ("像将同一季的账本与上年同季并排放置。", "季节性与基数改变增速含义；只使用当时已披露版本。", "配合绝对金额、同行和基期，避免把低基数当作持续增长。"),
    "Cash Flow": ("像查看钱何时真的进出钱包，而不只看纸面利润。", "应收款、存货与资本开支可使现金流偏离利润。", "与营运资本、盈利质量和披露日期同时复核。"),
    "Balance Sheet": ("像查看一张在某个日期拍下的资产和负债照片。", "披露时点和报告期末不同，读数只有披露后才可用于回看。", "区分存量与期间流量，结合行业资产结构和期限。"),
}
FORMULAS = {
    "rsi": "Δₜ = xₜ − xₜ₋₁；G = Wilder(max(Δ,0),n)，L = Wilder(max(−Δ,0),n)，RSI = 100 − 100/(1 + G/L)。",
    "macd": "DIFF = EMA(x,fast) − EMA(x,slow)；DEA = EMA(DIFF,signal)；柱 = DIFF − DEA。",
    "ma": "SMA(x,n) = Σx/n；EMA 用 α=2/(n+1) 递推；WMA 采用从旧到新的线性权重 1…n。",
    "boll": "中线 = SMA(x,n)；上下轨 = 中线 ± k·σ(x,n)，σ 为同窗口总体标准差。",
    "atr": "TRₜ = max(Hₜ−Lₜ, |Hₜ−Cₜ₋₁|, |Lₜ−Cₜ₋₁|)；ATR = Wilder(TR,n)。",
    "vwap": "典型价为 (H+L+C)/3；VWAP = Σ(典型价×成交量)/Σ成交量，盘中按交易日重置。",
    "channel": "上沿 = 最近 n 根最高价的最大值；下沿 = 最近 n 根最低价的最小值。",
    "volume": "副图值等于该柱成交量；涨跌配色是价格方向，不是主动买卖量。",
    "ma_cross": "计算快慢两条 SMA。前柱快线≤慢线且当前快线>慢线为上穿；相反定义下穿。",
    "confirmed_mtf": "先算高周期 EMA 或最高价；低周期开盘时，只做对已经收盘的高周期柱的 as-of join。",
    "intrabar_mtf": "在低周期柱逐次推进时，以现有高周期已收盘种子计算虚拟高点或 EMA；出现遗漏低周期柱则留空。",
}


def _history(frame):
    bars = [OHLCVBar(timestamp=int(stamp.value // 1_000_000), **row.to_dict())
            for stamp, row in frame.iterrows()]
    return StandardOHLCV(symbol="BTC-USD", market="CRYPTO", timeframe="1D", bars=bars, adjustment="unadjusted",
                         source="synthetic_teaching", volume_unit="shares")


def _financial_previews(history):
    releases = defaultdict(list)
    periods = [(3, 31), (6, 30), (9, 30), (12, 31)]
    for year in (2017, 2018, 2019, 2020):
        for index, (month, day) in enumerate(periods):
            end = date(year, month, day)
            start = date(year, month - 2, 1)
            known = end + timedelta(days=24)
            base = (1 + .075 * (year - 2017) + .018 * index)
            for field in financials.TAGS:
                values = dict(assets=1200, equity=650, cash=160, current_assets=420, current_liab=210, inventory=60,
                              short_debt=60, long_debt=220, liabilities=550, goodwill=40, shares=16, ppe=310,
                              revenue=240, cost=135, gross=105, income=27, ocf=39, capex=15, tax=8, pre_tax=35,
                              operating=47, eps=2, interest=5)
                value = values.get(field, 12) * base
                releases[known].append((field, end, None if field in financials.BALANCE else start, value))
    return financials.point_in_time_series(releases, history.bars, [])


def _plot_value(value, i, plot_type):
    if plot_type == "band":
        value = value[0]
    return value.iloc[i] if hasattr(value, "iloc") else value[i]


def _mark(value, i, plot_type):
    raw = _plot_value(value, i, plot_type)
    if isinstance(raw, dict):
        return raw["first"]
    if raw is not None and np.isfinite(raw):
        return round(float(raw), 6)
    return None


def _scenario(history, raw, entry, trap):
    known = {spec.id: (raw[spec.id], spec.type) for spec in entry.plots if spec.id in raw}
    size = len(history.bars)
    signals = [i for i in range(7, size - 1) if any(
        _mark(value, i, kind) not in {None, 0} for value, kind in known.values() if kind in {"marker", "zones", "segments"}
    )]
    if signals:
        pivot = signals[-1] if not trap else next((i for i in range(size - 5, 8, -1) if i not in signals), signals[0])
    else:
        pivot = size - (40 if trap else 2)
    indices = range(pivot - 7, pivot + 2)
    bars = [{"t": slot, "o": round(bar.open, 5), "h": round(bar.high, 5), "l": round(bar.low, 5),
             "c": round(bar.close, 5), "v": bar.volume,
             "studies": {key: _mark(value, i, kind) for key, (value, kind) in list(known.items())[:3]}}
            for slot, i in enumerate(indices) for bar in [history.bars[i]]]
    valid = bool(known) and any(value is not None for bar in bars for value in bar["studies"].values())
    if not valid:
        note = "本窗口没有可计算读数：需要对应数据源、时间框架或预热历史。"
    elif signals:
        note = "此根出现指标定义的标记。" if pivot in signals else "相似价格波动并未触发该指标标记。"
    else:
        labels = "、".join(known)
        note = f"对齐这一根收盘观察 {labels}；" + ("读数变化不能单独确认突破。" if trap else "先检查量价与结构，再解释读数。")
    return {
        "title": "反例：不能把读数当作确认" if trap else "正例：按时间对齐解读",
        "bars": bars, "annotations": [{"bar_index": 7, "type": "warning" if trap else "callout", "text": note}], "key_levels": [],
    }


def _formula(entry, params):
    outputs = "、".join(item.id for item in entry.plots)
    parameters = "、".join(f"{key}={value}" for key, value in params.items()) or "无可调参数"
    id_ = entry.indicator_id
    details = FORMULAS.get(id_, entry.description or entry.description_en)
    study = STUDIES.get(id_)
    kernel = study.compute if study else None
    if isinstance(kernel, partial):
        definition = kernel.keywords
        function = definition.get("function")
        fields = "、".join(definition.get("fields", ()))
        if definition.get("name"):
            details += f" 精确实现：TA-Lib 0.6.8 {definition['name']}({fields})，原生窗口。"
            if definition.get("pattern"):
                details += " 正分记为看涨，负分记为看跌，零分不触发，预热读数为空。"
        elif function:
            details += f" 精确实现：{entry.provider}.{function.__name__}({fields or 'OHLCV'})。"
            if id_.startswith("pta_"):
                details += " 以 lookahead=False、talib=False 对齐输入索引。"
        else:
            details += f" 执行核：{kernel.func.__name__}。"
    elif kernel:
        details += f" 执行核：{kernel.__name__}。"
    return f"{details} 计算标识 {id_}；默认参数 {parameters}；输出 {outputs}。"


def indicator_cards():
    from app.schemas.indicator import IndicatorCalculation
    from app.services.indicator_engine import compute_confirmed, compute_intrabar

    normal = _history(probe_frame(500))
    reversed_prices = probe_frame(500)
    old_high = reversed_prices.high.copy()
    reversed_prices[["open", "close", "high", "low"]] = reversed_prices[["open", "close", "low", "high"]].rsub(365).to_numpy()
    # Reflect around an axis above the sample high so that the reverse example has positive prices.
    if reversed_prices.low.min() < 0:
        reversed_prices[["open", "high", "low", "close"]] += old_high.max()
    contrasting = _history(reversed_prices)
    statements = [_financial_previews(normal), _financial_previews(contrasting)]
    for entry in REGISTRY.values():
        params = validate_params(entry, {})
        glossary = FIN_GUIDES if entry.category == "Financials" else GUIDES
        analogy, explanation, synergy = glossary.get(entry.subcategory, GUIDES["Statistics"])
        scenarios = {}
        for i, (key, history) in enumerate(zip(("bullish_success", "false_breakout_trap"), (normal, contrasting), strict=True)):
            if entry.category == "Financials":
                raw = {"value": statements[i][entry.indicator_id[4:]]}
            elif entry.indicator_id in {"confirmed_mtf", "intrabar_mtf"}:
                lower = history.model_copy(update={"timeframe": "15m", "bars": [bar.model_copy(update={
                    "timestamp": history.bars[0].timestamp + j * 900_000
                }) for j, bar in enumerate(history.bars)]})
                higher = history.model_copy(update={"bars": [bar.model_copy(update={"timestamp": bar.timestamp - 500 * 86_400_000})
                                                            for bar in history.bars]})
                request = IndicatorCalculation(indicator_id=entry.indicator_id, symbol=history.symbol, market="CRYPTO", timeframe="15m")
                compute = compute_confirmed if entry.indicator_id == "confirmed_mtf" else compute_intrabar
                raw = compute(request, lower, higher, params, lower.bars[-1].timestamp + 1)
                history = lower
            else:
                with np.errstate(all="ignore"):
                    raw = compute_builtin(entry.indicator_id, history, params)
            scenarios[key] = _scenario(history, raw, entry, bool(i))
        formula = _formula(entry, params)
        yield KnowledgeCard(
            card_id=entry.indicator_id, card_type="INDICATOR", indicator_ids=[entry.indicator_id],
            name_zh=entry.name, name_en=entry.name_en, category=entry.category, subcategory=entry.subcategory,
            difficulty="ADVANCED" if entry.category == "Financials" else "INTERMEDIATE",
            tags=list(dict.fromkeys([entry.short_name, entry.provider, *entry.aliases[:12], *entry.tags]))[:30],
            intuitive_guide={"analogy": analogy, "why_it_works": f"{entry.name}：{entry.description or entry.description_en} {explanation}",
                             "animation_script": {"scenarios": scenarios}},
            quant_rag_spec={"formula": formula, "synergy_indicators": [synergy],
                "entry_and_stop": {"entry_trigger": "先检查适用数据、参数和确认收盘；单指标读数不构成独立入场条件。",
                    "invalidation_stop": "回到信号前区间或数据口径变化时重新验证；未定义统一止损价。"},
                "pitfalls": ["预热不足、缺量或无效分母留空；案例为合成数据，不是回测胜率。"]},
            provenance=[f"运行时注册表：{entry.provider} / {entry.indicator_id}", "动画以当前引擎计算合成输入；未覆盖的输出保留缺失。"],
        )


def seed_cards():
    yield from indicator_cards()
    yield from knowledge_patterns.pattern_cards()


@lru_cache(maxsize=1)
def built_in():
    return {card.card_id: card for card in seed_cards()}


@lru_cache(maxsize=1)
def search_index():
    from app.services.knowledge_store import search_text, words

    return {card.card_id: frozenset(words(search_text(card))) for card in built_in().values()}


def summary(card):
    return KnowledgeSummary.model_validate(card.model_dump(include=KnowledgeSummary.model_fields.keys()))
