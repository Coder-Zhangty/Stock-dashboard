import type { IndicatorBar, IndicatorJob, IndicatorPayload, PlotValue } from '../../types/indicator'

type Study = Omit<IndicatorJob, 'job' | 'bars' | 'intraday'>
type Kernel = {
  sample(value: number, index: number): number
  commit(value: number, index: number, output: number): void
}
type Node = {
  read: (bar: IndicatorBar, values: Float64Array) => number
  kernel?: Kernel
  input?: number
}
type Output = (points: Float64Array) => PlotValue
const encode = (value: number) => Number.isFinite(value) ? value : null

function average(length: number, kind: 'sma' | 'wma' | 'deviation'): Kernel {
  const values = new Float64Array(length).fill(NaN)
  let filled = 0, sum = 0, weighted = 0, mean = 0, square = 0, position = 0
  const weights = length * (length + 1) / 2
  const refresh = Math.max(length, 512)
  function constants(value: number) {
    const previous = values[position]
    const remove = Number.isFinite(previous)
    const add = Number.isFinite(value)
    const kept = filled - Number(remove)
    const retainedMean = kept ? mean + (remove ? (mean - previous) / kept : 0) : 0
    const retainedSquare = kept ? square - (remove ? (previous - mean) * (previous - retainedMean) : 0) : 0
    const count = kept + Number(add)
    const nextMean = add ? retainedMean + (value - retainedMean) / count : retainedMean
    return {
      count, sum: sum + (add ? value : 0) - (remove ? previous : 0),
      weighted: weighted - sum + (add ? value * length : 0),
      mean: nextMean, square: Math.max(0, retainedSquare + (add ? (value - retainedMean) * (value - nextMean) : 0)),
    }
  }
  return {
    sample(value) {
      const next = constants(value)
      if (next.count !== length) return NaN
      if (kind === 'deviation') return Math.sqrt(next.square / length)
      return kind === 'wma' ? next.weighted / weights : next.sum / length
    },
    commit(value, index) {
      const next = constants(value)
      filled = next.count
      sum = next.sum
      weighted = next.weighted
      mean = next.mean
      square = next.square
      values[position] = value
      position = (position + 1) % length
      // Rebase periodically so subtraction error does not accumulate for the lifetime of a live chart.
      if ((index + 1) % refresh === 0) {
        sum = weighted = square = mean = filled = 0
        for (let i = 0; i < length; i++) {
          const point = values[(position + i) % length]
          if (!Number.isFinite(point)) continue
          sum += point
          weighted += (i + 1) * point
          const delta = point - mean
          mean += delta / ++filled
          square += delta * (point - mean)
        }
      }
    },
  }
}

function extreme(length: number, high: boolean): Kernel {
  const values = new Float64Array(length)
  const marks = new Float64Array(length)
  let head = 0, size = 0, run = 0
  return {
    sample(value, index) {
      if (!Number.isFinite(value) || run + 1 < length) return NaN
      const skipped = size > 0 && marks[head] <= index - length ? 1 : 0
      if (size <= skipped) return value
      const front = values[(head + skipped) % length]
      return high ? Math.max(front, value) : Math.min(front, value)
    },
    commit(value, index) {
      if (!Number.isFinite(value)) { head = size = run = 0; return }
      run++
      if (size && marks[head] <= index - length) { head = (head + 1) % length; size-- }
      while (size) {
        const tail = values[(head + size - 1) % length]
        if (high ? tail > value : tail < value) break
        size--
      }
      const slot = (head + size++) % length
      values[slot] = value
      marks[slot] = index
    },
  }
}

function smoother(length: number, alpha: number): Kernel {
  let value = NaN
  const seed = average(length, 'sma')
  return {
    sample(input, index) {
      return Number.isFinite(value) && Number.isFinite(input) ? value + alpha * (input - value) : seed.sample(input, index)
    },
    commit(input, index, output) {
      if (!Number.isFinite(value) || !Number.isFinite(input)) seed.commit(input, index, output)
      value = output
    },
  }
}

