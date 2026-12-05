import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { IChartApi } from 'lightweight-charts'
import { ArrowUpLeft, SlidersHorizontal } from 'lucide-react'
import InstrumentIcon from './InstrumentIcon'
import { PriceScaleMode } from 'lightweight-charts'
import KLineChart, { type ChartViewport, type ReadLiveSnapshot } from '../../../components/KLineChart'
import { useI18n } from '../../../i18n/I18nProvider'
import type { ChartSync } from '../../../lib/chartSync'
import type { Drawing } from '../../../lib/chartDrawings'
import type { WatchlistItem } from '../../../types'
import { toTimeframe } from '../chartPeriods'
import { useWorkspaceSeries } from '../useWorkspaceSeries'
import { useChartStream, useChartStreamRequest } from '../useChartStream'
import { useSymbolIdentity } from '../useSymbolIdentity'
import { useWorkspaceDrawings } from '../useWorkspaceDrawings'
import { changeIndicator, useIndicators } from '../useIndicators'
import type { GeneratedSummary } from '../useIndicatorStudio'
import { EMPTY_PREFERENCES, type Pane } from '../multiChartPreferences'
import type { Adjustment } from '../../../types/research'
import { desktopViewportKey, parseWorkspaceSymbol, workspaceSymbolKey, type WorkspaceSymbol } from '../workspacePreferences'
import { periodForCanvas, snapshotCanvas, useCanvasPane } from '../useCanvasAgent'
import { EMPTY_BARS, useMicrostructure } from '../useMicrostructure'
import { useAutopilotContext } from '../useAutopilot'
import { DraftControls } from '../../chart-autopilot/DraftControls'
import IndicatorCatalog from './IndicatorCatalog'
import ActiveStudies from './ActiveStudies'
import { ChartIntervalMenu } from './ChartIntervalMenu'
import SymbolPicker from './SymbolPicker'

interface Props {
  id: number
  symbol: WorkspaceSymbol
  period: string
  prices: { up: string; down: string }
  sync?: ChartSync
  sharedChart?: IChartApi | null
  watchlist: WatchlistItem[]
  sharedDrawings?: Drawing[]
  setSymbol: (symbol: WorkspaceSymbol) => void
  setPeriod: (period: string) => void
  promote: () => void
  pane: Pane
  generated: GeneratedSummary[]
  adjustPane: (value: Partial<Pane>) => void
  active: boolean
  linked: boolean
  activate: () => void
  catalogOpen: boolean
  openCatalog: () => void
  closeCatalog: () => void
  openKnowledge: (card: string) => void
  onScriptSaved: (definition: GeneratedSummary) => void
  owner?: string | null
  desktopTab?: string
}

