import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { AlarmClock, BarChart3, Bookmark, BookOpen, Camera, ChartCandlestick, ChartLine, CirclePlay, Cloud, Grid2X2, Maximize2, Menu, Minimize2, Plus, SlidersHorizontal, X } from 'lucide-react'
import { PriceScaleMode, type IChartApi } from 'lightweight-charts'
import KLineChart, { toChartTime, type ChartViewport, type ReadLiveSnapshot } from '../../components/KLineChart'
import { ExchangeClock } from '../../components/Layout'
import { useStockQuote, useWatchlist } from '../../hooks/useMarket'
import { useI18n } from '../../i18n/I18nProvider'
import { useToast } from '../../components/Toast'
import { useChatContext } from '../../contexts/ChatContext'
import { useCloudWorkspace } from '../../contexts/CloudWorkspaceContext'
import { useAppearance } from '../../contexts/AppearanceContext'
import MarketColorSettings from '../../components/settings/MarketColorSettings'
import { chartDefaults, matchesShortcut } from '../../components/settings/terminalPreferences'
import { createDrawing, drawingPointCount, isFreehandDrawing, validPosition, type DrawingPoint, type DrawingTool } from '../../lib/chartDrawings'
import { ChartSync, normalizedComparisons, type ChartCursor } from '../../lib/chartSync'
import type { MarketContext } from '../../types'
import type { IndicatorBar, IndicatorPreference, IndicatorPreferences } from '../../types/indicator'
import { requestJson } from '../../services/api'
import type { Adjustment, ScanMatch } from '../../types/research'
import type { AuthSession } from '../../types/auth'
import type { WorkspaceLayout, IndicatorInstance } from '../../types/cloudWorkspace'
import type { TabQuote } from '../desktop/tabs'
import { chartPeriodLabel, chartPeriods, TIMEFRAMES, toTimeframe } from './chartPeriods'
import { EMPTY_PREFERENCES, GRID_NAMES, LAYOUTS, PANES_BY_GRID, readGridPreferences, saveGridPreferences, type Pane } from './multiChartPreferences'
import { chartRows, useWorkspaceSeries } from './useWorkspaceSeries'
import { useChartStream, useChartStreamRequest } from './useChartStream'
import { useSymbolIdentity } from './useSymbolIdentity'
import type { ArtworkHint } from './instrumentArtwork'
import InstrumentIcon from './components/InstrumentIcon'
import { useWorkspaceDrawings } from './useWorkspaceDrawings'
import SecondaryChart from './components/SecondaryChart'
import ActiveStudies from './components/ActiveStudies'
import { DrawingToolbar, drawingToolbarGroup, type DrawingToolbarGroup } from './components/DrawingToolbar'
import { ChartIntervalMenu } from './components/ChartIntervalMenu'
import ResearchToolsPanel, { RESEARCH_LEVEL_COLORS, useResearchToolsData } from './components/ResearchToolsPanel'
import IndicatorCatalog from './components/IndicatorCatalog'
import IndicatorStudio from './components/IndicatorStudio'
import AlertsPanel, { type AlertSeed } from './components/AlertsPanel'
import ReplayWorkspace from './components/ReplayWorkspace'
import TimelinePanel, { IMPORTANCE, timelinePlots, useEventTimeline } from './components/TimelinePanel'
import ResearchRadar from './components/ResearchRadar'
import MicrostructurePanel from './components/MicrostructurePanel'
import TradingPanel from './components/TradingPanel'
import CloudWorkspacePanel from './components/CloudWorkspacePanel'
import { useCloudLayout } from './useCloudLayout'
import { AutopilotContext, useAutopilot, useAutopilotContext } from './useAutopilot'
import { DraftConfirmation, DraftControls, RuleConfirmation } from '../chart-autopilot/DraftControls'
import { EMPTY_BARS, useMicrostructure } from './useMicrostructure'
import { useTrading } from './useTrading'
import type { Drawing } from '../../lib/chartDrawings'
import { useIndicatorStudio, type GeneratedSummary } from './useIndicatorStudio'
import { changeIndicator, readIndicatorPreferences, saveIndicatorPreferences, useIndicators } from './useIndicators'
import { CanvasAgentContext, periodForCanvas, snapshotCanvas, useCanvasAgent, useCanvasPane } from './useCanvasAgent'
import SymbolPicker from './components/SymbolPicker'
import WorkspaceSidebar, { WORKSPACE_PANELS, type WorkspacePanel } from './components/WorkspaceSidebar'
import QuoteStatus from './components/QuoteStatus'
import FutuDataDialog from './components/FutuDataDialog'
import { latestFutuQuote, useFutuQuoteStream } from '../../hooks/useFutuQuoteStream'
import { futuCode, MACRO_CODE } from './futuSymbols'
import { desktopViewportKey, parseWorkspaceSymbol, readWorkspacePreferences, saveWorkspacePreferences, toWorkspaceMarket, workspaceSymbolKey, type ChartStyle, type WorkspaceSymbol } from './workspacePreferences'
import { f10Target, INSTITUTIONAL_API, MODULES, researchModuleEnabled, useResearchCapabilities, useResource, type EventRow, type Module, type Target } from '../researchCenter/contracts'

const KnowledgeLibrary = lazy(() => import('../knowledge/KnowledgeLibrary'))
const ResearchCenter = lazy(() => import('../researchCenter/ResearchCenter'))

interface Props {
  symbol: WorkspaceSymbol
  initialPeriod?: string
  chartRequest?: { period?: string; indicators?: IndicatorPreferences; alert?: { timestamp: number; event?: string }; researchEvent?: EventRow }
  onSelectSymbol: (symbol: WorkspaceSymbol, period?: string, researchEvent?: EventRow) => void
  session: AuthSession | null
  logout: () => Promise<void>
  onOpenDetails: () => void
  onOpenScreener: (indicatorId?: string) => void
  onChatWithAI: (context: MarketContext) => void
  chatPanel: ReactNode
  onToggleChat: () => void
  onOpenAccount: () => void
  onCloseChat: () => void
  scanRows?: ScanMatch[]
  onScanSymbol: (row: ScanMatch) => void
  initialPanel?: WorkspacePanel
  initialKnowledge?: boolean
  initialResearch?: Module
  onPeriodChange?: (period: string) => void
  localTab?: string
  openPrimary?: () => void
  onOpenHome?: () => void
  onQuoteChange?: (quote?: TabQuote) => void
  desktopTab?: string
  syncAcrossWindows?: boolean
}

const DESKTOP_PANEL_ORDER: WorkspacePanel[] = ['watchlist', 'alerts', 'objects', 'research', 'radar', 'micro', 'events', 'news', 'studio', 'scan', 'trading']
const DESKTOP_PANELS = DESKTOP_PANEL_ORDER.map((key) => ({
  key, icon: key === 'watchlist' ? Bookmark : key === 'alerts' ? AlarmClock : WORKSPACE_PANELS.find((panel) => panel.key === key)!.icon,
}))
const RANGE_DAYS = { '1D': 1, '1M': 30, '3M': 90, '6M': 182, YTD: 0, '1Y': 365, ALL: 0 } as const
type ChartRange = keyof typeof RANGE_DAYS

const ratioDefault = .72
const fromTimeframe = (timeframe: string) => Object.entries(TIMEFRAMES).find(([, value]) => value === timeframe)?.[0] ?? 'daily'
const serializeIndicators = (preferences: IndicatorPreferences = EMPTY_PREFERENCES): IndicatorInstance[] =>
  Object.entries(preferences).map(([id, setting]) => ({
    instance_id: id, indicator_id: setting.indicatorId ?? id, enabled: setting.enabled, params: setting.params, colors: setting.colors ?? {},
  }))
const paneSettings = (pane: NonNullable<WorkspaceLayout['panes'][number]>): Pane => ({
  symbol: pane.symbol ? parseWorkspaceSymbol(pane.symbol, pane.market) : null,
  period: fromTimeframe(pane.timeframe),
  indicators: Object.fromEntries(pane.active_indicators.map((item) =>
    [item.instance_id, { indicatorId: item.indicator_id, enabled: item.enabled, params: item.params, colors: item.colors }])),
  adjustment: pane.adjustment ?? undefined, ratio: pane.main_pane_ratio,
})

