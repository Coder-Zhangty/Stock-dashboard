import type { IChartApi, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, UTCTimestamp } from 'lightweight-charts'
import type { Timeframe } from '../features/dashboard/chartPeriods'
import { extraGeometry } from './extraDrawingGeometry'
import type { KLineItem } from '../types'

export interface DrawingPoint {
  time: UTCTimestamp
  price: number
}

const SINGLE_TOOLS = {
  horizontal: 'horizontal_line', marker: 'signal_marker', vertical: 'vertical_line', horizontalRay: 'horizontal_ray',
  crossLine: 'cross_line', text: 'text_label', note: 'chart_note', priceLabel: 'price_label',
  arrowUp: 'arrow_up', arrowDown: 'arrow_down', icon: 'chart_icon', anchoredVwap: 'anchored_vwap',
} as const
const MULTI_TOOLS = {
  trend: 'trend_line', rectangle: 'rectangle', ray: 'ray', fibonacci: 'fib_retracement', channel: 'parallel_channel',
  long: 'long_position', short: 'short_position', arrow: 'arrow_line', extended: 'extended_line', infoLine: 'info_line',
  angle: 'trend_angle', circle: 'circle', ellipse: 'ellipse', triangle: 'triangle', path: 'polyline',
  brush: 'brush', highlighter: 'highlighter', fibExtension: 'fib_extension', fibChannel: 'fib_channel',
  fibTime: 'fib_time_zone', fibFan: 'fib_speed_fan', pitchfork: 'pitchfork', disjointChannel: 'disjoint_channel',
  flatChannel: 'flat_channel', rectangleRange: 'rectangle_range', priceRange: 'price_range', dateRange: 'date_range',
  datePriceRange: 'date_price_range', forecast: 'forecast', elliottImpulse: 'elliott_impulse',
  elliottCorrection: 'elliott_correction', xabcd: 'xabcd', abcd: 'abcd', headShoulders: 'head_shoulders',
  gannBox: 'gann_box', gannFan: 'gann_fan', regressionTrend: 'regression_trend',
} as const
type SingleTool = keyof typeof SINGLE_TOOLS
type MultiTool = keyof typeof MULTI_TOOLS
type DrawingGeometry =
  | { kind: SingleTool; start: DrawingPoint }
  | { kind: MultiTool; start: DrawingPoint; end: DrawingPoint; third?: DrawingPoint; more?: DrawingPoint[] }

export type Drawing = DrawingGeometry & {
  id?: string
  label?: string
  style?: { color: string; lineWidth: number; lineStyle: 'solid' | 'dashed' | 'dotted' }
  visible_timeframes?: Timeframe[]
  alert_enabled?: boolean
}
export type DrawingTool = Drawing['kind']

export const DRAWING_TOOLS = { ...SINGLE_TOOLS, ...MULTI_TOOLS }
export const NEEDS_THIRD = new Set<DrawingTool>(['channel', 'long', 'short'])
const THREE_POINTS = new Set<DrawingTool>([...NEEDS_THIRD, 'triangle', 'path', 'fibExtension', 'fibChannel', 'pitchfork', 'disjointChannel', 'flatChannel'])
const POINT_COUNTS: Partial<Record<DrawingTool, number>> = { elliottImpulse: 6, elliottCorrection: 4, xabcd: 5, abcd: 4, headShoulders: 5 }
export const MAX_DRAWING_POINTS = 96
export const isSingleDrawing = (tool: DrawingTool): tool is SingleTool => Object.hasOwn(SINGLE_TOOLS, tool)
export const isFreehandDrawing = (tool: DrawingTool) => tool === 'brush' || tool === 'highlighter'
export const drawingPointCount = (tool: DrawingTool) => isSingleDrawing(tool) ? 1 : THREE_POINTS.has(tool) ? 3 : POINT_COUNTS[tool] ?? 2

export function drawingPoints(drawing: Drawing): DrawingPoint[] {
  if (!('end' in drawing)) return [drawing.start]
  return [drawing.start, drawing.end, ...(drawing.third ? [drawing.third] : []), ...(drawing.more ?? [])]
}

export function createDrawing(kind: DrawingTool, points: readonly DrawingPoint[]): Drawing | undefined {
  const [start, end, third, ...more] = points
  if (!start) return undefined
  if (isSingleDrawing(kind)) return { kind, start }
  if (!end) return undefined
  return { kind, start, end, ...(third ? { third } : {}), ...(more.length ? { more } : {}) }
}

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
  const drawing = value as Drawing
  if (!drawing.kind || !Object.hasOwn(DRAWING_TOOLS, drawing.kind) || ('more' in drawing && drawing.more && !Array.isArray(drawing.more))) return false
  const points = drawingPoints(drawing)
  return points.every(isPoint) && (isFreehandDrawing(drawing.kind)
    ? points.length >= 2 && points.length <= MAX_DRAWING_POINTS : points.length === drawingPointCount(drawing.kind))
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

