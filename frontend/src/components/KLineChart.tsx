import { useEffect, useMemo, useRef, type ReactNode, type RefObject } from 'react'
import { createChart, ColorType, CandlestickSeries, HistogramSeries, LineSeries, LineStyle, PriceScaleMode } from 'lightweight-charts'
import type { IChartApi, ISeriesApi, CandlestickData, MouseEventParams, Time, UTCTimestamp } from 'lightweight-charts'
import type { KLineItem, CyqData } from '../types'
import { calculateCyq } from '../lib/cyqCalc'
import { useI18n } from '../i18n/I18nProvider'
import { CHART_COLORS, MA_DEFS, BOLL_COLORS, KDJ_COLORS, RSI_COLORS } from '../lib/chartTheme'
import { ChartDrawingLayer, type Drawing, type DrawingPoint, type DrawingTool } from '../lib/chartDrawings'
import { matchingBar, toChartTime, type ChartSync } from '../lib/chartSync'
import type { Timeframe } from '../features/dashboard/chartPeriods'
import { IndicatorLayers } from '../lib/indicators/plotLayers'
import type { IndicatorPayload } from '../types/indicator'
import { TerminalOverlay } from '../lib/terminalOverlays'
import type { PatternMatching, VolumeProfile } from '../types/microstructure'
import type { TradingLine } from '../types/trading'

export { toChartTime } from '../lib/chartSync'

interface Props {
  data: KLineItem[]
  height?: number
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
  onDrawPoint?: (point: DrawingPoint) => void
  controls?: RefObject<IChartApi | null>
  terminal?: boolean
  preserveRangeOnAppend?: boolean
  priceColors?: { up: string; down: string }
  showVolume?: boolean
  chartStyle?: 'candles' | 'line'
  priceScaleMode?: PriceScaleMode
  legend?: ReactNode
  priceLevels?: { price: number; color: string; title: string }[]
  crosshairSync?: { controller: ChartSync; id: number; timeframe: Timeframe }
  comparison?: { base: number; lines: { label: string; data: { time: UTCTimestamp; value: number }[] }[] }
  plotPayloads?: IndicatorPayload[]
  volumeProfile?: VolumeProfile | null
  profileRange?: [number, number] | null
  projection?: PatternMatching | null
  tradingLines?: TradingLine[]
  onTradeMove?: (id: string, price: number) => void
  onVisibleBars?: (range: [number, number]) => void
  onProfilePick?: (timestamp: number) => void
}

export type SubIndicator = 'macd' | 'kdj' | 'rsi'

const INDICATORS = {
  macd: { keys: ['dif', 'dea'], colors: [CHART_COLORS.gold, CHART_COLORS.purple] },
  kdj: { keys: ['kdj_k', 'kdj_d', 'kdj_j'], colors: KDJ_COLORS },
  rsi: { keys: ['rsi6', 'rsi12', 'rsi24'], colors: Object.values(RSI_COLORS) },
} as const
const EMPTY_DRAWINGS: Drawing[] = []
const EMPTY_PLOTS: IndicatorPayload[] = []

function updateChartValues(element: HTMLDivElement, bars: KLineItem[], index: number) {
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
    `<span>V <b>${bar.volume.toLocaleString(undefined, { maximumFractionDigits: 2 })}</b></span>`,
  ].join(' ')
  if (element.firstChild) element.firstChild.textContent = bar.trade_date
  element.style.display = 'flex'
}

