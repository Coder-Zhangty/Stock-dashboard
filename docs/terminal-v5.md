# V5 实时行情与增量指标

对应 [《11.30技术文档4.txt》](../11.30技术文档4.txt)（`TDD-FIN-RT-2026-V5`）。可在图表工作台选择 **BTC-USDT、5 分钟**查看实时状态，添加 EMA、RSI、布林带或通道指标，再用「折叠副图」验证仅停止副图绘制。

## 行情与丢包恢复

- Binance `-USDT`：5 分钟、15 分钟、1 小时、日线；先用同交易所历史与累积 K 线取得基准，`aggTrade` 只累加未包含的连续成交，最终收盘以交易所 `kline.x` 为准。两条上游通道暂时错位时采用下一条权威 K 线，不重复累加成交量。
- Coinbase：5 分钟；高级交易 WS 提供累计 OHLCV，跨周期时用同交易所 REST 历史确认旧柱，再下发新柱。上游断序或读不到确认值时重建整条流，不伪造收盘。
- FastAPI 进程内为每个标的与周期共享一个上游采集任务，默认每 150 ms 冲刷，范围 100–250 ms。一次冲刷保留所有中间 `BAR_CLOSE`，同柱 `TICK_UPDATE` 只下发最新状态。当前部署的行情流和序列日志为单进程资源，多副本需要 WS 与回补请求粘在同一进程或迁移到共享日志。
- 沪深、港股和美股可配置接入授权行情转接器；未配置时和不支持的周期继续用行情快照。图表右上显示实时、回补或快照状态。目前未提供第三方授权凭据；已用协议夹具验证。

### 可选的授权证券上游

设置 `REALTIME_EQUITY_WS=wss://…`、`REALTIME_EQUITY_BEARER`、`REALTIME_EQUITY_MARKETS=CN,HK,US`。仅连接运维配置的受信任上游；后端用 Bearer 鉴权，浏览器不接触凭据。后端发送 `{type:"subscribe",symbol,market,timeframe,count,adjustment:"unadjusted"}`，转接器先返回 `{type:"snapshot",symbol,market,timeframe,adjustment,seq,forming,bars}`，之后发送 `{type:"bar",seq,closed,bar}` 或不占序列的 `heartbeat`。`bar` 是 `[开盘UTC毫秒,O,H,L,C,V]`，`forming` 是最后一根未收盘的时间戳或 `null`；成交量统一为股，价格不复权。分时以交易所的实际开盘、午休及提前收市时间分桶，日线用 UTC 午夜日期标签。转接器负责提供交易所级的同源历史与增量，不发送空档补造柱。复权图仍使用快照通路。

### 线协议

| 接口 | 数据 |
| --- | --- |
| `WS /api/v1/market/stream?market=CRYPTO&symbol=BTC-USDT&timeframe=5m` | 一次带 `epoch` 的 JSON 冷快照，之后是 MessagePack 二进制帧；空闲有心跳。 |
| 同一 WS 加 `epoch`、`after` | 从最后应用的序列续传。日志过期、进程重启或上游重建时发新快照。 |
| `GET /api/v1/market/gap-fill?symbol_id=…&epoch=…&from_seq=…` | `application/msgpack`，正文为有序的二进制帧数组。`from_seq` 包含在结果内；`409` 表示必须重取快照。 |
| `WS /api/v1/market/study-stream?...` | 登录后发送 `{indicator_id, instance_id, params}`；首次完整 `Plots`，之后仅两个时间点的数据及其行情 `seq`。 |

市场帧是定长字段数组 `[symbol_id, timeframe_s, seq, bar_unix_seconds, flags, open, high, low, close, volume]`。`flags & 1` 标识收盘；位 1–5 依次标识价格字段乘 100、量乘 `10⁸` 后以整数编码。只有可无损往返的值走紧凑路径，其余保持 `float64`。客户端把秒转回 UTC 毫秒。抽检 BTC 帧为 **37–41 字节**（只算应用层 MessagePack 正文，极小报价或不同精度时允许更长）。Uvicorn 的 WS 真实握手已验证协商 `permessage-deflate`；该设置不改变应用层精度。

每条流保留最近 4,096 条增量；客户端发现缺口时停止推进指标，按序消化回补和挂起帧。确认柱与新柱在后台也按序计算。用户脚本继续运行在受限 Python 子进程上；一个实例两次启动至少相隔 500 ms，整个实时调度池最多 4 路计算。网络事件继续合并等待，不为每个 Tick 排任务。载入或调整参数以及发生数据世代变更时才重建脚本的完整曲线。

## Web 与原生计算边界

