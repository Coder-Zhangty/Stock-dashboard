import { useEffect, useImperativeHandle, useMemo, useRef, type ReactNode, type RefObject } from 'react'
import { createChart, CandlestickSeries, CrosshairMode, HistogramSeries, LineSeries, LineStyle, PriceScaleMode, TickMarkType } from 'lightweight-charts'
import type { IChartApi, IRange, ISeriesApi, CandlestickData, LogicalRange, MouseEventParams, Time, UTCTimestamp } from 'lightweight-charts'
import type { KLineItem, CyqData } from '../types'
import { calculateCyq } from '../lib/cyqCalc'
import { useI18n } from '../i18n/I18nProvider'
import { CHART_COLORS, MA_DEFS, BOLL_COLORS, KDJ_COLORS, RSI_COLORS, readChartTheme } from '../lib/chartTheme'
import { ChartDrawingLayer, createDrawing, drawingPoints, isFreehandDrawing, isSingleDrawing, MAX_DRAWING_POINTS, snapPrice,
  validPosition, type Drawing, type DrawingPoint, type DrawingTool } from '../lib/chartDrawings'
import { chartBarAt, chartBarIndex, matchingBar, toChartTime, type ChartSync } from '../lib/chartSync'
import { DENSE_BAR_COUNT, DenseCandles, visibleBarCount } from '../lib/denseCandles'
import type { Timeframe } from '../features/dashboard/chartPeriods'
import { IndicatorLayers } from '../lib/indicators/plotLayers'
import type { IndicatorBar, IndicatorPayload } from '../types/indicator'
import { TerminalOverlay } from '../lib/terminalOverlays'
import type { PatternMatching, VolumeProfile } from '../types/microstructure'
import type { TradingLine } from '../types/trading'
import { liveBar, livePayloads, patchPlot } from '../lib/realtime/chartData'
import { plotValue } from '../lib/realtime/kernel'
import type { LiveBasis, LiveRequest } from '../lib/realtime/protocol'
import { useLiveWorker, type LiveStatus } from '../lib/realtime/useLiveWorker'
import { bindPriceAxisZoom } from '../lib/priceAxisZoom'
import { useAppearance } from '../contexts/AppearanceContext'
import { MARKET_DISPLAY_TIME_ZONE } from '../lib/marketTime'

declare module 'lightweight-charts' {
  interface HandleScrollOptions {
    /** Unlock autoscale on vertical plot drags (wired by the renderer patch). */
    priceDrag?: boolean
  }
}

export { toChartTime } from '../lib/chartSync'

interface Props {
  data: KLineItem[]
  height?: number
  chartHost?: (chart: IChartApi | null) => void
  sharedChart?: IChartApi | null
  sharedSlot?: number
  sharedCount?: number
  onPaneActivate?: () => void
  error?: string | null
  cyqData?: CyqData | null
  showMA: boolean
  showBoll: boolean
  showChip?: boolean
  subIndicators: SubIndicator[]
  drawings?: Drawing[]
  drawingTool?: DrawingTool | null
  drawingStart?: DrawingPoint | null
  drawingEnd?: DrawingPoint | null
  drawingAnchors?: readonly DrawingPoint[]
  drawingMeasurement?: Drawing
  drawingMagnet?: 'off' | 'weak' | 'strong'
  drawingCursor?: 'crosshair' | 'dot' | 'arrow' | 'eraser'
  onDrawingStroke?: (points: DrawingPoint[]) => void
  onDrawingRemove?: (drawing: Drawing) => void
  onDrawPoint?: (point: DrawingPoint) => void
  onDrawingChange?: (drawing: Drawing) => void
  controls?: RefObject<IChartApi | null>
  terminal?: boolean
  preserveRangeOnAppend?: boolean
  viewport?: RefObject<ChartViewport | null>
  viewportStorage?: { key: string; basis: string }
  priceColors?: { up: string; down: string }
  showVolume?: boolean
  chartStyle?: 'candles' | 'line'
  priceScaleMode?: PriceScaleMode
  legend?: ReactNode
  priceLevels?: { price: number; color: string; title: string; lineVisible?: boolean }[]
  crosshairSync?: { controller: ChartSync; id: number; timeframe: Timeframe }
  comparison?: { base: number; lines: { label: string; data: { time: UTCTimestamp; value: number }[] }[] }
  plotPayloads?: IndicatorPayload[]
  volumeProfile?: VolumeProfile | null
  sessionBreaks?: number[]
  profileRange?: [number, number] | null
  projection?: PatternMatching | null
  tradingLines?: TradingLine[]
  onTradeMove?: (id: string, price: number) => void
  onTradePreview?: (id?: string, price?: number) => void
  onVisibleBars?: (range: [number, number]) => void
  onProfilePick?: (timestamp: number) => void
  mainPaneRatio?: number
  realtime?: LiveRequest
  realtimeHost?: RefObject<HTMLElement | null>
  liveSnapshot?: RefObject<ReadLiveSnapshot | null>
  onRealtimeStatus?: (status: LiveStatus) => void
  collapseIndicatorPanes?: boolean
}

export type SubIndicator = 'macd' | 'kdj' | 'rsi'
export type ReadLiveSnapshot = () => (LiveBasis & { bars: IndicatorBar[]; payloads: IndicatorPayload[] }) | null
export type ChartViewport = { logical: LogicalRange; time: IRange<Time>; first: number; count: number }
function readViewport(key: string, basis: string): ChartViewport | null {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? 'null')
    const view = saved?.value
    if (saved?.basis !== basis || !view || ![view.logical?.from, view.logical?.to, view.time?.from, view.time?.to,
      view.first, view.count].every(Number.isFinite) || view.logical.to <= view.logical.from || view.time.to < view.time.from || view.count < 1) return null
    return view as ChartViewport
  } catch { return null }
}

const INDICATORS = {
  macd: { keys: ['dif', 'dea'], colors: [CHART_COLORS.gold, CHART_COLORS.purple] },
  kdj: { keys: ['kdj_k', 'kdj_d', 'kdj_j'], colors: KDJ_COLORS },
  rsi: { keys: ['rsi6', 'rsi12', 'rsi24'], colors: Object.values(RSI_COLORS) },
} as const
const EMPTY_DRAWINGS: Drawing[] = []
const EMPTY_PLOTS: IndicatorPayload[] = []
const VOLUME_FORMAT = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })
const marketFormatter = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat('en-GB', {
  timeZone: MARKET_DISPLAY_TIME_ZONE, hourCycle: 'h23', ...options,
})
const MARKET_DATE = marketFormatter({ dateStyle: 'medium' })
const MARKET_DATE_TIME = marketFormatter({ dateStyle: 'medium', timeStyle: 'short' })
const MARKET_TICKS = {
  [TickMarkType.Year]: marketFormatter({ year: 'numeric' }),
  [TickMarkType.Month]: marketFormatter({ month: 'short' }),
  [TickMarkType.DayOfMonth]: marketFormatter({ day: 'numeric' }),
  [TickMarkType.Time]: marketFormatter({ hour: '2-digit', minute: '2-digit' }),
  [TickMarkType.TimeWithSeconds]: marketFormatter({ timeStyle: 'medium' }),
}

function batchLiveUpdates(chart: IChartApi, apply: () => void) {
  const batched = chart as IChartApi & { batchLiveUpdates?: (update: () => void) => void }
  if (batched.batchLiveUpdates) batched.batchLiveUpdates(apply)
  else apply()
}

function updateChartValues(element: HTMLDivElement, bars: KLineItem[], index: number) {
  if (document.hidden) return
  const bar = bars[index]
  const previous = bars[index - 1]?.close ?? bar.open
  const move = bar.close - previous
  const pct = previous > 0 ? move * 100 / previous : 0
  const sign = move > 0 ? '+' : ''
  const direction = move > 0 ? 'up' : move < 0 ? 'down' : 'flat'
  element.innerHTML = [
    '<time></time>',
    ...Object.entries({ O: bar.open, H: bar.high, L: bar.low, C: bar.close })
      .map(([key, value]) => `<span>${key} <b data-direction="${direction}">${value.toFixed(2)}</b></span>`),
    `<b data-direction="${direction}">${sign}${move.toFixed(2)} (${sign}${pct.toFixed(2)}%)</b>`,
    `<span>V <b>${VOLUME_FORMAT.format(bar.volume)}</b></span>`,
  ].join(' ')
  if (element.firstChild) element.firstChild.textContent = bar.trade_date
  element.style.display = 'flex'
}

