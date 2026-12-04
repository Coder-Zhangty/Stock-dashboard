import { AreaSeries, createSeriesMarkers, HistogramSeries, LineSeries, LineStyle } from 'lightweight-charts'
import type {
  IChartApi, IPaneApi, ISeriesApi, ISeriesMarkersPluginApi, ISeriesPrimitive, LineWidth, Logical,
  SeriesAttachedParameter, SeriesMarker, Time, UTCTimestamp,
} from 'lightweight-charts'
import type { BandValue, IndicatorPayload, PlotPayload, PlotValue, StructOverlayPayload, StructureValue } from '../../types/indicator'

const STYLES = { solid: LineStyle.Solid, dashed: LineStyle.Dashed, dotted: LineStyle.Dotted }
const seriesOptions = { lastValueVisible: false, priceLineVisible: false }
const transparency = (color: string, alpha: string) => `#${color.slice(1, 7)}${alpha}`
const pointTime = (timestamp: number) => (timestamp / 1000) as UTCTimestamp
type PriceSeries = ISeriesApi<'Candlestick'> | ISeriesApi<'Line'>
type GraphSeries = ISeriesApi<'Line'> | ISeriesApi<'Area'> | ISeriesApi<'Histogram'>
type Point = { time: UTCTimestamp; value: PlotValue; color?: string | null }
const isBand = (point: PlotValue): point is BandValue => !!point && typeof point === 'object' && 'upper' in point
const isStructure = (point: PlotValue): point is StructureValue => !!point && typeof point === 'object' && 'start' in point
type Layer = {
  pane: string
  plot: PlotPayload
  timestamps: number[]
  series: GraphSeries[]
  update: (plot: PlotPayload, points: Point[]) => void
  append?: (point: Point, historical: boolean) => void
  last?: number
  detach?: () => void
}

const DISPLAY_LIMIT = 4000

function replacePoint(points: Point[], point: Point) {
  const last = points.at(-1)?.time
  if (last === undefined || point.time > last) points.push(point)
  else if (point.time === last) points[points.length - 1] = point
  else {
    let left = 0, right = points.length
    while (left < right) {
      const middle = (left + right) >>> 1
      if (points[middle].time < point.time) left = middle + 1
      else right = middle
    }
    if (points[left]?.time === point.time) points[left] = point
  }
}

/** Render bounded slices on the native time scale; dense buckets retain both vertical extremes. */
class LineViewport implements ISeriesPrimitive {
  private points: Point[] = []
  private levels = new Map<number, Int32Array>()
  private plot?: PlotPayload
  private repaint?: () => void

  constructor(private chart: IChartApi, private price: PriceSeries) {}

  attached({ requestUpdate }: SeriesAttachedParameter) { this.repaint = requestUpdate }
  detached() { this.repaint = undefined }

  update(plot: PlotPayload, points: Point[]) {
    this.plot = plot
    this.points = points
    this.levels.clear()
    this.repaint?.()
  }

  append(point: Point) {
    replacePoint(this.points, point)
    this.levels.clear()
    this.repaint?.()
  }

  private boundary(time: number) {
    let low = 0, high = this.points.length
    while (low < high) {
      const mid = (low + high) >>> 1
      if (this.points[mid].time < time) low = mid + 1
      else high = mid
    }
    return low
  }

  private extrema(stride: number, group: number) {
    let level = this.levels.get(stride)
    if (!level) {
      level = new Int32Array(Math.ceil(this.points.length / stride) * 3).fill(-2)
      this.levels.set(stride, level)
    }
    const offset = group * 3
    if (level[offset] === -2) {
      const start = group * stride, end = Math.min(this.points.length, start + stride)
      let low = -1, high = -1, gap = -1
      for (let i = start; i < end; i++) {
        const value = this.points[i].value
        if (typeof value !== 'number') { if (gap === -1) gap = i; continue }
        if (low === -1 || value < Number(this.points[low].value)) low = i
        if (high === -1 || value > Number(this.points[high].value)) high = i
      }
      level[offset] = low
      level[offset + 1] = high
      level[offset + 2] = gap
    }
    return [level[offset], level[offset + 1], level[offset + 2]]
  }

