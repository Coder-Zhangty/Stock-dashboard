# Trade Dashboard 技术交接

**交接时点：2026-12-02。** 目标是让 Web 和 Windows 工作台尽量贴近 TradingView 的布局与交互，由同一台新加坡后端提供账号、同步和富途行情。多品种输入预览、真实标的图片、登录页面改版、安全登录和安全注册均已上线。[生产站](https://trading.hyeroomy.com/) 已取消浏览器预览密码弹窗，访客可直接打开；账户和工作区仍使用应用自己的认证。**Windows 1.0.1 重开或刷新即可获取线上 UI，不需重新安装。**

保留现有双主题、三套涨跌色、设置和账号入口、K 线双轴拖动、Phase 1–10、V4、V5 和 [`11.30技术文档3.txt`](../11.30技术文档3.txt) 的 Milestones 1–3。**Milestone 4 继续暂停**。账号与通信变更以 [`12.1技术文档.txt`](../12.1技术文档.txt) 为需求基准；下文区分已上线和未验收条目。

## 1. 产物、启动与工作树

- 仓库：`C:\Users\Zty20\Desktop\项目\trade-dashboard`。Web 前端为 React 19、TypeScript、Vite、Lightweight Charts 5.3.0；后端为 FastAPI、SQLite，研究扫描另用 DuckDB、NumPy 和 Numba。
- 最新产物：[Windows 安装包 1.0.1](../desktop/dist/ui-verified/Trade%20Dashboard%20Setup%201.0.1.exe) · [免安装 EXE](../desktop/dist/ui-verified/win-unpacked/Trade%20Dashboard.exe)。实际验收的是免安装 EXE，未替换用户已经安装的应用。此包未签名，正式包连 `https://trading.hyeroomy.com`，运行不依赖本机 Python。早期 `1.0.0` 曾运行本地前后端；遇到界面仍旧，先核对正在运行的版本和服务器地址。`desktop/dist/` 不入 Git。
- 开发端口：Vite `5174` → FastAPI `8021`。Windows 源码模式 `npm start` 默认直连本机 `8032`，与打包后的正式运行方式不同。同源预览可用 `FRONTEND_DIST_DIR` 指向 `frontend/dist`。测试用独立数据库和 Electron `--user-data-dir`；旧测试端口及进程不保证仍在。
- 本机 `main` 与 `origin/main` 均停在 `7408b5e`。跨市场行情、登录加固、账号 UI、标的图和测试等大量改动仍在工作树，包含未跟踪的源码与资源，**未提交、未推送**。生产构建使用过这个工作树的源码归档，因此线上版本领先于 Git。先检查 `git status --short --branch` 与 diff；仅从远端重新克隆不足以重建线上版本。
- 配置字段看 [`.env.example`](../.env.example)。源码、交接文档和聊天中不保存实际凭据；富途只读授权和生产密钥由后端管理。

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

## 2. 新加坡生产部署

| 项目 | 当前状态或路径 |
| --- | --- |
| HTTPS 入口 | `https://trading.hyeroomy.com/`，Caddy 站点文件 `/etc/caddy/trading.hyeroomy.com.caddyfile`。该站点的 HTTP Basic 预览门已移除，应用匿名入口返回 `200`，未登录调用账号接口仍返回 `401`。 |
| 服务 | Compose 项目 `trade-dashboard`，主文件 `/opt/trade-dashboard/compose.yaml`。`backend` 当前镜像 `trade-dashboard:7408b5e-account-artwork`，仅映射 `127.0.0.1:18021`；安全注册和取消预览门是其后的生产配置变更，不是另一个镜像。`auth-redis` 是项目私有容器，不发布宿主端口。 |
| 数据和配置 | `/opt/trade-dashboard/data` 持久化目录，SQLite 为 `data/app.db`，富途只读授权也保存在持久化目录中。`runtime.env` 和权限为 `600` 的 `auth-providers.env` 由 Compose 读取；后者存放 Turnstile、Resend 配置。保留现有加密密钥以读取已保存的凭据。 |
| 回滚点 | `/opt/trade-dashboard/compose.before-7408b5e-account-artwork.yml`、`compose.before-auth-hardening.yml`、`compose.before-auth-trusted-proxy.yml`；安全认证上线前数据库快照在 `backups/auth-hardening-20261202T022501Z/app.before.sqlite3`。取消预览门前的 Caddy 配置备份在 `backups/remove-preview.*/Caddyfile`。按变更范围选择回滚点；普通发布回滚优先切回对应 Compose／镜像，避免覆盖上线后新增的用户数据。 |

- 发布前确认现用镜像和配置，备份 SQLite，候选镜像先隔离验收。用项目部署锁，只替换 Trade Dashboard 的 `backend`；保留 Caddy 站点路由、Redis、数据、富途授权和代理信任设置。`agent.hyeroomy.com`、`ai.hyeroomy.com`、`me.hyeroomy.com` 是同机其他服务，改动前后检查其状态，不修改这些站点或共享网络默认值。
- 上次上线后 Windows 凭据管理器的 `TradeDashboardDeploy` 已清理。新部署需要重新授权 SSH；若用户同意，可让其在本机用 `cmdkey /generic:TradeDashboardDeploy /user:root /pass` 输入密码。沿用已核对的 SSH 主机密钥，不从旧聊天取密码。用完临时凭据按原流程清理。
- 本机历史部署脚本、源码归档及部分线上 QA 位于 `%LOCALAPPDATA%\Temp\opencode\trade-dashboard-auth-deploy\`，例如 `public_account_artwork.py`。临时文件不随 Git 迁移。历史脚本可能仍使用旧镜像名或预览 Basic 凭据；生产现已开放，执行前先核对前置条件，尤其不要按旧脚本重新加预览门。

## 3. 最新功能与维护约定

| 范围 | 文件与约定 |
| --- | --- |
| 主题和行情配色 | **设置 → 外观与行情**提供浅色、深色、跟随系统以及绿涨红跌、红涨绿跌、蓝涨橙跌三套配色。[`AppearanceContext.tsx`](../frontend/src/contexts/AppearanceContext.tsx) 在根节点发布 `data-theme`、`data-market-colors`、`--db-up/down`；Web 主题与配色用本地存储，Electron 主题由窗口首选项保存。旧红涨设置可迁移，显式选择优先。 |
| 页面与画布样式 | [`index.css`](../frontend/src/index.css) 定义共用文字、背景、悬停、选中、状态与 `--chart-canvas-*` 颜色；[`workbench.css`](../frontend/src/workbench.css)、[`terminal.css`](../frontend/src/terminal.css) 及局部样式消费这些变量。修复范围包括因子筛选、资讯摘要、布局菜单、指标设置、绘图栏、知识库、云工作区、账号和 AI。[`chartTheme.ts`](../frontend/src/lib/chartTheme.ts) 提供 Canvas 颜色读取；[`KLineChart.tsx`](../frontend/src/components/KLineChart.tsx) 与 [`MinuteChart.tsx`](../frontend/src/components/MinuteChart.tsx) 切换主题时更新图表选项，保留视口。 |
| 双轴拖动 | [`vite.config.ts`](../frontend/vite.config.ts) 在 Lightweight Charts **5.3.0** 的开发和生产模块中通过原生拖动管线启用 `handleScroll.priceDrag`。点击或纯横拖保留 autoscale；纵向达到 **4 px** 后转手动价格范围，可斜拖。启用绘图工具、橡皮擦或固定区间选点时禁用纵向平移；原横拖、[`priceAxisZoom.ts`](../frontend/src/lib/priceAxisZoom.ts) 滚轮缩放及「适应价格范围」保留。升级图表库须复核两套补丁以及聚合、对数坐标、实时批处理。 |
| 设置与账号 | [`SettingsDrawer.tsx`](../frontend/src/components/settings/SettingsDrawer.tsx) 是统一设置；[`AccountSignIn.tsx`](../frontend/src/features/chat/AccountSignIn.tsx) 与 [`DesktopApproval.tsx`](../frontend/src/features/desktop/DesktopApproval.tsx) 共用账户卡片，适配双主题和窄屏。账号入口独立；设备与会话管理见 [`AccountSettings.tsx`](../frontend/src/components/settings/AccountSettings.tsx)。Electron 的 `Ctrl+,` 打开外观设置。 |
| 桌面工作台 | [`desktop/main.js`](../desktop/main.js)、[`desktop/workbench.js`](../desktop/workbench.js) 管理窗口、标签与持久化，[`DesktopShell.tsx`](../frontend/src/features/desktop/DesktopShell.tsx) 管理界面。历次 Windows 修复、八项验收和 TradingView 对照证据见 [桌面工作台文档](desktop-workbench.md)。未支持的逐笔、秒线、价格范围及绘图工具继续置灰。 |

### 多市场行情与标的图片

- Web 图表、Windows 首页和自选添加共用 [`SymbolPicker.tsx`](../frontend/src/features/dashboard/components/SymbolPicker.tsx)。全部分类（含「更多」里的债券、经济、期权、事件合约、其他）输入即匹配：缓存即时显示、取消过时请求，并区分无结果、未授权和上游不可用。保留 `EUR/USD`、`BTC/USDT` 及合成表达式各自语义。搜索布局按 TradingView 的分类、来源筛选、代码／名称左列和来源右列设计。
- [`futu_market.py`](../backend/app/api/routes/futu_market.py) 提供品种目录、期权链补查、期货和其他数据组。`HK.HSImain` 等完整代码保留大小写；经济指标用 `MACRO.<地区>.<ID>` 和真实数值序列绘制线图。右栏自选保留四列及可拖分隔线，并共享行情订阅。
- [`futu_quotes.py`](../backend/app/services/futu_quotes.py) 和 [`futu_quote_stream.py`](../backend/app/services/futu_quote_stream.py) 管理只读授权、共享报价 WS 和 REST 限流。REST 进程级预算 **80 次／分钟**，按富途 `Retry-After` 退避。无推送报价约 **3 秒**回退读取，扩展品种 K 线约 **5 秒**快照；已接入的港美股 K 线继续使用同源实时链路。行情页面公开所需的展示范围仍受富途市场和账号权限约束。
- [`InstrumentIcon.tsx`](../frontend/src/features/dashboard/components/InstrumentIcon.tsx) 与 [`instrumentArtwork.ts`](../frontend/src/features/dashboard/instrumentArtwork.ts) 用于搜索、自选、筛选器、图表和 Windows 标签。使用真实公司／基金标识、币标、外汇双旗、期货与期权的对应标的图；经济指标使用地区旗，富途提供图的事件使用上游图片。没有专属图时显示市场／类别标识，不能承诺全目录都有独立图片。
- **线上实测**：汇率 `EUR/USD`、`BTC/USDT`、恒指期货、AAPL 期权目录、美国 CPI 和债券目录返回真实匹配；苹果、腾讯、茅台、SPY、恒指、外汇和币标在网页及 Windows 1.0.1 实际加载。**期权报价和事件合约**对当前富途授权曾返回 `403 permission_denied`。待盘点富途 `/permissions`、`/apis` 和其余专门目录；目前只对已实测的市场、品种和接口确认覆盖。

### 安全登录、注册与邮件

- 生产已启用 `AUTH_HARDENING_ENABLED`、`AUTH_WEB_MEMORY_ENABLED`、`AUTH_DESKTOP_PKCE_ENABLED`。注册先通过 Turnstile 和邮件验证，阻止临时邮箱和泄露密码，使用 Argon2id；请求签名采用短期 HMAC 与 Redis 原子 nonce。验证码限流按访问来源、服务端设备标识和邮箱／手机号；Caddy 丢弃不可信的转发来源，Uvicorn 只信任宿主反代的实际路径。
- Web Access JWT 只在内存，Refresh Cookie 为 `HttpOnly; Secure; SameSite=Lax`。Windows 用系统浏览器 PKCE 与本机 `127.0.0.1` 回环授权，Electron 通过 DPAPI 保存刷新凭据。令牌轮换及重放撤销按设备会话处理，保留其他设备会话。源码见 [`auth.py`](../backend/app/api/routes/auth.py)、[`auth_hardening.py`](../backend/app/services/auth_hardening.py)、[`auth_identity.py`](../backend/app/services/auth_identity.py)、[`device_sessions.py`](../backend/app/services/device_sessions.py)、[`auth.ts`](../frontend/src/services/auth.ts)、[`desktop/account.js`](../desktop/account.js)；协议细节见 [认证加固文档](auth-security.md)。
- Resend SMTP `smtp.resend.com:587`（STARTTLS），发件人 `no-reply@auth.hyeroomy.com`，发送域已在 Resend 验证（Tokyo），Spaceship 上配置了双 CNAME、DKIM 和 DMARC。**用户确认从新加坡源站发出的测试邮件进了 Gmail 收件箱**。Turnstile 绑定 `trading.hyeroomy.com`；用户确认临时验收页通过，之后授权启用。临时验收页已关闭；自动化浏览器可能被 Cloudflare 拒绝，不能当作正常用户挑战失败的依据。

## 4. 既有功能与关键代码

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

## 5. 验收与复现

- **当前生产**：2026-12-02 再次查验首页与 `/api/health` 为 `200`，首页没有 Basic challenge，`/api/auth/methods` 返回邮箱验证码、Turnstile、桌面 PKCE 能力，匿名 `/api/auth/me` 为 `401`。同机另外三个站点均返回 `200`。前次切换用干净的浏览器与 Windows 1.0.1 配置直接打开生产站，均无预览密码弹窗。
- **真实认证与隔离测试**：线上实际账号登录、刷新、Windows 浏览器授权与 PKCE 兑换、设备单独撤销已测；更换代理信任后验证外来转发 IP 不被采信。生产注册页加载真人组件并要求发送验证码，实际邮件已从源站送达；**没有在生产创建测试账号完成整条注册流程**。并发冷却、签名拒绝、nonce 重放和无挑战注册拦截在隔离环境验证。
- **本机回归**：最近记录为后端 **155 通过、1 跳过**，前端 **73 通过**，桌面状态测试 **3 通过**，Vite 生产构建通过。11 类输入预览曾在 Web 和桌面布局用夹具覆盖。图表 [双主题与拖动 QA](../frontend/qa/theme_and_pan.py) 覆盖线性／对数坐标、横／纵／斜拖、价格轴滚轮、Auto、共享时间轴和画线，使用固定行情核验交互；与线上真实行情验收分别记录。
- **性能旧记录**：V5 四窗格 12 秒夹具短回归约 100.07 网关帧／秒、60.01 rAF FPS，含真实回补接口；此前 60 秒前台／600 秒模拟后台见 [V5 验收](terminal-v5.md#本地验证记录)。V4 最新记录的 600 秒完整夹具在 GC 后仍有 **4 棵分离 DOM**，零分离 DOM 断言未通过；后来未重跑，V5 结果不能替代它。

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

## 6. 规格进度与后续优先级

[`11.30技术文档2.txt`](../11.30技术文档2.txt) 是 **底层引擎 V4**，与 [`11.30技术文档3.txt`](../11.30技术文档3.txt) 的产品里程碑独立：

1. **[三端认证、增量同步与警报](terminal-milestone-1.md)**：沿用 Phase 8 账号和业务表，已新增原生令牌和设备配对协议、OIDC 和 Passkey、`/api/v1/sync/push`、`/pull`、Web IndexedDB Outbox、顶层字段合并及前台警报。APNs 和 FCM 支持直连，国内 Android 渠道用 HTTPS relay。双 Chromium 会话复验覆盖离线刷新、重连和冲突合并；第三方认证/推送仍需部署配置和实端联调。
2. **[双层知识库和微剧本动画](terminal-milestones-2-3.md)**：521 张指标卡、701 张形态卡，支持 PostgreSQL 批量导入、全文查卡、逐帧学习和正反示例。
3. **[确定性 FactSheet 与 Hybrid RAG](terminal-milestones-2-3.md)**：行情、指标与结构位在服务端计算；元数据、关键词、向量三路召回，用事实锚点验证数值、比较及失效边界。在 AI 助手内选择「数据锚定研报」。
4. **三端客户端整合与自动化压测：暂停。** 已有 Electron 工作台和 Web 同步底座可用；完整移动客户端、原生离线存储和跨端弱网冲突验收仍未交付。勿将桌面外观／图表修复计为 Milestone 4。

[`11.30技术文档4.txt`](../11.30技术文档4.txt) 是 **[V5 实时行情与增量指标](terminal-v5.md)**。Binance／Coinbase 有真实流验证，后续富途生产接入见第 3 节；未配置或不支持的周期继续走快照。保留 MessagePack 序列与回补、Rust/WASM Worker 和指标尾差通路。原生 Node-API 独立验证过，Electron 图表现阶段仍走 Web Worker，移动封装及实机未验收。部署反代保留 COOP／COEP 与 WebSocket Upgrade。

若新对话要继续推进，先按用户的新任务选择以下方向：

1. **版本可复现**：先核对工作树和线上源码归档，再经用户确认整理分支／提交。把生产的 Compose、Caddy 变更作为独立配置来核对，不能把 `7408b5e` 当成完整线上代码。
2. **权限和数据覆盖**：实查富途 `/permissions`、`/apis` 和专项目录，优先确认期权报价、事件合约缺失是权限还是产品覆盖；整理实测可用的市场、品种和数据组。保持真实数据、真实标识和明确的缺失提示。
3. **认证与通信补验**：若需做真实注册闭环，约定测试邮箱和临时账号，通过正常浏览器完成 Turnstile → 收到真实邮件 → 完成注册 → Web／Windows 登录。生产 TLS 1.3-only/HSTS、启用在用／备用 SPKI pins、跨业务单条 WSS、Windows SQLite 原生缓存和跨境性能调优仍没有完成或完整验收；与已上线的账号体系分开追踪。

### 给新对话的起始提示

> 继续维护 `C:\Users\Zty20\Desktop\项目\trade-dashboard`。请先读 `CLAUDE.md` 和 `docs/technical-handoff.md`，查看 `git status --short --branch`，保留未提交改动。线上是 `https://trading.hyeroomy.com/`，Windows 1.0.1 共用该站。安全登录与注册已上线，浏览器预览密码弹窗已取消。保留 TradingView 风格工作台、现有主题／配色、双轴拖动、Milestones 1–3 和 V5；Milestone 4 继续暂停。涉及生产只更新 Trade Dashboard，不影响同机其他站点。先按交接状态理解项目，再处理我接下来给的任务。