/** A graph shared by the active studies. The forming bar never mutates the committed node states. */
export class IndicatorStream {
  private readonly nodes: Node[] = []
  private readonly interned = new Map<string, number>()
  private readonly outputs: Record<string, Output>[]
  private readonly pending: Float64Array
  private readonly committed: Float64Array
  private readonly timestamps: number[] = []
  private readonly plots: Record<string, PlotValue[]>[]
  private forming?: IndicatorBar
  private index = 0
  private session?: number

  constructor(private readonly studies: readonly Study[], private readonly intraday: boolean) {
    this.outputs = studies.map(({ manifest, params }): Record<string, Output> => {
      const n = Number(params.length)
      const src = this.source(String(params.source ?? 'close'))
      const close = this.source('close')
      const high = this.source('high')
      const low = this.source('low')
      const fast = Number(params.fast), slow = Number(params.slow)
      const value = (id: number): Output => (points) => encode(points[id])
      const band = (upper: number, lower: number): Output => (points) =>
        Number.isFinite(points[upper]) && Number.isFinite(points[lower]) ? { upper: points[upper], lower: points[lower] } : null
      switch (manifest.indicator_id) {
        case 'ma':
          return { average: value(this.window(String(params.method).toLowerCase(), src, n)) }
        case 'boll': {
          const middle = this.window('sma', src, n)
          const stdev = this.window('deviation', src, n)
          const factor = Number(params.mult)
          const upper = this.node(['boll-upper', middle, stdev, factor], (_, a) => a[middle] + a[stdev] * factor)
          const lower = this.node(['boll-lower', middle, stdev, factor], (_, a) => a[middle] - a[stdev] * factor)
          return params.show_basis ? { band: band(upper, lower), basis: value(middle) } : { band: band(upper, lower) }
        }
        case 'macd': {
          const a = this.window('ema', src, fast), b = this.window('ema', src, slow)
          const delta = this.node(['difference', a, b], (_, data) => data[a] - data[b])
          const signal = this.window('ema', delta, Number(params.signal))
          const histogram = this.node(['difference', delta, signal], (_, data) => data[delta] - data[signal])
          return { difference: value(delta), signal: value(signal), histogram: value(histogram) }
        }
        case 'rsi': {
          const up = this.node(['up', src], (_, a) => Math.max(0, a[src] - this.committed[src]))
          const down = this.node(['down', src], (_, a) => Math.max(0, this.committed[src] - a[src]))
          const gain = this.window('wilder', up, n), loss = this.window('wilder', down, n)
          return { rsi: (a) => encode(a[gain] + a[loss] === 0 ? 50 : 100 * a[gain] / (a[gain] + a[loss])) }
        }
        case 'atr': {
          const range = this.node(['range'], (_, a) => {
            const prior = this.committed[close]
            return Number.isFinite(prior) ? Math.max(a[high] - a[low], Math.abs(a[high] - prior), Math.abs(a[low] - prior)) : a[high] - a[low]
          })
          return { atr: value(this.window('wilder', range, n)) }
        }
        case 'kdj': {
          const upper = this.window('highest', high, Number(params.k)), lower = this.window('lowest', low, Number(params.k))
          const raw = this.node(['stochastic', upper, lower], (_, a) => {
            const span = a[upper] - a[lower]
            return span === 0 ? 50 : 100 * (a[close] - a[lower]) / span
          })
          const k = this.window('sma', raw, Number(params.smooth)), d = this.window('sma', k, Number(params.d))
          return { k: value(k), d: value(d), j: (a) => encode(3 * a[k] - 2 * a[d]) }
        }
        case 'channel':
          return { channel: band(this.window('highest', high, n), this.window('lowest', low, n)) }
        case 'volume':
          return { volume: value(this.source('volume')) }
        case 'vwap': {
          const volume = this.source('volume'), price = this.source('hlc3')
          const weighted = this.node(['sum-weighted'], (bar, a) =>
            this.accumulated(weighted, bar) + a[price] * a[volume])
          const total = this.node(['sum-volume'], (bar, a) => this.accumulated(total, bar) + a[volume])
          return { vwap: (a) => encode(a[total] > 0 ? a[weighted] / a[total] : NaN) }
        }
        case 'ma_cross': {
          const a = this.window('sma', src, fast), b = this.window('sma', src, slow)
          const cross = (points: Float64Array, up: boolean) => {
            const now = points[a] - points[b], previous = this.committed[a] - this.committed[b]
            if (!Number.isFinite(now) || !Number.isFinite(previous)) return null
            return up ? now > 0 && previous <= 0 : now < 0 && previous >= 0
          }
          return { up: (a) => cross(a, true), down: (a) => cross(a, false) }
        }
        default:
          throw new Error(`Unknown streaming study ${manifest.indicator_id}`)
      }
    })
    this.plots = this.outputs.map((outputs) => Object.fromEntries(Object.keys(outputs).map((key) => [key, []])))
    this.pending = new Float64Array(this.nodes.length).fill(NaN)
    this.committed = this.pending.slice()
  }

