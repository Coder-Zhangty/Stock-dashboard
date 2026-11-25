import { useState, lazy, Suspense } from 'react'
import Layout from './components/Layout'
import Dashboard from './features/dashboard/Dashboard'
import { ErrorBoundary } from './components/ErrorBoundary'
import { useAuth } from './hooks/useAuth'
import { ChatProvider, useChatContext } from './contexts/ChatContext'
import type { MarketContext } from './types'
import { SkeletonChart } from './components/common/Skeleton'
import { readWorkspacePreferences, toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from './features/dashboard/workspacePreferences'
import { TIMEFRAMES } from './features/dashboard/chartPeriods'
import { readIndicatorPreferences, saveIndicatorPreferences } from './features/dashboard/useIndicators'
import type { ScanMatch, ScanSelection } from './types/research'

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

type Login = ReturnType<typeof useAuth>['login']
type Page = { view: 'chart' | 'screener' | 'detail'; stock: WorkspaceSymbol; period?: string; scanIndicator?: string }

function AppInner({ page, setPage, chatOpen, setChatOpen, login, authLoading }: {
  page: Page
  setPage: (page: Page) => void
  chatOpen: boolean
  setChatOpen: (open: boolean) => void
  login: Login
  authLoading: boolean
}) {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [scanSelection, setScanSelection] = useState<ScanSelection>()
  const { view, stock, period } = page
  const { setMarketContext } = useChatContext()
  const closeChat = () => setChatOpen(false)
  const toggleChat = () => setChatOpen(!chatOpen)
  const chat = chatOpen && (
    <Suspense fallback={null}>
      <FloatingChatOverlay open={chatOpen} setOpen={setChatOpen} onLogin={login} authLoading={authLoading}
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
    const settings = readIndicatorPreferences()
    for (const factor of selection.factors) {
      settings[factor.indicator_id] = { enabled: true, params: factor.params, colors: settings[factor.indicator_id]?.colors ?? {} }
    }
    saveIndicatorPreferences(settings)
    setScanSelection(selection)
    setPage({ view: 'chart', stock: { market: row.market, code: row.symbol },
      period: Object.entries(TIMEFRAMES).find(([, timeframe]) => timeframe === selection.timeframe)?.[0] })
  }

  return (
    <>
      <Layout view={view === 'screener' ? 'screener' : 'chart'}
        onNavigate={(next) => setPage({ view: next, stock })}
        onOpenChat={toggleChat} onOpenSettings={() => setSettingsOpen(true)}>
        <Suspense fallback={<StockDetailFallback />}>
          {view === 'chart' && <ChartWorkspace symbol={stock} onSelectSymbol={openSymbol} initialPeriod={period}
            scanRows={scanSelection?.rows} onScanSymbol={(row) => { if (scanSelection) openScanned(scanSelection, row) }}
            chatPanel={chat} onCloseChat={closeChat} onToggleChat={toggleChat}
            onOpenDetails={() => setPage({ view: 'detail', stock })} onOpenScreener={(scanIndicator) => setPage({ view: 'screener', stock, scanIndicator })}
            onChatWithAI={handleOpenChatForStock} />}
          {view === 'detail' && stock.market !== 'CRYPTO' && !stock.expression && <StockDetail key={workspaceSymbolKey(stock)} code={stock.code} market={stock.market} onBack={() => openSymbol(stock)}
            onOpenChart={(period) => setPage({ view: 'chart', stock, period })} onChatWithAI={handleOpenChatForStock} />}
          {view === 'screener' && <Dashboard initialIndicator={page.scanIndicator} onScanSelection={openScanned} onSelectStock={(code, market) => {
            setScanSelection(undefined)
            openSymbol({ code, market: market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(market) })
          }} />}
        </Suspense>
      </Layout>
      {view !== 'chart' && chat}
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
  const { session, login, isLoading } = useAuth()
  const [page, setPage] = useState<Page>(() => ({
    view: new URLSearchParams(location.search).get('view') === 'screener' ? 'screener' : 'chart',
    stock: readWorkspacePreferences().symbol,
  }))
  const [chatOpen, setChatOpen] = useState(() => new URLSearchParams(location.search).get('panel') === 'ai')

  return (
    <ErrorBoundary>
      <ChatProvider session={session}>
        <AppInner
          page={page} setPage={setPage}
          chatOpen={chatOpen} setChatOpen={setChatOpen} login={login} authLoading={isLoading}
        />
      </ChatProvider>
    </ErrorBoundary>
  )
}

export default App
