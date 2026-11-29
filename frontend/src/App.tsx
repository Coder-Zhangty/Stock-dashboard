import { useState, lazy, Suspense } from 'react'
import Layout from './components/Layout'
import Dashboard from './features/dashboard/Dashboard'
import { ErrorBoundary } from './components/ErrorBoundary'
import { useAuth } from './hooks/useAuth'
import { ChatProvider, useChatContext } from './contexts/ChatContext'
import { CloudWorkspaceProvider, useCloudWorkspace } from './contexts/CloudWorkspaceContext'
import { alertTarget } from './services/alertLinks'
import { useI18n } from './i18n/I18nProvider'
import type { AuthSession } from './types/auth'
import type { MarketContext } from './types'
import { SkeletonChart } from './components/common/Skeleton'
import { readWorkspacePreferences, toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from './features/dashboard/workspacePreferences'
import { TIMEFRAMES } from './features/dashboard/chartPeriods'
import { readIndicatorPreferences, saveIndicatorPreferences } from './features/dashboard/useIndicators'
import type { ScanMatch, ScanSelection } from './types/research'
import type { IndicatorPreferences } from './types/indicator'

const StockDetail = lazy(() => import('./features/dashboard/StockDetail'))
const ChartWorkspace = lazy(() => import('./features/dashboard/ChartWorkspace'))
const FloatingChatOverlay = lazy(() => import('./features/chat/FloatingChatOverlay'))
const SettingsDrawer = lazy(() => import('./components/settings/SettingsDrawer'))

function StockDetailFallback() {
  return (
    <div className="flex flex-col h-full animate-fade-in">
      <div className="flex items-center gap-3 p-3 border-b border-border-color bg-bg-secondary">
        <div className="h-5 w-5 rounded bg-bg-card animate-pulse" />
        <div className="h-4 w-24 rounded bg-bg-card animate-pulse" />
      </div>
      <SkeletonChart height={500} />
    </div>
  )
}

type Page = { view: 'chart' | 'screener' | 'detail'; stock: WorkspaceSymbol; period?: string; scanIndicator?: string;
  chartRequest?: { period?: string; indicators?: IndicatorPreferences; alert?: { timestamp: number; event?: string } } }

function pageForAlert(url: URL): Page | undefined {
  const target = alertTarget(url)
  return target ? { view: 'chart', stock: target.symbol, period: target.period,
    chartRequest: { period: target.period, alert: { timestamp: target.timestamp, event: target.event } } } : undefined
}

function AppInner({ page, setPage, chatOpen, setChatOpen, session, acceptSession, logout, authLoading }: {
  page: Page
  setPage: (page: Page) => void
  chatOpen: boolean
  setChatOpen: (open: boolean) => void
  session: AuthSession | null
  acceptSession: (session: AuthSession) => void
  logout: () => Promise<void>
  authLoading: boolean
}) {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [scanSelection, setScanSelection] = useState<ScanSelection>()
  const { view, stock, period } = page
  const { setMarketContext } = useChatContext()
  const { notice, noticeCount, dismissNotice } = useCloudWorkspace()
  const { t } = useI18n()
  const closeChat = () => setChatOpen(false)
  const toggleChat = () => setChatOpen(!chatOpen)
  const chat = chatOpen && (
    <Suspense fallback={null}>
      <FloatingChatOverlay open={chatOpen} setOpen={setChatOpen} onSession={acceptSession} authLoading={authLoading}
        showTrigger={false} docked={view === 'chart'} />
    </Suspense>
  )

  const handleOpenChatForStock = (ctx: MarketContext) => {
    setMarketContext({ type: 'stock', label: `${ctx.name} (${ctx.code})`, data: ctx })
    setChatOpen(true)
  }

  const openSymbol = (symbol: WorkspaceSymbol) => {
    setPage({ view: 'chart', stock: symbol })
  }

  const openScanned = (selection: ScanSelection, row: ScanMatch = selection.row) => {
    const settings = session ? {} as IndicatorPreferences : readIndicatorPreferences()
    for (const factor of selection.factors) {
      settings[factor.indicator_id] = { enabled: true, params: factor.params, colors: settings[factor.indicator_id]?.colors ?? {} }
    }
    if (!session) saveIndicatorPreferences(settings)
    setScanSelection(selection)
    const period = Object.entries(TIMEFRAMES).find(([, timeframe]) => timeframe === selection.timeframe)?.[0]
    setPage({ view: 'chart', stock: { market: row.market, code: row.symbol }, period, chartRequest: { period, indicators: settings } })
  }

  return (
    <>
      <Layout view={view === 'screener' ? 'screener' : 'chart'}
        onNavigate={(next) => setPage({ view: next, stock })}
        onOpenChat={toggleChat} onOpenSettings={() => setSettingsOpen(true)}>
        <Suspense fallback={<StockDetailFallback />}>
          {view === 'chart' && <ChartWorkspace symbol={stock} onSelectSymbol={openSymbol} initialPeriod={period}
            chartRequest={page.chartRequest}
            session={session} logout={logout}
            scanRows={scanSelection?.rows} onScanSymbol={(row) => { if (scanSelection) openScanned(scanSelection, row) }}
            chatPanel={chat} onCloseChat={closeChat} onToggleChat={toggleChat}
            onOpenDetails={() => setPage({ view: 'detail', stock })} onOpenScreener={(scanIndicator) => setPage({ view: 'screener', stock, scanIndicator })}
            onChatWithAI={handleOpenChatForStock} />}
          {view === 'detail' && stock.market !== 'CRYPTO' && !stock.expression && <StockDetail key={workspaceSymbolKey(stock)} code={stock.code} market={stock.market} onBack={() => openSymbol(stock)}
             onOpenChart={(period) => setPage({ view: 'chart', stock, period, chartRequest: { period } })} onChatWithAI={handleOpenChatForStock} />}
          {view === 'screener' && <Dashboard initialIndicator={page.scanIndicator} onScanSelection={openScanned} onSelectStock={(code, market) => {
            setScanSelection(undefined)
            openSymbol({ code, market: market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(market) })
          }} />}
        </Suspense>
      </Layout>
      {view !== 'chart' && chat}
      {notice && <aside role="alert" className="fixed top-16 right-4 z-50 w-80 max-w-[calc(100%-2rem)] rounded-lg border border-border-color bg-bg-card p-4">
        <strong>{notice.title}{noticeCount > 1 && ` (${noticeCount})`}</strong><p className="my-2 break-words">{notice.message}</p>
        <button type="button" className="workspace-tool" onClick={() => {
          const url = new URL(notice.deep_link)
          const target = pageForAlert(url)
          if (target) {
            window.history.replaceState(null, '', `/${url.search}`)
            setPage(target)
          }
          dismissNotice()
        }}>{t('cloud.openAlert')}</button>
        <button type="button" className="workspace-tool ml-1" onClick={dismissNotice}>{t('workspace.close')}</button>
      </aside>}
      <Suspense fallback={null}>
        <SettingsDrawer
          open={settingsOpen}
          onClose={() => setSettingsOpen(false)}
        />
      </Suspense>
    </>
  )
}

function App() {
  const { session, acceptSession, logout, isLoading } = useAuth()
  const [page, setPage] = useState<Page>(() => pageForAlert(new URL(location.href)) ?? ({
    view: new URLSearchParams(location.search).get('view') === 'screener' ? 'screener' : 'chart',
    stock: readWorkspacePreferences().symbol,
  }))
  const [chatOpen, setChatOpen] = useState(() => {
    const query = new URLSearchParams(location.search)
    return query.get('panel') === 'ai' || query.has('device')
  })

  return (
    <ErrorBoundary>
      <ChatProvider key={session?.userId ?? 'guest'} session={session}>
        <CloudWorkspaceProvider userId={session?.userId ?? null}>
          <AppInner page={page} setPage={setPage} chatOpen={chatOpen} setChatOpen={setChatOpen}
            session={session} acceptSession={acceptSession} logout={logout} authLoading={isLoading} />
        </CloudWorkspaceProvider>
      </ChatProvider>
    </ErrorBoundary>
  )
}

export default App
