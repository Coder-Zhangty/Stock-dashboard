import { useEffect, useState, lazy, Suspense } from 'react'
import Layout from './components/Layout'
import Dashboard from './features/dashboard/Dashboard'
import { ErrorBoundary } from './components/ErrorBoundary'
import { useAuth } from './hooks/useAuth'
import { ChatProvider, useChatContext } from './contexts/ChatContext'
import { CloudWorkspaceProvider, useCloudWorkspace } from './contexts/CloudWorkspaceContext'
import RiskNotice from './features/chart-autopilot/RiskNotice'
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
import { pageForLink, type Page, type TabQuote } from './features/desktop/tabs'
import { useDesktopTabs } from './features/desktop/useDesktopTabs'
import { AppearanceProvider } from './contexts/AppearanceContext'
import type { SettingsPage } from './components/settings/SettingsDrawer'
import { matchesShortcut } from './components/settings/terminalPreferences'
import { desktopApprovalId } from './features/desktop/desktopApprovalId'
import type { EventRow } from './features/researchCenter/contracts'
import { nativeChartTarget, platformBridge, takeNativeChartLink } from './services/platformAccount'
import { requestJson, WORKSPACE_HEADERS } from './services/api'

const StockDetail = lazy(() => import('./features/dashboard/StockDetail'))
const ChartWorkspace = lazy(() => import('./features/dashboard/ChartWorkspace'))
const FloatingChatOverlay = lazy(() => import('./features/chat/FloatingChatOverlay'))
const SettingsDrawer = lazy(() => import('./components/settings/SettingsDrawer'))
const DesktopShell = lazy(() => import('./features/desktop/DesktopShell'))
const DesktopApproval = lazy(() => import('./features/desktop/DesktopApproval'))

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

function pageForAlert(url: URL): Page | undefined {
  const target = alertTarget(url)
  return target ? { view: 'chart', stock: target.symbol, period: target.period,
    chartRequest: { period: target.period, alert: { timestamp: target.timestamp, event: target.event } } } : undefined
}

function WorkspaceNotice({ open }: { open: (page: Page) => void }) {
  const { notice, noticeCount, dismissNotice } = useCloudWorkspace()
  const { t } = useI18n()
  return notice && <aside role="alert" className="fixed top-16 right-4 z-50 w-80 max-w-[calc(100%-2rem)] rounded-lg border border-border-color bg-bg-card p-4">
    <strong>{notice.title}{noticeCount > 1 && ` (${noticeCount})`}</strong><p className="my-2 break-words">{notice.message}</p>
    <button type="button" className="workspace-tool" onClick={() => {
      const url = new URL(notice.deep_link)
      const chart = nativeChartTarget(url)
      const target = pageForAlert(url) ?? (chart && pageForLink(chart))
      if (target) {
        const next = chart ?? url
        if (new URLSearchParams(location.search).get('desktop') === '1') next.searchParams.set('desktop', '1')
        window.history.replaceState(null, '', `/${next.search}`)
        open(target)
      }
      dismissNotice()
    }}>{t('cloud.openAlert')}</button>
    <button type="button" className="workspace-tool ml-1" onClick={dismissNotice}>{t('workspace.close')}</button>
  </aside>
}

