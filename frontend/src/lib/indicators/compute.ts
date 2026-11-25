import type { IndicatorJob, IndicatorPayload, PlotValue } from '../../types/indicator'
import * as ta from './ta'

const finite = (data: number[]) => data.map((value) => Number.isFinite(value) ? value : null)
const band = (top: number[], bottom: number[]) => top.map((upper, index) =>
  Number.isFinite(upper) && Number.isFinite(bottom[index]) ? { upper, lower: bottom[index] } : null)

export function computeIndicator({ manifest, params, bars, intraday }: Omit<IndicatorJob, 'job'>): IndicatorPayload {
  const fields = {
    open: bars.map((bar) => bar.open),
    close: bars.map((bar) => bar.close),
    high: bars.map((bar) => bar.high),
    low: bars.map((bar) => bar.low),
    hl2: bars.map((bar) => (bar.high + bar.low) / 2),
    hlc3: bars.map((bar) => (bar.high + bar.low + bar.close) / 3),
  }
  const { high, low, close, hlc3 } = fields
  const src = fields[params.source as keyof typeof fields] ?? close
  const length = Number(params.length)
  const fast = Number(params.fast)
  const slow = Number(params.slow)
  const id = manifest.indicator_id
  if ((id === 'macd' || id === 'ma_cross') && fast >= slow) {
    throw new Error('Fast period must be less than slow period')
  }
  let output: Record<string, PlotValue[]>
  switch (id) {
    case 'ma': {
      const formula = params.method === 'EMA' ? ta.ema : params.method === 'WMA' ? ta.wma : ta.sma
      output = { average: finite(formula(src, length)) }
      break
    }
    case 'boll': {
      const [upper, middle, lower] = ta.bollingerBands(src, length, Number(params.mult))
      output = { band: band(upper, lower), ...(params.show_basis ? { basis: finite(middle) } : {}) }
      break
    }
    case 'macd': {
      const [difference, signal, histogram] = ta.macd(src, fast, slow, Number(params.signal))
      output = { difference: finite(difference), signal: finite(signal), histogram: finite(histogram) }
      break
    }
    case 'rsi':
      output = { rsi: finite(ta.rsi(src, length)) }
      break
    case 'kdj': {
      const [k, d] = ta.stoch(high, low, close, Number(params.k), Number(params.d), Number(params.smooth))
      output = { k: finite(k), d: finite(d), j: finite(k.map((value, index) => 3 * value - 2 * d[index])) }
      break
    }
    case 'atr':
      output = { atr: finite(ta.atr(high, low, close, length)) }
      break
    case 'vwap': {
      const sessions = intraday ? bars.map((bar) => Math.floor(bar.timestamp / 86_400_000)) : undefined
      output = { vwap: finite(ta.vwap(hlc3, bars.map((bar) => bar.volume), sessions)) }
      break
    }
    case 'volume':
      output = { volume: finite(bars.map((bar) => bar.volume)) }
      break
    case 'channel':
      output = { channel: band(ta.highest(high, length), ta.lowest(low, length)) }
      break
    case 'ma_cross': {
      const a = ta.sma(src, fast)
      const b = ta.sma(src, slow)
      output = { up: ta.cross(a, b, true), down: ta.cross(a, b, false) }
      break
    }
    default:
      throw new Error(`Unknown local indicator: ${id}`)
  }
  return {
    indicator_id: id, name: manifest.name, overlay: manifest.overlay, inputs: manifest.inputs,
    timestamps: bars.map((bar) => bar.timestamp),
    plots: manifest.plots.flatMap((plot) => output[plot.id] ? [{
      ...plot,
      ...(plot.type === 'histogram' && typeof params.graduated === 'boolean' ? { graduated: params.graduated } : {}),
      data: output[plot.id],
    }] : []),
  }
}
