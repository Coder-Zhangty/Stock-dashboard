# Trade Dashboard 桌面工作台

桌面版在同一个窗口中运行新标签页、图表、股票筛选器和个股详情。图表使用项目现有的行情、绘图、指标、回放、多图、知识库、AI 和警报入口。浏览器也可通过 `/?desktop=1` 预览桌面布局。

## 启动和打包

源码版使用仓库内的 `backend/.env` 和原有数据库配置。先按项目说明安装 `backend/requirements.txt` 及前端依赖，然后在仓库根目录执行：

```powershell
npm --prefix frontend run build
npm --prefix desktop install
npm --prefix desktop start
```

生产桌面版默认使用 `127.0.0.1:8032`。开发模式使用 `5174` 上的 Vite 和 `8021` 上的后端代理。用户名下的 Electron 登录状态和标签列表由 Electron 独立保存。

Windows x64 本机打包：

```powershell
npm --prefix desktop run build:win -- '-c.win.signAndEditExecutable=false'
```

生成 `desktop/dist/Trade Dashboard Setup 1.0.0.exe` 和免安装目录 `desktop/dist/win-unpacked/`。该命令生成未签名的本机验证包。安装包包含前端、FastAPI 源码、策略和知识库迁移文件；运行仍依赖本机 Python 及 `backend/requirements.txt`。可用 `TRADE_DESKTOP_PYTHON` 指定解释器。已打包应用默认将 SQLite、上传和资讯缓存保存到 `%APPDATA%\Trade Dashboard\backend`；同目录的 `.env` 可连接现有 PostgreSQL 和 AI 服务，或通过 `TRADE_DESKTOP_ENV_FILE` 指定配置。打包不包含开发环境的数据库或密钥。

## 实现边界

- “上次使用的布局”打开主图表，可继续切换和管理云端布局。“创建新布局”打开独立的本地布局。标签分别持久化品种、周期、指标、多图配置和视口。非当前标签释放图表渲染和行情订阅，切回时重新连接。
- 标签可固定、复制、单独重载、复制链接、关闭、重开及移动到另一窗口。固定标签与普通标签在各自区域内重排。关闭最后一个标签会生成新标签；移动最后一个标签则关掉空窗口。
- 九色连接组可跨窗口同步品种与周期。加入时接收已有组的启用字段，默认仅同步品种。跨窗口十字线是独立开关。标题字段的显示、顺序、浅色／深色／跟随系统、缩放及窗口位置由 Electron 统一保存。
- Windows 快捷键：`Ctrl+T` 新标签，`Ctrl+N` 新窗口，`Ctrl+U` 复制，`Ctrl+R` 或 `F5` 重载，`Ctrl+W` 或 `Ctrl+F4` 关闭，`Ctrl+Shift+T` 重开，`Ctrl+Tab` 或 `Ctrl+PageDown/PageUp` 切换，`Ctrl+1–8` 按序选择，`Ctrl+9` 选择最后一个，`Ctrl+,` 设置，`Ctrl+=/-/0` 缩放，`Ctrl+Shift+Q` 退出。
- 桌面应用使用项目账户体系、行情源和 Rust/WASM 图表。原版账户、经纪商、订阅内容和原版应用服务不能用本工作台链接打开。原版源码还包含功能门控的标签组菜单、时间／区间连接；本次对照范围是原版已观察到的桌面菜单与本项目的可用图表功能。

## 本机验收

已在 Windows x64 验证真实 Binance 实时行情、品种搜索、指标目录、筛选器、AI 登录入口、知识库和右栏调整。双窗口验收覆盖复制、固定、关闭重开、标题配置、加入连接组后接收已有品种、品种传播、启用后同步周期、全局缩放、分离为真实窗口和接收侧标签迁移。进程重启后验证两个窗口、标签顺序、固定、当前选中项和浅色主题恢复；改变鼠标位置验证另一个窗口收到了十字线。跨窗口拖放使用两个 Electron 窗口的拖放事件回放验证；多屏 DPI 切换及人工物理拖拽未验收。Windows 安装包已生成，未执行系统安装。

`node --test desktop/workbench.test.js` 回归跨窗口迁移的状态持久化、过期写入拦截、连接组默认规则和关闭／重开顺序。

## TradingView Desktop 3.5.1.8500 对照证据

| 对照项 | 依据 | 结论 |
| --- | --- | --- |
| 标题栏、新标签页 | REA 静态证据 `ev_9e63e098aed3e441feb711a83c4293491b956f5cb9ebe0f8753448308fe717a7`，Windows 安装包 `resources/app.asar` | 包内有独立的 `app/window/index.html` 和 `app/new-tab/index.html` 渲染入口。基于本机暗色新标签截图重建标题栏和首页。 |
| 桌面壳与图表分层 | REA 本机运行时枚举 `ev_fbf721448e8aa6d532edc1ac874d443cfb70301a3ff2f6a4c1886ca0c95c58d3` 及独立 CDP 页面截图 | 运行中的本地窗口与远端图表是两个渲染面。对照标题栏、顶部工具区、左右功能栏和底部周期栏；实现使用项目 React 组件和图表引擎。 |
| 右键菜单、快捷键、连接组语义 | 同一 REA 静态证据；`app/menu/bundle.js.map` 的 `menu-items.tsx:189–412`，`index.js.map` 的 `hotkey-service.ts:15–55`、`tab-drag-handler.ts:202–241`、`group.ts:3–20,77–85`；本机窗口观测 `ev_4794c1b2d2f0c389ed365735589d8623ba5774d210c42a7165938a0570805bfe` | 实机右键菜单和标题字段设置与源码相互印证。连接组采用既有组值、周期默认不联动，标签关闭和分离具有不同的空窗口行为。 |
| 左侧绘图栏和周期菜单 | 原版图表 REA 运行时证据 `ev_27428de81efbd18fb0cbe425539b9c9ccba26c141489696e91e542b54e33ab72`、`ev_7ab5f23940807642ccca0d0d0e689568a47f609ce174574fd4639e2f84f48501`，并在原版窗口实测分组和尺寸 | 复现 52×38 CSS 像素的绘图栏分组及飞出菜单。周期菜单按逐笔、秒、分钟、小时、日及以上、价格范围分组；各品种只启用行情源实际支持的周期，逐笔、秒线和价格范围显示为不可用。 |

原始 REA 记录及 `tv-original-tab-menu.png`、`tv-original-title-dialog.png` 等截图留在 `%LOCALAPPDATA%\Temp\opencode`。静态图对混淆后的 Electron 边界识别不完整；菜单结论基于明确源码位置和本机可见界面。前端主题覆盖工作台和图表；全部业务弹窗的逐像素一致性未验收。

八项修订的本机发布包在 `desktop/dist/workbench-final/`。通过其 `win-unpacked/Trade Dashboard.exe` 实测四市场搜索、线性与对数价格轴滚轮缩放、垂直线与笔刷重载恢复、图上指标显隐与移除、研究区间定位、真实 2H 快照、知识库自动播放与重播。未实现的原版绘图条目保留在对应分类并置灰；已启用工具使用本项目的图形与数据计算，原版的逐工具几何一致性未全部验收。
