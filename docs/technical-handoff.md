# Trade Dashboard 技术交接

**交接时点：2026-12-01。** 最新一轮完成了网页与 Windows 工作台的双主题修复和主 K 线双轴拖动，生产构建已通过，Windows x64 已打包并实机复验。三套行情配色、统一设置／独立账号入口、Phase 1–10、V4、V5 与 `11.30技术文档3.txt` 的 Milestones 1–3 都是现有基线。**该文档的 Milestone 4 继续暂停**；Windows 工作台已经可用，三端离线整合与验收另计。

## 1. 产物、启动与工作树

- 仓库：`C:\Users\Zty20\Desktop\项目\trade-dashboard`。Web 前端为 React 19、TypeScript、Vite、Lightweight Charts 5.3.0；后端为 FastAPI、SQLite，研究扫描另用 DuckDB、NumPy 和 Numba。
- 最新产物：[Windows 安装包](../desktop/dist/appearance-and-chart-pan/Trade%20Dashboard%20Setup%201.0.0.exe) · [免安装 EXE](../desktop/dist/appearance-and-chart-pan/win-unpacked/Trade%20Dashboard.exe)。已验证免安装 EXE 实际运行，未执行系统安装。`desktop/dist/` 不入 Git；换机器需重新构建。此包未签名，运行依赖本机 Python 与 `backend/requirements.txt`。
- Windows 默认端口 `8032`；交接时新版用独立预览配置目录 `%LOCALAPPDATA%\Trade Dashboard Theme Preview` 启动在 `8056`，`/api/health` 返回 `ok`。普通 Web 使用 Vite `5174` → FastAPI `8021`；同源生产预览可用 `FRONTEND_DIST_DIR` 指向 `frontend/dist`。临时测试端口和进程不保证跨会话保留。
- 当前 `main` 的 HEAD 为 `0885faf`。设置、配色、主题、拖动和 QA 脚本仍在工作树，含未跟踪文件。先看 `git status --short` 与 diff，保留已有工作；本轮未提交、推送或部署到远端。
- 配置看 [`.env.example`](../.env.example)。模型凭据由后端管理；交接文档、提交和浏览器不应包含 API Key、会话令牌或测试账号密码。

```powershell
# 后端：从仓库的 backend/ 运行
python -m pip install -r requirements.txt
# 同源生产预览：构建好 frontend/dist 后，再设这一项；Vite 开发模式可跳过
$env:FRONTEND_DIST_DIR = (Resolve-Path '../frontend/dist').Path
python -m uvicorn app.main:app --host 127.0.0.1 --port 8021
```

```powershell
# 从仓库根目录运行
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev
# 同源生产预览或发布时使用
npm.cmd --prefix frontend run build
# Windows x64：已有客户端运行时，换一个未占用的输出目录
npm.cmd --prefix desktop install
npm.cmd --prefix desktop run build:win -- '-c.win.signAndEditExecutable=false' '-c.directories.output=dist/<new-output>' --publish never
```

## 2. 最新改动与维护约定