  private visit(from: number, to: number, stride: number, includeEdge: boolean, visit: (point: Point, index: number) => void) {
    for (let start = from; start < to;) {
      const group = Math.floor(start / stride)
      const end = Math.min(to, (group + 1) * stride)
      if (stride === 1 || !includeEdge && (start !== group * stride || end !== (group + 1) * stride)) {
        for (let index = start; index < end; index++) visit(this.points[index], index)
      } else {
        const indexes = this.extrema(stride, group).sort((a, b) => a - b)
        indexes.forEach((index, i) => { if (index >= 0 && index !== indexes[i - 1]) visit(this.points[index], index) })
      }
      start = end
    }
  }

  autoscaleInfo(start: Logical, end: Logical) {
    const scale = this.chart.timeScale()
    const startX = scale.logicalToCoordinate(start), endX = scale.logicalToCoordinate(end)
    const first = startX == null ? null : scale.coordinateToTime(startX)
    const last = endX == null ? null : scale.coordinateToTime(endX)
    if (typeof first !== 'number' || typeof last !== 'number') return null
    const from = this.boundary(first), to = Math.min(this.points.length, this.boundary(last) + 1)
    const stride = 2 ** Math.max(0, Math.floor(Math.log2(Math.max(1, (to - from) / 128))))
    let minValue = Infinity, maxValue = -Infinity
    this.visit(from, to, stride, false, ({ value }) => {
      if (typeof value === 'number') { minValue = Math.min(minValue, value); maxValue = Math.max(maxValue, value) }
    })
    return Number.isFinite(minValue) ? { priceRange: { minValue, maxValue } } : null
  }

  private readonly view: ReturnType<NonNullable<ISeriesPrimitive['paneViews']>>[number] = {
    zOrder: () => 'normal',
    renderer: () => ({
      draw: (target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        const scale = this.chart.timeScale()
        const visible = scale.getVisibleRange(), plot = this.plot
        if (!plot || !visible || typeof visible.from !== 'number' || typeof visible.to !== 'number') return
        const from = Math.max(0, this.boundary(visible.from) - 1), to = Math.min(this.points.length, this.boundary(visible.to) + 2)
        if (from >= to || !mediaSize.width) return
        const stride = 2 ** Math.max(0, Math.ceil(Math.log2(Math.max(1, (to - from) / mediaSize.width))))
        const first = Math.floor(from / stride) * stride, last = Math.min(this.points.length, Math.ceil(to / stride) * stride) - 1
        const firstTime = this.points[first].time
        const firstIndex = scale.timeToIndex(firstTime), lastIndex = scale.timeToIndex(this.points[last].time)
        const x0 = firstIndex != null && lastIndex != null && lastIndex - firstIndex === last - first
          ? scale.timeToCoordinate(firstTime) : null
        const dx = scale.options().barSpacing
        context.save()
        context.lineWidth = plot.lineWidth
        context.strokeStyle = plot.color
        context.setLineDash(plot.lineStyle === 'dashed' ? [5, 4] : plot.lineStyle === 'dotted' ? [2, 3] : [])
        context.beginPath()
        let started = false, currentColor = plot.color, previous: { x: number; y: number } | undefined
        this.visit(from, to, stride, true, (point, index) => {
          const x = x0 != null ? x0 + (index - first) * dx : scale.timeToCoordinate(point.time)
          const y = typeof point.value === 'number' ? this.price.priceToCoordinate(point.value) : null
          if (x == null || y == null) { started = false; previous = undefined; return }
          const color = point.color ?? plot.color
          if (color !== currentColor) {
            context.stroke()
            context.beginPath()
            context.strokeStyle = currentColor = color
            if (previous) context.moveTo(previous.x, previous.y)
          }
          if (started) context.lineTo(x, y)
          else context.moveTo(x, y)
          previous = { x, y }
          started = true
        })
        context.stroke()
        context.restore()
      }),
    }),
  }

  paneViews() { return [this.view] }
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

  append(point: Point) {
    replacePoint(this.points, point)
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
        const visible = scale.getVisibleRange()
        const first = typeof visible?.from === 'number' ? visible.from : -Infinity
        const last = typeof visible?.to === 'number' ? visible.to : Infinity
        let begin = 0, end = this.points.length
        while (begin < end) {
          const middle = (begin + end) >>> 1
          if (this.points[middle].time < first) begin = middle + 1
          else end = middle
        }
        for (let index = Math.max(0, begin - 1); index < this.points.length; index++) {
          const { time, value } = this.points[index]
          const x = scale.timeToCoordinate(time)
          if (x == null || (left != null && x < left - spacing) || (right != null && x > right + spacing)
            || !isBand(value)) {
            fill()
            continue
          }
          const upper = this.line.priceToCoordinate(value.upper)
          const lower = this.line.priceToCoordinate(value.lower)
          if (upper == null || lower == null) fill()
          else patch.push({ x, upper, lower })
          if (time > last) break
        }
        fill()
        context.restore()
      }),
    }),
  }

  paneViews() { return [this.view] }
}

