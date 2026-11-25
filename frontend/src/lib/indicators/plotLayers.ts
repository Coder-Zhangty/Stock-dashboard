import { AreaSeries, createSeriesMarkers, HistogramSeries, LineSeries, LineStyle } from 'lightweight-charts'
import type {
  IChartApi, IPaneApi, ISeriesApi, ISeriesMarkersPluginApi, ISeriesPrimitive, LineWidth,
  SeriesAttachedParameter, SeriesMarker, Time, UTCTimestamp,
} from 'lightweight-charts'
import type { IndicatorPayload, PlotPayload, PlotValue } from '../../types/indicator'

const STYLES = { solid: LineStyle.Solid, dashed: LineStyle.Dashed, dotted: LineStyle.Dotted }
const seriesOptions = { lastValueVisible: false, priceLineVisible: false }
const transparency = (color: string, alpha: string) => `#${color.slice(1, 7)}${alpha}`
const pointTime = (timestamp: number) => (timestamp / 1000) as UTCTimestamp
type PriceSeries = ISeriesApi<'Candlestick'> | ISeriesApi<'Line'>
type GraphSeries = ISeriesApi<'Line'> | ISeriesApi<'Area'> | ISeriesApi<'Histogram'>
type Point = { time: UTCTimestamp; value: PlotValue; color?: string | null }
type Layer = {
  pane: string
  plot: PlotPayload
  timestamps: number[]
  series: GraphSeries[]
  update: (plot: PlotPayload, points: Point[]) => void
}

class BandFill implements ISeriesPrimitive {
  private points: Point[] = []
  private color = ''
  private repaint?: () => void

  constructor(private chart: IChartApi, private line: ISeriesApi<'Line'>) {}

  attached({ requestUpdate }: SeriesAttachedParameter) {
    this.repaint = requestUpdate
  }

  detached() {
    this.repaint = undefined
  }

  update(points: Point[], color: string) {
    this.points = points
    this.color = color
    this.repaint?.()
  }

  private view: ReturnType<NonNullable<ISeriesPrimitive['paneViews']>>[number] = {
    zOrder: () => 'bottom',
    renderer: () => ({
      draw: (target) => target.useMediaCoordinateSpace(({ context }) => {
        const scale = this.chart.timeScale()
        const range = scale.getVisibleLogicalRange()
        if (!range) return
        const left = scale.logicalToCoordinate(range.from)
        const right = scale.logicalToCoordinate(range.to)
        const spacing = scale.options().barSpacing
        const patch: { x: number; upper: number; lower: number }[] = []
        const fill = () => {
          if (patch.length < 2) { patch.length = 0; return }
          context.beginPath()
          context.moveTo(patch[0].x, patch[0].upper)
          for (const { x, upper } of patch.slice(1)) context.lineTo(x, upper)
          for (let index = patch.length - 1; index >= 0; index--) {
            const { x, lower } = patch[index]
            context.lineTo(x, lower)
          }
          context.closePath()
          context.fill()
          patch.length = 0
        }
        context.save()
        context.fillStyle = transparency(this.color, '26')
        for (const { time, value } of this.points) {
          const x = scale.timeToCoordinate(time)
          if (x == null || (left != null && x < left - spacing) || (right != null && x > right + spacing)
            || value === null || typeof value !== 'object') {
            fill()
            continue
          }
          const upper = this.line.priceToCoordinate(value.upper)
          const lower = this.line.priceToCoordinate(value.lower)
          if (upper == null || lower == null) fill()
          else patch.push({ x, upper, lower })
        }
        fill()
        context.restore()
      }),
    }),
  }

  paneViews() { return [this.view] }
}

const lineOptions = (plot: PlotPayload) => ({
  color: plot.color,
  lineWidth: Math.max(1, Math.round(plot.lineWidth)) as LineWidth,
  lineStyle: STYLES[plot.lineStyle],
})

export class IndicatorLayers {
  private layers = new Map<string, Layer>()
  private panes = new Map<string, IPaneApi<Time>>()
  private markerSeries?: PriceSeries
  private markers?: ISeriesMarkersPluginApi<Time>
  private available?: Set<number>

  constructor(private chart: IChartApi) {}