function AppInner({ page, setPage, chatOpen, setChatOpen, session, acceptSession, logout, authLoading,
  onOpenSettings, onOpenAccount, desktop }: {
  page: Page
  setPage: (page: Page) => void
  chatOpen: boolean
  setChatOpen: (open: boolean) => void
  session: AuthSession | null
  acceptSession: (session: AuthSession) => void
  logout: () => Promise<void>
  authLoading: boolean
  onOpenSettings: () => void
  onOpenAccount: () => void
  desktop?: { id: string; localTab?: string; setPeriod: (period: string) => void; setQuote: (quote?: TabQuote) => void;
    openHome: () => void; openPrimary?: () => void; crosshair: boolean }
}) {
  const [scanSelection, setScanSelection] = useState<ScanSelection>()
  const { view, stock, period } = page
  const { setMarketContext } = useChatContext()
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

  const openSymbol = (symbol: WorkspaceSymbol, selectedPeriod?: string, researchEvent?: EventRow) => {
    setPage({ view: 'chart', stock: symbol, period: selectedPeriod ?? (desktop ? period : undefined),
      chartRequest: researchEvent ? { researchEvent } : undefined })
  }

  const openScanned = (selection: ScanSelection, row: ScanMatch = selection.row) => {
    const settings = session && !desktop?.localTab ? {} as IndicatorPreferences : readIndicatorPreferences(desktop?.localTab)
    for (const factor of selection.factors) {
      settings[factor.indicator_id] = { enabled: true, params: factor.params, colors: settings[factor.indicator_id]?.colors ?? {} }
    }
    if (!session || desktop?.localTab) saveIndicatorPreferences(settings, desktop?.localTab)
    setScanSelection(selection)
    const period = Object.entries(TIMEFRAMES).find(([, timeframe]) => timeframe === selection.timeframe)?.[0]
    setPage({ view: 'chart', stock: { market: row.market, code: row.symbol }, period, chartRequest: { period, indicators: settings } })
  }

  const content = (
    <>
        <Suspense fallback={<StockDetailFallback />}>
          {view === 'chart' && <ChartWorkspace symbol={stock} onSelectSymbol={openSymbol} initialPeriod={period}
            chartRequest={page.chartRequest}
            initialPanel={page.initialPanel} initialKnowledge={page.initialKnowledge} initialResearch={page.initialResearch}
            localTab={desktop?.localTab} onPeriodChange={desktop?.setPeriod} openPrimary={desktop?.openPrimary}
            onOpenHome={desktop?.openHome} onQuoteChange={desktop?.setQuote} desktopTab={desktop?.id} syncAcrossWindows={desktop?.crosshair}
            session={session} logout={logout} onOpenAccount={onOpenAccount}
            scanRows={scanSelection?.rows} onScanSymbol={(row) => { if (scanSelection) openScanned(scanSelection, row) }}
            chatPanel={chat} onCloseChat={closeChat} onToggleChat={toggleChat}
            onOpenDetails={() => setPage({ view: 'detail', stock })} onOpenScreener={(scanIndicator) => setPage({ view: 'screener', stock, scanIndicator })}
            onChatWithAI={handleOpenChatForStock} />}
          {view === 'detail' && stock.market !== 'CRYPTO' && stock.market !== 'FUTU' && !stock.expression && <StockDetail key={workspaceSymbolKey(stock)} code={stock.code} market={stock.market} onBack={() => openSymbol(stock)}
             onOpenChart={(period) => setPage({ view: 'chart', stock, period, chartRequest: { period } })} onChatWithAI={handleOpenChatForStock} />}
          {view === 'screener' && <Dashboard initialTab={page.screenerTab} initialIndicator={page.scanIndicator} onScanSelection={openScanned} onSelectStock={(code, market) => {
            setScanSelection(undefined)
            openSymbol({ code, market: market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(market) })
          }} />}
        </Suspense>
    </>
  )
  return (
    <>
      {desktop ? content : <Layout view={view === 'screener' ? 'screener' : 'chart'}
        onNavigate={(next) => setPage({ view: next, stock })}
        onOpenChat={toggleChat} onOpenSettings={onOpenSettings} onOpenAccount={onOpenAccount} accountName={session?.name}>{content}</Layout>}
      {view !== 'chart' && chat}
    </>
  )
}

