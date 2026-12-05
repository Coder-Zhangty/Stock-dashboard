import type { IChartApi, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, UTCTimestamp } from 'lightweight-charts'
import type { PatternMatching, VolumeProfile } from '../types/microstructure'
import type { TradingLine } from '../types/trading'

type Layer = { profile?: VolumeProfile | null; fixed?: [number, number] | null; cone?: PatternMatching | null; latest?: UTCTimestamp; breaks?: number[] }

function drawProfile(context: CanvasRenderingContext2D, width: number, height: number, profile: VolumeProfile,
  y: (price: number) => number | null) {
  const peak = Math.max(...profile.bins.map((bin) => bin.buy_vol + bin.sell_vol))
  const barWidth = Math.min(width * .30, 220)
  const right = width - 4
  const topValue = y(profile.vah_price), bottomValue = y(profile.val_price)
  if (topValue != null && bottomValue != null) {
    context.fillStyle = '#6f89ec14'
    context.fillRect(0, topValue, width, bottomValue - topValue)
  }
  const nodeLabels: { name: string; left: number; level: number; color: string; volume: number }[] = []
  for (const bin of profile.bins) {
    const upper = y(bin.price_high), lower = y(bin.price_low)
    if (upper == null || lower == null || lower < 0 || upper > height) continue
    const buy = bin.buy_vol / peak * barWidth
    const sell = bin.sell_vol / peak * barWidth
    const thickness = Math.max(.35, lower - upper - Math.min(.65, (lower - upper) * .12))
    const valueArea = bin.price_low >= profile.val_price && bin.price_high <= profile.vah_price
    const left = right - buy - sell
    context.fillStyle = valueArea ? '#e7b756d9' : '#e7b75666'
    context.fillRect(left, upper, sell, thickness)
    context.fillStyle = valueArea ? '#6b98f0e0' : '#6b98f06b'
    context.fillRect(right - buy, upper, buy, thickness)
    if (bin.node_type === 'HVN' || bin.node_type === 'LVN') {
      const color = bin.node_type === 'HVN' ? '#f2c979' : '#b0c6ef'
      context.fillStyle = color
      context.fillRect(left - 3, upper, 2, thickness)
      nodeLabels.push({ name: bin.node_type, left, level: (upper + lower) / 2, color, volume: buy + sell })
    }
  }

  const labelRows: number[] = []
  context.font = '600 10px Inter, sans-serif'
  function label(text: string, x: number, level: number, color: string) {
    const row = Math.min(height - 9, Math.max(9, level))
    if (labelRows.some((position) => Math.abs(row - position) < 15)) return
    labelRows.push(row)
    const length = context.measureText(text).width + 10
    const left = Math.max(1, x - length)
    context.fillStyle = '#151825e9'
    context.fillRect(left, row - 7, length, 14)
    context.fillStyle = color
    context.fillText(text, left + 5, row + 3.5)
  }
  for (const [name, price, color] of [
    ['POC', profile.poc_price, '#ff806e'], ['VAH', profile.vah_price, '#94b5ff'], ['VAL', profile.val_price, '#94b5ff'],
  ] as const) {
    const level = y(price)
    if (level == null || level < 0 || level > height) continue
    context.lineWidth = name === 'POC' ? 1.35 : 1
    context.strokeStyle = color
    context.setLineDash(name === 'POC' ? [] : [5, 4])
    context.beginPath()
    context.moveTo(0, level)
    context.lineTo(width, level)
    context.stroke()
    label(name, right - barWidth - 4, level, color)
  }
  context.setLineDash([])
  const highNodes = nodeLabels.filter((node) => node.name === 'HVN').sort((a, b) => b.volume - a.volume).slice(0, 3)
  const lowNodes = nodeLabels.filter((node) => node.name === 'LVN').sort((a, b) => a.volume - b.volume).slice(0, 3)
  for (const node of [...highNodes, ...lowNodes]) label(node.name, node.left - 7, node.level, node.color)
}

export class TerminalOverlay implements ISeriesPrimitive {
  private repaint?: () => void
  private layer: Layer = {}
  private lines: TradingLine[] = []
  private drag?: TradingLine

  constructor(private chart: IChartApi, private series: ISeriesApi<'Candlestick'> | ISeriesApi<'Line'>) {}
  attached({ requestUpdate }: SeriesAttachedParameter) { this.repaint = requestUpdate }
  detached() { this.repaint = undefined }
  setLayer(layer: Layer) { this.layer = layer; this.repaint?.() }
  setLines(lines: TradingLine[]) { this.lines = lines; this.repaint?.() }
  setDrag(line?: TradingLine) { this.drag = line; this.repaint?.() }