type Pixel = { x: number; y: number }
const FIBONACCI = [0, .236, .382, .5, .618, .786, 1]
export function segmentHit(cursor: Pixel, a: Pixel, b: Pixel, ray = false) {
  if (!ray && (cursor.x < Math.min(a.x, b.x) - 8 || cursor.x > Math.max(a.x, b.x) + 8
    || cursor.y < Math.min(a.y, b.y) - 8 || cursor.y > Math.max(a.y, b.y) + 8)) return Infinity
  const dx = b.x - a.x, dy = b.y - a.y
  const squared = dx * dx + dy * dy
  if (squared === 0) return Math.hypot(cursor.x - a.x, cursor.y - a.y)
  const projection = ((cursor.x - a.x) * dx + (cursor.y - a.y) * dy) / squared
  if (projection < 0 || !ray && projection > 1) return Infinity
  return Math.abs(dy * (cursor.x - a.x) - dx * (cursor.y - a.y)) / Math.sqrt(squared)
}

export function snapPrice(price: number, pointer: Pixel, x: number | null, values: readonly number[],
  project: (value: number) => number | null, magnet: 'off' | 'weak' | 'strong' = 'weak') {
  if (x == null || magnet === 'off') return price
  let best = magnet === 'strong' ? Infinity : 8, snapped = price
  for (const value of values) {
    const y = project(value)
    if (y == null) continue
    const distance = Math.hypot(pointer.x - x, pointer.y - y)
    if (distance < best) { best = distance; snapped = value }
  }
  return snapped
}

export class ChartDrawingLayer implements ISeriesPrimitive {
  private requestUpdate?: () => void
  private drawings: Drawing[] = []
  private preview: Drawing | null = null
  private measurement?: Drawing
  private selected?: Drawing
  private hovered?: Drawing
  private moving?: Drawing

  constructor(private chart: IChartApi, private series: Pick<ISeriesApi<'Candlestick'>, 'priceToCoordinate'>,
    private bars: () => readonly KLineItem[]) {}

  attached({ requestUpdate }: SeriesAttachedParameter) {
    this.requestUpdate = requestUpdate
  }

  detached() {
    this.requestUpdate = undefined
  }

  setDrawings(drawings: Drawing[]) {
    this.selected = drawings.find((item) => item === this.selected || item.id && item.id === this.selected?.id)
    this.hovered = undefined
    this.drawings = drawings
    this.requestUpdate?.()
  }

  setPreview(preview: Drawing | null) {
    this.preview = preview
    this.requestUpdate?.()
  }

  setMeasurement(measurement?: Drawing) {
    this.measurement = measurement
    this.requestUpdate?.()
  }

  setInteraction(hovered?: Drawing, selected?: Drawing, moving?: Drawing) {
    if (this.hovered === hovered && this.selected === selected && this.moving === moving) return
    this.hovered = hovered
    this.selected = selected
    this.moving = moving
    this.requestUpdate?.()
  }

  private project(point: DrawingPoint): Pixel | null {
    const x = this.x(point.time), y = this.series.priceToCoordinate(point.price)
    return x == null || y == null ? null : { x, y }
  }