| 范围 | 文件与约定 |
| --- | --- |
| 主题和行情配色 | **设置 → 外观与行情**提供浅色、深色、跟随系统以及绿涨红跌、红涨绿跌、蓝涨橙跌三套配色。[`AppearanceContext.tsx`](../frontend/src/contexts/AppearanceContext.tsx) 在根节点发布 `data-theme`、`data-market-colors`、`--db-up/down`；Web 主题与配色用本地存储，Electron 主题由窗口首选项保存。旧红涨设置可迁移，显式选择优先。 |
| 页面与画布样式 | [`index.css`](../frontend/src/index.css) 定义共用文字、背景、悬停、选中、状态与 `--chart-canvas-*` 颜色；[`workbench.css`](../frontend/src/workbench.css)、[`terminal.css`](../frontend/src/terminal.css) 及局部样式消费这些变量。修复范围包括因子筛选、资讯摘要、布局菜单、指标设置、绘图栏、知识库、云工作区、账号和 AI。[`chartTheme.ts`](../frontend/src/lib/chartTheme.ts) 提供 Canvas 颜色读取；[`KLineChart.tsx`](../frontend/src/components/KLineChart.tsx) 与 [`MinuteChart.tsx`](../frontend/src/components/MinuteChart.tsx) 切换主题时更新图表选项，保留视口。 |
| 双轴拖动 | [`vite.config.ts`](../frontend/vite.config.ts) 在 Lightweight Charts **5.3.0** 的开发和生产模块中通过原生拖动管线启用 `handleScroll.priceDrag`。点击或纯横拖保留 autoscale；纵向达到 **4 px** 后转手动价格范围，可斜拖。启用绘图工具、橡皮擦或固定区间选点时禁用纵向平移；原横拖、[`priceAxisZoom.ts`](../frontend/src/lib/priceAxisZoom.ts) 滚轮缩放及「适应价格范围」保留。升级图表库须复核两套补丁以及聚合、对数坐标、实时批处理。 |
| 设置与账号 | [`SettingsDrawer.tsx`](../frontend/src/components/settings/SettingsDrawer.tsx) 是统一设置；账号由独立入口进入，登录／注册为 [`AccountSignIn.tsx`](../frontend/src/features/chat/AccountSignIn.tsx)，设备与会话管理为 [`AccountSettings.tsx`](../frontend/src/components/settings/AccountSettings.tsx)。Electron 的 `Ctrl+,` 打开外观设置。 |
| 桌面工作台 | [`desktop/main.js`](../desktop/main.js)、[`desktop/workbench.js`](../desktop/workbench.js) 管理窗口、标签与持久化，[`DesktopShell.tsx`](../frontend/src/features/desktop/DesktopShell.tsx) 管理界面。历次 Windows 修复、八项验收和 TradingView 对照证据见 [桌面工作台文档](desktop-workbench.md)。未支持的逐笔、秒线、价格范围及绘图工具继续置灰。 |

## 3. 既有功能与关键代码

- [Phase 1–7](terminal-phase-1.md)：专业图表、合成标的、多图、回放、研究工具、警报、微观结构、模拟交易和风控。逐期文档为 `docs/terminal-phase-1.md` 至 `docs/terminal-phase-7.md`。实盘券商通路未通过真实联调，默认关闭。
- [Phase 8](terminal-phase-8.md)：设备会话、短期 Access/轮换 Refresh、分级配额、云布局、独立画线和脚本、游标通知、历史回滚。SMTP/SMS/OAuth 的外部通道需部署配置。
- [Phase 9](terminal-phase-9.md)：V4 加入 `intrabar_mtf` 后目录共 521 项，顶部 **ƒx 指标** 或 `/` 打开，支持多实例、参数、收藏、同步。港股历史财务缺少经过验证的历史披露日期来源。
- [Phase 10](terminal-phase-10.md)：**AI 助手 → 图表 Agent** 操作活跃窗格，支持诊断、指标、画图、脚本、事务回执及撤销／重做；历史真实联调用 `deepseek-v4-pro` 验证。

