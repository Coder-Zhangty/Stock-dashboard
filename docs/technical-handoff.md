# Trade Dashboard 技术交接

**交接时点：2026-11-30。** Phase 1–10 已在现有仓库实现；`11.30技术文档2.txt`（`TDD-FIN-CORE-2026-V4`）的功能已接入本地工作台，最新 600 秒 Chromium 夹具复验因分离 DOM 断言失败。[`11.30技术文档3.txt`](../11.30技术文档3.txt) 的 [Milestone 1](terminal-milestone-1.md) 已实现服务端和 Web 底座，[Milestones 2–3](terminal-milestones-2-3.md) 已接入知识库、动画和数据锚定研报。

## 1. 环境与工作树

- 仓库：`C:\Users\Zty20\Desktop\项目\trade-dashboard`。Web 前端为 React 19、TypeScript、Vite、Lightweight Charts 5.3.0；后端为 FastAPI、SQLite，研究扫描另用 DuckDB、NumPy 和 Numba。
- 本地生产构建预览：[127.0.0.1:8021/?panel=ai](http://127.0.0.1:8021/?panel=ai)；`GET /api/health` 可确认服务状态。Vite 开发端口 `5174`，代理 `/api` 与工作区 WebSocket。后端从 `backend/` 启动，开发库默认是 `backend/storage/app.db`。
- Phase 8–10、V4 和两份技术规格涉及的改动仍在工作树，含大量未提交文件。先看 `git status --short`，保留既有工作；本轮没有提交、推送或部署到远端。
- 配置看 [`.env.example`](../.env.example)。模型凭据由后端管理；交接文档、提交和浏览器不应包含 API Key、会话令牌或测试账号密码。

```powershell
# 后端：从仓库的 backend/ 运行
python -m pip install -r requirements.txt
$env:FRONTEND_DIST_DIR = (Resolve-Path '../frontend/dist').Path  # 仅在已完成前端构建且需要同源预览时设置
python -m uvicorn app.main:app --host 127.0.0.1 --port 8021

# 前端：从仓库的 frontend/ 运行
npm ci
npm run dev
# 需要同源生产预览时运行 npm run build，生成 frontend/dist
```

## 2. 已有功能和入口

| 范围 | 交接要点 |
| --- | --- |
| Phase 1–7 | 现有专业图表、合成标的、多图、回放、研究工具、警报、微观结构、模拟交易和风控。逐期文档见 [Phase 1](terminal-phase-1.md)、[2](terminal-phase-2.md)、[3](terminal-phase-3.md)、[4](terminal-phase-4.md)、[5](terminal-phase-5.md)、[6](terminal-phase-6.md)、[7](terminal-phase-7.md)。实盘券商通路未通过真实联调，默认关闭。 |
| [Phase 8](terminal-phase-8.md) | 设备会话、短期 Access/轮换 Refresh、分级配额、命名布局、资产、独立画线与脚本、WebSocket 游标通知、历史和回滚。SMTP/SMS/OAuth 已用模拟或夹具验证。当前是 Web 同步底座，版本冲突拒绝覆盖，草稿保留在当前标签页。 |
| [Phase 9](terminal-phase-9.md) | 可执行指标目录原有 520 项，V4 新增 `intrabar_mtf` 后为 **521 项**。顶部 **ƒx 指标** 或 `/` 打开目录，支持多实例、参数、收藏与云同步。历史财务序列已验证 A 股和美股；港股缺少经验证的历史披露日期来源。 |
| [Phase 10](terminal-phase-10.md) | **AI 助手 → 图表 Agent** 操作活跃图窗格；支持图表诊断、指标编辑、画图、脚本编译、事务回执及撤销/重做。此前已用后端默认 `deepseek-v4-pro` 验证真实诊断与工具调用。V4 将模型侧指标读数压缩为最近 5 根，增加确认波段、方向和事件。 |
| [V4](terminal-v4.md) | 主图底部 **VPVR** 和 **微观结构与会诊 → 固定区间**；**多图布局 → 纵向窗格共享时间轴**；Canvas 结构图层、画线命中和拖拽吸附、5,000 根以上像素列 OHLCV 聚合；增量指标、两类跨周期、AI 影线纠偏、进程沙箱和张量扫描。 |

## 3. 关键代码地图

| 子系统 | 文件与约定 |
| --- | --- |
| 图表、共享时间轴 | [`frontend/src/components/KLineChart.tsx`](../frontend/src/components/KLineChart.tsx)、[`ChartWorkspace.tsx`](../frontend/src/features/dashboard/ChartWorkspace.tsx)、[`SecondaryChart.tsx`](../frontend/src/features/dashboard/components/SecondaryChart.tsx)、[`denseCandles.ts`](../frontend/src/lib/denseCandles.ts)。纵向模式使用同一个原生 `TimeScale` 及独立价格轴；横向网格继续用已有联动。`frontend/vite.config.ts` 针对精确锁定的 Lightweight Charts 5.3.0 修复聚合倍率变化后视口失效；升级依赖时须重测缩放和命中检测。 |
| VPVR 与绘图 | [`volumeProfile.ts`](../frontend/src/lib/volumeProfile.ts)、[`useMicrostructure.ts`](../frontend/src/features/dashboard/useMicrostructure.ts)、[`terminalOverlays.ts`](../frontend/src/lib/terminalOverlays.ts)、[`chartDrawings.ts`](../frontend/src/lib/chartDrawings.ts)。默认 200 桶、64 根一份前缀检查点，整块差分加有限边缘分配；价格网格不变时复用检查点。选区逐笔覆盖完整才使用逐笔分布，否则整个选区用 OHLCV 估计。几何持久化用时间戳和价格，6 px 命中、8 px 内 OHLC 吸附。 |
| 指标与行情时钟 | [`frontend/src/lib/indicators/stream.ts`](../frontend/src/lib/indicators/stream.ts)、[`indicator.worker.ts`](../frontend/src/lib/indicators/indicator.worker.ts)、[`useIndicators.ts`](../frontend/src/features/dashboard/useIndicators.ts)、[`backend/app/services/indicator_engine.py`](../backend/app/services/indicator_engine.py)、[`indicator_native_window.py`](../backend/app/services/indicator_native_window.py)、[`indicator_clock.py`](../backend/app/services/indicator_clock.py)、[`market_gateway.py`](../backend/app/services/market_gateway.py)。同 timestamp 覆写形成中结果，新 timestamp 固化上一根状态。合成指标基于交易日历交集，不前填休市柱。`confirmed_mtf` 和 `intrabar_mtf` 的时间语义分开。 |
| 账号、同步和 Agent | [`backend/app/services/cloud_workspace.py`](../backend/app/services/cloud_workspace.py)、[`device_sessions.py`](../backend/app/services/device_sessions.py)、[`frontend/src/contexts/CloudWorkspaceContext.tsx`](../frontend/src/contexts/CloudWorkspaceContext.tsx)、[`useCloudLayout.ts`](../frontend/src/features/dashboard/useCloudLayout.ts)、[`useCanvasAgent.ts`](../frontend/src/features/dashboard/useCanvasAgent.ts)、[`semanticChart.ts`](../frontend/src/lib/semanticChart.ts)、[`backend/app/services/canvas_agent.py`](../backend/app/services/canvas_agent.py)。Agent 由 `POST /api/canvas-agent/analyze` 生成计划和证据，`PUT /api/canvas-agent/transactions/{id}` 激活或撤销持久变更；影线锚点仅在证据区间的 ±3 根查找，未收盘确认的转折不送给模型。 |
| 自定义脚本和扫描 | [`indicator_sandbox.py`](../backend/app/services/indicator_sandbox.py)、[`indicator_process.py`](../backend/app/services/indicator_process.py)、[`indicator_limits.py`](../backend/app/services/indicator_limits.py)、[`market_tensor.py`](../backend/app/services/market_tensor.py)、[`research_store.py`](../backend/app/services/research_store.py)、[`research_scan.py`](../backend/app/services/research_scan.py)。受限 AST 解释执行，工作进程复用，1.5 秒执行超时，256 MiB 进程限额。已缓存且受支持的扫描因子使用驻留张量和 Numba，其他因子继续走原有执行路径。 |

## 4. 验收证据与接手顺序

1. **最新完整浏览器复验未通过。** 修补 Lightweight Charts 聚合重建的命中检测异常后，600 秒夹具复验完成 **3,552 次滚轮、100 次应用、100 次撤销**，平均 **59.64 FPS**，活动 Canvas 保持 **19 个**，捕获 **0 个浏览器异常**；结束时 Chrome 报告 **4 棵分离 DOM 树**，脚本退出码为 1。运行号 `sh_22a718c8a001FW56ki7PCuLhux`；历次结果及真实行情复核见 [`docs/terminal-v4.md`](terminal-v4.md)。
2. **回归与性能基线。** 本轮重跑后端 `python -m pytest -q`，**114 通过**；前端 `npm test`，**46 通过**。既有 `npm run build` 通过，8021 预览与现有 `frontend/dist` 一致。56 个 TA‑Lib 有限窗口指标/形态逐值误差小于 `1e-9`。VPVR 热查询 P95 **0.10 ms**，15 实例 Worker 内核每 25 次更新 P95 **0.10 ms**；5,000×500 的四因子热缓存扫描中位数 **23.45 ms**，冷读和初始化 **1.81 s**。指标内核、缓存扫描和真实行情传输是不同的测量边界。
3. **保留供应商与执行范围说明。** 10 万柱与批量 AI 回执用合成夹具压测，普通行情接口的返回量由供应商决定，当前更新是行情快照，未接通全市场 10–20 Hz 实盘推送。第三方研究及自定义扫描仍有批量或逐标的路径。不要将这些限制写成已完成项。

```powershell
# 在 backend/：后端回归及扫描基准
python -m pytest -q
python -m tests.bench_v4_scan

# 在 frontend/：构建、短测和完整验收
npm test
npm run build
# 浏览器脚本需要 Python Playwright 和 Chromium。先启动 8021 同源预览。
python qa/v4_soak.py --url http://127.0.0.1:8021 --seconds 90 --cycles 25 --layout-every 3
python qa/v4_soak.py --url http://127.0.0.1:8021 --seconds 600 --cycles 100
```

完整脚本要求 600 秒、100 次应用和撤销、平均 55 FPS 以上、无浏览器异常、0 个分离 DOM，且活动 Canvas 数不变。行情与回执由夹具提供，脚本不下单、不使用真实账号。

## 5. `11.30技术文档3.txt` 进度

这是独立的后续工作，虽然标题也写有 `v4.0`，但与底层引擎的 `TDD-FIN-CORE-2026-V4` 不同：

1. **[三端认证、增量同步与警报](terminal-milestone-1.md)**：沿用 Phase 8 账号和业务表，已新增原生令牌和设备配对协议、OIDC 和 Passkey、`/api/v1/sync/push`、`/pull`、Web IndexedDB Outbox、顶层字段合并及前台警报。APNs 和 FCM 支持直连，国内 Android 渠道用 HTTPS relay。双 Chromium 会话复验覆盖离线刷新、重连和冲突合并；第三方认证/推送仍需部署配置和实端联调。
2. **[双层知识库和微剧本动画](terminal-milestones-2-3.md)**：521 张指标卡、701 张形态卡，支持 PostgreSQL 批量导入、全文查卡、逐帧学习和正反示例。
3. **[确定性 FactSheet 与 Hybrid RAG](terminal-milestones-2-3.md)**：行情、指标与结构位在服务端计算；元数据、关键词、向量三路召回，用事实锚点验证数值、比较及失效边界。在 AI 助手内选择「数据锚定研报」。
4. **桌面／移动端整合**：当前只有响应式 Web 已验证；原生桌面与移动客户端、本地 SQLite 同步、弱网冲突测试留给后续里程碑。

## 6. `11.30技术文档4.txt` 实时流式架构

[V5 实时行情与增量指标](terminal-v5.md)记录网关、MessagePack/回补契约、WASM 工作线程、桌面与移动原生 ABI、脚本尾差，以及真实联调和压测边界。旧文档的 Milestone 4 暂停。

### 给新对话的起始提示

> 继续 `C:\Users\Zty20\Desktop\项目\trade-dashboard` 的开发。先读 `CLAUDE.md`、本页、`docs/terminal-v4.md` 和 `docs/terminal-v5.md`，保留既有改动，区分真实外部联调、夹具测试和未验收项。
