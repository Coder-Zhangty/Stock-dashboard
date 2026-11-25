# Phase 2：核心指标引擎

对应根目录 `11.29技术文档.txt` 的第 4.1–4.4 节。主工作台在顶栏 **指标** 中打开；既有个股详情继续使用兼容指标接口。

## 数据流

```text
StandardOHLCV → OHLCV 向量 → 算子 → IndicatorPayload → Lightweight Charts
                                       ↑
                    IndicatorManifest → 参数面板
```

- **注册与参数**：`GET /api/indicators` 返回 11 个指标的 `IndicatorManifest`。工作台按 `inputs` 生成数字框、滑块、开关、选项和数据源选择；每个声明式图元可改颜色。按指标保存启用状态、参数和颜色到浏览器。服务端拒绝未知、越界及不匹配类型的参数。
- **计算**：常用指标通过同一个 Web Worker 计算，参数变化只提交相应指标。`POST /api/indicators/calculate` 也能运行全部内置公式，同时负责需要额外行情的跨周期指标。工作台不再随 K 线请求兼容指标数据；Python 算子位于 `backend/app/services/ta.py`，浏览器镜像位于 `frontend/src/lib/indicators/ta.ts`。
- **渲染**：`IndicatorPayload` 带严格递增的 `timestamps`，每条 `plots[].data` 都与之等长。`pane: main` 叠加价格主图，`sub_*` 以指标 ID 隔离，不同指标可拥有独立副图，所有图层共享时间轴。支持线、柱、面积、上下轨填充和 K 线标记；数值点可用 `colors` 覆盖颜色，柱状图支持正负分色及按量渐变。改变参数时更新对应 Series，保留图表实例、画线和时间范围。

## 算子约定

- `sma`、`ema`、`wma`、`vwap`、`rsi`、`macd`、`stoch`、`atr`、`bollinger_bands`、`stdev`、`highest`、`lowest`、`crossover`、`crossunder` 输入和输出长度相同。窗口不足或输入缺失在 Python 中用 `NaN` 表示，JSON 中为 `null`；交叉信号只有在前后两点有效时才产生 `true` / `false`。
- EMA 用第一个完整窗口的简单均值初始化；RSI / ATR 用 Wilder 平滑；布林带用总体标准差；KDJ 基于可配置的随机指标平滑并计算 `J = 3K − 2D`。
- VWAP 用 `(H + L + C) / 3` 加权，分钟线按 UTC 日期重置（当前覆盖市场的常规时段不跨 UTC 日期）；日线及以上从载入历史首根累计。首个时间片若从交易日中途开始，只使用载入后的成交量。合成品种或成交量口径不明时不启用 VWAP。

## 跨周期确认与防未来函数

「已收盘跨周期」支持 EMA 和已确认高点。可选周期取决于图表周期和市场的数据覆盖。

1. 后端将高周期 K 线的日期标签映射为**实际确认时间**：A 股用 XSHG，港股用 XHKG，美股用 XNYS 常规股票时段；加密市场 24/7，以 UTC 日切分。日历处理假日、午休、半日市和夏令时。合成式使用最晚确认的成分；交易日历缺失或分钟 K 线落在常规交易段外时，不猜测时间。
2. 剔除确认时间仍晚于服务器当前时间的高周期 K 线。向后关联时，每根低周期 K 线以其**开盘时点**作为查询时间，取 `confirmed_at <= lower_open` 的最后一个已确认值。因而日线上最终最高价不会出现在当天尚未收盘的分钟 K 线里；即使数据源已经返回了聚合中的日线，也不会使用它。每组数据只读取自身或更早的有效历史。
3. 本阶段保证收盘时序隔离；行情修订、前复权回溯及供应商实时延迟仍取决于 Phase 1 数据源。长周期或长参数若没有足够的历史，留空并显示预热提示。前复权行情不是历史时点的复权快照。

示例请求：

```http
POST /api/indicators/calculate
Content-Type: application/json

{
  "indicator_id": "confirmed_mtf",
  "symbol": "NVDA",
  "market": "US",
  "timeframe": "15m",
  "params": {"timeframe": "1D", "method": "EMA", "length": 20}
}
```
