"""Adapters for the pinned TA-Lib and pandas-ta-classic releases."""
import ast
import inspect
import re
import warnings
from functools import partial

import numpy as np
import pandas as pd
import pandas_ta_classic as pandas_ta
import talib
from talib import abstract
from finta import TA as finta

from app.schemas.indicator import IndicatorInput
from app.services.indicator_catalog import SOURCE, Study, curve, definition, divide, integer, probe_frame, real, signal_pair

GROUPS = {
    "Pattern Recognition": "Candlesticks", "Overlap Studies": "Trend", "Momentum Indicators": "Momentum",
    "Volatility Indicators": "Volatility", "Volume Indicators": "Volume", "Cycle Indicators": "Cycles",
    "Statistic Functions": "Statistics", "Math Operators": "Math", "Math Transform": "Math", "Price Transform": "Price",
}
PANDAS_GROUPS = {
    "candles": "Candlesticks", "cycles": "Cycles", "momentum": "Momentum", "overlap": "Trend",
    "performance": "Statistics", "statistics": "Statistics", "trend": "Trend", "volatility": "Volatility", "volume": "Volume",
}
LABELS = {
    "SMA": ("简单移动平均线", "窗口内收盘价的算术平均。", "布林之前的基础均线"),
    "EMA": ("指数移动平均线", "近期价格权重更高，使用指数递减权重平滑。", "指数均线"),
    "WMA": ("线性加权移动平均线", "对从旧到新的价格施加递增线性权重。", "加权均线"),
    "DEMA": ("双重指数移动平均线", "使用两级指数移动平均抵消平滑滞后。", "双指数"),
    "TEMA": ("三重指数移动平均线", "使用三级指数移动平均抑制滞后。", "三指数"),
    "KAMA": ("考夫曼自适应均线", "通过价格效率比动态调整平滑速度。", "自适应"),
    "MAMA": ("MESA 自适应均线", "根据希尔伯特变换的相位变化调整平滑。", "相位均线"),
    "SAR": ("抛物线转向", "以趋势极值和加速因子推移止损价位。", "抛物线"),
    "BBANDS": ("布林带（TA-Lib）", "以移动平均为中轨，按标准差向上下扩展。", "布林通道"),
    "MACD": ("指数平滑异同平均线", "快慢 EMA 的差值、信号线及差值柱。", "平滑异同"),
    "RSI": ("相对强弱指数", "比较平滑后的涨幅和跌幅，输出 0–100。", "相对强弱"),
    "STOCH": ("随机振荡器", "收盘价在最近高低区间内的相对位置。", "随机指标"),
    "CCI": ("顺势指标", "典型价格距均值的偏差除以平均绝对偏差。", "商品通道"),
    "ADX": ("平均趋向指数", "对归一化方向性差值进行平滑，衡量趋势强度。", "趋向强度"),
    "AROON": ("阿隆指标", "比较距最高价与最低价各过去了多少根 K 线。", "阿隆"),
    "ATR": ("平均真实波幅", "对包含跳空的真实波幅执行 Wilder 平滑。", "真实波幅"),
    "OBV": ("能量潮", "收盘较前收上涨/下跌时累加/扣除成交量。", "累计量"),
    "MFI": ("资金流量指标", "按典型价格方向和成交额估计资金流量。", "资金流"),
    "CDLENGULFING": ("吞没形态", "本根实体吞没前根反色实体，在确认当根标记。", "反包"),
    "CDLDOJI": ("十字星", "实体相对近期波幅极短，标记形态成立。", "十字"),
    "CDLMORNINGSTAR": ("晨星形态", "下跌实体、短实体与反转上涨实体组成三根确认形态。", "启明星"),
    "CDLEVENINGSTAR": ("黄昏星", "上涨实体、短实体与反转下跌实体组成三根确认形态。", "暮星"),
    "CDLHAMMER": ("锤头线", "短实体和长下影揭示低位反转形态。", "锤子线"),
    "HMA": ("赫尔移动平均线", "以不同长度的 WMA 差值再次平滑，降低滞后。", "赫尔均线"),
    "ZLMA": ("零滞后移动平均线", "对平滑输入施加滞后补偿。", "ZLEMA"),
    "FISHER": ("费舍尔变换", "把区间归一化的价格变换成拉伸极值的振荡器。", "费舍尔"),
    "ER": ("考夫曼效率比", "区间净变动除以期间逐根绝对变动。", "效率比"),
    "CMF": ("蔡金资金流", "区间内收盘位置乘成交量，经成交量归一化。", "蔡金"),
    "KC": ("肯特纳通道", "用平均波幅形成移动平均线的上下边界。", "Keltner"),
    "DONCHIAN": ("唐奇安通道", "独立回看上下边界极值，绘出市场通道。", "唐奇安"),
    "VORTEX": ("涡旋指标", "比较跨根高低点位移除以同期真实波幅。", "涡旋"),
    "SSF": ("超级平滑滤波器", "使用二阶或三阶 IIR 滤波以降低价格噪声。", "Super Smoother"),
    "SUPERTREND": ("超级趋势（pandas-ta）", "ATR 构造的动态价格带，突破时翻转方向。", "超级趋势"),
    "ICHIMOKU": ("一目均衡表（pandas-ta）", "绘制转折线、基准线和先行云层；跨周期后移的迟行线不参与历史信号。", "云图"),
    "SQUEEZE": ("挤压动量（pandas-ta）", "以布林带和肯特纳通道重合判断波动收缩，另绘动量。", "TTM"),
}