export default function KLineChart({
  data: rawData, height = 500, error, cyqData, showMA, showBoll, showChip, subIndicators,
  drawings = EMPTY_DRAWINGS, drawingTool, drawingStart, drawingEnd, onDrawPoint, controls, terminal = false, preserveRangeOnAppend = false,
  priceColors = CHART_COLORS, showVolume = true, chartStyle = 'candles', priceScaleMode = PriceScaleMode.Normal, legend, priceLevels,
  crosshairSync, comparison, plotPayloads = EMPTY_PLOTS,
  volumeProfile, profileRange, projection, tradingLines, onTradeMove, onVisibleBars, onProfilePick,
}: Props) {
  const { t } = useI18n()
  const containerRef = useRef<HTMLDivElement>(null)
  const tooltipRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const drawingLayer = useRef<ChartDrawingLayer | null>(null)
  const indicatorLayers = useRef<IndicatorLayers | null>(null)
  const advancedLayer = useRef<TerminalOverlay | null>(null)
  const data = useMemo(() => {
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
  const dataRef = useRef<KLineItem[]>([])
  const crosshairDateRef = useRef<string | null>(null)
  const syncController = crosshairSync?.controller
  const syncId = crosshairSync?.id
  const timeframe = crosshairSync?.timeframe
  const movingCrosshair = useRef(false)

  const hasCyq = !!(cyqData && cyqData.chips && cyqData.chips.length > 0) || data.length >= 20
  const activeIndicators = subIndicators.filter((key) => data.some((bar) => bar[INDICATORS[key].keys[0]] != null)).join(',')

  useEffect(() => {
    if (!hasData || !containerRef.current) return

    const chart = createChart(containerRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: CHART_COLORS.bg },
        textColor: CHART_COLORS.text,
        fontFamily: getComputedStyle(containerRef.current).fontFamily,
        fontSize: 12,
        panes: { enableResize: true, separatorColor: CHART_COLORS.border },
      },
      grid: {
        vertLines: { color: CHART_COLORS.grid },
        horzLines: { color: CHART_COLORS.grid },
      },
      crosshair: { mode: 0, vertLine: { color: '#676767' }, horzLine: { color: '#676767' } },
      timeScale: {
        borderColor: CHART_COLORS.border,
        timeVisible: !terminal,
        rightOffset: terminal ? 5 : 0,
      },
      rightPriceScale: { borderColor: CHART_COLORS.border, autoScale: true, minimumWidth: terminal ? 58 : 76 },
      handleScroll: { mouseWheel: true, pressedMouseMove: true },
      handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true },
    })

    const candle = chart.addSeries(CandlestickSeries, {
      upColor: CHART_COLORS.up, downColor: CHART_COLORS.down,
      borderUpColor: CHART_COLORS.up, borderDownColor: CHART_COLORS.down,
      wickUpColor: CHART_COLORS.up, wickDownColor: CHART_COLORS.down,
    })

    const vol = chart.addSeries(HistogramSeries, {
      title: 'Vol',
      priceScaleId: terminal ? 'volume-overlay' : 'right',
      priceLineVisible: !terminal,
      lastValueVisible: !terminal,
      priceFormat: { type: 'volume' },
    }, terminal ? 0 : 1)
    if (terminal) vol.setSeriesOrder(0)

    const line = { lineWidth: 1 as const, lastValueVisible: false, priceLineVisible: false }
    const closeLine = terminal ? chart.addSeries(LineSeries, {
      visible: false, color: '#acbbf3', lineWidth: 2, priceLineColor: '#acbbf3',
    }) : null
    const maLines = MA_DEFS.map((m) =>
      chart.addSeries(LineSeries, { ...line, color: m.color })
    )

    const bollUp = chart.addSeries(LineSeries, { ...line, color: BOLL_COLORS.up })
    const bollMid = chart.addSeries(LineSeries, { ...line, color: BOLL_COLORS.mid, lineStyle: 2 })
    const bollLow = chart.addSeries(LineSeries, { ...line, color: BOLL_COLORS.low })

    seriesRef.current = {
      candle, closeLine, volume: vol, ma: maLines,
      boll: [bollUp, bollMid, bollLow],
      indicators: {},
    }
    chartRef.current = chart
    indicatorLayers.current = new IndicatorLayers(chart)
    if (controls) controls.current = chart

    chart.panes()[0].setStretchFactor(4)
    chart.panes()[1]?.setStretchFactor(1)
    vol.priceScale().applyOptions({ scaleMargins: { top: terminal ? 0.78 : 0.1, bottom: 0 } })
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
        let nearest = items[0]
        let nearestIdx = 0
        let best = Infinity
        for (let i = 0; i < items.length; i++) {
          const d = items[i]
          const diff = Math.abs(toChartTime(d) * 1000 - crossMs)
          if (diff < best) { best = diff; nearest = d; nearestIdx = i }
        }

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

    const container = containerRef.current
    chart.applyOptions({ width: container.clientWidth })
    const ro = new ResizeObserver(() => {
      chart.applyOptions({ width: container.clientWidth })
      requestAnimationFrame(() => drawChipRef.current())
    })
    ro.observe(container)

    chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
      requestAnimationFrame(() => drawChipRef.current())
    })

    return () => {
      ro.disconnect()
      chartRef.current = null
      dataRef.current = []
      if (controls?.current === chart) controls.current = null
      drawingLayer.current = null
      indicatorLayers.current = null
      crosshairDateRef.current = null
      chart.remove()
    }
  }, [hasData, terminal, controls])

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
  }, [syncController, syncId, timeframe, hasData, terminal, chartStyle, controls])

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
    const colors = ['#93a9fb', '#efb56f', '#c0a3ec']
    const series = comparison?.lines.map((line, index) => {
      const overlay = chart.addSeries(LineSeries, {
        color: colors[index], lineWidth: 2, title: line.label, priceFormat, priceLineVisible: false, lastValueVisible: false,
      })
      overlay.setData(line.data)
      return overlay
    })
    return () => {
      if (chartRef.current === chart) series?.forEach((overlay) => chart.removeSeries(overlay))
    }
  }, [comparison, hasData, terminal, controls])

  useEffect(() => {
    const chart = chartRef.current
    const { candle, closeLine } = seriesRef.current
    if (!chart || !candle) return
    const onLine = chartStyle === 'line' && closeLine !== null
    candle.applyOptions({ visible: !onLine })
    closeLine?.applyOptions({ visible: onLine })
    const activeSeries = onLine ? closeLine : candle
    const layer = new ChartDrawingLayer(chart, activeSeries)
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
  }, [hasData, terminal, controls, chartStyle])

  useEffect(() => {
    const latest = data.at(-1)
    advancedLayer.current?.setLayer({ profile: volumeProfile, fixed: profileRange, cone: projection,
      latest: latest ? toChartTime(latest) : undefined })
    advancedLayer.current?.setLines(tradingLines ?? [])
  }, [volumeProfile, profileRange, projection, tradingLines, hasData, chartStyle, data])

  useEffect(() => {
    const scale = chartRef.current?.timeScale()
    if (!scale || !onVisibleBars || !data.length) return
    const publish = () => {
      const range = scale.getVisibleRange()
      if (range && typeof range.from === 'number' && typeof range.to === 'number') {
        onVisibleBars([range.from * 1000, range.to * 1000])
      }
    }
    scale.subscribeVisibleTimeRangeChange(publish)
    publish()
    return () => scale.unsubscribeVisibleTimeRangeChange(publish)
  }, [onVisibleBars, hasData, data])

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
      if (typeof time === 'number') onProfilePick(time * 1000)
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
    if (!chart || !series || !pane || !layer || !onTradeMove || drawingTool || !tradingLines?.some((line) => line.draggable)) return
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
      const candidate = tradingLines.filter((line) => line.draggable).map((line) => ({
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
    }
    const finish = (event: PointerEvent) => {
      if (!drag || event.pointerId !== drag.id) return
      event.stopImmediatePropagation()
      const { initial, next } = drag
      drag = undefined
      layer.setDrag()
      if (pane.hasPointerCapture(event.pointerId)) pane.releasePointerCapture(event.pointerId)
      if (event.type === 'pointerup' && next > 0 && next !== initial.price) onTradeMove(initial.id, next)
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
  }, [tradingLines, onTradeMove, hasData, chartStyle, drawingTool])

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
    chartRef.current?.priceScale('right').applyOptions({ mode: priceScaleMode, autoScale: true })
    seriesRef.current.volume?.applyOptions({ visible: showVolume })
  }, [showVolume, priceScaleMode, hasData])

  useEffect(() => {
    chartRef.current?.applyOptions({ height })
    requestAnimationFrame(() => drawChipRef.current())
  }, [height, hasData])

  useEffect(() => {
    drawingLayer.current?.setDrawings(drawings)
  }, [drawings, hasData, chartStyle, terminal])

  useEffect(() => {
    const chart = chartRef.current
    const priceSeries = chartStyle === 'line' ? seriesRef.current.closeLine : seriesRef.current.candle
    const layer = drawingLayer.current
    const pane = chart?.panes()[0]?.getHTMLElement()
    if (!chart || !priceSeries || !layer || !pane || !drawingTool || !onDrawPoint) return
    const getPoint = (event: MouseEvent): DrawingPoint | null => {
      const bounds = pane.getBoundingClientRect()
      const x = event.clientX - bounds.left - chart.priceScale('left').width()
      const y = event.clientY - bounds.top
      const size = chart.paneSize(0)
      if (x < 0 || x >= size.width || y < 0 || y >= size.height) return null
      const time = chart.timeScale().coordinateToTime(x)
      const price = priceSeries.coordinateToPrice(y)
      return typeof time === 'number' && price != null ? { time, price } : null
    }
    let down: { x: number; y: number } | null = null
    const pointerDown = (event: PointerEvent) => {
      down = event.isPrimary && event.button === 0 ? { x: event.clientX, y: event.clientY } : null
    }
    const click = (event: MouseEvent) => {
      if (!down || Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) return
      const point = getPoint(event)
      if (point) onDrawPoint(point)
    }
    const move = (event: PointerEvent) => {
      const point = getPoint(event)
      if (!point) layer.setPreview(null)
      else if (drawingTool === 'horizontal') layer.setPreview({ kind: drawingTool, start: point })
      else if (drawingStart) layer.setPreview({ kind: drawingTool, start: drawingStart, end: drawingEnd ?? point, third: drawingEnd ? point : undefined })
    }
    const leave = () => layer.setPreview(null)
    // Native clicks preserve two rapid anchors that the chart's double-click handling coalesces.
    pane.addEventListener('pointerdown', pointerDown)
    pane.addEventListener('click', click)
    pane.addEventListener('pointermove', move)
    pane.addEventListener('pointerleave', leave)
    return () => {
      pane.removeEventListener('pointerdown', pointerDown)
      pane.removeEventListener('click', click)
      pane.removeEventListener('pointermove', move)
      pane.removeEventListener('pointerleave', leave)
      if (chartRef.current === chart) layer.setPreview(null)
    }
  }, [drawingTool, drawingStart, drawingEnd, onDrawPoint, hasData, chartStyle])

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
          ctx.fillStyle = isProfit ? 'rgba(239, 68, 68, 0.55)' : 'rgba(34, 197, 94, 0.45)' // kept as direct rgba for canvas performance
          ctx.fillRect(0, y - BAR_H / 2, barW, Math.max(BAR_H, 1))
        }

        // Current price line
        const priceY = candleSeries.priceToCoordinate(latest)
        if (priceY !== null && priceY >= 0 && priceY <= mainH) {
          ctx.strokeStyle = 'rgba(255,255,255,0.7)'
          ctx.lineWidth = 1
          ctx.setLineDash([4, 3])
          ctx.beginPath()
          ctx.moveTo(0, priceY)
          ctx.lineTo(w, priceY)
          ctx.stroke()
          ctx.setLineDash([])

          ctx.fillStyle = '#fff'
          ctx.font = 'bold 10px monospace'
          ctx.textAlign = 'left'
          ctx.fillText(latest.toFixed(2), 4, priceY - 3)
        }

        // Average cost line
        if (avgCost > 0) {
          const avgY = candleSeries.priceToCoordinate(avgCost)
          if (avgY !== null && avgY >= 0 && avgY <= mainH) {
            ctx.strokeStyle = '#fbbf24'
            ctx.lineWidth = 1
            ctx.setLineDash([2, 4])
            ctx.beginPath()
            ctx.moveTo(0, avgY)
            ctx.lineTo(w, avgY)
            ctx.stroke()
            ctx.setLineDash([])

            ctx.fillStyle = '#fbbf24'
            ctx.font = '9px monospace'
            ctx.textAlign = 'left'
            ctx.fillText(`成本 ${avgCost.toFixed(2)}`, 4, avgY - 2)
          }
        }

        // Profit ratio label at bottom
        ctx.fillStyle = 'rgba(255,255,255,0.6)'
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
  }, [showChip, cyqData, hasData])

  // ── Data + Indicator management ──
  useEffect(() => {
    const s = seriesRef.current
    const chart = chartRef.current
    if (!s.candle || !s.volume || !chart || !data.length) return

    const previous = dataRef.current
    const changed = previous !== data
    const append = preserveRangeOnAppend && previous.length > 0 && data.length > previous.length
      && data[previous.length - 1].timestamp === previous[previous.length - 1].timestamp
    const previousRange = append ? chart.timeScale().getVisibleLogicalRange() : null
    dataRef.current = data
    if (terminal) {
      chart.timeScale().applyOptions({ timeVisible: data[0].trade_date.length > 10 })
      if (tooltipRef.current) updateChartValues(tooltipRef.current, data, data.length - 1)
    }

    // Build candle data with A-share coloring (close vs prev_close, not close vs open)
    const candleData: CandlestickData[] = []
    for (let i = 0; i < data.length; i++) {
      const d = data[i]
      const prevClose = !terminal && i > 0 ? data[i - 1].close : d.open
      const dayUp = d.close >= prevClose
      candleData.push({
        time: toChartTime(d),
        open: d.open,
        high: d.high,
        low: d.low,
        close: d.close,
        color: dayUp ? priceColors.up : priceColors.down,
        borderColor: dayUp ? priceColors.up : priceColors.down,
        wickColor: dayUp ? priceColors.up : priceColors.down,
      })
    }
    s.candle.setData(candleData)
    s.closeLine?.setData(candleData.map(({ time, close }) => ({ time, value: close })))

    s.volume.setData(data.map((d, i) => {
      const prevClose = !terminal && i > 0 ? data[i - 1].close : d.open
      return {
        time: toChartTime(d),
        value: d.volume,
        color: `${d.close >= prevClose ? priceColors.up : priceColors.down}80`,
      }
    }))
    if (changed) {
      if (previousRange) {
        const follow = previousRange.to >= previous.length - 2
        const shift = follow ? data.length - previous.length : 0
        chart.timeScale().setVisibleLogicalRange({ from: previousRange.from + shift, to: previousRange.to + shift })
      } else if (terminal) {
        const bars = (containerRef.current?.clientWidth ?? 0) < 500 ? 64 : 110
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(-1, data.length - bars), to: data.length + 4 })
      } else chart.timeScale().fitContent()
    }
    requestAnimationFrame(() => drawChipRef.current())
  }, [data, hasData, terminal, priceColors, preserveRangeOnAppend])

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
  }, [data, showMA, showBoll, activeIndicators, hasData, priceColors])

  useEffect(() => {
    const { candle, closeLine } = seriesRef.current
    const price = chartStyle === 'line' ? closeLine : candle
    if (hasData && price) indicatorLayers.current?.reconcile(plotPayloads, availableTimes, price)
  }, [plotPayloads, availableTimes, hasData, terminal, controls, chartStyle])

  if (error) {
    return <div className="flex items-center justify-center text-red-400 text-xs py-8" style={{ height }}>{t('stockdetail.chart.dataError')}: {error}</div>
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
          style={{ width: 100, height: 300, backgroundColor: 'rgba(22,22,28,0.85)' }}
        />
      )}

      <div ref={containerRef} className={drawingTool ? 'cursor-crosshair' : undefined} />
    </div>
  )
}
