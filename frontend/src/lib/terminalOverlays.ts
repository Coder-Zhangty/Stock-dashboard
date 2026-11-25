import type { IChartApi, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, UTCTimestamp } from 'lightweight-charts'
import type { PatternMatching, VolumeProfile } from '../types/microstructure'
import type { TradingLine } from '../types/trading'

type Layer = { profile?: VolumeProfile | null; fixed?: [number, number] | null; cone?: PatternMatching | null; latest?: UTCTimestamp }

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
        if (this.layer.fixed) {
          const [start, end] = this.layer.fixed.map((stamp) => time.timeToCoordinate((stamp / 1000) as UTCTimestamp))
          if (start != null && end != null) {
            context.fillStyle = '#b2a6e415'
            context.fillRect(Math.min(start, end), 0, Math.abs(end - start), mediaSize.height)
          }
        }
        if (p) {
          const peak = Math.max(...p.bins.map((bin) => bin.buy_vol + bin.sell_vol))
          const barWidth = Math.min(width * .24, 170)
          const right = width - 4
          for (const bin of p.bins) {
            const upper = y(bin.price_high), lower = y(bin.price_low)
            if (upper == null || lower == null || lower < 0 || upper > mediaSize.height) continue
            const buy = bin.buy_vol / peak * barWidth
            const sell = bin.sell_vol / peak * barWidth
            const height = Math.max(1, lower - upper - 1)
            const valueArea = bin.price_low >= p.val_price && bin.price_high <= p.vah_price
            context.fillStyle = valueArea ? '#4dbaaaaf' : '#4dbaaa64'
            context.fillRect(right - buy - sell, upper, buy, height)
            context.fillStyle = valueArea ? '#d17791af' : '#d1779164'
            context.fillRect(right - sell, upper, sell, height)
            if (bin.node_type) {
              context.fillStyle = bin.node_type === 'POC' ? '#ffcf83' : bin.node_type === 'HVN' ? '#80e9d4' : '#b4b1c4'
              context.fillRect(right - Math.max(2, buy + sell) - 3, upper, 2, height)
            }
          }
        }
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
          context.strokeStyle = active.color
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
