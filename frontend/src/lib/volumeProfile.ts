import type { IndicatorBar } from '../types/indicator'
import type { FlowPoint, OrderFlow, VolumeBin, VolumeProfile } from '../types/microstructure'

const BLOCK = 64
export const PROFILE_BUCKETS = 200
type Histogram = { buy: Float64Array; sell: Float64Array }
type Checkpoint = { estimated: Histogram; observed?: Histogram; missing: number }
type Range = readonly [number, number]

const histogram = (count: number): Histogram => ({ buy: new Float64Array(count), sell: new Float64Array(count) })

function boundary(bars: readonly IndicatorBar[], stamp: number, inclusive: boolean) {
  let left = 0, right = bars.length
  while (left < right) {
    const middle = (left + right) >>> 1
    const time = bars[middle].timestamp
    if (time < stamp || inclusive && time === stamp) left = middle + 1
    else right = middle
  }
  return left
}

function addSpan(target: Float64Array, first: number, last: number, firstWeight: number, lastWeight: number,
  middleWeight: number, volume: number) {
  target[first] += firstWeight * volume
  target[first + 1] -= firstWeight * volume
  if (first === last) return
  target[first + 1] += middleWeight * volume
  target[last] -= middleWeight * volume
  target[last] += lastWeight * volume
  target[last + 1] -= lastWeight * volume
}

/** Exact volume-overlap allocation on a fixed price grid. Prefix checkpoints bound memory at N/64 × K. */
export class VolumeProfileIndex {
  readonly count: number
  readonly min: number
  readonly width: number
  private readonly low: number
  private readonly high: number
  private readonly checkpoints: Checkpoint[]
  private readonly points?: Map<number, FlowPoint[]>
  private readonly method?: OrderFlow['method']

  constructor(private readonly bars: readonly IndicatorBar[], count = PROFILE_BUCKETS, private readonly flow?: OrderFlow,
    previous?: VolumeProfileIndex | null) {
    if (!Number.isInteger(count) || count < 2 || count > 512) throw new RangeError('Volume profile bucket count must be between 2 and 512')
    this.count = count
    let change = 0
    if (previous?.count === count && previous.flow === flow && previous.bars.length <= bars.length) {
      const prior = previous.bars
      while (change < prior.length && sameCandle(prior[change], bars[change])) change++
    }
    let low = Infinity, high = -Infinity
    const tail = previous?.bars.at(-1)
    const reuseExtremes = tail && (change === previous!.bars.length || change === previous!.bars.length - 1
      && tail.low > previous!.low && tail.high < previous!.high)
    if (reuseExtremes) { low = previous!.low; high = previous!.high }
    for (let index = reuseExtremes ? change : 0; index < bars.length; index++) {
      const bar = bars[index]
      low = Math.min(low, bar.low)
      high = Math.max(high, bar.high)
    }
    if (!bars.length) low = high = 0
    this.low = low
    this.high = high
    const middle = Math.floor(count / 2) + .5
    this.width = high > low ? (high - low) / count : Math.max(Math.abs(high) * .00001, .00000001)
    this.min = high > low ? low : low - this.width * middle
    if (flow && flow.method !== 'quote_estimate' && flow.points.length) {
      this.method = flow.method
      this.points = previous?.flow === flow ? previous.points : undefined
      if (!this.points) {
        this.points = new Map()
        for (const point of flow.points) {
          if (point.bar_timestamp == null) continue
          const existing = this.points.get(point.bar_timestamp)
          if (existing) existing.push(point)
          else this.points.set(point.bar_timestamp, [point])
        }
      }
    }
    const reusable = change > 0 && previous?.low === low && previous.high === high ? Math.floor(change / BLOCK) : 0
    this.checkpoints = reusable ? previous!.checkpoints.slice(0, reusable + 1)
      : [{ estimated: histogram(count), observed: this.points ? histogram(count) : undefined, missing: 0 }]
    let missing = this.checkpoints.at(-1)!.missing
    const deltas = histogram(count + 1)
    const trades = histogram(count)
    // The unfinished block is resolved by the query's bounded edge scan.
    for (let i = reusable * BLOCK; i < bars.length - bars.length % BLOCK; i++) {
      const bar = bars[i]
      if (this.points && !this.hasCoverage(bar)) missing++
      this.allocate(bar, deltas, false)
      if (this.points) this.allocate(bar, trades, true)
      if ((i + 1) % BLOCK === 0) {
        const last = this.checkpoints.at(-1)!
        this.checkpoints.push({ estimated: this.checkpoint(last.estimated, deltas, false),
          observed: last.observed ? this.checkpoint(last.observed, trades, true) : undefined, missing })
      }
    }
  }

  private hasCoverage(bar: IndicatorBar) {
    const total = this.points?.get(bar.timestamp)?.reduce((sum, point) => sum + point.buy_vol + point.sell_vol, 0) ?? 0
    return total >= bar.volume * .97 && total <= bar.volume * 1.03
  }

  private bucket(price: number) {
    return Math.min(this.count - 1, Math.max(0, Math.floor((price - this.min) / this.width)))
  }