const mountedCharts = new WeakSet<IChartApi>()
const nativeSlots = new WeakMap<ReturnType<ISeriesApi<'Candlestick'>['getPane']>, number>()

export default function KLineChart({
  data: rawData, height = 500, error, cyqData, showMA, showBoll, showChip, subIndicators,
  drawings = EMPTY_DRAWINGS, drawingTool, drawingStart, drawingEnd, drawingAnchors, drawingMeasurement, drawingMagnet = 'weak',
  drawingCursor = 'crosshair', onDrawingStroke, onDrawingRemove, onDrawPoint, onDrawingChange, controls, terminal = false,
  preserveRangeOnAppend = false, viewport, viewportStorage,
  priceColors: palette, showVolume = true, chartStyle = 'candles', priceScaleMode = PriceScaleMode.Normal, legend, priceLevels,
  crosshairSync, comparison, plotPayloads = EMPTY_PLOTS,
  volumeProfile, profileRange, projection, tradingLines, onTradeMove, onTradePreview, onVisibleBars, onProfilePick, mainPaneRatio, sessionBreaks,
  chartHost, sharedChart, sharedSlot, sharedCount, onPaneActivate,
  realtime, realtimeHost, liveSnapshot, onRealtimeStatus, collapseIndicatorPanes = false,
}: Props) {
  const { t } = useI18n()
  const viewportKey = viewportStorage?.key
  const viewportBasis = viewportStorage?.basis
  const containerRef = useRef<HTMLDivElement>(null)
  const tooltipRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const drawingLayer = useRef<ChartDrawingLayer | null>(null)
  const indicatorLayers = useRef<IndicatorLayers | null>(null)
  const advancedLayer = useRef<TerminalOverlay | null>(null)
  const drawingChange = useRef(onDrawingChange)
  drawingChange.current = onDrawingChange
  const drawingRemove = useRef(onDrawingRemove)
  drawingRemove.current = onDrawingRemove
  const drawInput = useRef({ drawingAnchors, drawingStart, drawingEnd, onDrawPoint, onDrawingStroke })
  drawInput.current = { drawingAnchors, drawingStart, drawingEnd, onDrawPoint, onDrawingStroke }
  const canDraw = !!onDrawPoint
  const canDrawFreehand = !!onDrawingStroke
  const canEditDrawings = !!onDrawingChange
  const activatePane = useRef(onPaneActivate)
  activatePane.current = onPaneActivate
  const shared = sharedChart !== undefined
  const data = useMemo(() => {
    let previous = -Infinity
    let sorted = true
    for (const bar of rawData) {
      const time = toChartTime(bar)
      if (!Number.isFinite(time) || time <= previous) { sorted = false; break }
      previous = time
    }
    if (sorted) return rawData
    const bars = new Map<number, KLineItem>()
    for (const bar of rawData) {
      const time = toChartTime(bar)
      if (Number.isFinite(time)) bars.set(time, bar)
    }
    return [...bars.entries()].sort(([a], [b]) => a - b).map(([, bar]) => bar)
  }, [rawData])
  const hasData = !error && data.length > 0
  const availableTimes = useMemo(() => new Set(data.map((bar) => bar.timestamp ?? Math.round(toChartTime(bar) * 1000))), [data])

  const seriesRef = useRef<{
    candle: ISeriesApi<'Candlestick'> | null
    closeLine: ISeriesApi<'Line'> | null
    volume: ISeriesApi<'Histogram'> | null
    ma: ISeriesApi<'Line'>[]
    boll: ISeriesApi<'Line'>[]
    indicators: Partial<Record<SubIndicator, { lines: ISeriesApi<'Line'>[]; histogram?: ISeriesApi<'Histogram'> }>>
  }>({
    candle: null, closeLine: null, volume: null, ma: [], boll: [],
    indicators: {},
  })

  const chipCanvasRef = useRef<HTMLCanvasElement>(null)
  const drawChipRef = useRef<() => void>(() => {})
  const { prices } = useAppearance()
  const priceColors = palette ?? prices
  const dataRef = useRef<KLineItem[]>([])
  const restoreViewport = useRef<ChartViewport | null>(null)
  const live = useRef<{ request: LiveRequest; chart: IChartApi; epoch: string; basis: LiveBasis;
    times: Set<number>; payloads: Map<string, IndicatorPayload> } | null>(null)
  const dataColors = useRef<typeof priceColors | undefined>(undefined)
  useImperativeHandle(liveSnapshot, () => () => {
    const current = live.current
    if (!current || current.request !== realtime || current.chart !== chartRef.current) return null
    const bars = dataRef.current.slice(-500).flatMap((bar) => bar.timestamp === undefined ? [] : [{ ...bar, timestamp: bar.timestamp }])
    return { ...current.basis, bars, payloads: [...current.payloads.values()] }
  }, [realtime])
  const crosshairDateRef = useRef<string | null>(null)
  const syncController = crosshairSync?.controller
  const syncId = crosshairSync?.id
  const timeframe = crosshairSync?.timeframe
  const movingCrosshair = useRef(false)

  const hasCyq = !!(cyqData && cyqData.chips && cyqData.chips.length > 0) || data.length >= 20
  const activeIndicators = subIndicators.filter((key) => data.some((bar) => bar[INDICATORS[key].keys[0]] != null)).join(',')

  const tradeDrag = useRef({ tradingLines, onTradeMove, onTradePreview })
  tradeDrag.current = { tradingLines, onTradeMove, onTradePreview }
  const tradeDraggable = !!onTradeMove && !!tradingLines?.some((line) => line.draggable)
  useEffect(() => {
    const container = containerRef.current
    if (!hasData || (shared ? !sharedChart || !mountedCharts.has(sharedChart) : !container)) return
    restoreViewport.current = viewport?.current ?? (viewportKey && viewportBasis ? readViewport(viewportKey, viewportBasis) : null)

    const { line: lineColor, average: averageColor, ...appearance } = readChartTheme(container ?? document.documentElement)
    const chart = sharedChart ?? createChart(container!, {
      ...appearance,
      layout: {
        ...appearance.layout,
        fontFamily: getComputedStyle(container!).fontFamily,
        fontSize: 12,
        panes: { ...appearance.layout.panes, enableResize: true },
      },
      crosshair: { mode: 0, vertLine: { color: '#676767' }, horzLine: { color: '#676767' } },
      ...(terminal && { localization: { timeFormatter: (time: Time) => {
        if (typeof time === 'string') return time
        if (typeof time !== 'number') return `${time.year}-${time.month}-${time.day}`
        return ((dataRef.current[0]?.trade_date.length ?? 0) > 10 ? MARKET_DATE_TIME : MARKET_DATE).format(time * 1000)
      } } }),
      timeScale: {
        ...appearance.timeScale,
        ...(terminal && { tickMarkFormatter: (time: Time, kind: TickMarkType) =>
          typeof time === 'number' ? MARKET_TICKS[kind].format(time * 1000) : null }),
        timeVisible: !terminal,
        rightOffset: terminal ? 5 : 0,
        enableConflation: terminal && !realtime,
        minBarSpacing: terminal ? .002 : .5,
        conflationThresholdFactor: 2,
      },
      rightPriceScale: { ...appearance.rightPriceScale, autoScale: true, minimumWidth: terminal ? 58 : 76 },
      handleScroll: { mouseWheel: true, pressedMouseMove: true },
      handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true },
    })
    if (!shared) {
      mountedCharts.add(chart)
      chartHost?.(chart)
    }
    const pane = shared ? chart.addPane(true) : chart.panes()[0]
    if (shared && sharedSlot != null) {
      nativeSlots.set(pane, sharedSlot)
      const ahead = chart.panes().filter((item) => (nativeSlots.get(item) ?? Infinity) < sharedSlot).length
      for (let index = pane.paneIndex(); index > 1 + ahead; index--) chart.swapPanes(index, index - 1)
    }
    const place = pane.paneIndex()

    const candle = chart.addSeries(CandlestickSeries, {
      upColor: CHART_COLORS.up, downColor: CHART_COLORS.down,
      borderUpColor: CHART_COLORS.up, borderDownColor: CHART_COLORS.down,
      wickUpColor: CHART_COLORS.up, wickDownColor: CHART_COLORS.down,
    }, place)

    const vol = chart.addSeries(HistogramSeries, {
      title: 'Vol',
      priceScaleId: terminal ? 'volume-overlay' : 'right',
      priceLineVisible: !terminal,
      lastValueVisible: !terminal,
      priceFormat: { type: 'volume' },
    }, terminal ? place : 1)
    if (terminal) vol.setSeriesOrder(0)

    const line = { lineWidth: 1 as const, lastValueVisible: false, priceLineVisible: false }
    const closeLine = terminal ? chart.addSeries(LineSeries, {
      visible: false, color: lineColor, lineWidth: 2, priceLineColor: lineColor,
    }, place) : null
    const maLines = MA_DEFS.map((m) =>
      chart.addSeries(LineSeries, { ...line, color: m.color }, place)
    )

    const bollUp = chart.addSeries(LineSeries, { ...line, color: BOLL_COLORS.up }, place)
    const bollMid = chart.addSeries(LineSeries, { ...line, color: averageColor, lineStyle: 2 }, place)
    const bollLow = chart.addSeries(LineSeries, { ...line, color: BOLL_COLORS.low }, place)

    seriesRef.current = {
      candle, closeLine, volume: vol, ma: maLines,
      boll: [bollUp, bollMid, bollLow],
      indicators: {},
    }
    chartRef.current = chart
    indicatorLayers.current = new IndicatorLayers(chart)
    if (controls) controls.current = chart

    pane.setStretchFactor(shared ? 1 : 4)
    if (!terminal) chart.panes()[1]?.setStretchFactor(1)
    vol.priceScale().applyOptions({ scaleMargins: { top: terminal ? 0.78 : 0.1, bottom: 0 } })
    const element = chart.chartElement()
    const activate = (event: PointerEvent) => {
      if (event.target instanceof Node && pane.getHTMLElement()?.contains(event.target)) activatePane.current?.()
    }
    element.addEventListener('pointerdown', activate, true)
    function updateTheme() {
      const { line, average, ...appearance } = readChartTheme(container ?? chart.chartElement())
      if (!shared) chart.applyOptions(appearance)
      closeLine?.applyOptions({ color: line, priceLineColor: line })
      bollMid.applyOptions({ color: average })
      drawChipRef.current()
    }
    const observeTheme = new MutationObserver(updateTheme)
    observeTheme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    if (shared) {
      return () => {
        observeTheme.disconnect()
        element.removeEventListener('pointerdown', activate, true)
        if (mountedCharts.has(chart)) {
          indicatorLayers.current?.clear(candle)
          for (const series of pane.getSeries()) chart.removeSeries(series)
          chart.removePane(pane.paneIndex())
        }
        chartRef.current = null
        dataRef.current = []
        if (controls?.current === chart) controls.current = null
        drawingLayer.current = null
        advancedLayer.current = null
        indicatorLayers.current = null
      }
    }
    // Crosshair: free movement (mode 0) + nearest-candle exact values
    chart.subscribeCrosshairMove((param) => {
      try {
        if (movingCrosshair.current) return
        const el = tooltipRef.current
        if (!el) return
        if (!param.point || !param.time) {
          if (crosshairDateRef.current !== null) {
            crosshairDateRef.current = null
            requestAnimationFrame(() => drawChipRef.current())
          }
          if (terminal && dataRef.current.length) {
            updateChartValues(el, dataRef.current, dataRef.current.length - 1)
          } else el.style.display = 'none'
          return
        }

        // Convert crosshair time to ms for comparison
        let crossMs: number
        if (typeof param.time === 'number') {
          crossMs = param.time * 1000
        } else if (typeof param.time === 'string') {
          crossMs = new Date(param.time).getTime()
        } else {
          crossMs = 0
        }
        if (!crossMs) { el.style.display = 'none'; return }

        // Find nearest actual data point (with index for prev_close)
        const items = dataRef.current
        if (!items.length) return
        const time = crossMs / 1000
        let nearestIdx = Math.min(chartBarIndex(items, time), items.length - 1)
        if (nearestIdx && time - toChartTime(items[nearestIdx - 1]) <= toChartTime(items[nearestIdx]) - time) nearestIdx--
        const nearest = items[nearestIdx]

        // Trigger chip peak redraw for this bar's date
        if (nearest.trade_date !== crosshairDateRef.current) {
          crosshairDateRef.current = nearest.trade_date
          requestAnimationFrame(() => drawChipRef.current())
        }

        updateChartValues(el, items, nearestIdx)
      } catch {
        // silently ignore
      }
    })

    chart.applyOptions({ width: container!.clientWidth })
    const unbindPriceAxis = terminal ? bindPriceAxisZoom(chart, container!) : undefined
    const ro = new ResizeObserver(() => {
      chart.applyOptions({ width: container!.clientWidth })
      requestAnimationFrame(() => drawChipRef.current())
    })
    ro.observe(container!)

    const scale = chart.timeScale()
    let viewportTimer: ReturnType<typeof setTimeout> | undefined
    let savedViewport = ''
    function writeViewport() {
      if (!viewportKey || !viewportBasis || !viewport?.current) return
      const value = JSON.stringify({ basis: viewportBasis, value: viewport.current })
      if (value === savedViewport) return
      savedViewport = value
      try { localStorage.setItem(viewportKey, value) } catch { /* Window-local viewport still works. */ }
    }
    scale.subscribeVisibleLogicalRangeChange((logical) => {
      if (viewport && logical && dataRef.current.length && container?.clientWidth) {
        const time = scale.getVisibleRange()
        if (time) {
          viewport.current = { logical, time, first: toChartTime(dataRef.current[0]), count: dataRef.current.length }
          if (viewportKey && !viewportTimer) viewportTimer = setTimeout(() => {
            viewportTimer = undefined
            writeViewport()
          }, 150)
        }
      }
      requestAnimationFrame(() => drawChipRef.current())
    })

    return () => {
      ro.disconnect()
      unbindPriceAxis?.()
      observeTheme?.disconnect()
      clearTimeout(viewportTimer)
      writeViewport()
      element.removeEventListener('pointerdown', activate, true)
      const canvases = Array.from(element.querySelectorAll('canvas'))
      mountedCharts.delete(chart)
      chartHost?.(null)
      chartRef.current = null
      dataRef.current = []
      if (controls?.current === chart) controls.current = null
      drawingLayer.current = null
      advancedLayer.current = null
      indicatorLayers.current = null
      crosshairDateRef.current = null
      chart.remove()
      // Release canvas backing stores even if React or the browser keeps a detached element until the next GC.
      for (const canvas of canvases) { canvas.width = 0; canvas.height = 0 }
      element.replaceChildren()
    }
  }, [hasData, terminal, controls, shared, sharedChart, sharedSlot, chartHost, viewport, viewportKey, viewportBasis])

  useEffect(() => {
    const chart = chartRef.current
    const { candle, closeLine } = seriesRef.current
    const series = chartStyle === 'line' ? closeLine : candle
    if (!chart || !series || !syncController || syncId == null || !timeframe) return
    function broadcast(param: MouseEventParams<Time>) {
      if (!movingCrosshair.current && syncId != null && timeframe) {
        syncController?.publish(syncId, typeof param.time === 'number' && param.point ? { time: param.time, timeframe } : null)
      }
    }
    chart.subscribeCrosshairMove(broadcast)
    const unsubscribe = syncController.subscribe(syncId, (cursor) => {
      if (chartRef.current !== chart) return
      const items = dataRef.current
      const index = cursor ? matchingBar(items, cursor, timeframe) : -1
      const target = items[index]
      movingCrosshair.current = true
      try {
        const el = tooltipRef.current
        if (target) {
          chart.setCrosshairPosition(target.close, toChartTime(target), series)
          if (el) updateChartValues(el, items, index)
        } else {
          chart.clearCrosshairPosition()
          if (el && items.length) updateChartValues(el, items, items.length - 1)
        }
      } finally {
        movingCrosshair.current = false
      }
    })
    return () => {
      if (chartRef.current === chart) chart.unsubscribeCrosshairMove(broadcast)
      unsubscribe()
    }
  }, [syncController, syncId, timeframe, hasData, terminal, chartStyle, controls, sharedChart])

  useEffect(() => {
    const chart = chartRef.current
    const { candle, closeLine } = seriesRef.current
    if (!chart || !candle) return
    const priceFormat = comparison ? {
      type: 'custom' as const, minMove: comparison.base / 10_000,
      formatter: (price: number) => `${((price / comparison.base - 1) * 100).toFixed(2)}%`,
    } : { type: 'price' as const, precision: 2, minMove: 0.01 }
    candle.applyOptions({ priceFormat })
    closeLine?.applyOptions({ priceFormat })
    if (!comparison) return
    const colors = ['#93a9fb', '#efb56f', '#c0a3ec']
    const series = comparison.lines.map((line, index) => {
      const overlay = chart.addSeries(LineSeries, {
        color: colors[index], lineWidth: 2, title: line.label, priceFormat, priceLineVisible: false, lastValueVisible: false,
      })
      overlay.setData(line.data)
      return overlay
    })
    return () => {
      if (chartRef.current === chart) series.forEach((overlay) => chart.removeSeries(overlay))
    }
  }, [comparison, hasData, terminal, controls, sharedChart])

  useEffect(() => {
    const chart = chartRef.current
    const { candle, closeLine } = seriesRef.current
    if (!chart || !candle) return
    const onLine = chartStyle === 'line' && closeLine !== null
    candle.applyOptions({ visible: !onLine })
    closeLine?.applyOptions({ visible: onLine })
    const activeSeries = onLine ? closeLine : candle
    const layer = new ChartDrawingLayer(chart, activeSeries, () => dataRef.current)
    activeSeries.attachPrimitive(layer)
    drawingLayer.current = layer
    const advanced = new TerminalOverlay(chart, activeSeries)
    activeSeries.attachPrimitive(advanced)
    advancedLayer.current = advanced
    return () => {
      if (chartRef.current === chart) {
        activeSeries.detachPrimitive(layer)
        activeSeries.detachPrimitive(advanced)
      }
    }
  }, [hasData, terminal, controls, chartStyle, sharedChart])

  useEffect(() => {
    const latest = data.at(-1)
    advancedLayer.current?.setLayer({ profile: volumeProfile, fixed: profileRange, cone: projection,
      latest: latest ? toChartTime(latest) : undefined, breaks: sessionBreaks })
    advancedLayer.current?.setLines(tradingLines ?? [])
  }, [volumeProfile, profileRange, projection, tradingLines, hasData, chartStyle, data, sharedChart, sessionBreaks])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart || !onVisibleBars || !data.length) return
    const scale = chart.timeScale()
    const publish = () => {
      const range = scale.getVisibleRange()
      if (range && typeof range.from === 'number' && typeof range.to === 'number') {
        onVisibleBars([range.from * 1000, range.to * 1000])
      }
    }
    scale.subscribeVisibleTimeRangeChange(publish)
    publish()
    return () => { if (mountedCharts.has(chart)) scale.unsubscribeVisibleTimeRangeChange(publish) }
  }, [onVisibleBars, hasData, data, sharedChart])

  useEffect(() => {
    const chart = chartRef.current
    const pane = chart?.panes()[0]?.getHTMLElement()
    if (!chart || !pane || !onProfilePick) return
    let start: PointerEvent | undefined
    const down = (event: PointerEvent) => {
      start = event.isPrimary && event.button === 0 ? event : undefined
    }
    const pick = (event: PointerEvent) => {
      if (!start || event.pointerId !== start.pointerId) return
      const distance = Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY)
      start = undefined
      if (distance > 8) return
      const bounds = pane.getBoundingClientRect()
      const x = event.clientX - bounds.left - chart.priceScale('left').width()
      if (x < 0 || x >= chart.paneSize(0).width) return
      const time = chart.timeScale().coordinateToTime(x)
      if (typeof time === 'number' && chartBarAt(dataRef.current, time)) onProfilePick(time * 1000)
    }
    pane.addEventListener('pointerdown', down, true)
    pane.addEventListener('pointerup', pick, true)
    return () => { pane.removeEventListener('pointerdown', down, true); pane.removeEventListener('pointerup', pick, true) }
  }, [onProfilePick, hasData, chartStyle])

  useEffect(() => {
    const chart = chartRef.current
    const series = chartStyle === 'line' ? seriesRef.current.closeLine : seriesRef.current.candle
    const pane = chart?.panes()[0]?.getHTMLElement()
    const layer = advancedLayer.current
    if (!chart || !series || !pane || !layer || !tradeDraggable || drawingTool) return
    let drag: { id: number; initial: TradingLine; next: number } | undefined
    const point = (event: PointerEvent) => {
      const bounds = pane.getBoundingClientRect()
      return { x: event.clientX - bounds.left - chart.priceScale('left').width(), y: event.clientY - bounds.top }
    }
    const begin = (event: PointerEvent) => {
      if (event.button !== 0 || !event.isPrimary) return
      const { x, y } = point(event)
      const dimension = chart.paneSize(0)
      if (x < dimension.width - 145 || x >= dimension.width || y < 0 || y >= dimension.height) return
      const candidate = tradeDrag.current.tradingLines?.filter((line) => line.draggable).map((line) => ({
        line, distance: Math.abs((series.priceToCoordinate(line.price) ?? -1e9) - y),
      })).sort((a, b) => a.distance - b.distance)[0]
      if (!candidate || candidate.distance > 8) return
      event.preventDefault()
      event.stopImmediatePropagation()
      drag = { id: event.pointerId, initial: candidate.line, next: candidate.line.price }
      pane.setPointerCapture(event.pointerId)
      layer.setDrag(candidate.line)
    }
    const move = (event: PointerEvent) => {
      if (!drag || event.pointerId !== drag.id) return
      event.stopImmediatePropagation()
      const value = series.coordinateToPrice(point(event).y)
      if (value == null || value <= 0) return
      drag.next = Number(value.toFixed(drag.initial.price < 1 ? 6 : 2))
      layer.setDrag({ ...drag.initial, price: drag.next })
      if (drag.initial.staged) tradeDrag.current.onTradePreview?.(drag.initial.id, drag.next)
    }
    const finish = (event: PointerEvent) => {
      if (!drag || event.pointerId !== drag.id) return
      event.stopImmediatePropagation()
      const { initial, next } = drag
      drag = undefined
      layer.setDrag()
      if (initial.staged) tradeDrag.current.onTradePreview?.()
      if (pane.hasPointerCapture(event.pointerId)) pane.releasePointerCapture(event.pointerId)
      if (event.type === 'pointerup' && next > 0 && next !== initial.price) tradeDrag.current.onTradeMove?.(initial.id, next)
    }
    pane.addEventListener('pointerdown', begin, true)
    pane.addEventListener('pointermove', move, true)
    pane.addEventListener('pointerup', finish, true)
    pane.addEventListener('pointercancel', finish, true)
    return () => {
      if (drag && pane.hasPointerCapture(drag.id)) pane.releasePointerCapture(drag.id)
      layer.setDrag()
      pane.removeEventListener('pointerdown', begin, true)
      pane.removeEventListener('pointermove', move, true)
      pane.removeEventListener('pointerup', finish, true)
      pane.removeEventListener('pointercancel', finish, true)
    }
  }, [tradeDraggable, hasData, chartStyle, drawingTool])

  useEffect(() => {
    const chart = chartRef.current
    const { candle, closeLine } = seriesRef.current
    const series = chartStyle === 'line' ? closeLine : candle
    if (!chart || !series || !priceLevels?.length) return
    const lines = priceLevels.map((level) => series.createPriceLine({
      ...level, lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: true,
    }))
    return () => {
      if (chartRef.current === chart) lines.forEach((line) => series.removePriceLine(line))
    }
  }, [priceLevels, hasData, terminal, controls, chartStyle])

  useEffect(() => {
    seriesRef.current.candle?.priceScale().applyOptions({ mode: priceScaleMode, autoScale: true })
  }, [priceScaleMode, hasData, sharedChart])

  useEffect(() => {
    if (terminal && !shared) chartRef.current?.applyOptions({
      handleScroll: { priceDrag: !drawingTool && drawingCursor !== 'eraser' && !onProfilePick },
    })
  }, [terminal, shared, hasData, drawingTool, drawingCursor, onProfilePick, controls, chartHost, viewportKey, viewportBasis])

  useEffect(() => {
    seriesRef.current.volume?.applyOptions({ visible: showVolume })
  }, [showVolume, hasData, sharedChart])

  useEffect(() => {
    if (!shared) chartRef.current?.applyOptions({ height })
    requestAnimationFrame(() => drawChipRef.current())
  }, [height, hasData, shared])

  useEffect(() => {
    drawingLayer.current?.setDrawings(drawings)
  }, [drawings, hasData, chartStyle, terminal, sharedChart])

  useEffect(() => {
    drawingLayer.current?.setMeasurement(drawingMeasurement)
  }, [drawingMeasurement, hasData, chartStyle, terminal, sharedChart])

  useEffect(() => {
    chartRef.current?.applyOptions({ crosshair: { mode: drawingCursor === 'arrow' || drawingCursor === 'eraser'
      ? CrosshairMode.Hidden : CrosshairMode.Normal,
    vertLine: { style: drawingCursor === 'dot' ? LineStyle.Dotted : LineStyle.LargeDashed },
    horzLine: { style: drawingCursor === 'dot' ? LineStyle.Dotted : LineStyle.LargeDashed } } })
  }, [drawingCursor, hasData, sharedChart])

  useEffect(() => {
    const chart = chartRef.current
    const series = chartStyle === 'line' ? seriesRef.current.closeLine : seriesRef.current.candle
    const pane = chart?.panes()[0]?.getHTMLElement()
    const layer = drawingLayer.current
    if (!chart || !series || !pane || !layer || !canEditDrawings || drawingTool || onProfilePick || !drawings.length) return
    let selected: Drawing | undefined
    let drag: { id: number; index: number; initial: Drawing; next: Drawing } | undefined
    const point = (event: PointerEvent) => {
      const bounds = pane.getBoundingClientRect()
      return { x: event.clientX - bounds.left - chart.priceScale('left').width(), y: event.clientY - bounds.top }
    }
    const begin = (event: PointerEvent) => {
      if (!event.isPrimary || event.button !== 0) return
      const cursor = point(event)
      if (cursor.x < 0 || cursor.x > chart.paneSize(0).width) return
      const size = chart.paneSize(0)
      const hit = layer.hit(cursor, size.width, size.height, selected)
      selected = hit?.drawing
      layer.setInteraction(undefined, selected)
      if (hit && drawingCursor === 'eraser') {
        event.stopImmediatePropagation()
        event.preventDefault()
        drawingRemove.current?.(hit.drawing)
        return
      }
      if (!hit || hit.handle == null) return
      event.stopImmediatePropagation()
      event.preventDefault()
      drag = { id: event.pointerId, index: hit.handle, initial: hit.drawing, next: hit.drawing }
      pane.setPointerCapture(event.pointerId)
    }
    const move = (event: PointerEvent) => {
      const cursor = point(event)
      if (!drag) {
        const size = chart.paneSize(0)
        const hover = layer.hit(cursor, size.width, size.height, selected)
        pane.style.cursor = hover?.handle != null ? 'grab' : hover ? 'pointer' : ''
        layer.setInteraction(hover?.drawing, selected)
        return
      }
      if (event.pointerId !== drag.id) return
      event.stopImmediatePropagation()
      const scale = chart.timeScale()
      const time = scale.coordinateToTime(cursor.x)
      const raw = series.coordinateToPrice(cursor.y)
      if (typeof time !== 'number' || raw == null) return
      const bar = chartBarAt(dataRef.current, time)
      const price = bar ? snapPrice(raw, cursor, scale.timeToCoordinate(time), [bar.open, bar.high, bar.low, bar.close],
        (value) => series.priceToCoordinate(value), drawingMagnet) : raw
      const anchor = { time: time as UTCTimestamp, price }
      const anchors = drawingPoints(drag.initial)
      anchors[drag.index] = anchor
      const geometry = createDrawing(drag.initial.kind, anchors)
      if (!geometry) return
      drag.next = { ...drag.initial, ...geometry }
      layer.setInteraction(undefined, selected, drag.next)
    }
    const finish = (event: PointerEvent) => {
      if (!drag || event.pointerId !== drag.id) return
      const { initial, next } = drag
      drag = undefined
      if (pane.hasPointerCapture(event.pointerId)) pane.releasePointerCapture(event.pointerId)
      layer.setInteraction(undefined, selected)
      if (event.type !== 'pointerup' || initial === next) return
      if ('end' in next && next.third && !validPosition(next.kind, next.start.price, next.end.price, next.third.price)) return
      drawingChange.current?.(next)
    }
    const leave = () => { if (!drag) { pane.style.cursor = ''; layer.setInteraction(undefined, selected) } }
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { selected = undefined; layer.setInteraction(); return }
      if (event.key !== 'Delete' || !selected || !drawingRemove.current ||
          event.target instanceof HTMLElement && event.target.closest('input, textarea, select, [contenteditable], dialog')) return
      event.preventDefault()
      drawingRemove.current(selected)
      selected = undefined
      layer.setInteraction()
    }
    window.addEventListener('keydown', keyboard)
    pane.addEventListener('pointerdown', begin, true)
    pane.addEventListener('pointermove', move, true)
    pane.addEventListener('pointerup', finish, true)
    pane.addEventListener('pointercancel', finish, true)
    pane.addEventListener('pointerleave', leave)
    return () => {
      if (drag && pane.hasPointerCapture(drag.id)) pane.releasePointerCapture(drag.id)
      pane.style.cursor = ''
      layer.setInteraction()
      pane.removeEventListener('pointerdown', begin, true)
      pane.removeEventListener('pointermove', move, true)
      pane.removeEventListener('pointerup', finish, true)
      pane.removeEventListener('pointercancel', finish, true)
      pane.removeEventListener('pointerleave', leave)
      window.removeEventListener('keydown', keyboard)
    }
  }, [hasData, chartStyle, sharedChart, drawingTool, canEditDrawings, onProfilePick, drawings, drawingMagnet, drawingCursor])

  useEffect(() => {
    const chart = chartRef.current
    const priceSeries = chartStyle === 'line' ? seriesRef.current.closeLine : seriesRef.current.candle
    const layer = drawingLayer.current
    const pane = chart?.panes()[0]?.getHTMLElement()
    if (!chart || !priceSeries || !layer || !pane || !drawingTool || !canDraw) return
    const getPoint = (event: MouseEvent): DrawingPoint | null => {
      const bounds = pane.getBoundingClientRect()
      const x = event.clientX - bounds.left - chart.priceScale('left').width()
      const y = event.clientY - bounds.top
      const size = chart.paneSize(0)
      if (x < 0 || x >= size.width || y < 0 || y >= size.height) return null
      const time = chart.timeScale().coordinateToTime(x)
      const price = priceSeries.coordinateToPrice(y)
      if (typeof time !== 'number' || price == null) return null
      const bar = chartBarAt(dataRef.current, time)
      return { time, price: bar ? snapPrice(price, { x, y }, chart.timeScale().timeToCoordinate(time),
        [bar.open, bar.high, bar.low, bar.close], (value) => priceSeries.priceToCoordinate(value),
        isFreehandDrawing(drawingTool) ? 'off' : drawingMagnet) : price }
    }
    const freehand = isFreehandDrawing(drawingTool) && canDrawFreehand
    let ink: { id: number; points: DrawingPoint[]; x: number; y: number } | undefined
    let down: { x: number; y: number } | null = null
    const pointerDown = (event: PointerEvent) => {
      down = event.isPrimary && event.button === 0 ? { x: event.clientX, y: event.clientY } : null
      if (down && freehand) {
        const point = getPoint(event)
        if (!point) return
        event.preventDefault()
        event.stopImmediatePropagation()
        pane.setPointerCapture(event.pointerId)
        ink = { id: event.pointerId, points: [point], x: event.clientX, y: event.clientY }
      }
    }
    const click = (event: MouseEvent) => {
      if (freehand || !down || Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) return
      const point = getPoint(event)
      if (point) drawInput.current.onDrawPoint?.(point)
    }
    const move = (event: PointerEvent) => {
      const point = getPoint(event)
      if (freehand) {
        if (!ink || !point || Math.hypot(ink.x - event.clientX, ink.y - event.clientY) < 4) return
        if (ink.points.length >= MAX_DRAWING_POINTS) ink.points = ink.points.filter((_, index) => index % 2 === 0)
        ink.points.push(point)
        ink.x = event.clientX
        ink.y = event.clientY
        layer.setPreview(createDrawing(drawingTool, ink.points) ?? null)
        return
      }
      if (!point) layer.setPreview(null)
      else if (isSingleDrawing(drawingTool)) layer.setPreview(createDrawing(drawingTool, [point]) ?? null)
      else {
        const { drawingAnchors, drawingStart, drawingEnd } = drawInput.current
        const points = drawingAnchors ?? (drawingStart ? drawingEnd ? [drawingStart, drawingEnd] : [drawingStart] : [])
        layer.setPreview(points.length ? createDrawing(drawingTool, [...points, point]) ?? null : null)
      }
    }
    const finish = (event: PointerEvent) => {
      if (!ink || event.pointerId !== ink.id) return
      const points = ink.points
      ink = undefined
      if (pane.hasPointerCapture(event.pointerId)) pane.releasePointerCapture(event.pointerId)
      layer.setPreview(null)
      if (event.type === 'pointerup' && points.length >= 2) drawInput.current.onDrawingStroke?.(points)
    }
    const leave = () => layer.setPreview(null)
    // Native clicks preserve two rapid anchors that the chart's double-click handling coalesces.
    pane.addEventListener('pointerdown', pointerDown, freehand)
    pane.addEventListener('click', click)
    pane.addEventListener('pointermove', move)
    pane.addEventListener('pointerleave', leave)
    pane.addEventListener('pointerup', finish, freehand)
    pane.addEventListener('pointercancel', finish, freehand)
    return () => {
      if (ink && pane.hasPointerCapture(ink.id)) pane.releasePointerCapture(ink.id)
      pane.removeEventListener('pointerdown', pointerDown, freehand)
      pane.removeEventListener('click', click)
      pane.removeEventListener('pointermove', move)
      pane.removeEventListener('pointerleave', leave)
      pane.removeEventListener('pointerup', finish, freehand)
      pane.removeEventListener('pointercancel', finish, freehand)
      if (chartRef.current === chart) layer.setPreview(null)
    }
  }, [drawingTool, drawingMagnet, canDrawFreehand, canDraw, hasData, chartStyle, sharedChart])

  // ── Chip peak drawing ──
  useEffect(() => {
    drawChipRef.current = () => {
      try {
        const chart = chartRef.current
        const canvas = chipCanvasRef.current
        const container = containerRef.current
        if (!chart || !canvas || !container || !showChip) return

        const mainH = chart.paneSize(0).height
        if (mainH <= 0) return

        const dpr = window.devicePixelRatio || 1
        const w = 100
        const cw = Math.round(w * dpr)
        const ch = Math.round(mainH * dpr)
        if (cw <= 0 || ch <= 0) return

        // Determine target index for CYQ calculation
        const klines = dataRef.current
        let targetIndex = klines.length - 1
        const crossDate = crosshairDateRef.current
        if (crossDate) {
          const found = klines.findIndex((k) => k.trade_date === crossDate)
          if (found >= 0) targetIndex = found
        }

        // Calculate CYQ for the target bar
        const computedCyq = calculateCyq(klines, targetIndex)
        const displayCyq = computedCyq || cyqData
        if (!displayCyq || !displayCyq.chips || displayCyq.chips.length === 0) return

        canvas.width = cw
        canvas.height = ch
        canvas.style.width = `${w}px`
        canvas.style.height = `${mainH}px`
        canvas.style.right = `${chart.priceScale('right').width()}px`

        const ctx = canvas.getContext('2d')
        if (!ctx) return
        const { layout, average } = readChartTheme(container)
        ctx.scale(dpr, dpr)
        ctx.clearRect(0, 0, w, mainH)

        const candleSeries = seriesRef.current.candle
        if (!candleSeries) return

        const chips = displayCyq.chips
        const prices = displayCyq.prices
        const latest = displayCyq.latest_price
        const avgCost = displayCyq.avg_cost

        let maxChip = 1
        for (let i = 0; i < chips.length; i++) {
          if (chips[i] > maxChip) maxChip = chips[i]
        }

        // Draw chip bars
        const BAR_H = Math.max(1, mainH / 150)
        for (let i = 0; i < prices.length; i++) {
          const price = prices[i]
          const y = candleSeries.priceToCoordinate(price)
          if (y === null || y < 0 || y > mainH) continue

          const chipVal = chips[i]
          const barW = (chipVal / maxChip) * 88
          if (barW < 0.5) continue

          const isProfit = price < latest
          ctx.fillStyle = `${isProfit ? priceColors.up : priceColors.down}8c`
          ctx.fillRect(0, y - BAR_H / 2, barW, Math.max(BAR_H, 1))
        }

        // Current price line
        const priceY = candleSeries.priceToCoordinate(latest)
        if (priceY !== null && priceY >= 0 && priceY <= mainH) {
          ctx.strokeStyle = layout.textColor
          ctx.lineWidth = 1
          ctx.setLineDash([4, 3])
          ctx.beginPath()
          ctx.moveTo(0, priceY)
          ctx.lineTo(w, priceY)
          ctx.stroke()
          ctx.setLineDash([])

          ctx.fillStyle = layout.textColor
          ctx.font = 'bold 10px monospace'
          ctx.textAlign = 'left'
          ctx.fillText(latest.toFixed(2), 4, priceY - 3)
        }

        // Average cost line
        if (avgCost > 0) {
          const avgY = candleSeries.priceToCoordinate(avgCost)
          if (avgY !== null && avgY >= 0 && avgY <= mainH) {
            ctx.strokeStyle = average
            ctx.lineWidth = 1
            ctx.setLineDash([2, 4])
            ctx.beginPath()
            ctx.moveTo(0, avgY)
            ctx.lineTo(w, avgY)
            ctx.stroke()
            ctx.setLineDash([])

            ctx.fillStyle = average
            ctx.font = '9px monospace'
            ctx.textAlign = 'left'
            ctx.fillText(`成本 ${avgCost.toFixed(2)}`, 4, avgY - 2)
          }
        }

        // Profit ratio label at bottom
        ctx.fillStyle = layout.textColor
        ctx.font = '9px sans-serif'
        ctx.textAlign = 'left'
        const pr = displayCyq.profit_ratio ?? 0
        ctx.fillText(`获利 ${(pr * 100).toFixed(1)}%`, 4, mainH - 4)
      } catch {
        // Silently ignore drawing errors
      }
    }

    drawChipRef.current()
    return () => { drawChipRef.current = () => {} }
  }, [showChip, cyqData, hasData, priceColors])

  // ── Data + Indicator management ──
  function reconcileLive(price: ISeriesApi<'Candlestick'> | ISeriesApi<'Line'>) {
    const stream = live.current
    if (!stream || stream.request !== realtime || stream.chart !== chartRef.current) return
    indicatorLayers.current?.reconcile([
      ...plotPayloads.filter((item) => !stream.payloads.has(item.instance_id ?? item.indicator_id)),
      ...stream.payloads.values(),
    ], stream.times, price, collapseIndicatorPanes)
  }

  useLiveWorker(hasData ? realtime : undefined, realtimeHost ?? containerRef, ({ reset, rows, stride, studies, epoch, seq, basis }) => {
    const { candle, closeLine, volume } = seriesRef.current
    const chart = chartRef.current
    const price = chartStyle === 'line' ? closeLine : candle
    if (!realtime || !chart || !candle || !volume || !price || !rows.length) return
    const toCandle = (bar: KLineItem) => ({
      time: (bar.timestamp! / 1000) as UTCTimestamp, open: bar.open, high: bar.high, low: bar.low, close: bar.close,
    })
    const toVolume = (bar: KLineItem) => ({
      time: (bar.timestamp! / 1000) as UTCTimestamp, value: bar.volume,
      color: `${bar.close >= bar.open ? priceColors.up : priceColors.down}ad`,
    })
    let stream = live.current
    if (reset) {
      const scale = chart.timeScale()
      const range = scale.getVisibleRange()
      const logical = scale.getVisibleLogicalRange()
      const follow = logical && logical.to >= dataRef.current.length - 2
      chart.timeScale().applyOptions({ enableConflation: false })
      const history = Array.from({ length: rows.length / stride }, (_, i) => liveBar(rows, i * stride, realtime.timeframe))
      dataRef.current = history
      const native = livePayloads(rows, stride, studies)
      const old = stream?.epoch === epoch && stream.request === realtime ? stream.payloads : new Map<string, IndicatorPayload>()
      for (const payload of native) old.set(payload.instance_id!, payload)
      stream = { request: realtime, chart, epoch, basis, times: new Set(history.map((bar) => bar.timestamp!)), payloads: old }
      live.current = stream
      batchLiveUpdates(chart, () => {
        candle.setData(history.map(toCandle))
        closeLine?.setData(history.map((bar) => ({ time: (bar.timestamp! / 1000) as UTCTimestamp, value: bar.close })))
        volume.setData(history.map(toVolume))
        reconcileLive(price)
      })
      if (!shared) {
        if (logical && follow) {
          const to = history.length + 4
          scale.setVisibleLogicalRange({ to, from: to - (logical.to - logical.from) })
        } else if (range) {
          scale.setVisibleRange(range)
        }
      }
    } else if (stream?.request === realtime && stream.chart === chart) {
      const activeStream = stream
      batchLiveUpdates(chart, () => {
        for (let offset = 0; offset < rows.length; offset += stride) {
          const prior = dataRef.current.at(-1)
          const stamp = rows[offset]
          if (prior && stamp < prior.timestamp!) continue
          const bar = liveBar(rows, offset, realtime.timeframe, prior)
          if (bar === prior) continue
          if (prior?.timestamp === stamp) dataRef.current[dataRef.current.length - 1] = bar
          else dataRef.current.push(bar)
          activeStream.times.add(stamp)
          const point = toCandle(bar)
          candle.update(point)
          closeLine?.update({ time: point.time, value: point.close })
          volume.update(toVolume(bar))
          const updates = studies.flatMap((study, index) => {
            const payload = activeStream.payloads.get(study.id)!
            const values = Object.fromEntries(payload.plots.map((plot) =>
              [plot.id, plotValue(plot, rows, offset + 6 + index * 3, study)]))
            return patchPlot(payload, stamp, values)
          })
          indicatorLayers.current?.append(stamp, updates, price)
        }
      })
    }
    const date = crosshairDateRef.current
    if (tooltipRef.current && dataRef.current.length && (!date || date === dataRef.current.at(-1)?.trade_date)) {
      updateChartValues(tooltipRef.current, dataRef.current, dataRef.current.length - 1)
    }
    const host = realtimeHost?.current ?? containerRef.current
    if (host && stream?.request === realtime) {
      host.dataset.marketSeq = String(seq)
      host.dataset.marketStamp = String(dataRef.current.at(-1)?.timestamp ?? '')
    }
  }, (packet) => {
    const stream = live.current
    const price = chartStyle === 'line' ? seriesRef.current.closeLine : seriesRef.current.candle
    if (!stream || stream.request !== realtime || stream.chart !== chartRef.current || !price) return
    if (packet.type === 'full') {
      const study = realtime.studies.find((item) => item.id === packet.instance_id)
      if (!study) return
      const payload = packet.payload
      payload.instance_id = packet.instance_id
      for (const plot of payload.plots) {
        plot.color = study.manifest.plots.find((item) => item.id === plot.id)?.color ?? plot.color
      }
      stream.payloads.set(packet.instance_id, payload)
      reconcileLive(price)
    } else {
      const payload = stream.payloads.get(packet.instance_id)
      if (!payload) return
      batchLiveUpdates(stream.chart, () => packet.payload.timestamps.forEach((stamp, index) => {
        if (!stream.times.has(stamp)) return
        const values = Object.fromEntries(Object.entries(packet.payload.plots).map(([id, points]) => [id, points[index]]))
        indicatorLayers.current?.append(stamp, patchPlot(payload, stamp, values), price)
      }))
    }
  }, onRealtimeStatus, sharedChart)

  useEffect(() => {
    const s = seriesRef.current
    const chart = chartRef.current
    if (!s.candle || !s.volume || !chart || !data.length) return
    if (live.current?.request === realtime && live.current?.chart === chart) {
      if (dataColors.current !== priceColors) {
        dataColors.current = priceColors
        s.volume.setData(dataRef.current.map((bar) => ({
          time: toChartTime(bar), value: bar.volume,
          color: `${bar.close >= bar.open ? priceColors.up : priceColors.down}ad`,
        })))
      }
      return
    }

    const previous = dataRef.current
    const changed = previous !== data
    const sameStream = preserveRangeOnAppend && previous.length > 0 && data.length >= previous.length
      && toChartTime(data[0]) === toChartTime(previous[0])
      && toChartTime(data[previous.length - 1]) === toChartTime(previous[previous.length - 1])
    const previousRange = sameStream ? chart.timeScale().getVisibleLogicalRange() : null
    const delta = changed && sameStream && dataColors.current?.up === priceColors.up && dataColors.current.down === priceColors.down
      && previous.every((bar, i) => i === previous.length - 1 || (
        toChartTime(data[i]) === toChartTime(bar) && data[i].open === bar.open && data[i].high === bar.high
        && data[i].low === bar.low && data[i].close === bar.close && data[i].volume === bar.volume))
    dataColors.current = priceColors
    dataRef.current = data
    if (terminal) {
      if (!shared) chart.timeScale().applyOptions({ timeVisible: data[0].trade_date.length > 10 })
      if (tooltipRef.current) updateChartValues(tooltipRef.current, data, data.length - 1)
    }

    // Build candle data with A-share coloring (close vs prev_close, not close vs open)
    const candleAt = (i: number): CandlestickData => {
      const d = data[i]
      const prevClose = !terminal && i > 0 ? data[i - 1].close : d.open
      const dayUp = d.close >= prevClose
      return {
        time: toChartTime(d),
        open: d.open,
        high: d.high,
        low: d.low,
        close: d.close,
        ...(terminal ? {} : {
          color: dayUp ? priceColors.up : priceColors.down,
          borderColor: dayUp ? priceColors.up : priceColors.down,
          wickColor: dayUp ? priceColors.up : priceColors.down,
        }),
      }
    }
    const volumeAt = (d: KLineItem, i: number) => {
      const prevClose = !terminal && i > 0 ? data[i - 1].close : d.open
      return {
        time: toChartTime(d),
        value: d.volume,
        color: `${d.close >= prevClose ? priceColors.up : priceColors.down}ad`,
      }
    }
    if (delta) {
      for (let i = previous.length - 1; i < data.length; i++) {
        const candle = candleAt(i)
        s.candle.update(candle)
        s.closeLine?.update({ time: candle.time, value: candle.close })
        s.volume.update(volumeAt(data[i], i))
      }
    } else {
      const candles = data.map((_, i) => candleAt(i))
      s.candle.setData(candles)
      s.closeLine?.setData(candles.map(({ time, close }) => ({ time, value: close })))
      s.volume.setData(data.map(volumeAt))
    }
    if (changed && !shared) {
      const saved = restoreViewport.current
      restoreViewport.current = null
      if (saved && !previous.length) {
        const scale = chart.timeScale()
        if (saved.logical.to >= saved.count - 2) {
          const shift = data.length - saved.count
          scale.setVisibleLogicalRange({ from: saved.logical.from + shift, to: saved.logical.to + shift })
        } else if (saved.first === toChartTime(data[0])) {
          scale.setVisibleLogicalRange(saved.logical)
        } else {
          scale.setVisibleRange(saved.time)
        }
      } else if (previousRange) {
        const follow = previousRange.to >= previous.length - 2
        const shift = follow ? data.length - previous.length : 0
        chart.timeScale().setVisibleLogicalRange({ from: previousRange.from + shift, to: previousRange.to + shift })
      } else if (terminal) {
        const bars = (containerRef.current?.clientWidth ?? 0) < 500 ? 64 : 110
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(-1, data.length - bars), to: data.length + 4 })
      } else chart.timeScale().fitContent()
    }
    requestAnimationFrame(() => drawChipRef.current())
  }, [data, hasData, terminal, priceColors, preserveRangeOnAppend, shared, sharedChart, realtime])

  useEffect(() => {
    const chart = chartRef.current
    const { candle, volume } = seriesRef.current
    if (!hasData || !chart || !candle || !volume) return
    const setColors = (up: string, down: string) => candle.applyOptions({
      upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderUpColor: up, borderDownColor: down,
    })
    setColors(priceColors.up, priceColors.down)
    if (!terminal || chartStyle !== 'candles' || data.length <= DENSE_BAR_COUNT) return
    const primitive = new DenseCandles(candle, data, priceColors, showVolume)
    candle.attachPrimitive(primitive)
    const scale = chart.timeScale()
    let dense = false
    const onRange = () => {
      const visible = scale.getVisibleRange()
      const next = !!visible && typeof visible.from === 'number' && typeof visible.to === 'number'
        && visibleBarCount(data, visible.from, visible.to) > DENSE_BAR_COUNT
      if (dense === next) return
      dense = next
      setColors(dense ? 'transparent' : priceColors.up, dense ? 'transparent' : priceColors.down)
      volume.applyOptions({ visible: showVolume && !dense })
    }
    scale.subscribeVisibleTimeRangeChange(onRange)
    onRange()
    return () => {
      if (!mountedCharts.has(chart)) return
      scale.unsubscribeVisibleTimeRangeChange(onRange)
      if (chartRef.current !== chart) return
      candle.detachPrimitive(primitive)
      if (dense) volume.applyOptions({ visible: showVolume })
    }
  }, [data, hasData, terminal, chartStyle, sharedChart, priceColors, showVolume])

  useEffect(() => {
    const s = seriesRef.current
    const chart = chartRef.current
    if (!chart || !hasData) return

    const lineData = (key: keyof KLineItem) => data.flatMap((bar) => {
      const value = bar[key]
      return typeof value === 'number' && Number.isFinite(value)
        ? [{ time: toChartTime(bar), value }]
        : []
    })
    MA_DEFS.forEach((m, i) => {
      s.ma[i].setData(showMA ? lineData(m.key) : [])
    })
    const bollKeys = ['boll_up', 'boll_mid', 'boll_low'] as const
    bollKeys.forEach((key, i) => {
      s.boll[i].setData(showBoll ? lineData(key) : [])
    })

    for (const key of Object.keys(INDICATORS) as SubIndicator[]) {
      let indicator = s.indicators[key]
      if (!activeIndicators.split(',').includes(key)) {
        indicator?.lines.forEach((series) => chart.removeSeries(series))
        if (indicator?.histogram) chart.removeSeries(indicator.histogram)
        delete s.indicators[key]
        continue
      }
      const { keys, colors } = INDICATORS[key]
      if (!indicator) {
        const pane = chart.panes().length
        const histogram = key === 'macd'
          ? chart.addSeries(HistogramSeries, { lastValueVisible: false, priceLineVisible: false }, pane)
          : undefined
        const lines = keys.map((field, index) => chart.addSeries(LineSeries, {
          color: colors[index], lineWidth: 1, priceLineVisible: false,
          title: index === 0 ? key.toUpperCase() : '',
        }, pane))
        chart.panes()[pane].setStretchFactor(1.5)
        indicator = { lines, histogram }
        s.indicators[key] = indicator
      }
      indicator.lines.forEach((series, index) => series.setData(lineData(keys[index])))
      indicator.histogram?.setData(lineData('macd').map((bar) => ({
        ...bar, color: `${bar.value >= 0 ? priceColors.up : priceColors.down}80`,
      })))
    }
    requestAnimationFrame(() => drawChipRef.current())
  }, [data, showMA, showBoll, activeIndicators, hasData, priceColors, sharedChart])

  useEffect(() => {
    const { candle, closeLine } = seriesRef.current
    const price = chartStyle === 'line' ? closeLine : candle
    if (hasData && price) {
      if (live.current?.request === realtime && live.current?.chart === chartRef.current) reconcileLive(price)
      else indicatorLayers.current?.reconcile(plotPayloads, availableTimes, price, collapseIndicatorPanes)
    }
  }, [plotPayloads, availableTimes, hasData, terminal, controls, chartStyle, sharedChart, realtime, collapseIndicatorPanes])

  useEffect(() => {
    const panes = chartRef.current?.panes()
    if (mainPaneRatio == null || !panes || panes.length < 2) return
    if (shared || sharedCount) {
      seriesRef.current.candle?.getPane().setStretchFactor(1.5 * mainPaneRatio / (1 - mainPaneRatio))
      return
    }
    const subSize = panes.slice(1).reduce((sum, pane) => sum + pane.getStretchFactor(), 0)
    panes[0].setStretchFactor(subSize * mainPaneRatio / (1 - mainPaneRatio))
  }, [mainPaneRatio, showVolume, plotPayloads, hasData, terminal, chartStyle, shared, sharedCount, sharedChart])

  if (shared) return null
  if (error) {
    return <div className="flex items-center justify-center text-xs py-8" style={{ height, color: 'var(--ui-error)' }}>{t('stockdetail.chart.dataError')}: {error}</div>
  }
  if (!data.length) {
    return <div className="flex items-center justify-center text-text-secondary text-xs py-8" style={{ height }}>{t('stockdetail.chart.noData')}</div>
  }

  return (
    <div className="relative">
      <div className={terminal ? 'workspace-chart-legend' : 'chart-hover-legend'}>
        {legend}
        <div ref={tooltipRef} className="workspace-chart-values" style={{ display: 'none' }} />
      </div>

      {/* Chip peak canvas overlay */}
      {showChip && hasCyq && (
        <canvas
          ref={chipCanvasRef}
          className="absolute right-0 top-0 pointer-events-none z-10"
          width={100}
          height={300}
          style={{ width: 100, height: 300, backgroundColor: 'rgb(var(--db-bg-card) / .85)' }}
        />
      )}

      <div ref={containerRef} className={drawingTool ? 'cursor-crosshair' : undefined} />
    </div>
  )
}