class GeometryLayer implements ISeriesPrimitive {
  private shapes: StructOverlayPayload = { boxes: [], segments: [] }
  private latest?: UTCTimestamp
  private repaint?: () => void
  private ribbon = false

  constructor(private chart: IChartApi, private price: Pick<PriceSeries, 'priceToCoordinate'>) {}
  attached({ requestUpdate }: SeriesAttachedParameter) { this.repaint = requestUpdate }
  detached() { this.repaint = undefined }

  update(plot: PlotPayload, points: Point[]) {
    const boxes = new Map<string, StructOverlayPayload['boxes'][number]>()
    const segments: StructOverlayPayload['segments'] = []
    this.latest = points.at(-1)?.time
    const live = points.at(-1)?.value
    this.ribbon = plot.type === 'zones' && (plot.id === 'fear' || plot.id === 'greed')
    for (const { value } of points) {
      if (!isStructure(value)) continue
      const id = `${plot.id}:${value.start}:${value.first}:${value.second}`
      if (plot.type === 'zones') boxes.set(id, {
        id, start_ts: value.start, end_ts: value === live && !this.ribbon ? null : value.end,
        top_price: Math.max(value.first, value.second), bottom_price: Math.min(value.first, value.second),
        fill_color: transparency(plot.color, this.ribbon ? '15' : '2d'), border_color: plot.color,
        label: value === live && !this.ribbon ? plot.title : undefined,
      })
      else segments.push({
        id: `${id}:${value.end}`, p1: { timestamp: value.start, price: value.first }, p2: { timestamp: value.end, price: value.second },
        style: plot.lineStyle, color: plot.color, width: plot.lineWidth,
      })
    }
    this.shapes = { boxes: [...boxes.values()], segments }
    this.repaint?.()
  }