  private create(pane: string, plot: PlotPayload) {
    const place = pane === 'main' ? 0 : this.panes.get(pane)!.paneIndex()
    if (plot.type === 'band') {
      const upper = this.chart.addSeries(LineSeries, seriesOptions, place)
      const lower = this.chart.addSeries(LineSeries, seriesOptions, place)
      const fill = new BandFill(this.chart, upper)
      upper.attachPrimitive(fill)
      return {
        series: [upper, lower],
        update: (next: PlotPayload, points: Point[]) => {
          upper.applyOptions(lineOptions(next))
          lower.applyOptions(lineOptions(next))
          const bandPoints = (side: 'upper' | 'lower') => points.map(({ time, value, color }) =>
            value && typeof value === 'object' ? { time, value: value[side], color: color ?? undefined } : { time })
          upper.setData(bandPoints('upper'))
          lower.setData(bandPoints('lower'))
          fill.update(points, next.color)
        },
      }
    }
    if (plot.type === 'histogram') {
      const series = this.chart.addSeries(HistogramSeries, { ...seriesOptions, title: plot.title }, place)
      return {
        series: [series],
        update: (next: PlotPayload, points: Point[]) => {
          series.applyOptions({ color: next.color })
          const maximum = next.graduated ? points.reduce((peak, { value }) =>
            typeof value === 'number' ? Math.max(peak, Math.abs(value)) : peak, 0) : 0
          series.setData(points.map(({ time, value, color }) => {
            if (typeof value !== 'number') return { time }
            const base = value < 0 ? next.negative_color ?? next.color : next.color
            const alpha = maximum ? Math.round(75 + 180 * (Math.abs(value) / maximum)).toString(16).padStart(2, '0') : null
            return { time, value, color: color ?? (alpha ? transparency(base, alpha) : base) }
          }))
        },
      }
    }
    if (plot.type === 'area') {
      const series = this.chart.addSeries(AreaSeries, { ...seriesOptions, title: plot.title }, place)
      return {
        series: [series],
        update: (next: PlotPayload, points: Point[]) => {
          const { color, ...line } = lineOptions(next)
          series.applyOptions({ ...line, lineColor: color, topColor: transparency(color, '60'), bottomColor: transparency(color, '08') })
          series.setData(points.map(({ time, value, color }) => typeof value === 'number'
            ? { time, value, lineColor: color ?? undefined,
              topColor: color ? transparency(color, '60') : undefined, bottomColor: color ? transparency(color, '08') : undefined } : { time }))
        },
      }
    }
    const series = this.chart.addSeries(LineSeries, { ...seriesOptions, title: plot.title }, place)
    return {
      series: [series],
      update: (next: PlotPayload, points: Point[]) => {
        series.applyOptions(lineOptions(next))
        series.setData(points.map(({ time, value, color }) => typeof value === 'number'
          ? { time, value, color: color ?? undefined } : { time }))
      },
    }
  }

  reconcile(payloads: IndicatorPayload[], available: Set<number>, price: PriceSeries) {
    const present = new Set<string>()
    const usedPanes = new Set<string>()
    const markerData: SeriesMarker<Time>[] = []
    for (const payload of payloads) {
      for (const plot of payload.plots) {
        const id = `${payload.indicator_id}:${plot.id}`
        const pane = plot.pane === 'main' && payload.overlay ? 'main' : `${payload.indicator_id}:${plot.pane}`
        if (plot.type === 'marker') {
          if (pane !== 'main') continue
          payload.timestamps.forEach((stamp, index) => {
            if (plot.data[index] === true && available.has(stamp)) {
              markerData.push({ time: pointTime(stamp), position: plot.position ?? 'belowBar',
                shape: plot.shape ?? 'arrowUp', color: plot.colors?.[index] ?? plot.color, text: plot.text })
            }
          })
          continue
        }
        if (pane !== 'main' && !this.panes.has(pane)) {
          const instance = this.chart.addPane(true)
          instance.setStretchFactor(1.5)
          this.panes.set(pane, instance)
        }
        let layer = this.layers.get(id)
        if (layer && (layer.plot.type !== plot.type || layer.pane !== pane)) {
          layer.series.forEach((series) => this.chart.removeSeries(series))
          layer = undefined
        }
        usedPanes.add(pane)
        present.add(id)
        if (layer && this.available === available && layer.timestamps === payload.timestamps && layer.plot.data === plot.data
          && layer.plot.colors === plot.colors && layer.plot.color === plot.color && layer.plot.negative_color === plot.negative_color
          && layer.plot.lineWidth === plot.lineWidth && layer.plot.lineStyle === plot.lineStyle
          && layer.plot.graduated === plot.graduated) continue
        const next = layer ?? this.create(pane, plot)
        next.update(plot, payload.timestamps.flatMap((stamp, index) => available.has(stamp)
          ? [{ time: pointTime(stamp), value: plot.data[index], color: plot.colors?.[index] }] : []))
        this.layers.set(id, { ...next, pane, plot, timestamps: payload.timestamps })
      }
    }
    for (const [id, layer] of this.layers) {
      if (!present.has(id)) {
        layer.series.forEach((series) => this.chart.removeSeries(series))
        this.layers.delete(id)
      }
    }
    for (const [key, pane] of this.panes) {
      if (!usedPanes.has(key)) {
        this.chart.removePane(pane.paneIndex())
        this.panes.delete(key)
      }
    }
    if (this.markerSeries !== price) {
      this.markers?.detach()
      this.markers = undefined
      this.markerSeries = price
    }
    if (markerData.length) {
      if (!this.markers) this.markers = createSeriesMarkers(price, [], { autoScale: false })
      this.markers.setMarkers(markerData.sort((a, b) => Number(a.time) - Number(b.time)))
    } else if (this.markers) {
      this.markers.setMarkers([])
    }
    this.available = available
  }
}