export default function ChartWorkspace(props: Props) {
  const { symbol, initialPeriod, chatPanel, localTab, onPeriodChange, desktopTab } = props
  const { t } = useI18n()
  const { prices, migrateRedUp } = useAppearance()
  const { userId } = useChatContext()
  const cloud = useCloudWorkspace()
  const studioLibrary = useIndicatorStudio(userId)
  const [initial] = useState(() => readWorkspacePreferences(localTab))
  const [storedPeriod, setStoredPeriod] = useState(() => initialPeriod ?? initial.period)
  const period = desktopTab ? initialPeriod ?? storedPeriod : storedPeriod
  const setPeriod = (next: string) => {
    setStoredPeriod(next)
    if (desktopTab) onPeriodChange?.(next)
  }
  const [grid, setGrid] = useState(() => readGridPreferences(localTab))
  const [redUp, setRedUp] = useState(initial.redUp)
  const [chartStyle, setChartStyle] = useState(initial.style)
  const [showVolume, setShowVolume] = useState(initial.chart?.showVolume ?? true)
  const [indicatorPreferences, setIndicatorPreferences] = useState(() => readIndicatorPreferences(localTab))
  const [primaryRatio, setPrimaryRatio] = useState(initial.chart?.ratio ?? ratioDefault)
  const [adjustmentChoice, setAdjustment] = useState(initial.chart?.adjustment)
  const [cloudOpen, setCloudOpen] = useState(() => !!props.session && new URLSearchParams(location.search).has('device'))
  const appliedRequest = useRef<Props['chartRequest']>(undefined)
  const [panelPreference, setPanel] = useState<WorkspacePanel | null | undefined>(() => props.initialPanel ?? (props.scanRows?.length ? 'scan' : undefined))
  const [wide, setWide] = useState(() => matchMedia('(min-width: 680px)').matches)
  const panel = panelPreference === undefined ? wide ? 'watchlist' : null : panelPreference
  const [focusMode, setFocusMode] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [research, setResearch] = useState({ lookback: 20, show: false })
  const [replay, setReplay] = useState<{ key: string; cutoff: number; adjustment?: Adjustment } | null>(null)
  const symbolKey = workspaceSymbolKey(symbol)
  const cutoff = replay?.key === symbolKey ? replay.cutoff : null
  const periods = chartPeriods(symbol, true)
  const actualPeriod = periods.includes(period) ? period : 'daily'
  const adjustment = !actualPeriod.endsWith('min') && symbol.market !== 'CRYPTO' && symbol.market !== 'FUTU' && !symbol.expression ? adjustmentChoice : undefined
  const draft: WorkspaceLayout = {
    layout_grid: GRID_NAMES[grid.count], crosshair: grid.crosshair, shared_time_axis: grid.sharedAxis, symbol_link: grid.linked,
    red_up: redUp, chart_style: chartStyle, show_volume: showVolume,
    panes: [
      { pane_index: 0, symbol: symbol.code, market: symbol.market, timeframe: toTimeframe(actualPeriod), adjustment: adjustment ?? null,
        active_indicators: serializeIndicators(indicatorPreferences), main_pane_ratio: primaryRatio },
      ...grid.panes.slice(0, grid.count - 1).map((pane, index) => {
        const instrument = pane.symbol ?? symbol
         const selectedPeriod = chartPeriods(instrument, true).includes(pane.period) ? pane.period : 'daily'
        return { pane_index: index + 1, symbol: pane.symbol?.code ?? null, market: pane.symbol?.market ?? instrument.market,
          timeframe: toTimeframe(selectedPeriod),
          adjustment: instrument.market !== 'CRYPTO' && !instrument.expression && !selectedPeriod.endsWith('min') ? pane.adjustment ?? null : null,
          active_indicators: serializeIndicators(pane.indicators), main_pane_ratio: pane.ratio ?? ratioDefault }
      }),
    ],
  }
  const layout = useCloudLayout(draft, (snapshot) => {
    const [main, ...others] = [...snapshot.panes].sort((a, b) => a.pane_index - b.pane_index).map(paneSettings)
    if (!main.symbol) return
    setPeriod(main.period)
    setIndicatorPreferences(main.indicators ?? {})
    setPrimaryRatio(main.ratio ?? ratioDefault)
    setAdjustment(main.adjustment)
    setChartStyle(snapshot.chart_style)
    setRedUp(snapshot.red_up)
    if (snapshot.red_up) migrateRedUp()
    setShowVolume(snapshot.show_volume)
    setGrid({ count: PANES_BY_GRID[snapshot.layout_grid], crosshair: snapshot.crosshair, linked: snapshot.symbol_link,
      sharedAxis: snapshot.shared_time_axis === true,
      panes: readGridPreferences().panes.map((fallback, index) => others[index] ?? { symbol: null, period: fallback.period }) })
    setReplay(null)
    if (props.chartRequest && appliedRequest.current !== props.chartRequest) {
      setPeriod(props.chartRequest.period ?? main.period)
      if (props.chartRequest.indicators) setIndicatorPreferences({ ...main.indicators, ...props.chartRequest.indicators })
      appliedRequest.current = props.chartRequest
    } else {
      props.onSelectSymbol(main.symbol, main.period)
    }
  }, t('cloud.defaultLayout'), !!localTab)
  const canvasAgent = useCanvasAgent(layout.active?.workspace_id ?? (userId ? localTab : undefined), userId)
  const autopilot = useAutopilot(userId, layout.status === 'saved' ? layout.active : undefined, symbol,
    layout.acceptSnapshot, () => { cloud.delta?.refresh(); void cloud.reload() })
  const layoutName = layout.active?.workspace_name

  useEffect(() => {
    if (!userId || localTab) saveWorkspacePreferences(symbol, actualPeriod, redUp, chartStyle, localTab,
      localTab ? { showVolume, ratio: primaryRatio, adjustment: adjustmentChoice } : undefined)
    if (desktopTab && !localTab) saveWorkspacePreferences(symbol, actualPeriod, redUp, chartStyle, desktopTab,
      { showVolume, ratio: primaryRatio, adjustment: adjustmentChoice })
  }, [symbol, actualPeriod, redUp, chartStyle, userId, localTab, desktopTab, showVolume, primaryRatio, adjustmentChoice])

  const reportPeriod = useRef(onPeriodChange)
  reportPeriod.current = onPeriodChange
  useEffect(() => {
    if (desktopTab && actualPeriod !== initialPeriod) reportPeriod.current?.(actualPeriod)
  }, [actualPeriod, initialPeriod, desktopTab])
  useEffect(() => {
    if (!userId || localTab) saveGridPreferences(grid, localTab)
    if (desktopTab && !localTab) saveGridPreferences(grid, desktopTab)
  }, [grid, userId, localTab, desktopTab])
  useEffect(() => {
    if (!userId || localTab) saveIndicatorPreferences(indicatorPreferences, localTab)
    if (desktopTab && !localTab) saveIndicatorPreferences(indicatorPreferences, desktopTab)
  }, [indicatorPreferences, userId, localTab, desktopTab])
  useEffect(() => {
    const requested = props.chartRequest
    if (!requested || appliedRequest.current === requested || userId && !localTab && !layout.active) return
    appliedRequest.current = requested
    if (requested.period) setPeriod(requested.period)
    if (requested.indicators) setIndicatorPreferences((previous) => ({ ...previous, ...requested.indicators }))
  }, [props.chartRequest, userId, localTab, !!layout.active])
  useEffect(() => { setReplay((current) => current?.key === symbolKey ? current : null) }, [symbolKey])
  useEffect(() => {
    if (props.chartRequest?.alert) setReplay(null)
  }, [props.chartRequest])

  useEffect(() => {
    const rule = matchMedia('(min-width: 680px)')
    const update = () => setWide(rule.matches)
    rule.addEventListener('change', update)
    update()
    return () => rule.removeEventListener('change', update)
  }, [])

  const onIndicator = (key: string, value: IndicatorPreference | null) => setIndicatorPreferences((previous) => changeIndicator(previous, key, value))

  return (
    <CanvasAgentContext.Provider value={canvasAgent}>
    <AutopilotContext.Provider value={autopilot}>
    <section className="workspace" aria-label={t('chart.workspace')} data-focus={focusMode && !chatPanel && cutoff == null}>
      <DraftConfirmation />
      <RuleConfirmation />
      {cutoff !== null ? <ReplayWorkspace key={`${symbolKey}:${cutoff}`} symbol={symbol} timeframe={toTimeframe(actualPeriod)}
        cutoff={cutoff} adjustment={replay?.adjustment} prices={prices}
        preferences={indicatorPreferences} onIndicator={onIndicator}
        close={() => setReplay(null)} /> :
         <WorkspaceChart key={symbolKey} {...props} layoutName={layoutName} period={actualPeriod} onPeriod={setPeriod} grid={grid} setGrid={setGrid}
         showVolume={showVolume} setShowVolume={setShowVolume} indicatorPreferences={indicatorPreferences}
         onIndicator={onIndicator}
         onReplay={(selected, adjustment) => { props.onCloseChat(); setPickerOpen(false); setReplay({ key: symbolKey, cutoff: selected, adjustment }) }}
        studioLibrary={studioLibrary} onIndicatorInstalled={(entry) => {
          if (studioLibrary.add(entry)) setIndicatorPreferences((previous) => ({
            ...previous, [entry.manifest.indicator_id]: { enabled: true, params: {}, colors: {} },
          }))
        }}
         chartStyle={chartStyle} setChartStyle={setChartStyle}
        panel={panel} setPanel={setPanel} focusMode={focusMode && !chatPanel}
        research={research} setResearch={setResearch}
          paneLimit={userId && !localTab ? layout.maxPanes : 8} primaryRatio={primaryRatio} setPrimaryRatio={setPrimaryRatio}
         adjustment={adjustment} setAdjustment={setAdjustment} setPrimaryPreferences={setIndicatorPreferences}
          openCloud={() => setCloudOpen(true)} cloudStatus={userId && !localTab ? layout.status : undefined}
         setFocusMode={setFocusMode} pickerOpen={pickerOpen} setPickerOpen={setPickerOpen} />}
       {cloudOpen && <CloudWorkspacePanel session={props.session} logout={props.logout} layout={layout} openPrimary={props.openPrimary}
         close={() => setCloudOpen(false)} signIn={props.onOpenAccount} instrument={symbol.expression ? null : {
          code: symbol.code, market: symbol.market, name: cloud.assets?.watch_groups.flatMap((group) => group.items)
            .find((item) => item.code === symbol.code)?.name ?? symbol.code,
          added_at: new Date().toISOString(), notes: '',
        }} />}
    </section>
    </AutopilotContext.Provider>
    </CanvasAgentContext.Provider>
  )
}

interface ChartProps extends Props {
  period: string
  onPeriod: (period: string) => void
  showVolume: boolean
  setShowVolume: (value: boolean) => void
  indicatorPreferences: IndicatorPreferences
  onIndicator: (id: string, value: IndicatorPreference | null) => void
  onReplay: (cutoff: number, adjustment?: Adjustment) => void
  studioLibrary: ReturnType<typeof useIndicatorStudio>
  onIndicatorInstalled: (entry: GeneratedSummary) => void
  chartStyle: ChartStyle
  setChartStyle: (style: ChartStyle) => void
  panel: WorkspacePanel | null
  setPanel: (value: WorkspacePanel | null) => void
  focusMode: boolean
  setFocusMode: (value: boolean) => void
  pickerOpen: boolean
  setPickerOpen: (value: boolean) => void
  research: { lookback: number; show: boolean }
  setResearch: Dispatch<SetStateAction<ChartProps['research']>>
  grid: ReturnType<typeof readGridPreferences>
  setGrid: Dispatch<SetStateAction<ChartProps['grid']>>
  paneLimit: number
  primaryRatio: number
  setPrimaryRatio: (ratio: number) => void
  adjustment?: Adjustment
  setAdjustment: (value?: Adjustment) => void
  setPrimaryPreferences: (value: IndicatorPreferences) => void
  openCloud: () => void
  cloudStatus?: string
  layoutName?: string
}

