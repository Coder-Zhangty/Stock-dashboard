"""Chart overlays, statistical indicators, and independently defined signal studies."""
from functools import partial

import numpy as np
import pandas as pd
import talib

from app.schemas.indicator import IndicatorInput
from app.services.indicator_catalog import Study, crossings, curve, definition, divide, integer, real, signal_pair

LENGTH = integer("length", 20, 3, 240)
ATR = integer("atr_period", 10, 2, 150, "ATR period", "ATR 周期")


def ema(values, length):
    return values.ewm(span=length, adjust=False, min_periods=length).mean()


def ranges(f):
    prev = f.close.shift()
    return pd.concat((f.high - f.low, (f.high - prev).abs(), (f.low - prev).abs()), axis=1).max(axis=1)


def average_range(f, length):
    return pd.Series(talib.ATR(f.high, f.low, f.close, timeperiod=length), index=f.index)


def supertrend(frame, p):
    atr = average_range(frame, p["atr_period"]).to_numpy()
    close = frame.close.to_numpy()
    mid = ((frame.high + frame.low) / 2).to_numpy()
    upper, lower = mid + atr * p["multiplier"], mid - atr * p["multiplier"]
    direction = np.full(len(frame), np.nan)
    for i in range(p["atr_period"], len(frame)):
        if i == p["atr_period"]:
            direction[i] = 1 if close[i] >= mid[i] else -1
            continue
        if close[i - 1] <= upper[i - 1] and upper[i] > upper[i - 1]:
            upper[i] = upper[i - 1]
        if close[i - 1] >= lower[i - 1] and lower[i] < lower[i - 1]:
            lower[i] = lower[i - 1]
        direction[i] = 1 if close[i] > upper[i] else -1 if close[i] < lower[i] else direction[i - 1]
    side = pd.Series(direction, index=frame.index)
    return {"trail_up": np.where(direction > 0, lower, np.nan), "trail_down": np.where(direction < 0, upper, np.nan), **crossings(side)}


def midpoint(f, length):
    return (f.high.rolling(length).max() + f.low.rolling(length).min()) / 2


def ichimoku(frame, p):
    tenkan, kijun = midpoint(frame, p["tenkan"]), midpoint(frame, p["kijun"])
    a = ((tenkan + kijun) / 2).shift(p["displacement"])
    b = midpoint(frame, p["senkou"]).shift(p["displacement"])
    return {"conversion": tenkan, "baseline": kijun, "span_a": a, "span_b": b,
            "cloud": (np.maximum(a, b), np.minimum(a, b))}


def squeeze(frame, p):
    close = frame.close
    width = close.rolling(p["length"]).std(ddof=0) * p["deviations"]
    kc = ranges(frame).rolling(p["length"]).mean() * p["multiplier"]
    basis = close.rolling(p["length"]).mean()
    median = (midpoint(frame, p["length"]) + basis) / 2
    oscillator = pd.Series(talib.LINEARREG(close - median, timeperiod=p["length"]), index=frame.index)
    tight = width.lt(kc).where(width.notna() & kc.notna())
    release = tight.eq(False) & tight.shift().eq(True)
    return {"momentum": oscillator, "compression": tight.astype(float),
            "bullish": release & oscillator.gt(0), "bearish": release & oscillator.lt(0)}


def wave_trend(frame, p):
    source = (frame.high + frame.low + frame.close) / 3
    avg = ema(source, p["channel"])
    deviation = ema((source - avg).abs(), p["channel"])
    oscillator = ema(divide(source - avg, .015 * deviation), p["smooth"])
    signal = oscillator.rolling(p["signal"]).mean()
    return {"wave": oscillator, "signal": signal, **crossings(oscillator, signal)}