def _labels(code, english, group, provider):
    if code in LABELS:
        name, details, alias = LABELS[code]
        return name, details, (alias, code)
    group_zh = {"Candlesticks": "K线形态", "Trend": "趋势", "Momentum": "动量", "Volatility": "波动率",
                "Volume": "成交量", "Cycles": "周期分析", "Statistics": "统计", "Math": "数学变换", "Price": "价格"}
    return f"{code} · {group_zh[group]}", f"{provider} 的 {english}。使用图表数据计算，每个输出独立绘制。", (code,)


def _native(frame, params, *, name, fields, outputs, lookback, pattern):
    kwargs = dict(params)
    source = kwargs.pop("source", "close")
    if source == "range_position":
        top, bottom = frame.high.rolling(20).max(), frame.low.rolling(20).min()
        selected = (2 * divide(frame.close - bottom, top - bottom) - 1).clip(-1, 1)
    elif source == "log_return":
        selected = np.log(frame.close.where(frame.close > 0)).diff()
    else:
        selected = frame[source]
    call_inputs = [(selected if field == "close" and len(fields) == 1 else frame[field]).to_numpy(dtype="float64") for field in fields]
    if name == "MAVP":
        # A causal, variable period driven by a prior-close efficiency ratio.
        low, high = kwargs["minperiod"], kwargs["maxperiod"]
        if low > high:
            raise ValueError("Minimum period must not exceed the maximum period")
        p = frame.close
        efficiency = ((p - p.shift(low)).abs() / p.diff().abs().rolling(low).sum()).fillna(0).clip(0, 1)
        call_inputs.append((high - (high - low) * efficiency).to_numpy())
    with np.errstate(all="ignore"):
        raw = getattr(talib, name)(*call_inputs, **kwargs)
    if pattern:
        fn = abstract.Function(name)
        fn.set_parameters(kwargs)
        warmup = max(0, fn.lookback)
        bull, bear = (raw > 0).astype(float), (raw < 0).astype(float)
        bull[:warmup] = bear[:warmup] = np.nan
        return {"bullish": bull, "bearish": bear}
    if outputs == ("index",) or name in {"MINMAXINDEX", "MAXINDEX", "MININDEX"}:
        # Return relative age, rather than index from the origin of a paginated request.
        effective = kwargs.get("timeperiod", lookback + 1)
        values = raw if isinstance(raw, (list, tuple)) else (raw,)
        encoded = [np.where(np.arange(len(frame)) >= effective - 1, np.arange(len(frame)) - item, np.nan) for item in values]
        return dict(zip(outputs, encoded, strict=True))
    return dict(zip(outputs, raw if isinstance(raw, (tuple, list)) else (raw,), strict=True))


