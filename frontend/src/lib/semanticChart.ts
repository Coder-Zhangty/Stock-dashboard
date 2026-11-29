import type { IndicatorBar, IndicatorPayload, PlotValue } from '../types/indicator'
import type { MountedIndicator, SemanticChart } from '../types/canvasAgent'

/** Turns are emitted on reversal, never by looking ahead from a candidate wick. */
export function swingGeometry(bars: readonly IndicatorBar[]): SemanticChart['swings'] {
  if (!bars.length) return []
  const swings: SemanticChart['swings'] = []
  let high = bars[0], low = bars[0]
  let direction: 'up' | 'down' | undefined
  let atr = 0, previous = bars[0].close
  bars.forEach((bar, i) => {
    const range = Math.max(bar.high - bar.low, Math.abs(bar.high - previous), Math.abs(bar.low - previous))
    atr += (range - atr) / Math.min(i + 1, 14)
    previous = bar.close
    if (direction !== 'down' && bar.high > high.high) high = bar
    if (direction !== 'up' && bar.low < low.low) low = bar
    const threshold = Math.max(atr * 1.5, Math.abs(bar.close) * .001, Number.EPSILON)
    if (i < 2) return
    if (direction !== 'down' && high.timestamp < bar.timestamp && high.high - bar.close >= threshold) {
      swings.push({ timestamp: high.timestamp, price: high.high, kind: 'high', confirmed_at: bar.timestamp })
      direction = 'down'
      low = bar
    } else if (direction !== 'up' && low.timestamp < bar.timestamp && bar.close - low.low >= threshold) {
      swings.push({ timestamp: low.timestamp, price: low.low, kind: 'low', confirmed_at: bar.timestamp })
      direction = 'up'
      high = bar
    }
  })
  return swings.slice(-16)
}

function direction(values: PlotValue[]) {
  const current = values.at(-1), previous = values.at(-2), earlier = values.at(-3)
  if (typeof current !== 'number' || typeof previous !== 'number') return 'unavailable'
  const diff = current - previous
  if (Math.abs(diff) <= 1e-10 * Math.max(1, Math.abs(current))) return 'flat'
  if (typeof earlier === 'number') {
    if (diff < 0 && previous > earlier) return 'turning_down'
    if (diff > 0 && previous < earlier) return 'turning_up'
  }
  return diff < 0 ? 'falling' : 'rising'
}

function readingAt(payload: IndicatorPayload, data: PlotValue[], stamp: number) {
  let start = 0, end = payload.timestamps.length
  while (start < end) {
    const middle = (start + end) >>> 1
    if (payload.timestamps[middle] < stamp) start = middle + 1
    else end = middle
  }
  return payload.timestamps[start] === stamp ? data[start] : undefined
}

export function summarizeChart(bars: readonly IndicatorBar[], visible: [number, number], indicators: MountedIndicator[],
  payloads: ReadonlyMap<string, IndicatorPayload>): SemanticChart {
  const window = bars.filter(({ timestamp }) => timestamp >= visible[0] && timestamp <= visible[1])
  const swings = swingGeometry(window)
  return {
    swings,
    indicators: indicators.map((item) => {
      const events: string[] = []
      const instance = item.indicator_id
      const isRSI = instance === 'rsi' || instance.endsWith('_rsi')
      const rsi = isRSI ? item.plots[0]?.data.at(-1) : undefined
      if (typeof rsi === 'number' && rsi >= 70) events.push('rsi_overbought')
      if (typeof rsi === 'number' && rsi <= 30) events.push('rsi_oversold')
      const histogram = instance.includes('macd') ? item.plots.find((plot) => plot.type === 'histogram')?.data : undefined
      const now = histogram?.at(-1), prior = histogram?.at(-2)
      if (typeof now === 'number' && typeof prior === 'number') {
        if (prior <= 0 && now > 0) events.push('macd_cross_up')
        if (prior >= 0 && now < 0) events.push('macd_cross_down')
      }
      for (const plot of item.plots) if (plot.type === 'marker' && plot.data.at(-1) === true) events.push(plot.id)
      const payload = isRSI || instance.includes('macd') ? payloads.get(item.instance_id) : undefined
      const oscillator = isRSI ? payload?.plots[0] : payload?.plots.find((plot) => plot.type === 'histogram')
      if (payload && oscillator && item.timestamps.length) {
        for (const kind of ['high', 'low'] as const) {
          const [previous, latest] = swings.filter((point) => point.kind === kind).slice(-2)
          if (!latest || latest.confirmed_at < item.timestamps[0]) continue
          const from = readingAt(payload, oscillator.data, previous.timestamp)
          const to = readingAt(payload, oscillator.data, latest.timestamp)
          if (typeof from !== 'number' || typeof to !== 'number') continue
          if (kind === 'high' && latest.price > previous.price && to < from) events.push('bearish_divergence')
          if (kind === 'low' && latest.price < previous.price && to > from) events.push('bullish_divergence')
        }
      }
      return { instance_id: item.instance_id, events, directions: Object.fromEntries(item.plots
        .filter((plot) => ['line', 'area', 'histogram'].includes(plot.type)).map((plot) => [plot.id, direction(plot.data)])) }
    }),
  }
}
