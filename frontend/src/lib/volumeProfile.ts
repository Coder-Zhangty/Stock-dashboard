import type { IndicatorBar } from '../types/indicator'
import type { OrderFlow, VolumeProfile } from '../types/microstructure'

export function buildVolumeProfile(bars: IndicatorBar[], flow?: OrderFlow, count = 28): VolumeProfile | null {
  if (!bars.length) return null
  const low = Math.min(...bars.map((bar) => bar.low))
  const high = Math.max(...bars.map((bar) => bar.high))
  const spread = (high - low) / count || Math.max(Math.abs(high) / 1000, .0001)
  const buy = new Float64Array(count)
  const sell = new Float64Array(count)
  const index = (price: number) => Math.min(count - 1, Math.max(0, Math.floor((price - low) / spread)))
  const timestamps = new Set(bars.map((bar) => bar.timestamp))
  const observations = flow?.points.filter((point) => point.bar_timestamp != null && timestamps.has(point.bar_timestamp)) ?? []
  const totalsByBar = new Map<number, number>()
  for (const point of observations) {
    const stamp = point.bar_timestamp!
    totalsByBar.set(stamp, (totalsByBar.get(stamp) ?? 0) + point.buy_vol + point.sell_vol)
  }
  const flowIsComplete = flow && observations.length > 0 && flow.method !== 'quote_estimate' && bars.every((bar) => {
    const observed = totalsByBar.get(bar.timestamp)
    return observed != null && observed >= bar.volume * .97 && observed <= bar.volume * 1.03
  })
  // Use the whole visible sample under one volume/side convention. Partial order flow is shown separately.
  if (flowIsComplete) {
    for (const point of observations) {
      const slot = index(point.price)
      buy[slot] += point.buy_vol
      sell[slot] += point.sell_vol
    }
  } else {
    for (const bar of bars) {
      const min = index(bar.low), max = index(bar.high)
      const range = bar.high - bar.low
      const ratio = range > 0 ? Math.min(1, Math.max(0, (bar.close - bar.low) / range)) : .5
      for (let i = min; i <= max; i++) {
        const weight = range ? Math.max(0, Math.min(bar.high, low + (i + 1) * spread) - Math.max(bar.low, low + i * spread)) / range : 1
        const volume = bar.volume * weight
        buy[i] += volume * ratio
        sell[i] += volume * (1 - ratio)
      }
    }
  }
  const totals = buy.map((value, i) => value + sell[i])
  const total = totals.reduce((sum, value) => sum + value, 0)
  if (!total) return null
  const poc = totals.indexOf(Math.max(...totals))
  let lower = poc, upper = poc, included = totals[poc]
  while (included < total * .7 && (lower > 0 || upper < count - 1)) {
    if (upper < count - 1 && (lower === 0 || totals[upper + 1] >= totals[lower - 1])) included += totals[++upper]
    else included += totals[--lower]
  }
  const density = [...totals].sort((a, b) => a - b)
  return {
    poc_price: low + (poc + .5) * spread, val_price: low + lower * spread, vah_price: low + (upper + 1) * spread,
    method: flowIsComplete ? flow.method : 'bar_estimate', value_area: included / total,
    bins: [...totals].map((value, i) => {
      const before = totals[i - 1] ?? value, after = totals[i + 1] ?? value
      const node = i === poc ? 'POC'
        : value > 0 && value >= density[Math.floor(count * .75)] && value >= before && value >= after ? 'HVN'
          : value <= density[Math.floor(count * .25)] && value <= before && value <= after && (value < before || value < after) ? 'LVN' : null
      return { price_low: low + i * spread, price_high: low + (i + 1) * spread, buy_vol: buy[i], sell_vol: sell[i], node_type: node }
    }),
  }
}