def native_studies():
    for code in talib.get_functions():
        fn = abstract.Function(code)
        info = fn.info
        group = GROUPS[info["group"]]
        fields = tuple(column for item in info["input_names"].values() for column in ([item] if isinstance(item, str) else item)
                       if column != "periods")
        inputs = []
        if fields == ("close",):
            special = "range_position" if code in {"ACOS", "ASIN"} else "log_return" if code == "EXP" else None
            inputs.append(SOURCE.model_copy(update={"default": special, "options": [special, *SOURCE.options]}) if special else SOURCE)
        for key, value in info["parameters"].items():
            if isinstance(value, int):
                upper = 8 if "matype" in key else max(250, value)
                lower = 0 if "matype" in key else 1
                fn.set_parameters({key: lower})
                if fn.lookback < 0:
                    lower += 1
                fn.set_parameters({key: value})
                inputs.append(integer(key, value, min(value, lower), upper,
                                       zh="均线类型（0–8）" if "matype" in key else "周期"))
            else:
                lower, upper = (-20., 20.) if key == "startvalue" else (0., 20.)
                if code == "MAMA":
                    lower, upper = .01, .99
                elif key == "vfactor":
                    upper = 1.
                inputs.append(real(key, float(value), min(lower, value), max(value, upper), .0001))
        pattern = group == "Candlesticks"
        overlay = pattern or group == "Trend" or group == "Price" or code in {"HT_TRENDLINE", "LINEARREG", "TSF", "AVGPRICE", "MEDPRICE"}
        outputs = tuple(info["output_names"])
        zh, description, aliases = _labels(code, info["display_name"], group, "TA-Lib")
        plots = signal_pair() if pattern else [
            curve(output, (code if output == "real" else output.replace("_", " ").title()), overlay, i,
                  **({"type": "histogram", "negative_color": "#dd8296"} if "hist" in output else {}))
            for i, output in enumerate(outputs)
        ]
        if code in {"MAXINDEX", "MININDEX", "MINMAXINDEX"}:
            description += " 数值表示距窗口极值的 K 线数量。"
        if code == "MAVP":
            description += " 可变周期由仅用过去价格的效率比映射到最短/最长周期。"
        if code in {"ACOS", "ASIN", "EXP"}:
            description += " 默认输入满足函数定义域，可在参数中切换原始价格。"
        yield Study(definition(f"talib_{code.lower()}", zh, info["display_name"], group, description, inputs, plots,
                               provider="TA-Lib", overlay=overlay, needs_volume="volume" in fields, aliases=aliases, short=code,
                               description_en=f"{info['display_name']} · TA-Lib; calculated from {', '.join(fields)}."),
                    partial(_native, name=code, fields=fields, outputs=outputs, lookback=fn.lookback, pattern=pattern))


PANDAS_SKIP = {"ma", "vp", "cdl_pattern", "tos_stdevall", "long_run", "short_run", "tsignals", "xsignals"}
PANDAS_SAFETY = {"centered": False, "include_chikou": False}
PANDAS_META = {"offset", "talib", "drift", "asint", "asbool", "trade_offset", "trend_reset", *PANDAS_SAFETY}
PANDAS_COLUMN = {"open_": "open", "high": "high", "low": "low", "close": "close", "volume": "volume"}


def _constant(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError):
        return None