  get nodeCount() { return this.nodes.length }

  private accumulated(id: number, bar: IndicatorBar) {
    return this.intraday && this.session !== Math.floor(bar.timestamp / 86_400_000) ? 0 : this.committed[id] || 0
  }

  private source(key: string) {
    return this.node(['source', key], (bar) => {
      if (key === 'hl2') return (bar.high + bar.low) / 2
      if (key === 'hlc3') return (bar.high + bar.low + bar.close) / 3
      return bar[key as keyof IndicatorBar] ?? bar.close
    })
  }

  private node(key: unknown[], read: Node['read'], kernel?: Kernel, input?: number) {
    const encoded = JSON.stringify(key)
    const existing = this.interned.get(encoded)
    if (existing !== undefined) return existing
    const next = this.nodes.length
    this.nodes.push({ read, kernel, input })
    this.interned.set(encoded, next)
    return next
  }

  private window(kind: string, input: number, length: number) {
    if (!Number.isInteger(length) || length < 1) throw new Error('Invalid indicator period')
    const key = [kind, input, length]
    const existing = this.interned.get(JSON.stringify(key))
    if (existing !== undefined) return existing
    const kernel = kind === 'ema' || kind === 'wilder' ? smoother(length, kind === 'ema' ? 2 / (length + 1) : 1 / length)
      : kind === 'highest' || kind === 'lowest' ? extreme(length, kind === 'highest')
        : average(length, kind as 'sma' | 'wma' | 'deviation')
    return this.node(key, (_, points) => kernel.sample(points[input], this.index), kernel, input)
  }

  push(bar: IndicatorBar) {
    if (this.forming && bar.timestamp < this.forming.timestamp) throw new Error('Historical corrections require rebuilding the indicator graph')
    if (this.forming && bar.timestamp !== this.forming.timestamp) {
      for (let i = 0; i < this.nodes.length; i++) {
        const node = this.nodes[i]
        if (node.kernel) node.kernel.commit(this.pending[node.input!], this.index, this.pending[i])
      }
      this.session = Math.floor(this.forming.timestamp / 86_400_000)
      this.committed.set(this.pending)
      this.index++
    }
    this.forming = bar
    this.timestamps[this.index] = bar.timestamp
    for (let i = 0; i < this.nodes.length; i++) this.pending[i] = this.nodes[i].read(bar, this.pending)
    for (let i = 0; i < this.outputs.length; i++) {
      for (const key of Object.keys(this.outputs[i])) this.plots[i][key][this.index] = this.outputs[i][key](this.pending)
    }
  }

  payload(index: number): IndicatorPayload {
    const { manifest, params } = this.studies[index]
    return { indicator_id: manifest.indicator_id, name: manifest.name, overlay: manifest.overlay, inputs: manifest.inputs,
      timestamps: this.timestamps, plots: manifest.plots.flatMap((plot) => {
        const data = this.plots[index][plot.id]
        return data ? [{ ...plot, data, ...(plot.type === 'histogram' && typeof params.graduated === 'boolean'
          ? { graduated: params.graduated } : {}) }] : []
      }) }
  }
}