export default function SecondaryChart({ id, symbol, period, prices, sync, sharedChart, watchlist, sharedDrawings, setSymbol, setPeriod, promote,
  pane, generated, adjustPane, active, linked, activate, catalogOpen, openCatalog, closeCatalog, openKnowledge, onScriptSaved, owner,
  desktopTab }: Props) {
  const { t } = useI18n()
  const autopilot = useAutopilotContext()
  const identity = useSymbolIdentity(symbol, watchlist)
  const [picker, setPicker] = useState(false)
  const [collapsedIndicators, setCollapsedIndicators] = useState(false)
  const surface = useRef<HTMLDivElement>(null)
  const section = useRef<HTMLElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const [height, setHeight] = useState(170)
  const canAdjust = !period.endsWith('min') && symbol.market !== 'CRYPTO' && symbol.market !== 'FUTU' && !symbol.expression
  const adjustment = canAdjust ? pane.adjustment : undefined
  const viewport = useMemo(() => desktopTab ? { current: null as ChartViewport | null } : undefined,
    [desktopTab, symbol.code, symbol.market, period, adjustment])
  const { data, error, loading, series } = useWorkspaceSeries(symbol, period, adjustment, active, true)
  const [scaleMode, setScaleMode] = useState(PriceScaleMode.Normal)
  const { drawings, retry } = useWorkspaceDrawings(symbol, false)
  const timeframe = toTimeframe(period)
  const profile = useMicrostructure(symbol, timeframe, series?.bars ?? EMPTY_BARS, adjustment)
  const preferences = pane.indicators ?? EMPTY_PREFERENCES
  const realtime = useChartStream(symbol, timeframe, true, series?.adjustment === 'forward' ? 'forward' : adjustment)
  const engine = useIndicators(symbol, timeframe, series?.bars, series?.volume_unit, preferences, generated, false, adjustment, realtime.ownsStudies)
  const liveRequest = useChartStreamRequest(symbol, timeframe, realtime.supported, engine.streamStudies, owner)
  const liveSnapshot = useRef<ReadLiveSnapshot | null>(null)
  const visibleDrawings = (sharedDrawings ?? drawings).filter((drawing) =>
    !drawing.visible_timeframes?.length || drawing.visible_timeframes.includes(timeframe))
  useCanvasPane({
    pane: id, active, canSwitchSymbol: !linked, view: { symbol: symbol.code, market: symbol.market, timeframe, adjustment },
    preferences, snapshot: () => snapshotCanvas(id, symbol, timeframe, series, chart, preferences, engine, visibleDrawings, liveSnapshot.current),
    update: (next, viewChanged) => {
      const target = viewChanged ? parseWorkspaceSymbol(next.view.symbol, next.view.market) : null
      if (viewChanged && !target) return
      adjustPane({ indicators: next.preferences, ...(target ? {
        symbol: !linked && (target.code !== symbol.code || target.market !== symbol.market) ? target : pane.symbol,
        period: periodForCanvas(next.view.timeframe), adjustment: next.view.adjustment,
      } : {}) })
    },
    onScript: onScriptSaved, refreshDrawings: retry,
  })
  useLayoutEffect(() => {
    if (!surface.current) return
    const resize = new ResizeObserver(([entry]) => setHeight(Math.max(130, Math.floor(entry.contentRect.height))))
    resize.observe(surface.current)
    return () => resize.disconnect()
  }, [])
  return (
    <section ref={section} className="workspace-secondary" aria-label={`${t('workspace.chart')} ${id + 1}`} data-active-pane={active}
      data-shared-study-controls={sharedChart !== undefined || undefined}>
      <header>
        {sharedChart !== undefined && <button type="button" className="workspace-tool" onClick={activate}
          aria-label={`${t('workspace.chart')} ${id + 1}`} aria-pressed={active}>{id + 1}</button>}
        <button type="button" className="workspace-tool workspace-secondary-symbol" onClick={() => setPicker(true)}
           aria-label={`${t('workspace.symbolSearch')} (${symbol.code})`} title={identity.name ? `${identity.name} · ${symbol.code}` : symbol.code}>
           <InstrumentIcon symbol={symbol} venue={identity.exchange} {...identity} size={17} eager /><strong>{identity.name ?? symbol.code}</strong></button>
        <ChartIntervalMenu symbol={symbol} period={period} onPeriodChange={setPeriod} live={realtime.current?.status === 'live'} compact />
        <button type="button" className="workspace-tool workspace-indicator-trigger" aria-label={`${t('catalog.title')} · ${id + 1}`}
          onClick={() => { activate(); openCatalog() }}><span className="catalog-fx">ƒx</span></button>
        <small className="workspace-live-status" data-market-stream={realtime.current?.status ?? 'snapshot'}
          data-market-memory={realtime.current?.memory}>{t(`realtime.${realtime.current?.status ?? 'snapshot'}`)}</small>
        {engine.activeCount > 0 && <button type="button" className="workspace-tool" aria-pressed={collapsedIndicators}
          onClick={() => setCollapsedIndicators((value) => !value)}>
          {t(collapsedIndicators ? 'realtime.showStudies' : 'realtime.hideStudies')}
        </button>}
        <button type="button" className="workspace-tool" aria-label={`${t('micro.profile.visible')} · ${id + 1}`}
          disabled={!series || series.volume_unit === 'none'} aria-pressed={profile.profileMode === 'visible'}
          onClick={() => profile.setProfileMode(profile.profileMode === 'visible' ? 'off' : 'visible')}>VPVR</button>
        <details className="workspace-menu cloud-secondary-menu">
          <summary className="workspace-tool" aria-label={t('workspace.chartSettings')}><SlidersHorizontal size={15} /></summary>
          <div className="workspace-menu-content">
            <label className="studio-field">{t('cloud.paneRatio')}<input type="range" min=".45" max=".9" step=".01"
              value={pane.ratio ?? .72} onChange={(event) => adjustPane({ ratio: Number(event.target.value) })} /></label>
            <label className="studio-field">{t('workspace.priceScale')}<select value={scaleMode}
              onChange={(event) => setScaleMode(Number(event.target.value))}>
              <option value={PriceScaleMode.Normal}>{t('workspace.linearScale')}</option>
              <option value={PriceScaleMode.Logarithmic} disabled={data.some((bar) => bar.low <= 0)}>{t('workspace.logScale')}</option>
              <option value={PriceScaleMode.Percentage}>{t('workspace.percentScale')}</option>
            </select></label>
            {canAdjust && <label className="studio-field">{t('research.adjustment')}<select value={adjustment ?? ''}
              onChange={(event) => adjustPane({ adjustment: (event.target.value || undefined) as Adjustment | undefined })}>
              <option value="">{t('research.sourceDefault')}</option><option value="forward">{t('studio.adjustment.forward')}</option>
              <option value="unadjusted">{t('studio.adjustment.unadjusted')}</option>
            </select></label>}
          </div>
        </details>
        <button type="button" className="workspace-tool" title={t('workspace.promoteChart')}
          aria-label={t('workspace.promoteChart')} onClick={promote}><ArrowUpLeft size={15} /></button>
        {sharedChart !== undefined && <ActiveStudies preferences={preferences} catalog={engine.catalog}
          change={(id, value) => adjustPane({ indicators: changeIndicator(preferences, id, value) })}
          removeAll={() => adjustPane({ indicators: {} })} />}
      </header>
      <div className="workspace-canvas" ref={surface} onPointerDown={activate} hidden={sharedChart !== undefined}>
        {loading ? <div className="workspace-chart-placeholder">{t('workspace.loadingChart')}</div> :
          <KLineChart terminal preserveRangeOnAppend data={data} error={error} height={height} controls={chart}
             sharedChart={sharedChart} sharedSlot={id} onPaneActivate={activate} viewport={viewport}
             viewportStorage={desktopTab && !sharedChart ? {
               key: desktopViewportKey(desktopTab, id), basis: `${workspaceSymbolKey(symbol)}:${period}:${adjustment ?? ''}`,
             } : undefined}
            showMA={false} showBoll={false} showVolume={false} priceScaleMode={scaleMode}
             subIndicators={[]} priceColors={prices} mainPaneRatio={pane.ratio ?? .72} plotPayloads={engine.payloads}
             realtime={liveRequest} realtimeHost={sharedChart ? section : surface} liveSnapshot={liveSnapshot} onRealtimeStatus={realtime.update}
             collapseIndicatorPanes={collapsedIndicators}
            volumeProfile={profile.profile} sessionBreaks={series?.breaks} onVisibleBars={profile.profileMode === 'visible' ? profile.onVisible : undefined}
             crosshairSync={sync ? { controller: sync, id, timeframe } : undefined}
             tradingLines={autopilot?.lines(symbol)} onTradeMove={autopilot?.move} onTradePreview={autopilot?.onDrag}
              drawings={visibleDrawings} legend={<ActiveStudies preferences={preferences} catalog={engine.catalog}
                change={(id, value) => adjustPane({ indicators: changeIndicator(preferences, id, value) })}
                 removeAll={() => adjustPane({ indicators: {} })} />} />}
        {!loading && !error && <DraftControls symbol={symbol} />}
      </div>
      {picker && <SymbolPicker symbol={symbol} watchlist={watchlist} onSelect={setSymbol} onClose={() => setPicker(false)} />}
      {catalogOpen && <IndicatorCatalog engine={engine} preferences={preferences} close={closeCatalog} pane={id}
        openKnowledge={openKnowledge}
        onChange={(id, value) => adjustPane({ indicators: changeIndicator(preferences, id, value) })}
        script={{ symbol, timeframe, onSaved: onScriptSaved }} />}
    </section>
  )
}
