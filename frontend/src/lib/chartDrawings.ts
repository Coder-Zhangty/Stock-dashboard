import type { IChartApi, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, UTCTimestamp } from 'lightweight-charts'
import type { Timeframe } from '../features/dashboard/chartPeriods'

export interface DrawingPoint {
  time: UTCTimestamp
  price: number
}

type DrawingGeometry =
  | { kind: 'horizontal'; start: DrawingPoint }
  | { kind: 'trend' | 'rectangle' | 'ray' | 'fibonacci' | 'channel' | 'long' | 'short'; start: DrawingPoint; end: DrawingPoint; third?: DrawingPoint }

export type Drawing = DrawingGeometry & {
  id?: string
  style?: { color: string; lineWidth: number; lineStyle: 'solid' | 'dashed' | 'dotted' }
  visible_timeframes?: Timeframe[]
  alert_enabled?: boolean
}
export type DrawingTool = Drawing['kind']

export const DRAWING_TOOLS = {
  horizontal: 'horizontal_line', trend: 'trend_line', rectangle: 'rectangle', ray: 'ray',
  fibonacci: 'fib_retracement', channel: 'parallel_channel', long: 'long_position', short: 'short_position',
} as const
export const NEEDS_THIRD = new Set<DrawingTool>(['channel', 'long', 'short'])

export function validPosition(tool: DrawingTool, entry: number, stop: number, target: number) {
  if (tool === 'long') return stop < entry && entry < target
  if (tool === 'short') return target < entry && entry < stop
  return true
}

function isPoint(value: unknown): value is DrawingPoint {
  if (!value || typeof value !== 'object') return false
  const point = value as Partial<DrawingPoint>
  return Number.isFinite(point.time) && Number.isFinite(point.price)
}

function isDrawing(value: unknown): value is Drawing {
  if (!value || typeof value !== 'object') return false
  const drawing = value as { kind?: DrawingTool; start?: unknown; end?: unknown; third?: unknown }
  return isPoint(drawing.start) && !!drawing.kind && Object.hasOwn(DRAWING_TOOLS, drawing.kind)
    && (drawing.kind === 'horizontal' || (isPoint(drawing.end) && (!NEEDS_THIRD.has(drawing.kind) || isPoint(drawing.third))))
}

const storageKey = (symbol: string) => `trade-dashboard:chart-drawings:${symbol}`

export function readDrawings(symbol: string): Drawing[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey(symbol)) ?? '[]')
    return Array.isArray(value) ? value.filter(isDrawing) : []
  } catch {
    return []
  }
}

export function saveDrawings(symbol: string, drawings: Drawing[]) {
  try {
    localStorage.setItem(storageKey(symbol), JSON.stringify(drawings))
    return true
  } catch {
    return false
  }
}

export class ChartDrawingLayer implements ISeriesPrimitive {
  private requestUpdate?: () => void
  private drawings: Drawing[] = []
  private preview: Drawing | null = null

  constructor(private chart: IChartApi, private series: Pick<ISeriesApi<'Candlestick'>, 'priceToCoordinate'>) {}

  attached({ requestUpdate }: SeriesAttachedParameter) {
    this.requestUpdate = requestUpdate
  }

  detached() {
    this.requestUpdate = undefined
  }

  setDrawings(drawings: Drawing[]) {
    this.drawings = drawings
    this.requestUpdate?.()
  }

  setPreview(preview: Drawing | null) {
    this.preview = preview
    this.requestUpdate?.()
  }

  private x(time: UTCTimestamp) {
    const scale = this.chart.timeScale()
    const index = scale.timeToIndex(time, true)
    return index == null ? null : scale.logicalToCoordinate(Number(index) as Logical)
  }

  private readonly view: ReturnType<NonNullable<ISeriesPrimitive['paneViews']>>[number] = {
    zOrder: () => 'top',
    renderer: () => ({
      draw: (target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        const render = (drawing: Drawing, preview = false) => {
          const y = this.series.priceToCoordinate(drawing.start.price)
          if (y == null) return
          const style = drawing.style
          context.strokeStyle = style?.color ?? '#60a5fa'
          context.fillStyle = `${style?.color ?? '#60a5fa'}30`
          context.lineWidth = style?.lineWidth ?? 1.5
          context.setLineDash(preview || style?.lineStyle === 'dashed' ? [4, 3] : style?.lineStyle === 'dotted' ? [1, 3] : [])
          context.beginPath()
          if (drawing.kind === 'horizontal') {
            context.moveTo(0, y)
            context.lineTo(mediaSize.width, y)
          } else {
            const x = this.x(drawing.start.time)
            const endX = this.x(drawing.end.time)
            const endY = this.series.priceToCoordinate(drawing.end.price)
            if (x == null || endX == null || endY == null) return
            if (drawing.kind === 'long' || drawing.kind === 'short') {
              const target = drawing.third && this.series.priceToCoordinate(drawing.third.price)
              const width = Math.abs(endX - x) || 38
              context.fillStyle = '#dc687b30'
              context.fillRect(x, y, width, endY - y)
              if (target != null) {
                context.fillStyle = '#389d9048'
                context.fillRect(x, y, width, target - y)
                const risk = Math.abs(drawing.start.price - drawing.end.price)
                if (risk) {
                  context.fillStyle = '#c8c8c8'
                  context.font = '12px system-ui'
                  context.fillText(`${(Math.abs(drawing.third!.price - drawing.start.price) / risk).toFixed(2)} R`, x + 4, y - 5)
                }
              }
              context.moveTo(x, y)
              context.lineTo(x + width, y)
            } else if (drawing.kind === 'fibonacci') {
              const left = Math.min(x, endX)
              const right = Math.max(x, endX)
              context.fillStyle = context.strokeStyle
              context.font = '11px system-ui'
              for (const ratio of [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1]) {
                const level = drawing.end.price + ratio * (drawing.start.price - drawing.end.price)
                const levelY = this.series.priceToCoordinate(level)
                if (levelY == null) continue
                context.moveTo(left, levelY)
                context.lineTo(right, levelY)
                context.fillText(`${Number((ratio * 100).toFixed(1))}%`, right + 4, levelY - 3)
              }
            } else if (drawing.kind === 'rectangle') {
              context.rect(x, y, endX - x, endY - y)
              context.fill()
            } else if (drawing.kind === 'ray') {
              const edge = endX < x ? 0 : mediaSize.width
              context.moveTo(x, y)
              context.lineTo(endX === x ? x : edge, endX === x ? (endY < y ? 0 : mediaSize.height) : y + (endY - y) * (edge - x) / (endX - x))
            } else {
              context.moveTo(x, y)
              context.lineTo(endX, endY)
              if (drawing.kind === 'channel' && drawing.third && endX !== x) {
                const thirdX = this.x(drawing.third.time)
                const thirdY = this.series.priceToCoordinate(drawing.third.price)
                if (thirdX != null && thirdY != null) {
                  const offset = thirdY - (y + (thirdX - x) * (endY - y) / (endX - x))
                  context.lineTo(endX, endY + offset)
                  context.lineTo(x, y + offset)
                  context.closePath()
                  context.fill()
                }
              }
            }
          }
          context.stroke()
        }
        context.save()
        this.drawings.forEach((drawing) => render(drawing))
        if (this.preview) render(this.preview, true)
        context.restore()
      }),
    }),
  }

  paneViews() {
    return [this.view]
  }
}