| 子系统 | 文件与约定 |
| --- | --- |
| 图表、共享时间轴 | [`ChartWorkspace.tsx`](../frontend/src/features/dashboard/ChartWorkspace.tsx)、[`SecondaryChart.tsx`](../frontend/src/features/dashboard/components/SecondaryChart.tsx)、[`denseCandles.ts`](../frontend/src/lib/denseCandles.ts)。纵向模式使用同一个原生 `TimeScale` 和独立价格轴；横向网格沿用已有联动；密集 K 线按像素列做 OHLCV 聚合。 |
| VPVR 与绘图 | [`volumeProfile.ts`](../frontend/src/lib/volumeProfile.ts)、[`useMicrostructure.ts`](../frontend/src/features/dashboard/useMicrostructure.ts)、[`terminalOverlays.ts`](../frontend/src/lib/terminalOverlays.ts)、[`chartDrawings.ts`](../frontend/src/lib/chartDrawings.ts)。默认 200 桶、64 根一份前缀检查点，整块差分加有限边缘分配；价格网格不变时复用检查点。选区逐笔覆盖完整才使用逐笔分布，否则整个选区用 OHLCV 估计。几何持久化用时间戳和价格，6 px 命中、8 px 内 OHLC 吸附。 |
| 指标与行情时钟 | [`frontend/src/lib/indicators/stream.ts`](../frontend/src/lib/indicators/stream.ts)、[`indicator.worker.ts`](../frontend/src/lib/indicators/indicator.worker.ts)、[`useIndicators.ts`](../frontend/src/features/dashboard/useIndicators.ts)、[`backend/app/services/indicator_engine.py`](../backend/app/services/indicator_engine.py)、[`indicator_native_window.py`](../backend/app/services/indicator_native_window.py)、[`indicator_clock.py`](../backend/app/services/indicator_clock.py)、[`market_gateway.py`](../backend/app/services/market_gateway.py)。同 timestamp 覆写形成中结果，新 timestamp 固化上一根状态。合成指标基于交易日历交集，不前填休市柱。`confirmed_mtf` 和 `intrabar_mtf` 的时间语义分开。 |
| 账号、同步和 Agent | [`backend/app/services/cloud_workspace.py`](../backend/app/services/cloud_workspace.py)、[`device_sessions.py`](../backend/app/services/device_sessions.py)、[`frontend/src/contexts/CloudWorkspaceContext.tsx`](../frontend/src/contexts/CloudWorkspaceContext.tsx)、[`useCloudLayout.ts`](../frontend/src/features/dashboard/useCloudLayout.ts)、[`useCanvasAgent.ts`](../frontend/src/features/dashboard/useCanvasAgent.ts)、[`semanticChart.ts`](../frontend/src/lib/semanticChart.ts)、[`backend/app/services/canvas_agent.py`](../backend/app/services/canvas_agent.py)。Agent 由 `POST /api/canvas-agent/analyze` 生成计划和证据，`PUT /api/canvas-agent/transactions/{id}` 激活或撤销持久变更；影线锚点仅在证据区间的 ±3 根查找，未收盘确认的转折不送给模型。 |
| 自定义脚本和扫描 | [`indicator_sandbox.py`](../backend/app/services/indicator_sandbox.py)、[`indicator_process.py`](../backend/app/services/indicator_process.py)、[`indicator_limits.py`](../backend/app/services/indicator_limits.py)、[`market_tensor.py`](../backend/app/services/market_tensor.py)、[`research_store.py`](../backend/app/services/research_store.py)、[`research_scan.py`](../backend/app/services/research_scan.py)。受限 AST 解释执行，工作进程复用，1.5 秒执行超时，256 MiB 进程限额。已缓存且受支持的扫描因子使用驻留张量和 Numba，其他因子继续走原有执行路径。 |

## 4. 验收与复现

