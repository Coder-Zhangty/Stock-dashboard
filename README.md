# Trade Dashboard · 交易仪表盘

**简体中文** · [English](README.en.md)

一个工作台，看行情、画图、筛选股票，并带着当前标的和图表上下文继续向 AI 提问。

**[浏览产品介绍 ↗](https://trading.hyeroomy.com/intro/)** · **[打开网页版 ↗](https://trading.hyeroomy.com/)** · **[下载 Windows 安装包 ↓](https://github.com/Coder-Zhangty/Stock-dashboard/releases)**

[![Trade Dashboard 产品介绍页：看懂行情，做出自己的判断](docs/images/intro.webp)](https://trading.hyeroomy.com/intro/)

## 能做什么

| 功能 | 用途 |
| --- | --- |
| 多市场行情 | 查看 A 股、港股、美股及支持的加密货币品种，管理分组自选。 |
| 专业图表 | 切换周期、多图联动、叠加指标、画线和 K 线回放。 |
| 个股 F10 | 从股票图表工具栏点击 **F10**，或按 **Ctrl+K**（macOS：**⌘K**），查看财务、估值、公告和同业对比。实际覆盖视市场和数据源而定。 |
| AI 辅助投研 | 在图表旁提问、运行结构化分析，并配置多个模型服务与备用路由。 |
| 筛选、组合与告警 | 筛选关注品种，记录持仓并监控价格、指标和其他已配置的触发条件。 |
| 跨端工作区 | Web/PWA、Tauri 桌面端与 Capacitor 移动端共享应用；登录后可同步自选、画线和工作区。 |

## 安装与使用

- **Web/PWA**：[打开网页版](https://trading.hyeroomy.com/)，在支持的浏览器中可安装为应用。
- **Windows 10/11（x64）**：从 [GitHub Releases](https://github.com/Coder-Zhangty/Stock-dashboard/releases) 下载 `*-setup.exe` 或 `.msi`。当前公开包为预发行版，以对应 Release 的说明为准。
- **Android / iOS**：仓库包含两个原生工程；正式安装包需平台签名。

## 本地开发

需要 **Python 3.11+**、**Node.js 22.12+** 和 **pnpm 10.15.1**。

克隆仓库，复制环境模板并启动后端：

```bash
git clone https://github.com/Coder-Zhangty/Stock-dashboard.git
cd Stock-dashboard
cp .env.example backend/.env
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8021
```

从仓库根目录另开终端，启动 Web：

```bash
pnpm install --frozen-lockfile
pnpm --filter @fin/web dev
```

访问 [Web 工作台](http://localhost:5174/)、[本地 Intro](http://localhost:5174/intro/) 或 [API 文档](http://localhost:8021/docs)。模型、账号及可选数据源配置见 [.env.example](.env.example)。

## 项目结构

| 路径 | 内容 |
| --- | --- |
| [`frontend/`](frontend/) | React、TypeScript、交互式图表与共享界面 |
| [`backend/`](backend/) | FastAPI、SQLite、行情和账号同步 API |
| [`apps/`](apps/) | Web、Tauri Windows 和 Capacitor Android/iOS 入口 |
| [`packages/`](packages/) | 应用外壳、指标内核接口、同步客户端和平台桥 |
| [`realtime-core/`](realtime-core/) | WebAssembly 与 Windows 共享的 Rust 实时指标内核 |

`pnpm build:web` 生成 Web/PWA 构建产物。装好 Rust 和 Windows 构建工具后，可用 `pnpm --filter @fin/desktop bundle --debug --bundles nsis,msi` 生成本地预览安装包。正式发布配置见 [客户端发布工作流](.github/workflows/release-clients.yml)。
