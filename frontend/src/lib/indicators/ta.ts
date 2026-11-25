/** Causal kernels for the indicator worker. NaN means an unavailable value. */
type Series = number[]

function rolling(data: Series, length: number, kernel: (values: Series) => number): Series {
  return data.map((_, index) => {
    if (index < length - 1) return NaN
    const values = data.slice(index - length + 1, index + 1)
    return values.every(Number.isFinite) ? kernel(values) : NaN
  })
}

const mean = (values: Series) => values.reduce((sum, value) => sum + value, 0) / values.length

export const sma = (data: Series, length: number) => rolling(data, length, mean)
export const wma = (data: Series, length: number) => rolling(data, length,
  (values) => values.reduce((sum, value, index) => sum + value * (index + 1), 0) / ((length * (length + 1)) / 2))
export const highest = (data: Series, length: number) => rolling(data, length, (values) => Math.max(...values))
export const lowest = (data: Series, length: number) => rolling(data, length, (values) => Math.min(...values))
export const stdev = (data: Series, length: number) => rolling(data, length, (values) => {
  const center = mean(values)
  return Math.sqrt(mean(values.map((value) => (value - center) ** 2)))
})

function recursive(data: Series, length: number, alpha: number) {
  let previous = NaN
  const seeds = sma(data, length)
  return data.map((value, index) => {
    previous = Number.isFinite(value) && Number.isFinite(previous)
      ? previous + alpha * (value - previous) : seeds[index]
    return previous
  })
}

export const ema = (data: Series, length: number) => recursive(data, length, 2 / (length + 1))
const difference = (a: Series, b: Series) => a.map((value, index) => value - b[index])

export function macd(data: Series, fast: number, slow: number, signal: number) {
  const delta = difference(ema(data, fast), ema(data, slow))
  const average = ema(delta, signal)
  return [delta, average, difference(delta, average)] as const
}

export function rsi(data: Series, length: number) {
  const change = data.map((value, index) => value - (data[index - 1] ?? NaN))
  const gains = recursive(change.map((value) => Math.max(value, 0)), length, 1 / length)
  const losses = recursive(change.map((value) => Math.max(-value, 0)), length, 1 / length)
  return gains.map((value, index) => {
    const total = value + losses[index]
    return total === 0 ? 50 : 100 * value / total
  })
}

export function stoch(high: Series, low: Series, close: Series, k: number, d: number, smooth: number) {
  const upper = highest(high, k)
  const lower = lowest(low, k)
  const raw = close.map((value, index) => {
    const span = upper[index] - lower[index]
    return !Number.isFinite(value) || !Number.isFinite(span) ? NaN
      : span === 0 ? 50 : (100 * (value - lower[index])) / span
  })
  const kValues = sma(raw, smooth)
  return [kValues, sma(kValues, d)] as const
}

export function atr(high: Series, low: Series, close: Series, length: number) {
  const range = high.map((value, index) => {
    if (!Number.isFinite(value) || !Number.isFinite(low[index]) || !Number.isFinite(close[index])) return NaN
    const previous = close[index - 1]
    return Number.isFinite(previous) ? Math.max(value - low[index], Math.abs(value - previous), Math.abs(low[index] - previous))
      : value - low[index]
  })
  return recursive(range, length, 1 / length)
}

export function bollingerBands(data: Series, length: number, mult: number) {
  const basis = sma(data, length)
  const spread = stdev(data, length)
  return [basis.map((value, index) => value + spread[index] * mult), basis,
    basis.map((value, index) => value - spread[index] * mult)] as const
}

export function vwap(price: Series, volume: Series, sessions?: number[]) {
  let weighted = 0
  let total = 0
  return price.map((value, index) => {
    if (sessions && sessions[index] !== sessions[index - 1]) {
      weighted = 0
      total = 0
    }
    const size = volume[index]
    if (!Number.isFinite(value) || !Number.isFinite(size) || size < 0) return NaN
    weighted += value * size
    total += size
    return total > 0 ? weighted / total : NaN
  })
}

export function cross(a: Series, b: Series, up: boolean) {
  const delta = difference(a, b)
  return delta.map((value, index) => {
    const previous = delta[index - 1]
    if (!Number.isFinite(value) || !Number.isFinite(previous)) return null
    return up ? value > 0 && previous <= 0 : value < 0 && previous >= 0
  })
}