  private view: ReturnType<NonNullable<ISeriesPrimitive['paneViews']>>[number] = {
    zOrder: () => this.ribbon ? 'bottom' : 'normal',
    renderer: () => ({
      draw: (target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        const scale = this.chart.timeScale()
        const x = (timestamp: number) => scale.timeToCoordinate(pointTime(timestamp))
        const y = (price: number) => this.price.priceToCoordinate(price)
        context.save()
        context.lineWidth = 1
        context.font = '10px Inter, sans-serif'
        for (const box of this.shapes.boxes) {
          const left = x(box.start_ts)
          const right = box.end_ts == null ? this.latest == null ? null : scale.timeToCoordinate(this.latest) : x(box.end_ts)
          const top = this.ribbon ? 0 : y(box.top_price)
          const bottom = this.ribbon ? mediaSize.height : y(box.bottom_price)
          if (left == null || right == null || top == null || bottom == null || right < 0 || left > mediaSize.width) continue
          const halfBar = this.ribbon ? scale.options().barSpacing / 2 : 0
          const width = Math.max(1, right - left + 2 * halfBar)
          context.fillStyle = box.fill_color
          context.strokeStyle = box.border_color
          context.fillRect(left - halfBar, top, width, bottom - top)
          if (this.ribbon) continue
          context.strokeRect(left, top, width, bottom - top)
          if (box.label) {
            context.fillStyle = box.border_color
            context.fillText(box.label, Math.max(2, left + 4), top - 4)
          }
        }
        for (const segment of this.shapes.segments) {
          const left = x(segment.p1.timestamp), right = x(segment.p2.timestamp)
          const y1 = y(segment.p1.price), y2 = y(segment.p2.price)
          if (left == null || right == null || y1 == null || y2 == null || right < 0 || left > mediaSize.width) continue
          context.strokeStyle = segment.color
          context.lineWidth = segment.width
          context.setLineDash(segment.style === 'dashed' ? [5, 4] : segment.style === 'dotted' ? [2, 3] : [])
          context.beginPath()
          context.moveTo(left, y1)
          context.lineTo(right, y2)
          context.stroke()
        }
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
  private markerPoints = new Map<string, SeriesMarker<Time>>()

  constructor(private chart: IChartApi) {}

  private create(pane: string, plot: PlotPayload, price: PriceSeries, scaleId: string) {
    const place = pane === 'main' ? price.getPane().paneIndex() : this.panes.get(pane)!.paneIndex()
    if (pane === 'main' && plot.type === 'line' && !plot.separate_scale && plot.data.length > DISPLAY_LIMIT) {
      const viewport = new LineViewport(this.chart, price)
      price.attachPrimitive(viewport)
      return {
        series: [],
        detach: () => price.detachPrimitive(viewport),
        update: (next: PlotPayload, points: Point[]) => viewport.update(next, points),
        append: (point: Point) => viewport.append(point),
      }
    }
    if (plot.type === 'band') {
      const upper = this.chart.addSeries(LineSeries, seriesOptions, place)
      const lower = this.chart.addSeries(LineSeries, seriesOptions, place)
      const fill = new BandFill(this.chart, upper)
      upper.attachPrimitive(fill)
      const bandPoint = ({ time, value, color }: Point, side: 'upper' | 'lower') =>
        isBand(value) ? { time, value: value[side], color: color ?? undefined } : { time }
      return {
        series: [upper, lower],
        append: (point: Point, historical: boolean) => {
          upper.update(bandPoint(point, 'upper'), historical)
          lower.update(bandPoint(point, 'lower'), historical)
          fill.append(point)
        },
        update: (next: PlotPayload, points: Point[]) => {
          upper.applyOptions(lineOptions(next))
          lower.applyOptions(lineOptions(next))
          const bandPoints = (side: 'upper' | 'lower') => points.map((point) => bandPoint(point, side))
          upper.setData(bandPoints('upper'))
          lower.setData(bandPoints('lower'))
          fill.update(points, next.color)
        },
      }
    }
    if (plot.type === 'segments' || plot.type === 'zones') {
      const subSeries = pane === 'main' ? undefined : this.chart.addSeries(LineSeries, { ...seriesOptions, lineVisible: false }, place)
      const host = subSeries ?? price
      const geometry = new GeometryLayer(this.chart, host)
      host.attachPrimitive(geometry)
      return {
        series: subSeries ? [subSeries] : [],
        detach: () => host.detachPrimitive(geometry),
        update: (next: PlotPayload, points: Point[]) => {
          if (subSeries) {
            const endpoints = new Map<UTCTimestamp, number>()
            for (const { value } of points) {
              if (!isStructure(value)) continue
              endpoints.set(pointTime(value.start), value.first)
              endpoints.set(pointTime(value.end), value.second)
            }
            subSeries.setData([...endpoints].sort(([left], [right]) => left - right).map(([time, value]) => ({ time, value })))
          }
          geometry.update(next, points)
        },
      }
    }
    if (plot.type === 'histogram') {
      const series = this.chart.addSeries(HistogramSeries, { ...seriesOptions, title: plot.title }, place)
      let maximum = 0
      let style = plot
      const pointData = ({ time, value, color }: Point) => {
        if (typeof value !== 'number') return { time }
        const base = value < 0 ? style.negative_color ?? style.color : style.color
        const alpha = maximum ? Math.round(75 + 180 * Math.min(1, Math.abs(value) / maximum)).toString(16).padStart(2, '0') : null
        return { time, value, color: color ?? (alpha ? transparency(base, alpha) : base) }
      }
      return {
        series: [series],
        append: (point: Point, historical: boolean) => series.update(pointData(point), historical),
        update: (next: PlotPayload, points: Point[]) => {
          series.applyOptions({ color: next.color })
          style = next
          maximum = next.graduated ? points.reduce((peak, { value }) =>
            typeof value === 'number' ? Math.max(peak, Math.abs(value)) : peak, 0) : 0
          series.setData(points.map(pointData))
        },
      }
    }
    if (plot.type === 'area') {
      const series = this.chart.addSeries(AreaSeries, { ...seriesOptions, title: plot.title }, place)
      const pointData = ({ time, value, color }: Point) => typeof value === 'number'
        ? { time, value, lineColor: color ?? undefined,
          topColor: color ? transparency(color, '60') : undefined, bottomColor: color ? transparency(color, '08') : undefined } : { time }
      return {
        series: [series],
        append: (point: Point, historical: boolean) => series.update(pointData(point), historical),
        update: (next: PlotPayload, points: Point[]) => {
          const { color, ...line } = lineOptions(next)
          series.applyOptions({ ...line, lineColor: color, topColor: transparency(color, '60'), bottomColor: transparency(color, '08') })
          series.setData(points.map(pointData))
        },
      }
    }
    const series = this.chart.addSeries(LineSeries, { ...seriesOptions, title: plot.title,
      ...(plot.separate_scale ? { priceScaleId: scaleId } : {}) }, place)
    const pointData = ({ time, value, color }: Point) => typeof value === 'number'
      ? { time, value, color: color ?? undefined } : { time }
    return {
      series: [series],
      append: (point: Point, historical: boolean) => series.update(pointData(point), historical),
      update: (next: PlotPayload, points: Point[]) => {
        series.applyOptions(lineOptions(next))
        series.setData(points.map(pointData))
      },
    }
  }

  reconcile(payloads: IndicatorPayload[], available: Set<number>, price: PriceSeries, hideSubpanes = false) {
    const present = new Set<string>()
    const usedPanes = new Set<string>()
    this.markerPoints.clear()
    for (const payload of payloads) {
      for (const plot of payload.plots) {
        const identity = payload.instance_id ?? payload.indicator_id
        const id = `${identity}:${plot.id}`
        const pane = plot.pane === 'main' && payload.overlay ? 'main' : `${identity}:${plot.pane}`
        if (hideSubpanes && pane !== 'main') continue
        if (plot.type === 'marker') {
          if (pane !== 'main') continue
          payload.timestamps.forEach((stamp, index) => {
            if (plot.data[index] === true && available.has(stamp)) {
              this.markerPoints.set(`${id}:${stamp}`, { time: pointTime(stamp), position: plot.position ?? 'belowBar',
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
        if (layer && (layer.plot.type !== plot.type || layer.pane !== pane || layer.plot.separate_scale !== plot.separate_scale || layer.detach && this.markerSeries !== price
          || pane === 'main' && plot.type === 'line' && (layer.plot.data.length > DISPLAY_LIMIT) !== (plot.data.length > DISPLAY_LIMIT))) {
          layer.detach?.()
          layer.series.forEach((series) => this.chart.removeSeries(series))
          layer = undefined
        }
        usedPanes.add(pane)
        present.add(id)
        if (layer && this.available === available && layer.timestamps === payload.timestamps && layer.plot.data === plot.data
          && layer.plot.colors === plot.colors && layer.plot.color === plot.color && layer.plot.negative_color === plot.negative_color
          && layer.plot.lineWidth === plot.lineWidth && layer.plot.lineStyle === plot.lineStyle
          && layer.plot.graduated === plot.graduated) continue
        const next = layer ?? this.create(pane, plot, price, `external:${id}`)
        next.update(plot, payload.timestamps.flatMap((stamp, index) => available.has(stamp)
          ? [{ time: pointTime(stamp), value: plot.data[index], color: plot.colors?.[index] }] : []))
        this.layers.set(id, { ...next, pane, plot, timestamps: payload.timestamps, last: payload.timestamps.at(-1) })
      }
    }
    for (const [id, layer] of this.layers) {
      if (!present.has(id)) {
        layer.detach?.()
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
    this.paintMarkers(price)
    this.available = available
  }

  private paintMarkers(price: PriceSeries) {
    if (this.markerPoints.size) {
      if (!this.markers) this.markers = createSeriesMarkers(price, [], { autoScale: false })
      this.markers.setMarkers([...this.markerPoints.values()].sort((a, b) => Number(a.time) - Number(b.time)))
    } else if (this.markers) {
      this.markers.setMarkers([])
    }
  }

  append(stamp: number, updates: { instance: string; plot: PlotPayload; value: PlotValue }[], price: PriceSeries) {
    let markersChanged = false
    for (const { instance, plot, value } of updates) {
      const id = `${instance}:${plot.id}`
      if (plot.type === 'marker' && plot.pane === 'main') {
        const key = `${id}:${stamp}`
        if (value === true && !this.markerPoints.has(key)) {
          this.markerPoints.set(key, { time: pointTime(stamp), position: plot.position ?? 'belowBar',
            shape: plot.shape ?? 'arrowUp', color: plot.color, text: plot.text })
          markersChanged = true
        } else if (value !== true && this.markerPoints.delete(key)) {
          markersChanged = true
        }
        continue
      }
      const layer = this.layers.get(id)
      if (layer?.append) {
        layer.append({ time: pointTime(stamp), value }, layer.last !== undefined && stamp < layer.last)
        layer.last = Math.max(stamp, layer.last ?? stamp)
      }
    }
    if (markersChanged) this.paintMarkers(price)
  }

  clear(price: PriceSeries) {
    this.reconcile([], new Set(), price)
    this.markers?.detach()
    this.markers = undefined
  }

}