def _exposed_parameters(function):
    defaults = {}
    syntax = ast.parse(inspect.getsource(function))
    for node in ast.walk(syntax):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.IfExp) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            fallback = _constant(node.value.orelse)
            if fallback is not None:
                defaults.setdefault(node.targets[0].id, fallback)
    for key, param in inspect.signature(function).parameters.items():
        if key in PANDAS_COLUMN or key in PANDAS_META or param.kind == inspect.Parameter.VAR_KEYWORD:
            continue
        default = defaults.get(key, param.default)
        if isinstance(default, bool):
            yield IndicatorInput(id=key, label=key, label_en=key, type="bool", default=default)
        elif isinstance(default, int):
            if "length" in key or key in {"fast", "slow", "signal", "smooth", "k", "d", "tenkan", "kijun", "senkou", "tclength", "p", "q", "poles"}:
                maximum = 3 if key == "poles" else 250
                minimum = 4 if function.__name__ == "hma" and key == "length" else min(2, default)
                yield integer(key, default, minimum, maximum)
            else:
                yield integer(key, default, min(0, default), max(1000, default), zh=key)
        elif isinstance(default, float):
            if key in {"q", "gamma", "distribution_offset", "a", "af0", "af", "max_af", "na", "nb", "nc", "nd"}:
                bounds = 0., 1.
            elif key == "phase":
                bounds = -100., 100.
            else:
                bounds = (0., max(20., default * 4))
            yield real(key, default, *bounds, step=.001, zh=key)
        elif key == "mamode" and isinstance(default, str):
            yield IndicatorInput(id=key, label="均线类型", label_en="Moving average", type="select", default=default,
                                 options=list(dict.fromkeys([default, "ema", "sma", "wma", "rma", "hma"])))
        elif key == "anchor":
            yield IndicatorInput(id=key, label="重置周期", label_en="Anchor", type="select", default="D", options=["D", "W", "M", "Q", "Y"])


def _pandas_result(frame, params, function, fields):
    values = dict(params)
    source = values.pop("source", "close")
    single = fields == ("close",)
    inputs = {key: frame[source if single else PANDAS_COLUMN[key]] for key in fields}
    signature = inspect.signature(function).parameters
    flags = {key: value for key, value in PANDAS_SAFETY.items() if key in signature}
    if function.__name__ == "vwap" and len(frame) > 1 and (frame.index[1] - frame.index[0]).days >= 1 and values.get("anchor") == "D":
        values["anchor"] = "W"
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        for category in (RuntimeWarning, UserWarning, FutureWarning):
            warnings.simplefilter("ignore", category)
        result = function(**inputs, **values, **flags, lookahead=False, talib=False)
    if isinstance(result, tuple):
        result = result[0]  # Ichimoku returns a second frame of projected, out-of-sample timestamps.
    if isinstance(result, pd.Series):
        return result.to_frame().reindex(frame.index)
    if isinstance(result, pd.DataFrame):
        return result.reindex(frame.index)
    return None


def _pandas_run(frame, params, *, function, fields, outputs, pattern):
    lengths = [value for key, value in params.items() if ("length" in key or key in {"fast", "slow"})
               and type(value) is int]
    result = _pandas_result(frame, params, function, fields) if len(frame) >= max(lengths, default=1) else None
    if result is None or result.shape[1] != len(outputs):
        return {key: np.full(len(frame), np.nan) for key in (("bullish", "bearish") if pattern else outputs)}
    values = [pd.to_numeric(result.iloc[:, i], errors="coerce").astype(float).to_numpy() for i in range(len(outputs))]
    if pattern:
        series = values[0]
        return {"bullish": np.where(np.isfinite(series), series > 0, np.nan),
                "bearish": np.where(np.isfinite(series), series < 0, np.nan)}
    return dict(zip(outputs, values, strict=True))