function App() {
  const { session, acceptSession, logout, isLoading, offline } = useAuth()
  const [desktopApproval] = useState(desktopApprovalId)
  const [settings, setSettings] = useState<SettingsPage | undefined>(
    () => new URLSearchParams(location.search).has('account') ? 'account' : undefined,
  )
  const [launch] = useState(() => {
    const url = new URL(location.href)
    const alert = pageForAlert(url)
    const shared = pageForLink(url)
    const screener = url.searchParams.get('view') === 'screener'
    const chatOpen = url.searchParams.get('panel') === 'ai' || url.searchParams.has('device') || url.searchParams.has('autopilot')
    const page: Page = alert ?? shared ?? { view: screener ? 'screener' : 'chart', stock: readWorkspacePreferences().symbol }
    return { desktop: platformBridge()?.platform === 'DESKTOP' || !!window.electronAPI?.isElectron || url.searchParams.get('desktop') === '1',
      page, chatOpen, entry: alert || shared || screener || chatOpen ? { page, chatOpen } : undefined }
  })
  const [page, setPage] = useState(launch.page)
  const [chatOpen, setChatOpen] = useState(launch.chatOpen)
  const desktop = useDesktopTabs(launch.desktop, launch.entry)
  useEffect(() => { window.dispatchEvent(new Event('trade:web-ready')) }, [])
  useEffect(() => {
    const openSignIn = () => setSettings('account')
    window.addEventListener('trade:remote-logout', openSignIn)
    return () => window.removeEventListener('trade:remote-logout', openSignIn)
  }, [])
  useEffect(() => {
    const bridge = platformBridge()
    if (!bridge || !session?.userId) return
    let active = true
    let stop: (() => void) | undefined
    let push: { channel: 'APNS' | 'FCM'; token: string } | undefined
    const controller = new AbortController()
    const send = () => {
      if (!push || !active) return
      void requestJson('/api/v1/devices/register', { method: 'PUT', signal: controller.signal,
        headers: { ...WORKSPACE_HEADERS, 'X-Workspace-User': session.userId }, body: JSON.stringify(push) }).catch(() => {})
    }
    window.addEventListener('online', send)
    void bridge.pushNotification.register((credential) => {
      push = credential
      send()
    }).then((remove) => { if (active) stop = remove; else remove() }).catch(() => {})
    return () => { active = false; controller.abort(); stop?.(); window.removeEventListener('online', send) }
  }, [session?.userId])
  useEffect(() => {
    const follow = () => {
      const link = takeNativeChartLink()
      if (!link) return
      const target = new URL(link)
      if (launch.desktop) target.searchParams.set('desktop', '1')
      if (target.href !== location.href) location.replace(target)
    }
    window.addEventListener('trade:chart-link', follow)
    follow()
    return () => window.removeEventListener('trade:chart-link', follow)
  }, [launch.desktop])
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (!matchesShortcut(event, 'settings')) return
      event.preventDefault()
      setSettings('appearance')
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [])
  const props = { session, acceptSession, logout, authLoading: isLoading, onOpenSettings: () => setSettings('appearance'),
    onOpenAccount: () => setSettings('account') }

  return (
    <ErrorBoundary>
      <AppearanceProvider desktopTheme={launch.desktop ? desktop.preferences.theme : undefined}
        changeDesktopTheme={(theme) => desktop.changePreferences({ ...desktop.preferences, theme })}>
      {desktopApproval ? <Suspense fallback={null}>
        <DesktopApproval id={desktopApproval} session={session} loading={isLoading} acceptSession={acceptSession} />
      </Suspense> : <ChatProvider key={session?.userId ?? 'guest'} session={session}>
        <CloudWorkspaceProvider userId={session?.userId ?? null}>
          <RiskNotice owner={session?.userId ?? null} />
          {launch.desktop ? <Suspense fallback={<StockDetailFallback />}>
            <DesktopShell {...desktop} onOpenSettings={setSettings} accountName={session?.name} offline={offline}
              renderNotice={(open) => <WorkspaceNotice open={open} />}
              renderPage={(tab, actions) => <AppInner {...props} page={tab.page} setPage={actions.setPage}
                chatOpen={!!tab.chatOpen} setChatOpen={actions.setChatOpen}
                desktop={{ id: tab.id, setPeriod: actions.setPeriod, setQuote: actions.setQuote, openHome: actions.openHome,
                  localTab: tab.primary ? undefined : tab.id, crosshair: desktop.preferences.crosshair,
                  openPrimary: tab.primary ? undefined : actions.openPrimary }} />} />
          </Suspense> : <>
            <AppInner {...props} page={page} setPage={setPage} chatOpen={chatOpen} setChatOpen={setChatOpen} />
            <WorkspaceNotice open={setPage} />
          </>}
          {settings && <Suspense fallback={null}>
            <SettingsDrawer page={settings} setPage={setSettings} close={() => setSettings(undefined)}
              session={session} acceptSession={acceptSession} logout={logout} authLoading={isLoading}
              desktop={launch.desktop ? desktop : undefined} />
          </Suspense>}
        </CloudWorkspaceProvider>
      </ChatProvider>}
      </AppearanceProvider>
    </ErrorBoundary>
  )
}

export default App
