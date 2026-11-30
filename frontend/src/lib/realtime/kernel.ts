import type { PlotSpec, PlotValue } from '../../types/indicator'
import type { Bar, Study } from './protocol'

type KernelConfig = [kind: number, source: number, a: number, b: number, c: number, option: number]
type Exports = {
  memory: WebAssembly.Memory
  rt_new(intraday: number): number
  rt_free(engine: number): void
  rt_add(engine: number, ...config: KernelConfig): number
  rt_apply(engine: number, ...bar: [...Bar, number]): number
  rt_values(engine: number): number
}

function configuration({ manifest, params: p }: Study): KernelConfig | null {
  const source = ['close', 'open', 'high', 'low', 'hl2', 'hlc3'].indexOf(String(p.source ?? 'close'))
  if (source < 0) return null
  const length = Number(p.length ?? p.timeperiod ?? 1)
  switch (manifest.indicator_id) {
    case 'ma': return [0, source, length, 1, 1, ['SMA', 'EMA', 'WMA'].indexOf(String(p.method))]
    case 'talib_sma': return [0, source, length, 1, 1, 0]
    case 'talib_ema': return [0, source, length, 1, 1, 1]
    case 'talib_wma': return [0, source, length, 1, 1, 2]
    case 'rsi': return [1, source, length, 1, 1, 0]
    case 'talib_rsi': return [1, source, length, 1, 1, 1]
    case 'channel': return [2, source, length, 1, 1, 0]
    case 'macd': return Number(p.fast) < Number(p.slow) ? [3, source, Number(p.fast), Number(p.slow), Number(p.signal), 0] : null
    case 'talib_macd': {
      const a = Number(p.fastperiod), b = Number(p.slowperiod), c = Number(p.signalperiod)
      // TA-Lib swaps the periods internally if the caller lists them in reverse order.
      return a !== b && c >= 2 ? [3, source, Math.min(a, b), Math.max(a, b), c, 1] : null
    }
    case 'boll': return [4, source, length, 1, 1, Number(p.mult)]
    case 'atr': return [5, source, length, 1, 1, 0]
    case 'talib_atr': return [5, source, length, 1, 1, 1]
    case 'kdj': return [6, source, Number(p.k), Number(p.d), Number(p.smooth), 0]
    case 'vwap': return [7, source, 1, 1, 1, 0]
    case 'volume': return [8, source, 1, 1, 1, 0]
    case 'ma_cross': return Number(p.fast) < Number(p.slow) ? [9, source, Number(p.fast), Number(p.slow), 1, 0] : null
    default: return null
  }
}

export const nativeStudy = (study: Study) => configuration(study) !== null
export const customStudy = (study: Study) => study.manifest.indicator_id.startsWith('ai_')
export const plotsFor = (study: Study) => study.manifest.plots.filter((plot) =>
  !(plot.id === 'basis' && study.manifest.indicator_id === 'boll' && study.params.show_basis === false))

export function plotValue(plot: PlotSpec, values: ArrayLike<number>, offset: number, study: Study): PlotValue {
  if (plot.type === 'band') {
    const upper = values[offset], lower = values[offset + 1]
    return Number.isFinite(upper) && Number.isFinite(lower) ? { upper, lower } : null
  }
  const id = study.manifest.indicator_id
  const slot = ['basis', 'histogram', 'macdhist', 'j'].includes(plot.id) ? 2
    : ['signal', 'macdsignal', 'd', 'down'].includes(plot.id) ? 1 : 0
  const value = values[offset + slot]
  if (!Number.isFinite(value)) return null
  return id === 'ma_cross' ? value === 1 : value
}

export async function loadKernel(url: string): Promise<Exports> {
  const response = await fetch(url)
  if (!response.ok) throw new Error('Realtime WASM asset is unavailable')
  const { instance } = await WebAssembly.instantiate(await response.arrayBuffer())
  return instance.exports as unknown as Exports
}

export class Kernel {
  private readonly handle: number
  private readonly readout: Float64Array

  constructor(private wasm: Exports, studies: Study[], timeframe: string) {
    this.handle = wasm.rt_new(Number(!['1D', '1W', '1M'].includes(timeframe)))
    try {
      for (const study of studies) {
        const params = configuration(study)
        if (!params || wasm.rt_add(this.handle, ...params) < 0) throw new Error(`Invalid live indicator: ${study.id}`)
      }
      this.readout = new Float64Array(wasm.memory.buffer, wasm.rt_values(this.handle), studies.length * 3)
    } catch (error) {
      wasm.rt_free(this.handle)
      throw error
    }
  }

  sample(bar: Bar, closed: boolean) {
    if (this.wasm.rt_apply(this.handle, ...bar, Number(closed))) throw new Error('Kernel received a stale or invalid bar')
    return this.readout
  }

  destroy() { this.wasm.rt_free(this.handle) }
}