  private allocate(bar: IndicatorBar, target: Histogram, observed: boolean) {
    if (observed) {
      for (const point of this.points?.get(bar.timestamp) ?? []) {
        const slot = this.bucket(point.price)
        target.buy[slot] += point.buy_vol
        target.sell[slot] += point.sell_vol
      }
      return
    }
    if (bar.volume <= 0) return
    const first = this.bucket(bar.low), last = this.bucket(bar.high)
    const range = bar.high - bar.low
    const fraction = range ? Math.max(0, Math.min(1, (bar.close - bar.low) / range)) : .5
    const firstWeight = first === last ? 1 : (this.min + (first + 1) * this.width - bar.low) / range
    const lastWeight = first === last ? 0 : (bar.high - (this.min + last * this.width)) / range
    const middleWeight = range ? this.width / range : 0
    addSpan(target.buy, first, last, firstWeight, lastWeight, middleWeight, bar.volume * fraction)
    addSpan(target.sell, first, last, firstWeight, lastWeight, middleWeight, bar.volume * (1 - fraction))
  }

  private checkpoint(prefix: Histogram, pending: Histogram, observed: boolean) {
    const result = histogram(this.count)
    let buy = 0, sell = 0
    for (let i = 0; i < this.count; i++) {
      buy = pending.buy[i] + (observed ? 0 : buy)
      sell = pending.sell[i] + (observed ? 0 : sell)
      result.buy[i] = prefix.buy[i] + Math.max(0, buy)
      result.sell[i] = prefix.sell[i] + Math.max(0, sell)
    }
    pending.buy.fill(0)
    pending.sell.fill(0)
    return result
  }

  profile(range?: Range): VolumeProfile | null {
    const start = range ? boundary(this.bars, range[0], false) : 0
    const end = range ? boundary(this.bars, range[1], true) : this.bars.length
    if (start >= end) return null
    const firstBlock = Math.ceil(start / BLOCK), lastBlock = Math.floor(end / BLOCK)
    const interior = firstBlock < lastBlock
    const first = interior ? this.checkpoints[firstBlock] : undefined
    const last = interior ? this.checkpoints[lastBlock] : undefined
    const leftEnd = interior ? firstBlock * BLOCK : end
    const rightStart = interior ? lastBlock * BLOCK : end
    let useTrades = !!this.points && first?.missing === last?.missing
    for (let i = start; useTrades && i < leftEnd; i++) useTrades = this.hasCoverage(this.bars[i])
    for (let i = rightStart; useTrades && i < end; i++) useTrades = this.hasCoverage(this.bars[i])
    const before = useTrades ? first?.observed : first?.estimated
    const after = useTrades ? last?.observed : last?.estimated
    const remainder = histogram(this.count + 1)
    const result = histogram(this.count)
    for (let i = start; i < leftEnd; i++) this.allocate(this.bars[i], remainder, useTrades)
    for (let i = rightStart; i < end; i++) this.allocate(this.bars[i], remainder, useTrades)
    let buy = 0, sell = 0
    for (let i = 0; i < this.count; i++) {
      buy = remainder.buy[i] + (useTrades ? 0 : buy)
      sell = remainder.sell[i] + (useTrades ? 0 : sell)
      result.buy[i] = Math.max(0, buy + (before && after ? after.buy[i] - before.buy[i] : 0))
      result.sell[i] = Math.max(0, sell + (before && after ? after.sell[i] - before.sell[i] : 0))
    }
    return summarize(result, this.min, this.width, useTrades ? this.method! : 'bar_estimate')
  }
}

function sameCandle(a: IndicatorBar, b: IndicatorBar) {
  return a === b || a.timestamp === b.timestamp && a.high === b.high && a.low === b.low && a.close === b.close && a.volume === b.volume
}

function summarize({ buy, sell }: Histogram, min: number, width: number, method: VolumeProfile['method']): VolumeProfile | null {
  const totals = buy.map((value, index) => value + sell[index])
  const total = totals.reduce((sum, value) => sum + value, 0)
  if (total <= 0) return null
  const peak = Math.max(...totals)
  const epsilon = peak * 1e-11
  const poc = totals.findIndex((value) => peak - value <= epsilon)
  const first = totals.findIndex((value) => value > epsilon)
  let last = totals.length - 1
  while (totals[last] <= epsilon) last--
  let lower = poc, upper = poc, included = totals[poc]
  while (included + total * 1e-12 < total * .7 && (lower > first || upper < last)) {
    if (upper < last && (lower === first || totals[upper + 1] + epsilon >= totals[lower - 1])) included += totals[++upper]
    else included += totals[--lower]
  }
  const mean = total / (last - first + 1)
  const highThreshold = mean * 1.2
  const lowThreshold = mean * .65
  const nodes = new Map<number, VolumeBin['node_type']>([[poc, 'POC']])
  for (let i = first; i <= last;) {
    const value = totals[i]
    let tail = i
    while (tail < last && Math.abs(totals[tail + 1] - value) <= epsilon) tail++
    if (poc < i || poc > tail) {
      const before = totals[i - 1] ?? 0, after = totals[tail + 1] ?? 0
      const middle = Math.floor((i + tail) / 2)
      if (value >= highThreshold && value > before + epsilon && value > after + epsilon) nodes.set(middle, 'HVN')
      if (i > first && tail < last && value <= lowThreshold && value + epsilon < before && value + epsilon < after) nodes.set(middle, 'LVN')
    }
    i = tail + 1
  }
  return {
    poc_price: min + (poc + .5) * width, val_price: min + lower * width, vah_price: min + (upper + 1) * width,
    value_area: Math.min(1, included / total), total_volume: total, method,
    bins: Array.from(totals, (_, i) => ({
      price_low: min + i * width, price_high: min + (i + 1) * width,
      buy_vol: buy[i], sell_vol: sell[i], node_type: nodes.get(i) ?? null,
    })),
  }
}

export function buildVolumeProfile(bars: IndicatorBar[], flow?: OrderFlow, count = PROFILE_BUCKETS) {
  return new VolumeProfileIndex(bars, count, flow).profile()
}