function WorkspaceChart({ symbol, onSelectSymbol, onOpenDetails, onOpenScreener, onChatWithAI, period, onPeriod,
  showVolume, setShowVolume, indicatorPreferences, onIndicator, onReplay, studioLibrary, onIndicatorInstalled, chartStyle, setChartStyle,
  panel, setPanel, focusMode, setFocusMode, pickerOpen, setPickerOpen, chatPanel, onToggleChat, onCloseChat, research, setResearch, grid, setGrid,
  scanRows, onScanSymbol, paneLimit, primaryRatio, setPrimaryRatio, adjustment, setAdjustment, setPrimaryPreferences, openCloud, cloudStatus,
   chartRequest, initialKnowledge, initialResearch, onOpenHome, onQuoteChange, layoutName, syncAcrossWindows, desktopTab }: ChartProps) {
  const { t, locale } = useI18n()
  const { toast } = useToast()
   const { setMarketContext, userId, activeModel } = useChatContext()
  const [activePane, setActivePane] = useState(0)
  const [indicatorPane, setIndicatorPane] = useState<number | null>(null)
  const [knowledgeCard, setKnowledgeCard] = useState<string | null>(() => initialKnowledge ? '' : null)
  const isIntraday = period.endsWith('min')
  const timeframe = toTimeframe(period)
  const canAdjust = !isIntraday && symbol.market !== 'CRYPTO' && symbol.market !== 'FUTU' && !symbol.expression
  const market = useWorkspaceSeries(symbol, period, adjustment, true, true, chartRequest?.researchEvent?.chart_date ? 500 : undefined)
  const { loading, series } = market
  const anchor = chartRequest?.period === period ? chartRequest?.alert : undefined
  const [archived, setArchived] = useState<{ event: string; bar: IndicatorBar }>()
  const marketHasAnchor = !!anchor && market.data.some((bar) => bar.timestamp === anchor.timestamp)
  const snapshot = !marketHasAnchor && anchor?.event && archived?.event === anchor.event ? archived?.bar : undefined
  const data = useMemo(() => snapshot ? chartRows([snapshot], timeframe) : market.data, [snapshot, timeframe, market.data])
  const error = snapshot ? null : market.error
  const realtime = useChartStream(symbol, timeframe, !snapshot, series?.adjustment === 'forward' ? 'forward' : canAdjust ? adjustment : undefined)
  const [collapsedIndicators, setCollapsedIndicators] = useState(false)
  const [marketDataOpen, setMarketDataOpen] = useState(false)
  const researchCapabilities = useResearchCapabilities()
  const capabilities = researchCapabilities?.data
  const researchName = locale.startsWith('zh') ? '投研中心' : 'Research center'
  const [researchModal, setResearchModal] = useState<{ initial: Module; symbol?: Target } | undefined>(() =>
    initialResearch ? { initial: initialResearch, symbol: f10Target(symbol) } : undefined)
  const { data: watchlist, loading: watchlistLoading, add } = useWatchlist()
  const providerSymbol = futuCode(symbol)
  const selectedFutu = symbol.market === 'CN' ? undefined : providerSymbol
  const quoteCodes = panel === 'watchlist' ? watchlist.flatMap((item) => {
    const market = toWorkspaceMarket(item.market)
    const code = market !== 'CN' && item.market !== 'CRYPTO' ? futuCode({ market, code: item.code }) : undefined
    return code ? [code] : []
  }) : []
  const pushed = useFutuQuoteStream(selectedFutu ? [selectedFutu, ...quoteCodes] : quoteCodes)
  const push = selectedFutu ? pushed[selectedFutu] : undefined
  const macro = symbol.market === 'FUTU' && MACRO_CODE.test(symbol.code)
  const useQuote = symbol.market !== 'CRYPTO' && !symbol.expression && !macro
  const { quote: baseline, error: snapshotError } = useStockQuote(symbol.market === 'CRYPTO' ? 'US' : symbol.market, symbol.code,
    useQuote, true, push?.disconnected ? undefined : push?.data_time_ms)
  const quote = baseline ? latestFutuQuote(baseline, push) : baseline
  const quoteError = quote?.pushed ? null : snapshotError
  const onTabQuote = useRef(onQuoteChange)
  onTabQuote.current = onQuoteChange
  const identity = useSymbolIdentity(symbol, watchlist, quote, locale !== 'zh-CN')
  const { kind: artworkKind, exchange: artworkVenue, iconUrl, underlyingCode } = identity
  const { drawings, write, removeAll: removeAllDrawings, ready, saving, error: storageError, retry } = useWorkspaceDrawings(symbol)
  const indicatorEngine = useIndicators(symbol, timeframe, series?.bars, series?.volume_unit, indicatorPreferences, studioLibrary.entries,
    false, adjustment, realtime.ownsStudies)
  const liveRequest = useChartStreamRequest(symbol, timeframe, realtime.supported, indicatorEngine.streamStudies, userId)
  const liveSnapshot = useRef<ReadLiveSnapshot | null>(null)
  const viewport = useMemo(() => onOpenHome && !chartRequest?.alert ? { current: null as ChartViewport | null } : undefined,
    [!!onOpenHome, !!chartRequest?.alert, period, adjustment])
  useEffect(() => {
    if (!onTabQuote.current) return
    const tabDetails = { layout: layoutName, kind: artworkKind, venue: artworkVenue, iconUrl, underlyingCode }
    const update = () => {
      if (quote && quote.latest_price > 0 && Number.isFinite(quote.change_pct) && !quote.stale && !quoteError) {
        onTabQuote.current?.({ ...tabDetails, price: quote.latest_price, change: quote.change_pct })
        return
      }
      if (symbol.market !== 'CRYPTO') { onTabQuote.current?.(tabDetails); return }
      const bars = liveSnapshot.current?.()?.bars ?? data
      const last = bars.at(-1)
      const previous = bars.at(-2)?.close
      onTabQuote.current?.(last && previous && last.close > 0
        ? { ...tabDetails, price: last.close, change: (last.close - previous) * 100 / previous } : tabDetails)
    }
    update()
    if (symbol.market !== 'CRYPTO' || realtime.current?.status !== 'live') return
    const timer = window.setInterval(update, 1000)
    return () => window.clearInterval(timer)
  }, [quote, quoteError, symbol.market, data, realtime.current?.status, layoutName, artworkKind, artworkVenue, iconUrl, underlyingCode])
  const micro = useMicrostructure(symbol, timeframe, series?.bars ?? EMPTY_BARS, adjustment)
  const trading = useTrading(userId, symbol, panel === 'trading')
  const autopilot = useAutopilotContext()
  const [riskDrawing, setRiskDrawing] = useState<Drawing>()
  const timeline = useEventTimeline(symbol, timeframe, series?.bars[0]?.timestamp, series?.bars.at(-1)?.timestamp)
  const [importance, setImportance] = useState<ReadonlySet<string>>(() => new Set(IMPORTANCE))
  const [eventBar, setEventBar] = useState<number | null>(null)
  const calendarEvent = chartRequest?.researchEvent
  const filingStamp = calendarEvent?.chart_date && timeframe === '1D' && calendarEvent.instrument?.code === symbol.code &&
    calendarEvent.region === symbol.market ? Date.parse(calendarEvent.chart_date) : undefined
  const events = useMemo(() => {
    const visible = timeline.data?.events.filter((event) => importance.has(event.importance)) ?? []
    if (filingStamp === undefined || !calendarEvent || visible.some((event) => event.id === calendarEvent.event_id)) return visible
    return [...visible, { id: calendarEvent.event_id, timestamp: Date.parse(calendarEvent.occurred_at ?? calendarEvent.display_date),
      bar_timestamp: filingStamp, kind: 'announcement' as const, precision: calendarEvent.occurred_at ? 'minute' as const : 'date' as const,
      title: calendarEvent.title, importance: 'high' as const, source: calendarEvent.source, url: calendarEvent.url ?? null,
      actual: null, estimate: null, revenue_actual: null, revenue_estimate: null }]
  }, [timeline.data, importance, calendarEvent, filingStamp])
  const eventPlots = useMemo(() => timelinePlots(events, series?.bars.map((bar) => bar.timestamp) ?? []), [events, series])
  const filingContext = filingStamp !== undefined && eventBar === filingStamp ? calendarEvent : undefined
  const volumeVisible = !!series && series.volume_unit !== 'none'
  const [adding, setAdding] = useState(false)
  const [hidden, setHidden] = useState(false)
  const [hiddenGroups, setHiddenGroups] = useState<Partial<Record<DrawingToolbarGroup, boolean>>>({})
  const [tool, setTool] = useState<DrawingTool | null>(null)
  const [anchors, setAnchors] = useState<DrawingPoint[]>([])
  const [magnet, setMagnet] = useState<'off' | 'weak' | 'strong'>('off')
  const [cursor, setCursor] = useState<'crosshair' | 'dot' | 'arrow' | 'eraser'>('crosshair')
  const [stay, setStay] = useState(false)
  const [locked, setLocked] = useState(false)
  const [measuring, setMeasuring] = useState(false)
  const [zooming, setZooming] = useState(false)
  const [measurement, setMeasurement] = useState<Drawing>()
  const [pendingLabel, setPendingLabel] = useState<Drawing>()
  const labelDialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = labelDialog.current
    if (pendingLabel && dialog && !dialog.open) dialog.showModal()
  }, [pendingLabel])
  const [priceMode, setPriceMode] = useState(PriceScaleMode.Normal)
  const [range, setRange] = useState<ChartRange | null>(null)
  const [chooseReplay, setChooseReplay] = useState(false)
  const [panelWidth, setPanelWidth] = useState<number>()
  const [alertSeed, setAlertSeed] = useState<{ value: AlertSeed; key: number }>()
  const chart = useRef<IChartApi | null>(null)
  const [nativeChart, setNativeChart] = useState<IChartApi | null>(null)
  const surface = useRef<HTMLDivElement>(null)
  const toolbar = useRef<HTMLElement>(null)
  const [height, setHeight] = useState(420)
  const [controller] = useState(() => new ChartSync())
  const count = focusMode ? 1 : Math.min(grid.count, paneLimit)
  const stacked = grid.sharedAxis && count > 1 && (loading || data.length > 0)
  const sync = (grid.crosshair && !stacked || syncAcrossWindows) ? controller : undefined
  const targetPane = activePane < count ? activePane : 0
  const activeSymbol = grid.linked || targetPane === 0 ? symbol : grid.panes[targetPane - 1]?.symbol ?? symbol
  const activeStock = f10Target(activeSymbol, activeSymbol === symbol ? identity.kind : undefined)
  const stockMarket = activeStock?.market
  const stockCode = activeStock?.code
  const activeScope = activeStock ? `${activeStock.market}:${activeStock.code}` :
    activeSymbol.market === 'CRYPTO' && !activeSymbol.expression ? `${activeSymbol.market}:${activeSymbol.code}` : null
  const [positioningRevision, refreshPositioning] = useState(0)
  const positioning = useResource<{ crowded_trade_warning?: boolean; source?: string }>(
    capabilities?.features.sentiment && activeScope ? `${INSTITUTIONAL_API}/sentiment/positioning/${encodeURIComponent(activeScope)}` : null,
    positioningRevision)
  const f10Enabled = capabilities?.features.f10
  const entry = (!activeStock || !f10Enabled) && capabilities && MODULES.find((module) =>
    module !== 'f10' && researchModuleEnabled(capabilities, module) && (module !== 'institutional' || !!activeStock))
  const openF10 = useCallback((item: WorkspaceSymbol, kind?: string) => {
    const target = f10Target(item, kind)
    if (target) setResearchModal({ initial: 'f10', symbol: target })
  }, [])
  const shortcuts = chartDefaults().shortcuts
  const f10Hint = shortcuts.research === 'off' ? '' : ` (${shortcuts.research.replace('Mod', 'Ctrl/⌘')})`
  const symbolHint = shortcuts.symbol === 'off' ? '' : ` (${shortcuts.symbol.replace('Mod', 'Ctrl/⌘')})`
  const completedCalendarJump = useRef<EventRow | undefined>(undefined)

  useEffect(() => {
    if (researchModal?.initial !== 'f10' || !researchCapabilities || f10Enabled) return
    setResearchModal(undefined)
    toast(t('workspace.companyF10Unavailable'), 'error')
  }, [researchModal, researchCapabilities, f10Enabled, toast, t])

  useEffect(() => { controller.setLocalEnabled(grid.crosshair && !stacked) }, [controller, grid.crosshair, stacked])
  useEffect(() => {
    if (!capabilities?.features.sentiment || !activeScope) return
    const timer = window.setInterval(() => { if (!document.hidden) refreshPositioning((value) => value + 1) }, 120_000)
    return () => window.clearInterval(timer)
  }, [activeScope, capabilities?.features.sentiment])
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (stockMarket && stockCode && matchesShortcut(event, 'research')) {
        event.preventDefault()
        openF10({ market: stockMarket, code: stockCode })
      } else if (stockMarket && stockCode && capabilities?.features.institutional && matchesShortcut(event, 'institutional')) {
        event.preventDefault()
        setResearchModal({ initial: 'institutional', symbol: { market: stockMarket, code: stockCode } })
      } else if (matchesShortcut(event, 'symbol') || (!stockCode && matchesShortcut(event, 'research'))) {
        event.preventDefault()
        setPickerOpen(true)
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [stockMarket, stockCode, openF10, capabilities?.features.institutional, setPickerOpen])
  useEffect(() => {
    if (calendarEvent?.status === 'released') setPanel('events')
  }, [calendarEvent, setPanel])
  useEffect(() => {
    if (calendarEvent?.status !== 'released' || completedCalendarJump.current === calendarEvent || !chart.current) return
    const existing = timeline.data?.events.find((event) => event.id === calendarEvent.event_id && event.bar_timestamp != null)
    const timestamp = filingStamp ?? existing?.bar_timestamp
    const index = timestamp == null ? -1 : data.findIndex((bar) => bar.timestamp === timestamp)
    if (index < 0 || timestamp == null) {
      if (filingStamp !== undefined && !loading && filingStamp < (data[0]?.timestamp ?? -Infinity)) {
        completedCalendarJump.current = calendarEvent
        toast(locale.startsWith('zh') ? '该公告超出主图已加载的日线范围。' : 'This filing is older than the loaded daily chart.', 'error')
      }
      return
    }
    completedCalendarJump.current = calendarEvent
    setEventBar(timestamp)
    chart.current.timeScale().setVisibleLogicalRange(filingStamp === undefined ?
      { from: Math.max(-1, index - 35), to: index + 15 } : { from: Math.max(-1, index - 7), to: index + 7 })
  }, [calendarEvent, data, timeline.data, filingStamp, nativeChart, loading, locale, toast])

  useEffect(() => {
    if (!syncAcrossWindows || typeof BroadcastChannel === 'undefined') return
    const channel = new BroadcastChannel('trade-dashboard:desktop-crosshair')
    let frame = 0
    let pending: ChartCursor | null = null
    const disconnect = controller.connect((cursor) => {
      pending = cursor
      if (frame) return
      frame = requestAnimationFrame(() => { frame = 0; channel.postMessage(pending) })
    })
    channel.onmessage = ({ data }: MessageEvent<ChartCursor | null>) => {
      if (data === null || Number.isFinite(data?.time)) controller.receive(data)
    }
    return () => {
      disconnect()
      if (frame) cancelAnimationFrame(frame)
      channel.postMessage(null)
      channel.close()
    }
  }, [controller, syncAcrossWindows])

  useEffect(() => {
    if (!anchor?.event || loading || marketHasAnchor) return
    const controller = new AbortController()
    const event = anchor.event
    void requestJson<IndicatorBar>(`/api/workspace-alerts/events/${event}/bar`, { signal: controller.signal, cache: 'no-store' })
      .then((bar) => { if (!controller.signal.aborted && bar.timestamp === anchor.timestamp) setArchived({ event, bar }) })
      .catch(() => {})
    return () => controller.abort()
  }, [anchor, loading, marketHasAnchor])

  useEffect(() => {
    if (!anchor || !nativeChart || loading) return
    const index = data.findIndex((bar) => bar.timestamp === anchor.timestamp)
    if (index < 0) return
    const frame = requestAnimationFrame(() => {
      if (chart.current !== nativeChart) return
      nativeChart.timeScale().setVisibleLogicalRange({ from: index - 24, to: index + 14 })
      const main = nativeChart.panes()[0]?.getSeries().find((item) => ['Candlestick', 'Line'].includes(item.seriesType()))
      if (main) nativeChart.setCrosshairPosition(data[index].close, toChartTime(data[index]), main)
    })
    return () => cancelAnimationFrame(frame)
  }, [anchor, data, loading, nativeChart])

  useEffect(() => {
    const openIndicators = (event: KeyboardEvent) => {
      if (!matchesShortcut(event, 'indicators')) return
      event.preventDefault()
      setIndicatorPane(targetPane)
    }
    window.addEventListener('keydown', openIndicators)
    return () => window.removeEventListener('keydown', openIndicators)
  }, [targetPane])
  const { prices: colors } = useAppearance()
  const [comparePicker, setComparePicker] = useState(false)
  const [compared, setCompared] = useState<WorkspaceSymbol[]>([])
  const compareA = useWorkspaceSeries(compared[0] ?? null, period)
  const compareB = useWorkspaceSeries(compared[1] ?? null, period)
  const compareC = useWorkspaceSeries(compared[2] ?? null, period)
  const comparison = useMemo(() => normalizedComparisons(data, compared.map((item, index) =>
    ({ label: item.code, data: [compareA.data, compareB.data, compareC.data][index] }))), [data, compared, compareA.data, compareB.data, compareC.data])
  const sidebarOpen = (panel !== null || !!chatPanel) && !focusMode && !micro.selecting
  const title = identity.name ?? symbol.code
  const displayCode = symbol.market === 'CN' && identity.exchange ? `${symbol.code}.${identity.exchange}` : symbol.code
  const dateRanges: ChartRange[] = isIntraday ? ['1D', 'ALL'] : ['1M', '3M', '6M', 'YTD', '1Y', 'ALL']
  const researchData = useResearchToolsData({ bars: series?.bars ?? EMPTY_BARS, basis: series, lookback: research.lookback,
    liveRequest, liveSnapshot, enabled: panel === 'research' || research.show })
  const priceRange = researchData.range
  const priceLevels = useMemo(() => {
    const levels: { price: number; color: string; title: string; lineVisible?: boolean }[] = research.show && priceRange ? [
       { price: priceRange.high, color: RESEARCH_LEVEL_COLORS.high, title: t('workspace.rangeHigh') },
       { price: priceRange.low, color: RESEARCH_LEVEL_COLORS.low, title: t('workspace.rangeLow') },
    ] : []
    if (micro.profile) levels.push(
      { price: micro.profile.poc_price, color: '#ff806e', title: 'POC', lineVisible: false },
      { price: micro.profile.vah_price, color: '#94b5ff', title: 'VAH', lineVisible: false },
      { price: micro.profile.val_price, color: '#94b5ff', title: 'VAL', lineVisible: false },
    )
    if (micro.showOptions && micro.optionWall) {
      const wall = micro.optionWall
      if (wall.call_wall != null) levels.push({ price: wall.call_wall, color: '#e58a94a8', title: 'Call Wall' })
      if (wall.put_wall != null) levels.push({ price: wall.put_wall, color: '#68bcada8', title: 'Put Wall' })
      if (wall.zero_gamma != null) levels.push({ price: wall.zero_gamma, color: '#ac9fe9ab', title: 'Zero Gamma' })
      levels.push({ price: wall.max_pain, color: '#e9c78eab', title: 'Max Pain' })
    }
    return levels
  }, [priceRange, research.show, t, micro.profile, micro.showOptions, micro.optionWall])

  useEffect(() => {
    const instance = chart.current
    if (!chooseReplay || !instance || loading) return
    const select = ({ time }: { time?: unknown }) => {
      if (typeof time !== 'number') return
      const bar = data.find((item) => toChartTime(item) === time)
      if (bar?.timestamp != null) {
        setMarketContext({ type: 'none', label: '', data: null })
        onReplay(bar.timestamp, adjustment)
      }
    }
    instance.subscribeClick(select)
    return () => instance.unsubscribeClick(select)
  }, [chooseReplay, data, loading, onReplay, setMarketContext, adjustment])

  useEffect(() => {
    const instance = chart.current
    if (!instance || loading || chooseReplay || tool || micro.selecting) return
    const select = ({ time }: { time?: unknown }) => {
      if (typeof time !== 'number') return
      const timestamp = data.find((bar) => toChartTime(bar) === time)?.timestamp
      if (timestamp == null || panel !== 'events' && !events.some((event) => event.bar_timestamp === timestamp)) return
      setEventBar(timestamp)
      if (panel !== 'events') {
        setPanel('events')
        onCloseChat()
        if (focusMode) setFocusMode(false)
      }
    }
    instance.subscribeClick(select)
    return () => instance.unsubscribeClick(select)
  }, [data, events, panel, loading, chooseReplay, tool, micro.selecting, setPanel, focusMode, setFocusMode, onCloseChat])

  useEffect(() => {
    if (!quote) {
      setMarketContext({ type: 'none', label: '', data: null })
      return
    }
    setMarketContext({
      type: 'stock',
      label: `${quote.name} (${quote.code})`,
      data: {
        code: quote.code, name: quote.name, price: quote.latest_price, prevClose: quote.prev_close,
        changePct: quote.change_pct, changeAmount: quote.change_amount, open: quote.open, high: quote.high,
        low: quote.low, volume: quote.volume, amount: quote.amount, turnover: quote.turnover ?? 0,
      },
    })
  }, [quote, setMarketContext])

  useEffect(() => {
    if (!surface.current) return
    const observer = new ResizeObserver(([entry]) => setHeight(Math.max(130, Math.floor(entry.contentRect.height))))
    observer.observe(surface.current)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const cancel = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        micro.cancelRange()
        setChooseReplay(false)
        setTool(null)
        setAnchors([])
        setMeasuring(false)
        setZooming(false)
        setMeasurement(undefined)
        toolbar.current?.querySelectorAll<HTMLDetailsElement>('details[open]').forEach((menu) => { menu.open = false })
      }
    }
    const closeMenus = (event: PointerEvent) => {
      if (!(event.target instanceof Node)) return
      toolbar.current?.querySelectorAll<HTMLDetailsElement>('details[open]').forEach((menu) => {
        if (!menu.contains(event.target as Node)) menu.open = false
      })
    }
    window.addEventListener('keydown', cancel)
    window.addEventListener('pointerdown', closeMenus)
    return () => {
      window.removeEventListener('keydown', cancel)
      window.removeEventListener('pointerdown', closeMenus)
    }
  }, [])

  function chooseTool(next: DrawingTool | null) {
    setAnchors([])
    setTool(next)
    setMeasuring(false)
    setZooming(false)
    setMeasurement(undefined)
    if (next) { setHidden(false); setChooseReplay(false); micro.cancelRange() }
  }

  function finishDrawing(points: DrawingPoint[]) {
    if (!tool || saving) return
    const drawing = createDrawing(tool, points)
    if (!drawing) return
    if (zooming && 'end' in drawing) {
      const from = Math.min(drawing.start.time, drawing.end.time) as DrawingPoint['time']
      const to = Math.max(drawing.start.time, drawing.end.time) as DrawingPoint['time']
      if (to > from) chart.current?.timeScale().setVisibleRange({ from, to })
      chooseTool(null)
      return
    }
    if (measuring) {
      setTool(null)
      setAnchors([])
      setMeasuring(false)
      setMeasurement(drawing)
      return
    }
    if (!ready || locked) return
    if ('end' in drawing && drawing.third && !validPosition(tool, drawing.start.price, drawing.end.price, drawing.third.price)) {
        toast(t('workspace.positionInvalid'), 'error')
        chooseTool(tool)
        return
    }
    if (tool === 'text' || tool === 'note' || tool === 'icon') setPendingLabel(drawing)
    else void write(drawing)
    if (tool === 'long' || tool === 'short') {
      setRiskDrawing(drawing)
      setPanel('trading')
      onCloseChat()
      if (focusMode) setFocusMode(false)
    }
    chooseTool(stay ? tool : null)
  }

  function drawPoint(point: DrawingPoint) {
    if (!tool || !ready || saving || (locked && !measuring && !zooming) || isFreehandDrawing(tool)) return
    const points = [...anchors, point]
    if (points.length < drawingPointCount(tool)) setAnchors(points)
    else finishDrawing(points)
  }

  function setPeriod(next: string) {
    if (next === period) return
    setRange(null)
    setAnchors([])
    setChooseReplay(false)
    setEventBar(null)
    micro.cancelRange()
    micro.setProjection(undefined)
    onPeriod(next)
  }

  function selectRange(next: ChartRange) {
    const scale = chart.current?.timeScale()
    if (!scale || !data.length) return
    setRange(next)
    if (next === 'ALL') {
      scale.fitContent()
      return
    }
    const last = toChartTime(data[data.length - 1])
    const first = toChartTime(data[0])
    const requested = next === 'YTD'
      ? Date.UTC(new Date(last * 1000).getUTCFullYear(), 0, 1) / 1000
      : next === '1D' ? Math.floor(last / 86400) * 86400 : last - RANGE_DAYS[next] * 86400
    const from = Math.max(first, requested) as typeof last
    if (from < last) scale.setVisibleRange({ from, to: last })
    else scale.fitContent()
  }

  function saveSnapshot() {
    const canvas = chart.current?.takeScreenshot(true)
    if (!canvas) return
    const link = document.createElement('a')
    link.download = `${symbol.code}-${period}.png`
    link.href = canvas.toDataURL('image/png')
    link.click()
  }

  async function addWatchSymbol(item: WorkspaceSymbol, name?: string, exchange?: string | null, artwork?: ArtworkHint) {
    if (item.expression) return
    setAdding(true)
    try {
      const market = item.market === 'CN' && exchange && ['SH', 'SZ', 'BJ'].includes(exchange) ? exchange : item.market
      await add(item.code, name?.slice(0, 100) || item.code.slice(0, 100), market, artwork?.kind, {
        icon_url: artwork?.iconUrl, underlying_code: artwork?.underlyingCode,
      })
    } catch {
      toast(t('workspace.watchlistError'), 'error')
    } finally {
      setAdding(false)
    }
  }

  const latest = data.at(-1)
  const activeHint = tool && (isFreehandDrawing(tool) ? t('workspace.freehandHint') :
    t('workspace.anchorHint').replace('{next}', String(anchors.length + 1)).replace('{total}', String(drawingPointCount(tool))))
  const visibleDrawings = useMemo(() => drawings.filter((drawing) => {
    const group = drawingToolbarGroup(drawing.kind)
    return (!group || !hiddenGroups[group]) && (!drawing.visible_timeframes?.length || drawing.visible_timeframes.includes(timeframe))
  }), [drawings, timeframe, hiddenGroups])
  useCanvasPane({
    pane: 0, active: targetPane === 0, canSwitchSymbol: !grid.linked || count <= 1,
    view: { symbol: symbol.code, market: symbol.market, timeframe, adjustment }, preferences: indicatorPreferences,
    snapshot: () => snapshotCanvas(0, symbol, timeframe, series, chart, indicatorPreferences, indicatorEngine,
      hidden ? [] : visibleDrawings, liveSnapshot.current),
    update: (next, viewChanged) => {
      if (next.preferences !== indicatorPreferences) setPrimaryPreferences(next.preferences)
      if (viewChanged) {
        const instrument = parseWorkspaceSymbol(next.view.symbol, next.view.market)
        if (!instrument) return
        setPeriod(periodForCanvas(next.view.timeframe))
        setAdjustment(next.view.adjustment)
        if (workspaceSymbolKey(instrument) !== workspaceSymbolKey(symbol)) onSelectSymbol(instrument)
      }
    },
    onScript: studioLibrary.add,
    refreshDrawings: retry,
  })
  const indicatorCount = indicatorEngine.activeCount

  function togglePanel(next: WorkspacePanel) {
    if (micro.selecting) micro.cancelRange()
    if (next === 'alerts') setAlertSeed(undefined)
    setPanel(!chatPanel && panel === next ? null : next)
    onCloseChat()
    if (focusMode) setFocusMode(false)
  }

  function bindAlert(value: AlertSeed) {
    setAlertSeed((prior) => ({ value, key: (prior?.key ?? 0) + 1 }))
    setPanel('alerts')
    onCloseChat()
    if (focusMode) setFocusMode(false)
  }

  const comparisonMenu = <details className="workspace-menu">
    <summary className="workspace-tool" aria-label={t('workspace.compare')} title={t('workspace.compare')} data-active={compared.length > 0}>
      <Plus size={17} />{!onOpenHome && <span className="workspace-toolbar-label">{t('workspace.compare')}</span>}
    </summary>
    <div className={`workspace-menu-content workspace-compare-menu${onOpenHome ? '' : ' workspace-menu-right'}`}>
      {compared.map((item) => <button key={workspaceSymbolKey(item)} type="button" className="workspace-tool"
        onClick={() => setCompared((previous) => previous.filter((entry) => entry !== item))}>
        <X size={14} /> {item.market}:{item.code}
      </button>)}
      <button type="button" className="workspace-tool" disabled={compared.length >= 3} onClick={(event) => {
        setComparePicker(true)
        const menu = event.currentTarget.closest('details')
        if (menu) menu.open = false
      }}><Plus size={14} /> {t('workspace.addComparison')}</button>
    </div>
  </details>

  return (
    <>
      <header className="workspace-toolbar" ref={toolbar}>
        {onOpenHome && <button type="button" className="workspace-tool" onClick={onOpenHome}
          aria-label={t('desktop.home')} title={t('desktop.home')}><Menu size={19} /></button>}
        <button className="workspace-ticker" type="button" onClick={() => setPickerOpen(true)}
           aria-label={`${t('workspace.symbolSearch')} (${symbol.code})`} title={`${t('workspace.symbolSearch')}${symbolHint}`}>
           <InstrumentIcon symbol={symbol} venue={identity.exchange} {...identity} size={19} eager />
           <strong>{title}</strong>{title !== symbol.code && <small>{displayCode}</small>}
        </button>
        {onOpenHome && comparisonMenu}
        <ChartIntervalMenu symbol={symbol} period={period} onPeriodChange={setPeriod} live={realtime.current?.status === 'live'} />
        <button type="button" className="workspace-tool" aria-pressed={chartStyle === 'line'}
          aria-label={t('workspace.toggleChartStyle')} title={t('workspace.toggleChartStyle')}
          onClick={() => { chooseTool(null); setChartStyle(chartStyle === 'line' ? 'candles' : 'line') }}>
          {chartStyle === 'line' ? <ChartLine size={17} /> : <ChartCandlestick size={17} />}
        </button>
         <button type="button" className="workspace-tool workspace-indicator-trigger" aria-label={t('catalog.title')} title={`${t('catalog.title')} (/)`}
           onClick={() => setIndicatorPane(targetPane)}>
           <span className="catalog-fx" aria-hidden="true">ƒx</span> <span className="workspace-toolbar-label">{t('stockdetail.chart.indicator')}</span>
           {targetPane === 0 && indicatorCount > 0 && <small className="workspace-toolbar-label">{indicatorCount}</small>}
          </button>
         {onOpenHome && <button type="button" className="workspace-tool" aria-pressed={sidebarOpen && !chatPanel && panel === 'alerts'}
           aria-label={t('workspace.alerts')} title={t('workspace.alerts')} onClick={() => togglePanel('alerts')}>
           <AlarmClock size={17} /><span className="workspace-toolbar-label">{t('workspace.alerts')}</span>
         </button>}
          <button type="button" className="workspace-tool" disabled={!data.length} aria-pressed={chooseReplay}
           aria-label={t('replay.title')} title={t('replay.title')} onClick={() => { chooseTool(null); micro.cancelRange(); setChooseReplay(!chooseReplay) }}>
           <CirclePlay size={17} /> <span className="workspace-toolbar-label">{t('replay.title')}</span>
         </button>
          <button type="button" className="workspace-tool workspace-research-tool" onClick={() => togglePanel('research')}
          aria-pressed={sidebarOpen && !chatPanel && panel === 'research'} aria-label={t('workspace.research')} title={t('workspace.research')}>
           <BarChart3 size={16} /> <span className="workspace-toolbar-label">{t('workspace.research')}</span>
          </button>
          {activeStock && <button type="button" className="workspace-tool" aria-label={t('workspace.companyF10')}
            title={`${t('workspace.companyF10')}${f10Hint}`} onClick={() => openF10(activeStock)}>
            <BookOpen size={16} /><span>F10</span>
          </button>}
          {entry && <button type="button" className="workspace-tool" aria-label={researchName} title={researchName}
            onClick={() => setResearchModal({ initial: entry, symbol: activeStock })}>
            <BookOpen size={16} /><span className="workspace-toolbar-label">{researchName}</span>
          </button>}
          <div className="workspace-toolbar-group workspace-toolbar-end">
            <button type="button" className="workspace-tool" aria-label={t('knowledge.title')} title={t('knowledge.title')}
              onClick={() => setKnowledgeCard('')}><BookOpen size={16} /><span className="workspace-toolbar-label">{t('knowledge.title')}</span></button>
           <button type="button" className="workspace-tool cloud-toolbar-button" aria-label={t('cloud.title')} title={t('cloud.title')}
              data-status={cloudStatus} onClick={openCloud}><Cloud size={17} /><span className="workspace-toolbar-label">{t('cloud.title')}</span></button>
          {!onOpenHome && comparisonMenu}
          <details className="workspace-menu">
            <summary className="workspace-tool" aria-label={t('workspace.grid')} title={t('workspace.grid')}>
              <Grid2X2 size={16} /> <span>{grid.count}</span>
            </summary>
            <div className="workspace-menu-content workspace-menu-right">
              <div className="workspace-grid-options">
                 {LAYOUTS.map((value) => <button key={value} className="workspace-tool" type="button" aria-pressed={value === grid.count}
                   disabled={value > paneLimit}
                  aria-label={`${value} ${t('workspace.charts')}`} onClick={(event) => {
                    setGrid((previous) => ({
                      ...previous, count: value,
                      panes: previous.panes.map((pane, index) => index < value - 1 && !pane.symbol ? { ...pane, symbol } : pane),
                    }))
                    setFocusMode(false)
                    const menu = event.currentTarget.closest('details')
                    if (menu) menu.open = false
                  }}>{value}</button>)}
              </div>
               <label><input type="checkbox" checked={grid.sharedAxis}
                 onChange={(event) => setGrid({ ...grid, sharedAxis: event.target.checked })} />{t('workspace.sharedTimeAxis')}</label>
               <label><input type="checkbox" checked={grid.crosshair || stacked} disabled={stacked}
                 onChange={(event) => setGrid({ ...grid, crosshair: event.target.checked })} />{t('workspace.syncCrosshair')}</label>
              <label><input type="checkbox" checked={grid.linked} onChange={(event) => setGrid({ ...grid, linked: event.target.checked })} />{t('workspace.syncSymbol')}</label>
            </div>
          </details>
          <details className="workspace-menu">
            <summary className="workspace-tool" aria-label={t('workspace.chartSettings')} title={t('workspace.chartSettings')}>
              <SlidersHorizontal size={17} />
            </summary>
            <div className="workspace-menu-content workspace-menu-right">
                <MarketColorSettings compact />
               <label className="studio-field">{t('cloud.paneRatio')}<input type="range" min=".45" max=".9" step=".01" value={primaryRatio}
                 onChange={(event) => setPrimaryRatio(Number(event.target.value))} /></label>
              {canAdjust && <label>{t('research.adjustment')}
                <select aria-label={t('research.adjustment')} value={adjustment ?? series?.adjustment ?? ''}
                  onChange={(event) => setAdjustment(event.target.value === '' ? undefined : event.target.value as Adjustment)}>
                  <option value="">{t('research.sourceDefault')}</option>
                  <option value="forward">{t('studio.adjustment.forward')}</option>
                  <option value="unadjusted">{t('studio.adjustment.unadjusted')}</option>
                  {series?.adjustment === 'provider' && <option value="provider" disabled>{t('studio.adjustment.provider')}</option>}
                </select>
              </label>}
            </div>
          </details>
          <button className="workspace-tool" type="button" onClick={saveSnapshot} disabled={!data.length}
            aria-label={t('workspace.snapshot')} title={t('workspace.snapshot')}><Camera size={17} /></button>
          <button className="workspace-tool" type="button" onClick={() => { chooseTool(null); onCloseChat(); setFocusMode(!focusMode) }}
            aria-pressed={focusMode} aria-label={t('workspace.focusMode')} title={t('workspace.focusMode')}>
            {focusMode ? <Minimize2 size={17} /> : <Maximize2 size={17} />}
          </button>
        </div>
      </header>
        {positioning?.data?.crowded_trade_warning && <p className="workspace-drawing-status" role="status">
          {locale.startsWith('zh') ? '交易极度拥挤，警惕流动性踩踏' : 'Extreme crowding; liquidity risk'} · {positioning.data.source}
        </p>}
        {filingContext && <p className="workspace-drawing-status" data-filing-study role="status">
          <strong>{filingContext.chart_date} · {filingContext.title}</strong>
          {' · '}{locale.startsWith('zh') ? '前 5 日 / 反应日起 5 日' : '5 sessions before / from reaction day'}:{' '}
          {[filingContext.filing_returns?.before, filingContext.filing_returns?.after].map((value) =>
            value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`).join(' / ')}
          {filingContext.filing_returns?.source && ` · ${filingContext.filing_returns.source}`}
        </p>}
        <div className="workspace-body" data-sidebar={sidebarOpen} style={{ '--workspace-side-width': panelWidth ? `${panelWidth}px` : undefined } as CSSProperties}>
        {!focusMode && <DrawingToolbar tool={tool} onToolChange={chooseTool} disabled={!data.length || !ready || saving || locked}
          cursorMode={cursor} onCursorModeChange={(next) => { chooseTool(null); setCursor(next) }}
          magnetMode={magnet} onMagnetModeChange={setMagnet} stayInDrawingMode={stay} onStayInDrawingModeChange={setStay}
          locked={locked} onLockedChange={(next) => { chooseTool(null); setLocked(next) }}
          hidden={hidden} onHiddenChange={(next) => { chooseTool(null); setHidden(next) }}
          hiddenGroups={hiddenGroups} onGroupVisibilityChange={(group, hidden) => setHiddenGroups((previous) => ({ ...previous, [group]: hidden }))}
          measuring={measuring} onMeasure={() => { if (data.length) { chooseTool(measuring ? null : 'datePriceRange'); setMeasuring(!measuring) } }}
          zooming={zooming} onZoom={() => { if (data.length) { chooseTool(zooming ? null : 'rectangle'); setZooming(!zooming) } }}
          drawingCount={drawings.length} removing={saving || locked}
          onRemoveLast={() => { const last = drawings.at(-1); if (last) void write(last, true) }}
          onRemoveAll={() => void removeAllDrawings()} />}
        <div className="workspace-center">
           <div className="workspace-chart-grid" data-count={count} data-shared-axis={stacked}>
            <div className="workspace-canvas workspace-primary-canvas" ref={surface}
              onPointerDown={stacked ? undefined : () => setActivePane(0)} data-active-pane={targetPane === 0}>
            {loading ? <div className="workspace-chart-placeholder">{t('workspace.loadingChart')}</div> : (
                <KLineChart data={data} error={error} height={height} controls={chart} terminal preserveRangeOnAppend priceLevels={priceLevels}
                  chartHost={setNativeChart} sharedCount={stacked ? count : undefined} onPaneActivate={stacked ? () => setActivePane(0) : undefined}
                  priceColors={colors} showVolume={showVolume && volumeVisible} chartStyle={macro ? 'line' : chartStyle} mainPaneRatio={primaryRatio}
                 priceScaleMode={comparison ? PriceScaleMode.Normal : priceMode}
                comparison={comparison ?? undefined}
                crosshairSync={sync ? { controller: sync, id: 0, timeframe } : undefined}
                 showMA={false} showBoll={false} subIndicators={[]} plotPayloads={[...indicatorEngine.payloads, ...eventPlots, ...micro.payload]}
                  realtime={liveRequest} realtimeHost={surface} liveSnapshot={liveSnapshot} onRealtimeStatus={realtime.update} viewport={viewport}
                  viewportStorage={viewport && desktopTab ? {
                    key: desktopViewportKey(desktopTab, 0), basis: `${workspaceSymbolKey(symbol)}:${period}:${adjustment ?? ''}`,
                  } : undefined}
                 collapseIndicatorPanes={collapsedIndicators}
                 volumeProfile={micro.profile} profileRange={micro.profileMode === 'fixed' ? micro.fixed : null} sessionBreaks={series?.breaks}
                projection={micro.showCone ? micro.projection : null} onVisibleBars={micro.profileMode === 'visible' ? micro.onVisible : undefined}
                onProfilePick={micro.selecting ? micro.pickRange : undefined}
                 tradingLines={comparison ? [] : [...trading.lines, ...(autopilot?.lines(symbol) ?? [])]}
                 onTradePreview={autopilot?.onDrag}
                 onTradeMove={chooseReplay || micro.selecting || comparison ? undefined : (id, price) => {
                   if (id.startsWith('drf_')) { void autopilot?.move(id, price); return }
                   trading.amend(id, price); setPanel('trading'); onCloseChat(); if (focusMode) setFocusMode(false)
                }}
                  drawings={hidden ? undefined : visibleDrawings} drawingMeasurement={hidden ? undefined : measurement}
                  drawingTool={locked && !measuring && !zooming ? null : tool} drawingAnchors={anchors}
                  drawingCursor={cursor} drawingMagnet={magnet} onDrawPoint={drawPoint} onDrawingStroke={finishDrawing}
                  onDrawingRemove={ready && !locked && !chooseReplay && !micro.selecting ? (drawing) => void write(drawing, true) : undefined}
                  onDrawingChange={ready && !locked && !chooseReplay && !micro.selecting ? (drawing) => void write(drawing) : undefined}
                 legend={<>
                    <div className="workspace-chart-symbol" title={title === symbol.code ? displayCode : `${title} · ${displayCode}`}>
                      <InstrumentIcon symbol={symbol} venue={identity.exchange} {...identity} size={23} eager />
                     <strong>{title}</strong>{title !== symbol.code && <small>{displayCode}</small>}
                     <span>· {chartPeriodLabel(period)} · {identity.exchange ?? symbol.market}</span>
                   </div>
                    <span className="workspace-live-status" data-market-stream={realtime.current?.status ?? 'snapshot'}
                      data-market-memory={realtime.current?.memory}>
                      {t(`realtime.${realtime.current?.status ?? 'snapshot'}`)}
                      {(realtime.current?.source ?? series?.source) ? ` · ${realtime.current?.source ?? series?.source}` : ''}
                    </span>
                    {indicatorEngine.activeCount > 0 && <button type="button" className="workspace-tool"
                      aria-pressed={collapsedIndicators} onClick={() => setCollapsedIndicators((value) => !value)}>
                      {t(collapsedIndicators ? 'realtime.showStudies' : 'realtime.hideStudies')}
                    </button>}
                   {anchor && data.some((bar) => bar.timestamp === anchor.timestamp) && <span>
                     {t(snapshot ? 'cloud.archivedAlert' : 'cloud.openAlert')} · {new Date(anchor.timestamp).toLocaleString()}
                   </span>}
                   {quote && <span className="workspace-legend-snapshot">
                     <QuoteStatus quote={quote} interrupted={!!quoteError} precise />
                   </span>}
                   {showVolume && latest && volumeVisible && <span className="workspace-legend-volume">Vol <b>{new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 2 }).format(latest.volume)}</b>
                     <button type="button" className="workspace-volume-hide" title={t('workspace.hideVolume')}
                       aria-label={t('workspace.hideVolume')} onClick={() => setShowVolume(false)}><X size={12} /></button>
                   </span>}
                   <ActiveStudies preferences={indicatorPreferences} catalog={indicatorEngine.catalog} change={onIndicator}
                     removeAll={() => setPrimaryPreferences({})} />
                  {comparison && <span className="workspace-compare-legend">{comparison.lines.map((line) => line.label).join(' · ')} · {t('workspace.compareBase')} {comparison.date}</span>}
                </>}
              />
            )}
             {!comparison && !loading && !error && <DraftControls symbol={symbol} />}
             {!stacked && data.length > 0 && !error && !loading && <div className="workspace-watermark" aria-hidden="true">
              <strong>{title}</strong><span>{displayCode} · {chartPeriodLabel(period)}</span>
            </div>}
            {compared.length > 0 && !comparison && <p className="workspace-compare-status" role="status">
              {[compareA, compareB, compareC].some((entry) => entry.loading) ? t('workspace.loadingChart') :
                [compareA, compareB, compareC].find((entry) => entry.error)?.error ?? t('workspace.compareNoData')}
            </p>}
            {(activeHint || storageError) && <p className="workspace-drawing-status" role="status">
              {storageError ? t('chart.storageError') : activeHint}
              {storageError && !ready && <button type="button" onClick={retry}>{t('workspace.retryDrawings')}</button>}
            </p>}
            {chooseReplay && <p className="workspace-drawing-status replay-pick" role="status">
              {t('replay.pick')} <button type="button" onClick={() => setChooseReplay(false)}>{t('studio.cancel')}</button>
            </p>}
            {micro.selecting && <p className="workspace-drawing-status replay-pick" role="status">
              {t(micro.anchor == null ? 'micro.first' : 'micro.second')} <button type="button" onClick={micro.cancelRange}>{t('studio.cancel')}</button>
            </p>}
          </div>
           <div className="workspace-secondary-group">{grid.panes.slice(0, count - 1).map((pane, index) => {
            const selected = grid.linked ? symbol : pane.symbol ?? symbol
             const selectedPeriod = chartPeriods(selected, true).includes(pane.period) ? pane.period : 'daily'
             return <SecondaryChart key={`${index}:${workspaceSymbolKey(selected)}`} id={index + 1} symbol={selected}
                period={selectedPeriod} prices={colors} sync={stacked ? undefined : sync} watchlist={watchlist}
                sharedChart={stacked ? nativeChart : undefined}
               pane={pane} generated={studioLibrary.entries}
                active={targetPane === index + 1} activate={() => setActivePane(index + 1)} linked={grid.linked}
                catalogOpen={indicatorPane === index + 1} openCatalog={() => setIndicatorPane(index + 1)}
                closeCatalog={() => setIndicatorPane(null)} onScriptSaved={studioLibrary.add}
                openKnowledge={(card) => { setIndicatorPane(null); setKnowledgeCard(card) }}
                 owner={userId} desktopTab={desktopTab}
               adjustPane={(patch) => setGrid((previous) => ({ ...previous,
                 panes: previous.panes.map((item, slot) => slot === index ? { ...item, ...patch } : item) }))}
              sharedDrawings={workspaceSymbolKey(selected) === workspaceSymbolKey(symbol) ? drawings : undefined}
              setSymbol={(next) => {
                if (grid.linked) onSelectSymbol(next)
                else setGrid((previous) => ({ ...previous, panes: previous.panes.map((item, slot) => slot === index ? { ...item, symbol: next } : item) }))
              }}
              setPeriod={(next) => setGrid((previous) => ({ ...previous, panes: previous.panes.map((item, slot) => slot === index ? { ...item, period: next } : item) }))}
               promote={() => {
                 setGrid((previous) => ({ ...previous, panes: previous.panes.map((item, slot) => slot === index
                   ? { symbol, period, indicators: indicatorPreferences, ratio: primaryRatio, adjustment } : item) }))
                 setPeriod(selectedPeriod)
                 setPrimaryPreferences(pane.indicators ?? EMPTY_PREFERENCES)
                 setPrimaryRatio(pane.ratio ?? ratioDefault)
                 setAdjustment(pane.adjustment)
                 onSelectSymbol(selected)
              }} />
           })}</div>
          </div>
          <footer className="workspace-footer">
            <div className="workspace-ranges" role="group" aria-label={t('workspace.dateRange')}>
              {dateRanges.map((option) => (
                <button key={option} type="button" className="workspace-tool" aria-pressed={range === option}
                  disabled={!data.length} onClick={() => selectRange(option)}>{t(`workspace.range.${option}`)}</button>
              ))}
            </div>
            <div className="workspace-axis-tools">
              <ExchangeClock />
               <button type="button" className="workspace-tool" aria-pressed={micro.profileMode === 'visible'} disabled={!data.length || !volumeVisible}
                 aria-label={t('micro.profile.visible')} onClick={() => {
                   micro.cancelRange()
                   micro.setProfileMode(micro.profileMode === 'visible' ? 'off' : 'visible')
                 }}>VPVR</button>
               <button type="button" className="workspace-tool" aria-pressed={priceMode === PriceScaleMode.Logarithmic && !comparison}
                 disabled={!data.length || !!comparison || data.some((bar) => bar.low <= 0)} aria-label={t('workspace.logScale')}
                 onClick={() => setPriceMode(priceMode === PriceScaleMode.Logarithmic ? PriceScaleMode.Normal : PriceScaleMode.Logarithmic)}>log</button>
               <button type="button" className="workspace-tool" aria-pressed={priceMode === PriceScaleMode.Percentage && !comparison}
                 disabled={!data.length || !!comparison} aria-label={t('workspace.percentScale')}
                 onClick={() => setPriceMode(priceMode === PriceScaleMode.Percentage ? PriceScaleMode.Normal : PriceScaleMode.Percentage)}>%</button>
              <button type="button" className="workspace-tool" disabled={!data.length} aria-label={t('workspace.autoScale')}
                title={t('workspace.autoScale')} onClick={() => chart.current?.priceScale('right').setAutoScale(true)}>auto</button>
            </div>
          </footer>
        </div>
         {sidebarOpen && <div className="workspace-sidebar-resize" role="separator" tabIndex={0} aria-orientation="vertical"
          aria-label={t('terminal.resizePanels')} aria-valuemin={230} aria-valuemax={500}
           aria-valuenow={panelWidth ?? Math.round(Math.min(420, Math.max(300, innerWidth * .29)))}
          onPointerDown={(event) => { if (event.button === 0) event.currentTarget.setPointerCapture(event.pointerId) }}
          onPointerMove={(event) => {
            const sidebar = event.currentTarget.nextElementSibling
            if (!sidebar || !event.currentTarget.hasPointerCapture(event.pointerId)) return
            setPanelWidth(Math.round(Math.min(500, Math.max(230, sidebar.getBoundingClientRect().right - event.clientX))))
          }}
          onKeyDown={(event) => {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
            event.preventDefault()
            const width = event.currentTarget.nextElementSibling?.getBoundingClientRect().width ?? 300
            setPanelWidth(Math.round(Math.min(500, Math.max(230, width + (event.key === 'ArrowLeft' ? 20 : -20)))))
          }} />}
        {sidebarOpen && (chatPanel ? <aside className="workspace-sidebar workspace-sidebar-chat" aria-label={t('workspace.ai')}>
          {chatPanel}
          </aside> : panel && <WorkspaceSidebar panel={panel} close={() => setPanel(null)} symbol={symbol} identity={identity} pushed={pushed}
           quote={quote} quoteError={!!quoteError} latest={latest} eventsForSymbol={timeline.data?.events} onOpenEvents={() => setPanel('events')}
            watchlist={watchlist} watchlistLoading={watchlistLoading}
             onAddSymbol={(item, name, exchange, artwork) => void addWatchSymbol(item, name, exchange, artwork)} adding={adding}
           onSelectSymbol={onSelectSymbol} onOpenScreener={onOpenScreener} onOpenDetails={onOpenDetails} onChatWithAI={onChatWithAI}
           onOpenF10={openF10}
           detailsAvailable={useQuote && symbol.market !== 'FUTU'} drawings={drawings} drawingBusy={saving}
           onOpenMarketData={providerSymbol ? () => setMarketDataOpen(true) : undefined}
           onDeleteDrawing={(index) => void write(drawings[index], true)}
           onDrawingTimeframes={(index, visible_timeframes) => void write({ ...drawings[index], visible_timeframes })}
           onDrawingAlert={(id) => bindAlert({ kind: 'drawing', id })}
           studio={panel === 'studio' && <IndicatorStudio key={userId ?? 'guest'} library={studioLibrary}
             symbol={symbol} timeframe={timeframe} preferences={indicatorPreferences} onInstalled={onIndicatorInstalled} signIn={onToggleChat}
             onAlert={(id) => bindAlert({ kind: 'indicator', id })} onScan={onOpenScreener} adjustment={adjustment} />}
            events={panel === 'events' && <TimelinePanel {...timeline} events={events} active={importance} institutional={capabilities?.features.institutional}
             toggle={(level) => setImportance((current) => {
               const next = new Set(current)
               if (next.has(level)) next.delete(level)
               else next.add(level)
               return next
             })} selected={eventBar} symbol={symbol} timeframe={timeframe} onJump={(timestamp) => {
               setEventBar(timestamp)
               const index = data.findIndex((bar) => bar.timestamp === timestamp)
               if (index >= 0) chart.current?.timeScale().setVisibleLogicalRange({ from: Math.max(-1, index - 35), to: index + 15 })
             }} />}
           radar={panel === 'radar' && <ResearchRadar onSelect={(code, market) => onSelectSymbol({ code, market: market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(market) })} />}
           micro={panel === 'micro' && <MicrostructurePanel key={`${timeframe}:${adjustment ?? 'default'}`} tool={micro} symbol={symbol} timeframe={timeframe} adjustment={adjustment}
             indicators={[...indicatorEngine.payloads, ...micro.payload]} broker={trading.broker} onSymbol={onSelectSymbol}
             beginRange={() => { chooseTool(null); setChooseReplay(false); micro.beginRange() }} onProjection={(result) => {
               const index = data.findIndex((bar) => bar.timestamp === result.query_end)
               if (index >= 0 && result.projection_cone.length) {
                 micro.setShowCone(true)
                 chart.current?.timeScale().setVisibleLogicalRange({ from: Math.max(-1, index - 78), to: index + result.forward_bars + 3 })
               }
             }} />}
           trading={panel === 'trading' && <TradingPanel key={`${userId ?? 'guest'}:${symbol.code}`} trade={trading} symbol={symbol}
             marks={data.at(-1)?.close} drawing={riskDrawing} signIn={onToggleChat} />}
           scan={panel === 'scan' && <div className="workspace-studio">
             <ul className="research-results workspace-scan-results">
               {scanRows?.map((row) => <li key={`${row.market}:${row.symbol}`}>
                 <button className="workspace-tool" type="button" onClick={() => onScanSymbol(row)} aria-pressed={symbol.code === row.symbol && symbol.market === row.market}>
                   <strong>{row.symbol}</strong><span>{row.name}</span></button>
               </li>)}
             </ul>
           </div>}
           alerts={panel === 'alerts' && <AlertsPanel key={`${userId ?? 'guest'}:${alertSeed?.key ?? 0}`} symbol={symbol} timeframe={timeframe}
             engine={indicatorEngine} generated={studioLibrary.entries} preferences={indicatorPreferences}
             drawings={drawings} seed={alertSeed?.value ?? null} signIn={onToggleChat} />}
           research={panel === 'research' && <ResearchToolsPanel symbol={symbol.code} timeframe={timeframe} data={researchData}
             lookback={research.lookback} showLevels={research.show} loading={loading} error={error} status={realtime.current?.status}
              onLookbackChange={(lookback) => setResearch((previous) => ({ ...previous, lookback }))}
              onShowLevelsChange={(show) => setResearch((previous) => ({ ...previous, show }))}
             onFocusRange={({ start, end }) => {
               if (end > start) chart.current?.timeScale().setVisibleRange({ from: (start / 1000) as ReturnType<typeof toChartTime>, to: (end / 1000) as ReturnType<typeof toChartTime> })
             }}
             onOpenScanner={onOpenScreener} onOpenRadar={() => togglePanel('radar')} onOpenStructure={() => togglePanel('micro')} />} />)}
        {!focusMode && <nav className="workspace-panel-rail" aria-label={t('workspace.panels')}>
           {(onOpenHome ? DESKTOP_PANELS : WORKSPACE_PANELS).filter(({ key }) => key !== 'scan' || !!scanRows?.length).map(({ key, icon: Icon }) => (
            <button key={key} type="button" className="workspace-tool" aria-pressed={!chatPanel && panel === key}
              aria-label={t(`workspace.${key}`)} title={t(`workspace.${key}`)} onClick={() => togglePanel(key)}>
              <Icon size={19} />
            </button>
          ))}
          <button type="button" className="workspace-tool workspace-ai-tool" aria-pressed={!!chatPanel}
            aria-label={t('workspace.ai')} title={t('workspace.ai')} onClick={onToggleChat}><span>AI</span></button>
        </nav>}
       </div>
         {marketDataOpen && providerSymbol && <FutuDataDialog code={providerSymbol} kind={identity.kind} name={title} quote={quote}
           onOpen={onSelectSymbol} onClose={() => setMarketDataOpen(false)} />}
          {researchModal && capabilities && researchModuleEnabled(capabilities, researchModal.initial) && <Suspense fallback={null}>
            <ResearchCenter key={userId ?? 'guest'} {...researchModal} cryptoCode={activeSymbol.market === 'CRYPTO' && !activeSymbol.expression ? activeSymbol.code : undefined}
             capabilities={capabilities} watchlist={watchlist} signedIn={!!userId} model={activeModel}
             signIn={() => { setResearchModal(undefined); onToggleChat() }}
             close={() => setResearchModal(undefined)}
             mount={(indicatorId) => {
               const entry = indicatorEngine.catalog.find((study) => study.indicator_id === indicatorId)
               if (!entry) return
               const value = { enabled: true, indicatorId, params: {}, colors: {} }
               if (targetPane === 0) onIndicator(indicatorId, value)
               else setGrid((previous) => ({ ...previous, panes: previous.panes.map((pane, index) => index === targetPane - 1 ?
                 { ...pane, indicators: changeIndicator(pane.indicators ?? EMPTY_PREFERENCES, indicatorId, value) } : pane) }))
               setResearchModal(undefined)
             }}
              open={(target, event) => { setResearchModal(undefined); onSelectSymbol(target, event?.chart_date ? 'daily' : undefined, event) }}
             add={async (target, name) => { await add(target.code, name, target.market, 'STOCK') }} />
         </Suspense>}
        {pendingLabel && <dialog className="workspace-symbol-dialog workspace-drawing-label" ref={labelDialog}
         aria-labelledby="drawing-label-heading" onCancel={() => setPendingLabel(undefined)}>
         <header><h2 id="drawing-label-heading">{t('workspace.drawingLabel')}</h2>
           <button type="button" className="workspace-tool" aria-label={t('workspace.close')} onClick={() => setPendingLabel(undefined)}><X size={17} /></button>
         </header>
         <form onSubmit={(event) => {
           event.preventDefault()
           const label = String(new FormData(event.currentTarget).get('label') ?? '').trim()
           if (!label) return
           void write({ ...pendingLabel, label })
           setPendingLabel(undefined)
         }}>
           <input name="label" autoFocus required maxLength={100} aria-label={t('workspace.drawingLabel')}
             defaultValue={pendingLabel.kind === 'icon' ? '★' : ''} />
           <button type="submit" className="workspace-tool">{t('cloud.save')}</button>
         </form>
       </dialog>}
       {indicatorPane === 0 && <IndicatorCatalog engine={indicatorEngine} preferences={indicatorPreferences} onChange={onIndicator}
        close={() => setIndicatorPane(null)} pane={0} showVolume={showVolume && volumeVisible} onVolume={setShowVolume}
        openKnowledge={(card) => { setIndicatorPane(null); setKnowledgeCard(card) }}
        script={{ symbol, timeframe, onSaved: studioLibrary.add, openStudio: () => { setIndicatorPane(null); setPanel('studio'); if (focusMode) setFocusMode(false) } }} />}
      {pickerOpen && <SymbolPicker symbol={symbol} watchlist={watchlist} onSelect={onSelectSymbol} onClose={() => setPickerOpen(false)} />}
      {comparePicker && <SymbolPicker symbol={symbol} watchlist={watchlist} onClose={() => setComparePicker(false)} onSelect={(selected) => {
        const key = workspaceSymbolKey(selected)
        setCompared((previous) => key === workspaceSymbolKey(symbol) || previous.some((item) => workspaceSymbolKey(item) === key) ? previous : [...previous, selected].slice(0, 3))
      }} />}
      {knowledgeCard !== null && <Suspense fallback={null}>
        <KnowledgeLibrary initial={knowledgeCard || undefined} close={() => setKnowledgeCard(null)} />
      </Suspense>}
    </>
  )
}