  hit(pointer: Pixel, width: number, height: number, handles: Drawing | undefined) {
    if (handles) {
      const anchors = isFreehandDrawing(handles.kind) ? [] : drawingPoints(handles)
      for (let i = 0; i < anchors.length; i++) {
        const a = anchors[i] && this.project(anchors[i]!)
        if (a && Math.hypot(a.x - pointer.x, a.y - pointer.y) <= 8) return { drawing: handles, handle: i }
      }
    }
    let selected: Drawing | undefined
    let best = 6.00001
    for (const drawing of this.drawings) {
      const a = this.project(drawing.start)
      if (!a) continue
      let distance = Infinity
      const paths = extraGeometry(drawing, drawingPoints(drawing), (p) => this.project(p),
        (price) => this.series.priceToCoordinate(price), width, height, this.bars)
      if (paths) {
        for (const path of paths.paths) {
          for (let index = 1; index < path.points.length; index++) {
            distance = Math.min(distance, segmentHit(pointer, path.points[index - 1], path.points[index]))
          }
          if (path.closed && path.points.length) distance = Math.min(distance, segmentHit(pointer, path.points.at(-1)!, path.points[0]))
        }
        for (const { point, text } of paths.labels) {
          if (pointer.x >= point.x - 7 && pointer.x <= point.x + Math.min(235, text.length * 12) + 7) {
            distance = Math.min(distance, Math.abs(pointer.y - point.y + 9))
          }
        }
      } else if (drawing.kind === 'horizontal' && pointer.x >= 0 && pointer.x <= width) distance = Math.abs(pointer.y - a.y)
      else if (drawing.kind === 'marker') distance = Math.hypot(pointer.x - a.x, pointer.y - a.y)
      else if ('end' in drawing) {
        const b = this.project(drawing.end)
        if (!b) continue
        if (drawing.kind === 'rectangle') {
          const top = { x: b.x, y: a.y }, bottom = { x: a.x, y: b.y }
          distance = Math.min(segmentHit(pointer, a, top), segmentHit(pointer, top, b),
            segmentHit(pointer, b, bottom), segmentHit(pointer, bottom, a))
        } else if (drawing.kind === 'fibonacci') {
          const left = Math.min(a.x, b.x), right = Math.max(a.x, b.x)
          if (pointer.x < left || pointer.x > right) continue
          for (const ratio of FIBONACCI) {
            const level = drawing.end.price + ratio * (drawing.start.price - drawing.end.price)
            const y = this.series.priceToCoordinate(level)
            if (y != null) distance = Math.min(distance, Math.abs(pointer.y - y))
          }
        } else if (drawing.kind === 'long' || drawing.kind === 'short') {
          const edge = a.x + (Math.abs(b.x - a.x) || 38)
          distance = segmentHit(pointer, a, { x: edge, y: a.y })
        } else {
          distance = segmentHit(pointer, a, b, drawing.kind === 'ray')
          if (drawing.kind === 'channel' && drawing.third && b.x !== a.x) {
            const c = this.project(drawing.third)
            if (c) {
              const offset = c.y - a.y - (c.x - a.x) * (b.y - a.y) / (b.x - a.x)
              const shiftedA = { x: a.x, y: a.y + offset }, shiftedB = { x: b.x, y: b.y + offset }
              distance = Math.min(distance, segmentHit(pointer, shiftedA, shiftedB), segmentHit(pointer, a, shiftedA),
                segmentHit(pointer, b, shiftedB))
            }
          }
        }
      }
      if (distance <= best) { best = distance; selected = drawing }
    }
    return selected ? { drawing: selected, handle: isSingleDrawing(selected.kind) ? 0 : undefined } : null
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
          const active = drawing === this.selected || drawing === this.hovered || drawing === this.moving
          context.lineWidth = (style?.lineWidth ?? 1.5) + (active ? 1 : 0)
          context.setLineDash(preview || style?.lineStyle === 'dashed' ? [4, 3] : style?.lineStyle === 'dotted' ? [1, 3] : [])
          const geometry = extraGeometry(drawing, drawingPoints(drawing), (point) => this.project(point),
            (price) => this.series.priceToCoordinate(price), mediaSize.width, mediaSize.height, this.bars)
          context.beginPath()
          if (geometry) {
            if (drawing.kind === 'highlighter') {
              context.strokeStyle = `${style?.color ?? '#eab308'}52`
              context.lineWidth = Math.max(10, context.lineWidth * 4)
            }
            context.lineJoin = 'round'
            context.lineCap = 'round'
            for (const path of geometry.paths) {
              const [first, ...points] = path.points
              if (!first) continue
              context.beginPath()
              context.moveTo(first.x, first.y)
              for (const point of points) context.lineTo(point.x, point.y)
              if (path.closed) context.closePath()
              if (path.fill) context.fill()
              context.stroke()
            }
            context.beginPath()
            for (const { point, text, pill } of geometry.labels) {
              context.font = '12px system-ui'
              const width = Math.min(220, context.measureText(text).width)
              const x = Math.max(3, Math.min(point.x + 4, mediaSize.width - width - 10))
              const textY = Math.max(14, Math.min(point.y - 5, mediaSize.height - 3))
              if (pill) {
                context.fillStyle = style?.color ?? '#2563eb'
                context.fillRect(x - 4, textY - 13, width + 8, 18)
              }
              context.fillStyle = pill ? '#fff' : style?.color ?? '#60a5fa'
              context.fillText(text, x, textY, 220)
            }
          } else if (drawing.kind === 'marker') {
            const x = this.x(drawing.start.time)
            if (x == null) return
            context.moveTo(x, y)
            context.lineTo(x + 5, y - 8)
            context.lineTo(x - 5, y - 8)
            context.closePath()
            context.fillStyle = style?.color ?? '#60a5fa'
            context.fill()
          } else if (drawing.kind === 'horizontal') {
            context.moveTo(0, y)
            context.lineTo(mediaSize.width, y)
          } else if ('end' in drawing) {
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
              for (const ratio of FIBONACCI) {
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
          if (active) {
            const anchors = isFreehandDrawing(drawing.kind) ? [] : drawingPoints(drawing)
            context.setLineDash([])
            context.fillStyle = '#191d2a'
            for (const point of anchors) {
              const pixel = point && this.project(point)
              if (!pixel) continue
              context.beginPath()
              context.arc(pixel.x, pixel.y, 4, 0, Math.PI * 2)
              context.fill()
              context.stroke()
            }
          }
          if (drawing.label && !preview && !geometry) {
            const x = drawing.kind === 'horizontal' ? 6 : this.x(drawing.start.time)
            if (x != null) {
              context.font = '11px system-ui'
              context.fillStyle = style?.color ?? '#60a5fa'
              context.fillText(drawing.label, Math.max(5, x + 5), Math.max(13, y - 11), 220)
            }
          }
        }
        context.save()
        this.drawings.forEach((drawing) => render(this.moving && drawing === this.selected ? this.moving : drawing))
        if (this.measurement) render(this.measurement, true)
        if (this.preview) render(this.preview, true)
        context.restore()
      }),
    }),
  }

  paneViews() {
    return [this.view]
  }
}
