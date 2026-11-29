import type { UTCTimestamp } from 'lightweight-charts'
import type { KLineItem } from '../types'
import type { Timeframe } from '../features/dashboard/chartPeriods'

type ChartCursor = { time: UTCTimestamp; timeframe: Timeframe }

export class ChartSync {
  private listeners = new Map<number, (cursor: ChartCursor | null) => void>()
  private active: number | null = null

  subscribe(id: number, listener: (cursor: ChartCursor | null) => void) {
    this.listeners.set(id, listener)
    return () => {
      if (this.active === id) this.publish(id, null)
      this.listeners.delete(id)
    }
  }

  publish(id: number, cursor: ChartCursor | null) {
    if (cursor === null && this.active !== id) return
    this.active = cursor ? id : null
    for (const [target, listener] of this.listeners) if (target !== id) listener(cursor)
  }
}

export function toChartTime(date: string | KLineItem): UTCTimestamp {
  if (typeof date !== 'string') {
    if (date.timestamp != null) return (date.timestamp / 1000) as UTCTimestamp
    date = date.trade_date
  }
  const iso = date.length === 10 ? `${date}T00:00:00` : date.replace(' ', 'T')
  return Math.floor(Date.parse(`${iso}Z`) / 1000) as UTCTimestamp
}

const MINUTES: Partial<Record<Timeframe, number>> = { '5m': 5, '15m': 15, '30m': 30, '1H': 60 }
export function chartBarAt(data: readonly KLineItem[], time: number) {
  const bar = data[chartBarIndex(data, time)]
  return bar && toChartTime(bar) === time ? bar : undefined
}

export function chartBarIndex(data: readonly KLineItem[], time: number, inclusive = false) {
  let low = 0, high = data.length
  while (low < high) {
    const middle = (low + high) >>> 1
    const stamp = toChartTime(data[middle])
    if (stamp < time || inclusive && stamp === time) low = middle + 1
    else high = middle
  }
  return low
}
const DAY = 86_400
const midnight = (time: number) => Math.floor(time / DAY) * DAY

function periodEnd(time: number, timeframe: Timeframe) {
  if (timeframe === '1M') {
    const date = new Date(time * 1000)
    return Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 1) / 1000
  }
  return time + (timeframe === '1W' ? 7 * DAY : (MINUTES[timeframe] ?? 1440) * 60)
}

export function matchingBar(data: KLineItem[], cursor: ChartCursor, timeframe: Timeframe) {
  if (!MINUTES[cursor.timeframe] && MINUTES[timeframe]) {
    const start = midnight(cursor.time)
    const end = periodEnd(start, cursor.timeframe)
    const index = chartBarIndex(data, start)
    return index < data.length && toChartTime(data[index]) < end ? index : -1
  }
  const index = chartBarIndex(data, cursor.time, true) - 1
  return index >= 0 && cursor.time < periodEnd(toChartTime(data[index]), timeframe) ? index : -1
}

export function normalizedComparisons(primary: KLineItem[], comparisons: { label: string; data: KLineItem[] }[]) {
  if (!comparisons.length) return null
  const byTime = comparisons.map(({ data }) => new Map(data.map((bar) => [toChartTime(bar), bar.close])))
  const common = primary.filter((bar) => byTime.every((values) => values.has(toChartTime(bar))))
  const first = common[0]
  if (!first || first.close <= 0 || byTime.some((values) => (values.get(toChartTime(first)) ?? 0) <= 0)) return null
  return {
    base: first.close,
    date: first.trade_date,
    lines: comparisons.map(({ label }, index) => {
      const values = byTime[index]
      const base = values.get(toChartTime(first))!
      return { label, data: common.map((bar) => {
        const time = toChartTime(bar)
        return { time, value: (values.get(time)! / base) * first.close }
      }) }
    }),
  }
}