- 核心源在 [`realtime-core/`](../realtime-core/)。已接入主图、分图行情 Worker：均线（含 TA-Lib SMA/EMA/WMA）、RSI、通道、MACD、布林、ATR、KDJ、VWAP、量柱及均线交叉。其余目录指标沿用既有批量／服务端计算，未声明为高频 Rust 增量算子。
- 同柱只试算，明确收盘才提交；滑窗极值用单调双端队列。Worker 通过 64 字节头部和 10,000 根 OHLCV/指标 `Float64` 环共享缓冲区发布，读取端用原子世代/序列检查，只读取渲染需要的尾部切片，不结构化克隆历史数组。禁用跨源隔离时自动转移尾部二进制缓冲。部署反代需保留 COOP、COEP 并支持 WS Upgrade。
- 页面隐藏、窗格离屏或指标副图折叠时仍计算，绘制暂停；恢复拉取最新可用状态。正常实时帧调用 `series.update()`；冷热切换、超长暂停恢复或快照换代允许以有界历史重建。图表补丁精确锁定 Lightweight Charts 5.3.0，避免同一个显示帧里对每条指标重复执行 autoscale；升级依赖需复验。
- 原生 C ABI、Windows DLL、Node-API 后台线程、Android JNI 和 iOS XCFramework 构建入口共用 Rust 数据结构。C ABI 可直接解析 MessagePack；Android `updateFrame` 校验标的、周期和下一个序列再推进内核。验证了 Windows DLL、Node 和 Electron 28 运行时的后台线程，以及 macOS、Linux、iOS 和 Android 的 Rust 静态目标编译。现有 Electron 窗口仍使用 Web Worker 路径；原生模块可独立调用。未完成 Android NDK 链接、Xcode 封装与 iOS/Android 实机验收，未增加移动 App 与跨端离线同步。

## 复现

```powershell
# 仓库根目录，修改 Rust 后重建提交到 frontend/public 的 WASM
rustup target add wasm32-unknown-unknown
.\realtime-core\build-web.ps1
cargo build --manifest-path realtime-core/Cargo.toml --release --locked

# backend/
python -m pip install -r requirements.txt
python -m pytest -q
python -m scripts.bench_realtime_core ../realtime-core/target/release/realtime_core.dll
# 沙箱压测额外使用 psutil
python -m scripts.bench_realtime_studies --users 200 --seconds 22

# frontend/
npm test
npm run build
```

本地压测请用独立库运行 `scripts.realtime_qa_server:app`（绑定 `127.0.0.1:8032`），从 `frontend/` 执行 `python qa/realtime_v5.py --foreground 60 --background 600`。夹具生成 100 帧/秒、在真实 WS 输出上丢一帧并通过真实 `/gap-fill` 恢复。需要 Playwright Chromium；可加 `--headed` 测试实际切标签。如果 Chromium 未产生后台状态，脚本注入 visibility 事件并如实标记，不等同于移动设备、系统休眠或网络断开验收。普通部署入口仍是 `app.main:app`。

原生后台线程烟测从 `realtime-core/platform/node/` 运行 `npx node-gyp@11 configure build`、`node smoke.cjs`；`node check-wasm.cjs` 用同一组输入对照 WASM 与原生。Android 和 iOS 构建入口分别为 `realtime-core/platform/android/build-jni.sh` 和 `realtime-core/platform/apple/build-xcframework.sh`。

## 本地验证记录

- 真实行情：Binance BTC-USDT 与 Coinbase BTC-USD 的网关均收到实时报文；在 Binance 真实运行中验证收盘帧与下一根形成帧序列连续，断开重连返回与 HTTP 回补完全相同的二进制帧。Windows Chromium 分别验证共享内存与 transferable 后备通道，以及副图折叠期间继续吸收行情。真实 Binance 流上的 AST 脚本收到 390 点冷启动及 2 点尾差。
- 数值验收：Windows DLL 的 15 个算子实例（含 MACD、布林带）经 5,000 次盘中覆写和 500 次收盘，逐次对照 TA-Lib，最大误差 `2.44e-11`。原生 P95 `0.0027 ms`，WASM P95 `0.0013 ms`，相同输入下 WASM 与原生输出偏差为 0。这些是内核调用指标，不含浏览器绘制和网络。
- 压测夹具：200 个并发订阅执行实际沙箱，22 秒内完成 3,723 次计算，4 个子进程，最小重算间隔 500.0 ms，进程 RSS 峰值 326.5 MiB，采样 CPU 约 1.60 核，结束无遗留等待者或子进程。
- 回归：后端 135 项（含真实 PostgreSQL 集成项）、前端 52 项测试与 Vite 生产构建通过，Rust 格式和 Clippy 检查通过。真实 Python 编码生成的 128 个二进制帧逐个在 Windows 原生 ABI 中无损解码。原离线／虚拟 Passkey 与知识库／FactSheet／研报页面的浏览器回归通过。
- 四分屏夹具最终通过：60 秒、每屏 15 指标，实测 100.02 帧/秒、rAF 中位数 60.01 FPS、10 个主线程长任务；600 秒模拟后台期间 0 次行情绘制，四窗格最慢 33.8 ms 完成行情及指标提交。恢复时网关序列 66048，四窗格提交序列 66049–66052。另用每秒收盘一次的高密度夹具验证 32 秒积压，最慢 68.6 ms。此验收使用无头 Chromium 的 visibility 事件模拟；物理设备切后台及桌面系统休眠未验收。
