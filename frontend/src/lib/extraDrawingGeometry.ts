import type { Drawing, DrawingPoint } from './chartDrawings'
import type { KLineItem } from '../types'
import { toChartTime } from './chartSync'

type Pixel = { x: number; y: number }
type Path = { points: Pixel[]; closed?: true; fill?: true }
type Label = { point: Pixel; text: string; pill?: true }
type Geometry = { paths: Path[]; labels: Label[] }

const ratios = [0, .236, .382, .5, .618, .786, 1, 1.272, 1.618, 2.618]
const levels = (x: number, y: number) => ({ x, y })
const number = (value: number) => new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 }).format(value)

export function extraGeometry(drawing: Drawing, anchors: DrawingPoint[], project: (point: DrawingPoint) => Pixel | null,
  priceY: (value: number) => number | null, width: number, height: number, getBars: () => readonly KLineItem[]): Geometry | null {
  const projected = anchors.map(project)
  const [a, b, c] = projected
  if (!a || 'end' in drawing && !b) return null
  const paths: Path[] = [], labels: Label[] = []
  const line = (...points: Pixel[]) => paths.push({ points })
  const rectangle = (x1: number, y1: number, x2: number, y2: number) => paths.push({
    points: [levels(x1, y1), levels(x2, y1), levels(x2, y2), levels(x1, y2)], closed: true, fill: true,
  })
  const title = (point: Pixel, text: string, pill?: true) => labels.push({ point, text, pill })
  const along = (from: Pixel, to: Pixel, factor: number): Pixel =>
    levels(from.x + (to.x - from.x) * factor, from.y + (to.y - from.y) * factor)
  const edge = (from: Pixel, to: Pixel, x: number) => to.x === from.x
    ? levels(x, x === 0 ? 0 : height) : along(from, to, (x - from.x) / (to.x - from.x))
  const arrow = (from: Pixel, to: Pixel) => {
    const angle = Math.atan2(to.y - from.y, to.x - from.x)
    line(from, to)
    line(levels(to.x - 9 * Math.cos(angle - .46), to.y - 9 * Math.sin(angle - .46)), to,
      levels(to.x - 9 * Math.cos(angle + .46), to.y - 9 * Math.sin(angle + .46)))
  }
  const vertical = (x: number) => line(levels(x, 0), levels(x, height))
  const horizontal = (y: number) => line(levels(0, y), levels(width, y))

  switch (drawing.kind) {
    case 'vertical': vertical(a.x); break
    case 'horizontalRay': line(a, levels(width, a.y)); break
    case 'crossLine': vertical(a.x); horizontal(a.y); break
    case 'text':
    case 'note':
    case 'icon':
      if (drawing.label) title(a, drawing.label, drawing.kind === 'note' ? true : undefined)
      break
    case 'priceLabel': title(a, number(drawing.start.price), true); line(a, levels(a.x + 7, a.y)); break
    case 'arrowUp': arrow(levels(a.x, a.y + 22), a); break
    case 'arrowDown': arrow(levels(a.x, a.y - 22), a); break
    case 'anchoredVwap': {
      let total = 0, volume = 0
      const points: Pixel[] = []
      for (const bar of getBars()) {
        const time = toChartTime(bar)
        if (time < drawing.start.time) continue
        if (bar.volume > 0) {
          total += (bar.high + bar.low + bar.close) / 3 * bar.volume
          volume += bar.volume
        }
        const point = volume ? project({ time, price: total / volume }) : null
        if (point && point.x >= -16 && point.x <= width + 16) points.push(point)
      }
      if (points.length) {
        paths.push({ points })
        title(points[0], 'AVWAP')
      }
      break
    }
    default: {
      if (!b || !('end' in drawing)) return null
      const dx = b.x - a.x
      const dy = b.y - a.y
      const change = drawing.end.price - drawing.start.price
      const pct = drawing.start.price ? change / drawing.start.price * 100 : null
      const changeText = `${change >= 0 ? '+' : ''}${number(change)}${pct === null ? '' : ` (${pct.toFixed(2)}%)`}`
      const seconds = Math.abs(drawing.end.time - drawing.start.time)
      const time = seconds >= 86400 ? `${number(seconds / 86400)}d` : seconds >= 3600 ? `${number(seconds / 3600)}h` : `${number(seconds / 60)}m`
      const mid = along(a, b, .5)
      switch (drawing.kind) {
        case 'arrow': arrow(a, b); break
        case 'extended':
          if (!dx) vertical(a.x)
          else line(edge(a, b, 0), edge(a, b, width))
          break
        case 'infoLine':
        case 'angle':
        case 'forecast':
          arrow(a, b)
          if (drawing.kind === 'angle') {
            line(a, levels(b.x, a.y))
            title(mid, `${(-Math.atan2(dy, Math.abs(dx)) * 180 / Math.PI).toFixed(1)}°`, true)
          } else title(mid, `${changeText} · ${time}`, true)
          break
        case 'rectangleRange':
        case 'datePriceRange':
          rectangle(a.x, a.y, b.x, b.y)
          title(mid, `${changeText} · ${time}`, true)
          break
        case 'dateRange':
          rectangle(a.x, 0, b.x, height)
          title(levels(mid.x, height - 24), time, true)
          break
        case 'priceRange':
          rectangle(a.x, a.y, Math.abs(dx) < 18 ? a.x + 36 : b.x, b.y)
          title(mid, changeText, true)
          break
        case 'triangle':
          if (c) paths.push({ points: [a, b, c], closed: true, fill: true })
          else line(a, b)
          break
        case 'gannBox':
          rectangle(a.x, a.y, b.x, b.y)
          for (const ratio of [.25, .5, .75]) {
            const mark = along(a, b, ratio)
            line(levels(mark.x, a.y), levels(mark.x, b.y))
            line(levels(a.x, mark.y), levels(b.x, mark.y))
          }
          line(a, b)
          line(levels(a.x, b.y), levels(b.x, a.y))
          break
        case 'gannFan':
          if (!dx) { vertical(a.x); break }
          for (const [rise, run] of [[1, 8], [1, 4], [1, 3], [1, 2], [1, 1], [2, 1], [3, 1], [4, 1], [8, 1]]) {
            const point = levels(b.x, a.y + dy * rise / run)
            line(a, edge(a, point, dx > 0 ? width : 0))
            if (point.y >= 0 && point.y <= height) title(point, `${rise}×${run}`)
          }
          break
        case 'regressionTrend': {
          const first = Math.min(drawing.start.time, drawing.end.time)
          const last = Math.max(drawing.start.time, drawing.end.time)
          const bars = getBars().filter((bar) => { const time = toChartTime(bar); return time >= first && time <= last })
          const count = bars.length
          if (count < 2) { line(a, b); break }
          const meanX = (count - 1) / 2
          const meanY = bars.reduce((sum, bar) => sum + bar.close, 0) / count
          const length = count * (count * count - 1) / 12
          const slope = bars.reduce((sum, bar, index) => sum + (index - meanX) * (bar.close - meanY), 0) / length
          const estimate = (index: number) => meanY + slope * (index - meanX)
          const deviation = Math.sqrt(bars.reduce((sum, bar, index) => sum + (bar.close - estimate(index)) ** 2, 0) / count)
          for (const factor of [-2, 0, 2]) {
            const start = project({ time: toChartTime(bars[0]), price: estimate(0) + factor * deviation })
            const end = project({ time: toChartTime(bars[count - 1]), price: estimate(count - 1) + factor * deviation })
            if (start && end) line(start, end)
          }
          break
        }
        case 'circle':
        case 'ellipse': {
          const radius = Math.hypot(dx, dy)
          const center = drawing.kind === 'circle' ? a : mid
          const rx = drawing.kind === 'circle' ? radius : Math.max(1, Math.abs(dx) / 2)
          const ry = drawing.kind === 'circle' ? radius : Math.max(1, Math.abs(dy) / 2)
          const points = Array.from({ length: 48 }, (_, index) => {
            const radians = 2 * Math.PI * index / 48
            return levels(center.x + rx * Math.cos(radians), center.y + ry * Math.sin(radians))
          })
          paths.push({ points, closed: true, fill: true })
          break
        }
        case 'path':
        case 'brush':
        case 'highlighter':
        case 'elliottImpulse':
        case 'elliottCorrection':
        case 'xabcd':
        case 'abcd':
        case 'headShoulders': {
          const points = projected.filter((point): point is Pixel => !!point)
          line(...points)
          const tokens = drawing.kind === 'elliottImpulse' ? ['', '1', '2', '3', '4', '5'] :
            drawing.kind === 'elliottCorrection' ? ['', 'A', 'B', 'C'] :
              drawing.kind === 'xabcd' ? ['X', 'A', 'B', 'C', 'D'] :
                drawing.kind === 'abcd' ? ['A', 'B', 'C', 'D'] :
                  drawing.kind === 'headShoulders' ? ['LS', '', 'H', '', 'RS'] : []
          tokens.forEach((token, index) => { if (token && projected[index]) title(projected[index]!, token, true) })
          if (drawing.kind === 'headShoulders' && projected[1] && projected[3]) line(projected[1], projected[3])
          break
        }
        case 'fibExtension':
          line(a, b)
          if (c && drawing.third) {
            line(b, c)
            for (const ratio of ratios) {
              const y = priceY(drawing.third.price + change * ratio)
              if (y == null) continue
              line(levels(c.x, y), levels(width, y))
              title(levels(Math.max(5, c.x), y), `${number(ratio * 100)}%`)
            }
          }
          break
        case 'fibTime':
          if (Math.abs(dx) > 0) for (const n of [0, 1, 2, 3, 5, 8, 13, 21, 34, 55]) {
            const x = a.x + dx * n
            if (x < 0 || x > width) continue
            vertical(x)
            title(levels(x, height - 12), String(n))
          }
          break
        case 'fibFan':
          for (const ratio of ratios.slice(2, 7)) {
            if (!dx) break
            const endpoint = levels(b.x, a.y + dy * ratio)
            line(a, edge(a, endpoint, dx > 0 ? width : 0))
            title(endpoint, `${number(ratio * 100)}%`)
          }
          break
        case 'pitchfork':
          if (!c) { line(a, b); break }
          {
            const center = along(b, c, .5)
            const vector = levels(center.x - a.x, center.y - a.y)
            const direction = vector.x >= 0 ? width : 0
            for (const point of [a, b, c]) {
              const to = levels(point.x + vector.x, point.y + vector.y)
              line(point, vector.x ? edge(point, to, direction) : levels(point.x, vector.y < 0 ? 0 : height))
            }
            line(b, c)
          }
          break
        case 'fibChannel':
        case 'disjointChannel':
        case 'flatChannel':
          line(a, b)
          if (c && dx) {
            if (drawing.kind === 'flatChannel') line(levels(a.x, c.y), levels(b.x, c.y))
            else {
              const offset = c.y - a.y - dy * (c.x - a.x) / dx
              for (const ratio of drawing.kind === 'fibChannel' ? ratios.slice(1) : [1]) {
                const y = a.y + offset * ratio
                line(levels(a.x, y), levels(b.x, y + dy))
                if (drawing.kind === 'fibChannel') title(levels(b.x, y + dy), `${number(ratio * 100)}%`)
              }
            }
          }
          break
        default: return null
      }
    }
  }
  return { paths, labels }
}