def pandas_studies():
    probe = probe_frame()
    for native_group, names in pandas_ta.Category.items():
        group = PANDAS_GROUPS[native_group]
        for name in names:
            if name in PANDAS_SKIP:
                continue
            function = getattr(pandas_ta, name, None)
            if function is None:
                continue
            signature = inspect.signature(function).parameters
            fields = tuple(key for key in signature if key in PANDAS_COLUMN)
            if not fields:
                continue
            inputs = list(_exposed_parameters(function))
            if fields == ("close",):
                inputs.append(SOURCE)
            default = {item.id: item.default for item in inputs}
            try:
                candidate = _pandas_result(probe, default, function, fields)
                prefix = _pandas_result(probe.iloc[:-17], default, function, fields)
                if candidate is None or prefix is None or candidate.shape[1] == 0:
                    continue
                left = candidate.iloc[:-17].to_numpy(dtype=float)
                right = prefix.to_numpy(dtype=float)
                if not np.isfinite(left).any() or left.shape != right.shape or not np.allclose(left, right, equal_nan=True):
                    continue
            except (IndexError, KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
                continue
            english = (inspect.getdoc(function) or name.upper()).splitlines()[0].removeprefix("Indicator: ").strip()
            code = name.upper()
            zh, description, aliases = _labels(code, english, group, "pandas-ta")
            pattern = name in {"cdl_doji", "cdl_inside"}
            overlay = pattern or native_group == "overlap" and name not in {"mmar", "rainbow"} or name in {
                "ha", "aberration", "accbands", "bbands", "donchian", "hwc", "kc", "cksp", "psar", "pmax",
            }
            outputs = tuple(f"series_{i + 1}" for i in range(candidate.shape[1]))
            plots = signal_pair() if pattern else [
                curve(key, re.sub(r"(?:_[-+]?\d+(?:[.]\d+)?)+$", "", str(title)).replace("_", " "), overlay, index,
                      **({"type": "histogram", "negative_color": "#dd8296"} if "hist" in str(title).lower() or str(title).startswith("MACDh") else {}))
                for index, (key, title) in enumerate(zip(outputs, candidate.columns, strict=True))
            ]
            yield Study(definition(f"pta_{name}", zh, english, group, description, inputs, plots, provider="pandas-ta",
                                   overlay=overlay, needs_volume="volume" in fields, aliases=aliases, short=code,
                                   description_en=f"{english} · pandas-ta; outputs: {', '.join(p.title for p in plots)}."),
                        partial(_pandas_run, function=function, fields=fields, outputs=outputs, pattern=pattern))


FINTA_DISTINCT = {
    "APZ": ("自适应价格区域", "Adaptive Price Zone", "Volatility", "用双重 EMA 平滑高低价与波幅，画出动态边界。", True, False),
    "BASP": ("买卖压力", "Buying and Selling Pressure", "Volume", "以收盘距高低点及成交量计算双侧压力。", False, True),
    "BASPN": ("归一化买卖压力", "Normalized Buying and Selling Pressure", "Volume", "分别将买卖压力除以其历史平滑基线。", False, True),
    "BBWIDTH": ("归一化布林宽度", "Bollinger Bandwidth", "Volatility", "布林上轨与下轨之差除以中轨。", False, False),
    "CFI": ("累计强力指数", "Cumulative Force Index", "Volume", "累加成交量加权价格变化。", False, True),
    "CHANDELIER": ("吊灯止损", "Chandelier Exit", "Structure", "近期极值加减 ATR 倍数，分别为多空跟踪线。", True, False),
    "DYMI": ("动态动量指数", "Dynamic Momentum Index", "Momentum", "根据近期波动率选择可变相对强弱周期。", False, False),
    "EVSTC": ("弹性量加权沙夫周期", "Elastic Volume Schaff Trend Cycle", "Cycles", "在弹性成交量均线差上计算双平滑周期。", False, True),
    "EVWMA": ("弹性成交量加权均线", "Elastic Volume Weighted Moving Average", "Volume", "以成交量相对滚动总量作为动态权重。", True, True),
    "EV_MACD": ("弹性成交量 MACD", "Elastic Volume Weighted MACD", "Volume", "计算快慢弹性量加权均线差与信号线。", False, True),
    "FRAMA": ("分形自适应均线", "Fractal Adaptive Moving Average", "Trend", "利用两半价格振幅估算分形维数并调整平滑。", True, False),
    "FVE": ("有限成交量估计", "Finite Volume Elements", "Volume", "根据两种价格变化及波动阈值归类并累积方向成交量。", False, True),
    "IFT_RSI": ("逆费舍尔 RSI", "Inverse Fisher RSI", "Momentum", "先平滑 RSI 偏移，再用逆费舍尔变换突出涨跌区间。", False, False),
    "MOBO": ("动量突破带", "Momentum Breakout Bands", "Volatility", "以窄标准差带过滤震荡，输出连续上下边界。", True, False),
    "PERCENT_B": ("布林百分比位置", "Bollinger Percent B", "Momentum", "当前价在布林双轨之间的位置，可越过 0–1。", False, False),
    "PZO": ("价格区间震荡", "Price Zone Oscillator", "Momentum", "按价格方向对收盘赋予符号后比较指数平滑。", False, False),
    "SMMA": ("平滑移动平均", "Smoothed Moving Average", "Trend", "采用 Wilder 型低权重平滑，突出长期价格变化。", True, False),
    "TMF": ("特威格资金流", "Twiggs Money Flow", "Volume", "对真实高低区间的资金流与成交量分别平滑并取比值。", False, True),
    "VAMA": ("量能调整均线", "Volume Adjusted Moving Average", "Volume", "根据成交量幅度调整价格均线的权重。", True, True),
    "VBM": ("波动调整动量", "Volatility Based Momentum", "Momentum", "以均真实波幅归一化指定窗口价格变动。", False, False),
    "VZO": ("成交量区间震荡", "Volume Zone Oscillator", "Volume", "比较按涨跌方向分配的量与总量的指数均值。", False, True),
    "WOBV": ("加权能量潮", "Weighted On-Balance Volume", "Volume", "累积价格变动幅度加权的成交量。", False, True),
    "ZLEMA": ("零滞后指数均线", "Zero Lag EMA", "Trend", "按周期补偿价格滞后，再做指数平滑。", True, False),
}


def _finta_run(frame, params, *, function, outputs):
    kwargs = dict(params)
    if "source" in kwargs:
        kwargs["column"] = kwargs.pop("source")
    with np.errstate(all="ignore"):
        result = function(frame, **kwargs)
    if isinstance(result, pd.Series):
        result = result.to_frame()
    return dict(zip(outputs, (result.iloc[:, index].reindex(frame.index).to_numpy(dtype=float)
                               for index in range(result.shape[1])), strict=True))


def finta_studies():
    probe = probe_frame()
    for code, (zh, en, group, desc, overlay, volume) in FINTA_DISTINCT.items():
        function = getattr(finta, code)
        signature = inspect.signature(function).parameters
        inputs = []
        for key, param in signature.items():
            value = param.default
            if key == "column":
                inputs.append(SOURCE)
            elif isinstance(value, bool):
                inputs.append(IndicatorInput(id=key, label="调整初始权重", label_en="Adjust initial weights", type="bool", default=value))
            elif isinstance(value, int):
                inputs.append(integer(key, value, 2, max(240, value)))
            elif isinstance(value, float):
                inputs.append(real(key, value, 0., max(20., value), .001))
        defaults = {item.id: item.default for item in inputs}
        try:
            sample = function(probe, **{("column" if k == "source" else k): v for k, v in defaults.items()})
            if isinstance(sample, pd.Series):
                sample = sample.to_frame()
            outputs = tuple(f"series_{i+1}" for i in range(sample.shape[1]))
            kernel = partial(_finta_run, function=function, outputs=outputs)
            calculated, prefix = kernel(probe, defaults), kernel(probe.iloc[:-17], defaults)
            if not all(np.allclose(values[:-17], prefix[key], equal_nan=True) for key, values in calculated.items()):
                continue
            if not any(np.isfinite(item).any() for item in calculated.values()):
                continue
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, NotImplementedError):
            continue
        plots = [curve(key, re.sub(r"(?:_[-+]?\d+(?:[.]\d+)?)+$", "", str(title)), overlay, index)
                 for index, (key, title) in enumerate(zip(outputs, sample.columns, strict=True))]
        yield Study(definition(f"finta_{code.lower()}", zh, en, group, desc, inputs, plots, provider="Finta",
                               overlay=overlay, needs_volume=volume, aliases=[code], short=code), kernel)