def anchored_vwap(frame, p):
    stamp = pd.to_datetime(p["anchor_seconds"], unit="s")
    valid = pd.Series(frame.index >= stamp, index=frame.index)
    price = (frame.high + frame.low + frame.close) / 3
    weights = frame.volume.where(valid, 0)
    total = weights.cumsum()
    mean = divide((weights * price).cumsum(), total)
    stdev = np.sqrt((divide((weights * price.pow(2)).cumsum(), total) - mean.pow(2)).clip(lower=0))
    return {"vwap": mean, "deviation": (mean + stdev * p["deviations"], mean - stdev * p["deviations"])}


def pivots(frame, p, *, mode):
    labels = frame.index.to_period(p["anchor"])
    prev = frame.groupby(labels, sort=True).agg({"high": "max", "low": "min", "close": "last"}).shift()
    prev = prev.reindex(labels).set_axis(frame.index)
    span = prev.high - prev.low
    pivot = (prev.high + prev.low + prev.close) / 3
    if mode == "fibonacci":
        offsets = [(pivot + scale * span, pivot - scale * span) for scale in (.382, .618, 1.)]
    elif mode == "camarilla":
        offsets = [(prev.close + scale * span, prev.close - scale * span) for scale in (1.1 / 12, 1.1 / 6, 1.1 / 4)]
    elif mode == "woodie":
        pivot = (prev.high + prev.low + 2 * prev.close) / 4
        offsets = [(2 * pivot - prev.low, 2 * pivot - prev.high), (pivot + span, pivot - span)]
    else:
        offsets = [(2 * pivot - prev.low, 2 * pivot - prev.high), (pivot + span, pivot - span),
                   (prev.high + 2 * (pivot - prev.low), prev.low - 2 * (prev.high - pivot))]
    output = {"pivot": pivot}
    for index, (resistance, support) in enumerate(offsets, 1):
        output[f"r{index}"], output[f"s{index}"] = resistance, support
    return output


def _core():
    palette = lambda names, overlay=False: [curve(key, label, overlay, i) for i, (key, label) in enumerate(names)]
    specs = [
        ("tv_supertrend", "超级趋势线", "SuperTrend", "Trend", "ATR 跟踪止损带；收盘穿越动态边界时切换多空。",
         [ATR, real("multiplier", 3., .5, 10, .1)], palette([("trail_up", "Long trail"), ("trail_down", "Short trail")], True) + signal_pair(),
         supertrend, True, False, ["ST", "超级趋势", "趋势追踪"]),
        ("tv_ichimoku", "一目均衡表", "Ichimoku Cloud", "Trend", "转折线与基准线取区间中点，先行云按真实位移渲染；不把后来的价格写回历史。",
         [integer("tenkan", 9), integer("kijun", 26), integer("senkou", 52), integer("displacement", 26)],
         [curve("cloud", "Kumo", True, 4, type="band"), *palette([("conversion", "Tenkan"), ("baseline", "Kijun"),
                                                                ("span_a", "Senkou A"), ("span_b", "Senkou B")], True)],
         ichimoku, True, False, ["Ichimoku", "云图", "均衡表"]),
        ("tv_squeeze_momentum", "TTM 挤压动量", "TTM Squeeze Momentum", "Momentum", "布林带缩入肯特纳通道时压缩成立，并以归一化价格的线性回归显示方向。",
         [LENGTH, real("deviations", 2., .25, 6), real("multiplier", 1.5, .25, 6)],
         [curve("momentum", "Squeeze momentum", type="histogram", negative_color="#dd8296"),
          curve("compression", "Compression", index=1, pane="sub_2"), *signal_pair()],
         squeeze, True, False, ["TTM", "Squeeze", "挤压"]),
        ("tv_wavetrend", "WaveTrend 波动趋势", "WaveTrend Oscillator", "Momentum", "对价格距 EMA 的偏移做偏差归一化，再计算波动线和信号线。",
         [integer("channel", 10), integer("smooth", 21), integer("signal", 4)],
         palette([("wave", "WaveTrend"), ("signal", "Signal")]) + signal_pair(), wave_trend, True, False, ["WT", "波动趋势"]),
        ("tv_anchored_vwap", "锚定成交量加权均价", "Anchored VWAP", "Volume", "从所选 UTC 时间向后累计成交量加权均价和加权标准差。锚点为 Unix 秒，0 表示图表起点。",
         [integer("anchor_seconds", 0, 0, 4_102_444_800, "Anchor (UTC Unix seconds)", "锚定时间（UTC秒）"),
          real("deviations", 1., .25, 6)],
         [curve("deviation", "VWAP deviation", True, 4, type="band"), curve("vwap", "AVWAP", True, 1)],
         anchored_vwap, True, True, ["AVWAP", "锚定VWAP"]),
    ]
    anchor = IndicatorInput(id="anchor", label="枢轴周期", label_en="Pivot period", type="select", default="W",
                            options=["D", "W", "M", "Q", "Y"])
    for mode, zh, name, levels in (("standard", "标准", "Standard", 3), ("fibonacci", "斐波那契", "Fibonacci", 3),
                                  ("woodie", "伍迪", "Woodie", 2), ("camarilla", "卡玛利拉", "Camarilla", 3)):
        plots = [curve("pivot", "Pivot", True, 1)]
        for i in range(1, levels + 1):
            plots += [curve(f"r{i}", f"R{i}", True, 3, lineStyle="dashed"), curve(f"s{i}", f"S{i}", True, 2, lineStyle="dashed")]
        specs.append((f"tv_pivot_{mode}", f"{zh}枢轴点", f"{name} Pivot Points", "Structure",
                      f"从上一完整周期高、低、收盘计算 {name} 支撑与阻力，可选日／周／月／季／年。",
                      [anchor], plots, partial(pivots, mode=mode), True, False, [name, "枢轴", "支撑阻力"]))
    for key, zh, en, group, desc, inputs, plots, kernel, overlay, volume, aliases in specs:
        yield Study(definition(key, zh, en, group, desc, inputs, plots, provider="Trading Studies", aliases=aliases,
                               overlay=overlay, needs_volume=volume), kernel)