- **本轮通过**：前端 57 项、桌面状态 3 项、Vite 生产构建和 Windows x64 打包。Chromium 网页与实际 Electron 跑过 [双主题与拖动 QA](../frontend/qa/theme_and_pan.py)：布局悬停、指标输入、筛选与摘要、个股分时有／无数据及 K 线、知识库、研究、云工作区、账号／AI 入口。手势覆盖线性／对数坐标、横／纵／斜拖、价格轴滚轮、Auto、共享时间轴和画线。这里使用固定行情和摘要响应，核验渲染与交互。
- **真实会话**：两端复验三套涨跌配色重绘及重载保存、注册、密码显示、当前设备、退出与重新登录；网页端另验证远程注销另一设备。截图在本机 `%LOCALAPPDATA%\Temp\opencode\trade-theme-qa`。Electron UI 回归用独立配置目录；若出现 CDP 点击或 Canvas 重绘超时，先将实际 Windows 窗口切到前台。
- **本轮 V5 短回归**：四窗格、12 秒、网关约 100.07 帧/秒、rAF 中位数约 60.01 FPS；夹具注入断序并经过真实回补接口。更早的 V5 60 秒前台／600 秒模拟后台结果见 [V5 验收](terminal-v5.md#本地验证记录)。本轮未重跑后端全套或 V5 长时测试。
- **V4 旧待办**：最新有记录的 600 秒完整夹具复验为 2026-11-30，59.64 FPS、19 个活动 Canvas、0 次浏览器异常，GC 后 **4 棵分离 DOM**，零分离 DOM 断言未通过；本轮没有重跑。V4 的 VPVR、TA-Lib、扫描基准与详细复现见 [V4 文档](terminal-v4.md)。V5 回归结果不能替代此项。

```powershell
# 从仓库根目录。浏览器 QA 需要 Python Playwright 和 Chromium。
npm.cmd --prefix frontend test
node --test desktop/workbench.test.js
python frontend/qa/theme_and_pan.py http://127.0.0.1:8021
# Windows QA：以下端口须对应有独立 user-data-dir 的真实 Electron 测试实例
python frontend/qa/theme_and_pan.py http://127.0.0.1:8055 --electron http://127.0.0.1:9285
# V5：先按 terminal-v5.md 启动独立数据库的 realtime_qa_server
python frontend/qa/realtime_v5.py --url http://127.0.0.1:8057 --foreground 12 --background 0
```

主题 QA 可加 `--screenshots <目录>`；`--theme-only` 用于只跑界面。专用 Electron QA 启动参数为 `--user-data-dir=<隔离目录> --remote-debugging-port=9285 --remote-debugging-address=127.0.0.1`，同时设置 `TRADE_DESKTOP_PORT=8055`。日常启动不需远程调试。测试和预览用独立的 SQLite、缓存路径与 Python 进程。

## 5. 规格进度与保留边界

[`11.30技术文档2.txt`](../11.30技术文档2.txt) 是 **底层引擎 V4**，与 [`11.30技术文档3.txt`](../11.30技术文档3.txt) 的产品里程碑独立：

1. **[三端认证、增量同步与警报](terminal-milestone-1.md)**：沿用 Phase 8 账号和业务表，已新增原生令牌和设备配对协议、OIDC 和 Passkey、`/api/v1/sync/push`、`/pull`、Web IndexedDB Outbox、顶层字段合并及前台警报。APNs 和 FCM 支持直连，国内 Android 渠道用 HTTPS relay。双 Chromium 会话复验覆盖离线刷新、重连和冲突合并；第三方认证/推送仍需部署配置和实端联调。
2. **[双层知识库和微剧本动画](terminal-milestones-2-3.md)**：521 张指标卡、701 张形态卡，支持 PostgreSQL 批量导入、全文查卡、逐帧学习和正反示例。
3. **[确定性 FactSheet 与 Hybrid RAG](terminal-milestones-2-3.md)**：行情、指标与结构位在服务端计算；元数据、关键词、向量三路召回，用事实锚点验证数值、比较及失效边界。在 AI 助手内选择「数据锚定研报」。
4. **三端客户端整合与自动化压测：暂停。** 已有 Electron 工作台和 Web 同步底座可用；完整移动客户端、原生离线存储和跨端弱网冲突验收仍未交付。勿将桌面外观／图表修复计为 Milestone 4。

[`11.30技术文档4.txt`](../11.30技术文档4.txt) 是 **[V5 实时行情与增量指标](terminal-v5.md)**：Binance／Coinbase 已有真实流验证，授权的沪深、港股、美股 WS 缺少真实上游凭据；未配置或不支持的周期走快照。保留 MessagePack 序列与回补、Rust/WASM Worker 和指标尾差通路。原生 Node-API 独立验证过，Electron 图表目前仍走 Web Worker，移动封装及实机未验收。部署反代需保留 COOP／COEP 与 WebSocket Upgrade。真实移动后台、系统休眠和新版本的长时压测不在本轮验收范围。

### 给新对话的起始提示

> 继续维护 `C:\Users\Zty20\Desktop\项目\trade-dashboard`。先读 `CLAUDE.md`、`docs/technical-handoff.md`，运行 `git status --short` 并保留现有未提交改动。网页和 Windows 的双主题、三套行情配色、统一设置／账号与 K 线双轴拖动已交付，依现有基线处理我接下来给的任务。保留 Milestones 1–3 与 V5 实时通路；`11.30技术文档3.txt` 的 Milestone 4 继续暂停。涉及桌面、V4 或 V5 时查对应文档，分别报告真实联调、夹具与未验收项。