  autoscaleInfo(start: Logical, end: Logical) {
    const scale = this.chart.timeScale()
    const latest = this.layer.latest == null ? null : scale.timeToIndex(this.layer.latest)
    const prices = latest != null && latest >= Number(start) && latest <= Number(end) ? this.lines.map((line) => line.price) : []
    const cone = this.layer.cone
    const origin = cone ? scale.timeToIndex((cone.query_end / 1000) as UTCTimestamp) : null
    if (cone && origin != null && Number(origin) >= start && Number(origin) <= end) {
      for (const point of cone.projection_cone) prices.push(point.p25, point.p75)
    }
    return prices.length ? { priceRange: { minValue: Math.min(...prices), maxValue: Math.max(...prices) } } : null
  }

  private view: ReturnType<NonNullable<ISeriesPrimitive['paneViews']>>[number] = {
    zOrder: () => 'top',
    renderer: () => ({
      draw: (target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        const p = this.layer.profile
        const time = this.chart.timeScale()
        const y = (price: number) => this.series.priceToCoordinate(price)
        const width = mediaSize.width
        context.save()
        if (this.layer.breaks?.length) {
          context.strokeStyle = '#8c85b356'
          context.setLineDash([2, 4])
          context.beginPath()
          for (const stamp of this.layer.breaks) {
            const next = time.timeToCoordinate((stamp / 1000) as UTCTimestamp)
            if (next == null) continue
            const x = next - time.options().barSpacing / 2
            if (x < 0 || x > width) continue
            context.moveTo(x, 0)
            context.lineTo(x, mediaSize.height)
          }
          context.stroke()
          context.setLineDash([])
        }
        if (this.layer.fixed) {
          const [start, end] = this.layer.fixed.map((stamp) => time.timeToCoordinate((stamp / 1000) as UTCTimestamp))
          if (start != null && end != null) {
            context.fillStyle = '#b2a6e415'
            context.fillRect(Math.min(start, end), 0, Math.abs(end - start), mediaSize.height)
          }
        }
        if (p) drawProfile(context, width, mediaSize.height, p, y)
        const cone = this.layer.cone
        const last = cone ? time.timeToCoordinate((cone.query_end / 1000) as UTCTimestamp) : null
        if (cone && last != null && cone.projection_cone.length) {
          const dx = time.options().barSpacing
          const origin = y(cone.last_price)
          const values = cone.projection_cone.map((point) => ({
            x: last + point.step * dx, upper: y(point.p75), center: y(point.p50_median), lower: y(point.p25),
          }))
          if (origin != null && values.every((point) => point.upper != null && point.lower != null && point.center != null)) {
            context.beginPath()
            context.moveTo(last, origin)
            for (const point of values) context.lineTo(point.x, point.upper!)
            for (const point of [...values].reverse()) context.lineTo(point.x, point.lower!)
            context.closePath()
            context.fillStyle = '#9477d840'
            context.fill()
            context.beginPath()
            context.moveTo(last, origin)
            for (const point of values) context.lineTo(point.x, point.center!)
            context.setLineDash([5, 4])
            context.strokeStyle = '#c8aaf5'
            context.lineWidth = 1.5
            context.stroke()
            context.setLineDash([])
          }
        }
        context.font = '11px Inter, sans-serif'
        for (const line of this.lines) {
          const active = this.drag?.id === line.id ? this.drag : line
          const level = y(active.price)
          if (level == null || level < 1 || level > mediaSize.height - 1) continue
          context.strokeStyle = line.staged && !this.drag ? `${active.color}a6` : active.color
          context.lineWidth = this.drag?.id === line.id ? 2 : 1
          context.setLineDash([5, 4])
          context.beginPath()
          const strokeY = Math.floor(level) + .5
          context.moveTo(0, strokeY)
          context.lineTo(width, strokeY)
          context.stroke()
          context.setLineDash([])
          const label = `${line.draggable ? '↕ ' : ''}${active.title} · ${Number(active.price.toPrecision(8))}`
          const size = context.measureText(label).width + 12
          context.fillStyle = '#191820ec'
          context.fillRect(Math.max(0, width - size - 6), level - 8, size, 16)
          context.fillStyle = active.color
          context.fillText(label, Math.max(2, width - size), level + 4)
        }
        context.restore()
      }),
    }),
  }
  paneViews() { return [this.view] }
}
