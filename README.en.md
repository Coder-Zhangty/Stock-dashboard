# Trade Dashboard

[简体中文](README.md) · **English**

A market research workspace for charting, screening, and asking AI questions with the current symbol and chart in context.

**[Product tour ↗](https://trading.hyeroomy.com/intro/)** · **[Open the web app ↗](https://trading.hyeroomy.com/)** · **[Download for Windows ↓](https://github.com/Coder-Zhangty/Stock-dashboard/releases)**

[![Trade Dashboard product intro, with a preview of the chart and watchlist](docs/images/intro.webp)](https://trading.hyeroomy.com/intro/)

## What you can do

| Feature | Use it to |
| --- | --- |
| Multi-market quotes | Follow mainland Chinese, Hong Kong and US stocks and supported crypto pairs, and organize them in watchlists. |
| Interactive charts | Switch timeframes, link chart panes, overlay indicators, draw on charts, and replay candles. |
| Company F10 | Click **F10** on an equity chart or press **Ctrl+K** (**⌘K** on macOS) to view financials, valuation, filings, and peers. Coverage depends on the market and data source. |
| AI-assisted research | Ask questions beside the chart, run structured analyses, and configure model providers and fallback routes. |
| Screens, portfolios, and alerts | Screen for symbols, record positions, and monitor price, indicator, and other configured conditions. |
| Cross-platform workspace | Share the application across Web/PWA, Tauri desktop, and Capacitor mobile; sign in to sync watchlists, drawings, and workspaces. |

## Get started

- **Web/PWA:** [Open in your browser](https://trading.hyeroomy.com/). Supported browsers can install it as an app.
- **Windows 10/11 (x64):** Download `*-setup.exe` or the `.msi` from [GitHub Releases](https://github.com/Coder-Zhangty/Stock-dashboard/releases). The public installers are preview builds; see the release notes for details.
- **Android and iOS:** The native projects are included. Production installers require platform signing.

## Run locally

Install **Python 3.11+**, **Node.js 22.12+**, and **pnpm 10.15.1**.

Clone the repository, copy the environment template, and start the backend:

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

In a second terminal, start the web app from the repository root:

```bash
pnpm install --frozen-lockfile
pnpm --filter @fin/web dev
```

Open the [web workspace](http://localhost:5174/), the [local product tour](http://localhost:5174/intro/), or the [API docs](http://localhost:8021/docs). See [.env.example](.env.example) for model, account, and data-source settings.

## Repository layout

| Path | Contents |
| --- | --- |
| [`frontend/`](frontend/) | React, TypeScript, interactive charts, and the shared UI |
| [`backend/`](backend/) | FastAPI, SQLite, quotes, and account sync APIs |
| [`apps/`](apps/) | Web, Tauri Windows, and Capacitor Android/iOS entry points |
| [`packages/`](packages/) | App shell, indicator engine interface, sync client, and platform bridge |
| [`realtime-core/`](realtime-core/) | Rust realtime indicator engine shared by Windows and WebAssembly |

Run `pnpm build:web` to build the Web/PWA bundle. With Rust and the Windows build tools installed, run `pnpm --filter @fin/desktop bundle --debug --bundles nsis,msi` to build local preview installers. See the [client release workflow](.github/workflows/release-clients.yml) for production signing.