def log_returns(f):
    return np.log(f.close.where(f.close > 0)).diff()


def beta(x, y, n):
    return divide(x.rolling(n).cov(y), y.rolling(n).var())


def outcome_rate(r, n):
    return r.gt(0).where(r.notna()).rolling(n).mean() * 100


def range_corr(f, n):
    return (f.high - f.low).rolling(n).corr(f.close.pct_change().abs())


def _analytics():
    # One definition per distinct statistic; each window is trailing.
    rows = [
        ("parkinson", "帕金森波动率", "Parkinson Volatility", "Volatility", "高低价对数比平方估算波动率。",
         lambda f, n: np.sqrt(np.log(f.high / f.low).pow(2).rolling(n).mean() / (4 * np.log(2)))),
        ("garman_klass", "加曼–克拉斯波动率", "Garman–Klass Volatility", "Volatility", "日内高低价幅度减去开收盘方向项。",
         lambda f, n: np.sqrt((.5 * np.log(f.high / f.low).pow(2) - (2*np.log(2)-1) * np.log(f.close/f.open).pow(2)).rolling(n).mean().clip(lower=0))),
        ("rogers_satchell", "罗杰斯–萨切尔波动率", "Rogers–Satchell Volatility", "Volatility", "使用开盘和收盘的高低比值，适合有漂移的价格路径。",
         lambda f, n: np.sqrt((np.log(f.high/f.open)*np.log(f.high/f.close)+np.log(f.low/f.open)*np.log(f.low/f.close)).rolling(n).mean().clip(lower=0))),
        ("overnight_vol", "隔夜跳空波动率", "Overnight Gap Volatility", "Volatility", "开盘相对上一收盘的对数收益标准差。",
         lambda f, n: np.log(f.open/f.close.shift()).rolling(n).std()),
        ("session_vol", "日内实体波动率", "Open-to-Close Volatility", "Volatility", "开盘到同期收盘的对数收益标准差。",
         lambda f, n: np.log(f.close/f.open).rolling(n).std()),
        ("up_semivariance", "上行半方差", "Upside Semivariance", "Volatility", "仅累积上涨收益的平方。",
         lambda f, n: log_returns(f).clip(lower=0).pow(2).rolling(n).mean()),
        ("down_semivariance", "下行半方差", "Downside Semivariance", "Volatility", "仅累积下跌收益的平方。",
         lambda f, n: log_returns(f).clip(upper=0).pow(2).rolling(n).mean()),
        ("bipower", "双幂连续波动", "Realized Bipower Variation", "Volatility", "用相邻绝对收益乘积估计连续波动成分。",
         lambda f, n: np.pi/2 * (log_returns(f).abs() * log_returns(f).shift().abs()).rolling(n).mean()),
        ("jump_variation", "跳跃波动成分", "Realized Jump Variation", "Volatility", "从实现方差扣除双幂估计，识别价格跳跃。",
         lambda f, n: (log_returns(f).pow(2).rolling(n).mean() - np.pi/2 * (log_returns(f).abs() * log_returns(f).shift().abs()).rolling(n).mean()).clip(lower=0)),
        ("vol_of_vol", "波动率的波动", "Volatility of Volatility", "Volatility", "实现波动率在后续滚动窗口中的变化离散度。",
         lambda f, n: log_returns(f).rolling(n).std().rolling(n).std()),
        ("range_percentile", "振幅历史分位", "Trailing Range Percentile", "Volatility", "将本根相对振幅与最近窗口分布比较。",
         lambda f, n: divide(f.high - f.low, f.close).rolling(n).rank(pct=True)*100),
        ("return_iqr", "收益四分位差", "Return Interquartile Range", "Volatility", "以滚动收益分布的第 75 与第 25 百分位差度量波动。",
         lambda f, n: log_returns(f).rolling(n).quantile(.75) - log_returns(f).rolling(n).quantile(.25)),
        ("range_median", "典型振幅中位数", "Median True Range", "Volatility", "用中位数估算典型真实波幅，减少跳空影响。",
         lambda f, n: ranges(f).rolling(n).median()),
        ("tail_balance", "上下尾不对称", "Return Tail Balance", "Statistics", "比较正负 5% 收益尾部绝对幅度。",
         lambda f, n: divide(log_returns(f).rolling(n).quantile(.95), -log_returns(f).rolling(n).quantile(.05))),
        ("expected_shortfall", "历史期望损失", "Historical Expected Shortfall", "Statistics", "对窗口最差 5% 收益取平均，显示历史尾部损失。",
         lambda f, n: log_returns(f).rolling(n).apply(lambda a: -a[a <= np.quantile(a, .05)].mean(), raw=True)),
        ("value_at_risk", "历史风险价值", "Historical Value at Risk", "Statistics", "用滚动收益分布的第 5 百分位估计尾部风险。",
         lambda f, n: -log_returns(f).rolling(n).quantile(.05)),
        ("max_drawdown", "滚动最大回撤", "Rolling Maximum Drawdown", "Statistics", "窗口内先出现峰值、后出现谷底的最大跌幅。",
         lambda f, n: f.close.rolling(n).apply(lambda a: np.min(a/np.maximum.accumulate(a)-1), raw=True)),
        ("max_runup", "滚动最大上行", "Rolling Maximum Run-up", "Statistics", "窗口内先出现谷底、后出现峰顶的最大上涨。",
         lambda f, n: f.close.rolling(n).apply(lambda a: np.max(a/np.minimum.accumulate(a)-1), raw=True)),
        ("drawdown_age", "距滚动峰值时长", "Rolling Time Under Water", "Statistics", "从最近窗口新高到当前 K 线的间隔。",
         lambda f, n: f.close.rolling(n).apply(lambda a: np.argmax(a[::-1]), raw=True)),
        ("return_sharpe", "滚动夏普比", "Rolling Sharpe Ratio", "Statistics", "零基准的平均对数收益除以收益标准差（每根 K 线）。",
         lambda f, n: divide(log_returns(f).rolling(n).mean(), log_returns(f).rolling(n).std())),
        ("return_sortino", "滚动索提诺比", "Rolling Sortino Ratio", "Statistics", "平均收益除以低于零基准的均方根跌幅。",
         lambda f, n: divide(log_returns(f).rolling(n).mean(), np.sqrt(log_returns(f).clip(upper=0).pow(2).rolling(n).mean()))),
        ("omega", "滚动欧米伽比", "Rolling Omega Ratio", "Statistics", "零阈值以上的收益总额对以下损失总额。",
         lambda f, n: divide(log_returns(f).clip(lower=0).rolling(n).sum(), -log_returns(f).clip(upper=0).rolling(n).sum())),
        ("gain_rate", "收涨频率", "Positive Return Frequency", "Statistics", "窗口内收盘较前一根上涨的比例。",
         lambda f, n: outcome_rate(log_returns(f), n)),
        ("sign_persistence", "方向持续概率", "Directional Persistence", "Statistics", "连续两根收益相同方向的历史频率。",
         lambda f, n: np.sign(log_returns(f)).eq(np.sign(log_returns(f)).shift()).where(log_returns(f).shift().notna()).rolling(n).mean()*100),
        ("return_autocorr", "收益自相关", "Return Autocorrelation", "Statistics", "比较收益率与其一阶滞后的滚动相关性。",
         lambda f, n: log_returns(f).rolling(n).corr(log_returns(f).shift())),
        ("volatility_persistence", "波动聚集相关性", "Volatility Clustering", "Statistics", "绝对收益与一阶滞后绝对收益的相关性。",
         lambda f, n: log_returns(f).abs().rolling(n).corr(log_returns(f).abs().shift())),
        ("gap_reversal", "跳空反转率", "Gap Reversal Frequency", "Statistics", "跳空方向与开盘后走势相反的比例。",
         lambda f, n: np.sign(f.open-f.close.shift()).ne(np.sign(f.close-f.open)).where(f.close.shift().notna()).rolling(n).mean()*100),
        ("overnight_share", "隔夜收益占比", "Overnight Return Contribution", "Statistics", "期间累计隔夜对数收益占全部对数收益的比例。",
         lambda f, n: divide(np.log(f.open/f.close.shift()).rolling(n).sum(), log_returns(f).rolling(n).sum())),
        ("session_gap_beta", "日内对跳空贝塔", "Intrabar Gap Beta", "Statistics", "以隔夜跳空为解释变量度量同根开收盘收益响应。",
         lambda f, n: beta(np.log(f.close/f.open), np.log(f.open/f.close.shift()), n)),
        ("range_move_corr", "振幅与绝对涨跌相关性", "Range vs Absolute Return Correlation", "Statistics", "日内振幅与绝对收益的滚动相关。",
         range_corr),
        ("volume_return_corr", "量价相关性", "Volume–Return Correlation", "Volume", "每根成交量与对数收益的滚动相关。",
         lambda f, n: f.volume.rolling(n).corr(log_returns(f))),
        ("volume_range_corr", "量幅相关性", "Volume–Range Correlation", "Volume", "每根成交量与其高低振幅的滚动相关。",
         lambda f, n: f.volume.rolling(n).corr(f.high-f.low)),
        ("dollar_volume", "名义成交额", "Average Notional Turnover", "Volume", "成交量乘典型价格的均值，近似成交额。",
         lambda f, n: (f.volume*(f.high+f.low+f.close)/3).rolling(n).mean()),
        ("amihud", "阿米胡德非流动性", "Amihud Illiquidity", "Volume", "单位名义成交额造成的绝对价格变化。",
         lambda f, n: divide(log_returns(f).abs(), f.volume*f.close).rolling(n).mean()),
        ("relative_turnover", "名义相对成交额", "Relative Notional Turnover", "Volume", "本根估算成交额相对过去均值（排除本根）。",
         lambda f, n: divide(f.volume*f.close, (f.volume*f.close).shift().rolling(n).mean())),
        ("volume_imbalance", "涨跌成交量失衡", "Directional Volume Imbalance", "Volume", "按收盘涨跌分配成交量，输出方向量差占比。",
         lambda f, n: divide((np.sign(f.close.diff())*f.volume).rolling(n).sum(), f.volume.rolling(n).sum())),
        ("volume_concentration", "成交量集中度", "Volume Concentration Index", "Volume", "窗口量占比平方之和（Herfindahl 指数）。",
         lambda f, n: divide(f.volume.pow(2).rolling(n).sum(), f.volume.rolling(n).sum().pow(2))),
        ("volume_cv", "成交量变异系数", "Volume Coefficient of Variation", "Volume", "滚动成交量标准差相对均量。",
         lambda f, n: divide(f.volume.rolling(n).std(), f.volume.rolling(n).mean())),
        ("volume_acceleration", "量能二阶变化", "Volume Acceleration", "Volume", "对成交量进行对数化和平滑，再计算二阶差分。",
         lambda f, n: ema(np.log1p(f.volume), n).diff().diff()),
        ("body_ratio", "实体占振幅比", "Candle Body Ratio", "Candlesticks", "蜡烛实体绝对幅度占高低跨度的平均比例。",
         lambda f, n: divide((f.close - f.open).abs(), f.high - f.low).rolling(n).mean()),
        ("upper_wick_share", "上影线平均占比", "Upper Wick Share", "Candlesticks", "上影线长度占全幅的平均比例。",
         lambda f, n: divide(f.high - f[["close","open"]].max(axis=1), f.high-f.low).rolling(n).mean()),
        ("lower_wick_share", "下影线平均占比", "Lower Wick Share", "Candlesticks", "下影线长度占全幅的平均比例。",
         lambda f, n: divide(f[["close","open"]].min(axis=1)-f.low, f.high-f.low).rolling(n).mean()),
        ("wick_pressure", "影线压力差", "Wick Pressure", "Candlesticks", "上影与下影的长度差按振幅标准化。",
         lambda f, n: divide(f.high+f.low-f.open-f.close, f.high-f.low).rolling(n).mean()),
        ("gap_fill", "跳空回补比例", "Gap Fill Frequency", "Candlesticks", "前收处于本根区间内的跳空根数占比。",
         lambda f, n: (f.low.le(f.close.shift()) & f.high.ge(f.close.shift())).where(f.close.shift().notna()).rolling(n).mean()*100),
        ("close_location", "收盘位置强度", "Close Location Strength", "Momentum", "比较收盘在同期高低区间的归一化位置。",
         lambda f, n: divide(2*f.close-f.high-f.low, f.high-f.low).rolling(n).mean()),
        ("mean_reversion_speed", "均值回归斜率", "Mean Reversion Speed", "Statistics", "价格变化对前一期距均线偏离的滚动回归斜率。",
         lambda f, n: beta(f.close.diff(), (f.close-f.close.rolling(n).mean()).shift(), n)),
        ("path_tortuosity", "走势曲折度", "Path Tortuosity", "Trend", "长度内价格路径的总移动量除以始末位移平方根及时间尺度。",
         lambda f, n: divide(f.close.diff().abs().rolling(n).sum(), np.sqrt((f.close-f.close.shift(n)).pow(2)+n))),
        ("high_low_persistence", "高低点同步强度", "High–Low Trend Coherence", "Trend", "新高变化与新低变化在窗口内的相关。",
         lambda f, n: f.high.diff().rolling(n).corr(f.low.diff())),
        ("trend_curvature", "均线曲率", "Smoothed Trend Curvature", "Trend", "计算 EMA 的二阶差分并用波幅归一化。",
         lambda f, n: divide(ema(f.close, n).diff().diff(), ranges(f).rolling(n).mean())),
        ("median_channel", "中位价格趋势", "Robust Median Trend Slope", "Trend", "比较窗口前后两半价格中位数以滤除异常点。",
         lambda f, n: (f.close.rolling(n//2).median()-f.close.shift(n//2).rolling(n//2).median())/(n//2)),
        ("return_efficiency", "对数收益效率", "Log Return Efficiency", "Momentum", "区间净对数收益绝对值除以同期绝对收益总和。",
         lambda f, n: divide(log_returns(f).rolling(n).sum().abs(), log_returns(f).abs().rolling(n).sum())),
        ("rolling_sign_entropy", "涨跌方向熵", "Return Sign Entropy", "Statistics", "以滚动涨跌比例估算方向二元 Shannon 熵。",
         lambda f, n: _entropy(outcome_rate(log_returns(f), n) / 100)),
        ("lagged_turnover_corr", "量能领先相关性", "Lagged Turnover–Return Correlation", "Volume", "上一根成交量与当前收益的滚动相关。",
         lambda f, n: f.volume.shift().rolling(n).corr(log_returns(f))),
    ]
    for name, zh, en, group, details, kernel in rows:
        yield Study(definition(f"tv_{name}", zh, en, group, details, [LENGTH], [curve("value", en)],
                               provider="Trading Studies", needs_volume=group == "Volume"),
                    lambda f, p, calc=kernel: {"value": calc(f, p["length"])})


def _entropy(p):
    a, b = p.clip(1e-15, 1), (1-p).clip(1e-15, 1)
    return -(a*np.log2(a)+b*np.log2(b))


def strategies():
    """Each recipe applies a distinct setup with a separately interpretable confirmation filter."""
    setup = {
        "ema": ("均线翻转", "EMA Cross", lambda f, n: (f.close - ema(f.close, n), 0.)),
        "golden": ("双均线交叉", "Dual EMA Cross", lambda f, n: (ema(f.close, n//2)-ema(f.close, n), 0.)),
        "roc": ("动量过零", "ROC Zero Cross", lambda f, n: (f.close.pct_change(n), 0.)),
        "rsi": ("相对强弱中枢", "RSI Regime Cross", lambda f, n: (pd.Series(talib.RSI(f.close, timeperiod=n), index=f.index), 50.)),
        "cci": ("顺势指标过零", "CCI Zero Cross", lambda f, n: (pd.Series(talib.CCI(f.high, f.low, f.close, timeperiod=n), index=f.index), 0.)),
        "fisher": ("费舍尔动量", "Fisher Reversal", lambda f, n: (_fisher(f, n), 0.)),
        "channel": ("前高前低突破", "Prior Channel Breakout", lambda f, n: ((f.close, f.high.shift().rolling(n).max(), f.low.shift().rolling(n).min()), 0.)),
        "atr": ("ATR 扩张突破", "ATR Expansion Breakout", lambda f, n: ((f.close, ema(f.close, n) + average_range(f, n), ema(f.close, n) - average_range(f, n)), 0.)),
        "percentile": ("价格分位突破", "Price Percentile Breakout", lambda f, n: ((f.close, f.close.shift().rolling(n).quantile(.9),
                                                                          f.close.shift().rolling(n).quantile(.1)), 0.)),
        "boll": ("布林回归", "Bollinger Re-entry", lambda f, n: ((f.close, _band(f,n,-1), _band(f,n,1)), 0.)),
        "stoch": ("随机指标离开极端", "Stochastic Reversal", lambda f, n: ((_stoch(f,n), 20., 80.), 0.)),
        "gap": ("跳空回补反转", "Gap Fill Reversal", lambda f, n: ((f.close, f.close.shift(), f.close.shift()), 0.)),
        "vwma": ("量价均线翻转", "VWMA Cross", lambda f, n: (f.close - divide((f.close*f.volume).rolling(n).sum(), f.volume.rolling(n).sum()), 0.)),
    }
    filters = {
        "core": ("", "", "直接显示设置成立的首个确认信号。", False),
        "volume": ("放量确认", "with Volume Expansion", "仅保留量高于此前均量的信号。", True),
        "trend": ("长趋势确认", "with Trend Alignment", "要求同向处于较长的双窗口 EMA 一侧。", False),
        "quiet": ("收缩确认", "after Compression", "要求上一根 ATR 低于此前 ATR 中位数。", False),
        "body": ("实体确认", "with Candle Conviction", "要求当前蜡烛实体占当期振幅至少一半，且与信号同向。", False),
    }
    combinations = {
        "ema": ("core", "volume", "trend", "quiet", "body"),
        "golden": ("core", "volume", "quiet", "body"),
        "roc": ("core", "volume", "trend", "body"),
        "rsi": ("core", "volume", "trend", "quiet", "body"),
        "cci": ("core", "volume", "trend", "quiet"),
        "fisher": ("core", "trend", "quiet", "body"),
        "channel": ("core", "volume", "trend", "quiet", "body"),
        "atr": ("core", "volume", "trend", "body"),
        "percentile": ("core", "volume", "quiet", "body"),
        "boll": ("core", "volume", "quiet", "body"),
        "stoch": ("core", "trend", "quiet", "body"),
        "gap": ("core", "volume", "trend", "body"),
        "vwma": ("core", "trend", "quiet", "body"),
    }
    for key, recipes in combinations.items():
        name, title, kernel = setup[key]
        for confirmation in recipes:
            zh, en, desc, volume = filters[confirmation]
            manifest = definition(f"tv_signal_{key}_{confirmation}", f"{name}{' · ' + zh if zh else ''}", f"{title} {en}".strip(),
                                  "Strategies", f"{name}：{desc}", [LENGTH], signal_pair(), provider="Trading Studies",
                                  overlay=True, needs_volume=volume or key == "vwma", aliases=[title])
            yield Study(manifest, partial(_run_strategy, setup=key, kernel=kernel, confirmation=confirmation))


def _band(f, n, sign):
    return f.close.rolling(n).mean()+sign*2*f.close.rolling(n).std(ddof=0)


def _stoch(f, n):
    low = f.low.rolling(n).min()
    return 100*divide(f.close-low, f.high.rolling(n).max()-low)


def _fisher(f, n):
    stoch = _stoch(f, n)/50-1
    limited = ema(stoch, 3).clip(-.999, .999)
    return np.arctanh(limited)


def _run_strategy(f, p, *, setup, kernel, confirmation):
    n = p["length"]
    source, baseline = kernel(f, n)
    if isinstance(source, tuple):
        price, upper, lower = source
        buy, sell = crossings(price, upper)["bullish"], crossings(price, lower)["bearish"]
        if setup == "gap":
            buy &= f.open.lt(f.close.shift())
            sell &= f.open.gt(f.close.shift())
    else:
        signals = crossings(source, baseline)
        buy, sell = signals["bullish"], signals["bearish"]
    if confirmation == "volume":
        aligned = f.volume.gt(f.volume.shift().rolling(n).mean())
        buy, sell = buy & aligned, sell & aligned
    elif confirmation == "trend":
        regime = ema(f.close, n*2)
        buy, sell = buy & f.close.gt(regime), sell & f.close.lt(regime)
    elif confirmation == "quiet":
        atr = average_range(f, n).shift()
        compressed = atr.lt(atr.rolling(n).median())
        buy, sell = buy & compressed, sell & compressed
    elif confirmation == "body":
        strength = divide(f.close - f.open, f.high - f.low)
        buy, sell = buy & strength.ge(.5), sell & strength.le(-.5)
    return {"bullish": buy.astype(float), "bearish": sell.astype(float)}


def studies():
    yield from _core()
    yield from _analytics()
    yield from strategies()
