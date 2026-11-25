import { describe, expect, it } from 'vitest'
import type { IndicatorManifest } from '../../types/indicator'
import { computeIndicator } from './compute'
import { atr, bollingerBands, cross, ema, highest, lowest, macd, rsi, sma, stoch, vwap, wma } from './ta'

describe('indicator worker math', () => {
  it('keeps indices through warm-up and missing input', () => {
    const prices = [2, 4, 8, NaN, 5, 9, 13]
    expect(sma(prices, 2)).toEqual([NaN, 3, 6, NaN, NaN, 7, 11])
    expect(ema(prices, 2)[2]).toBeCloseTo(19 / 3)
    expect(ema(prices, 2).slice(3)).toEqual([NaN, NaN, 7, 11])
    expect(wma([1, 2, 3], 3)[2]).toBeCloseTo(14 / 6)
    expect(highest(prices, 2)).toEqual([NaN, 4, 8, NaN, NaN, 9, 13])
    expect(lowest(prices, 2)).toEqual([NaN, 2, 4, NaN, NaN, 5, 9])
  })

  it('matches the documented zero, warm-up and crossing behavior', () => {
    expect(rsi([2, 2, 2, 2], 2)).toEqual([NaN, NaN, 50, 50])
    expect(atr([3, 5, 7], [1, 3, 5], [2, 4, 6], 2)).toEqual([NaN, 2.5, 2.75])
    expect(macd([3, 5, 7, 9, 10], 2, 3, 2)[2].slice(0, 3)).toEqual([NaN, NaN, NaN])
    expect(vwap([3, 7, 11, 14], [0, 2, 3, 1], [1, 1, 2, 2])).toEqual([NaN, 7, 11, 11.75])
    expect(stoch([3, 5, 7], [1, 3, 5], [2, 4, 6], 2, 2, 1)[1]).toEqual([NaN, NaN, 75])
    expect(cross([2, 1, 4, 3, 1], [2, 2, 2, 2, 2], true)).toEqual([null, false, true, false, false])
    expect(bollingerBands([1, 3, 5], 2, 2)).toEqual([[NaN, 4, 6], [NaN, 2, 4], [NaN, 0, 2]])
  })

  it('calculates declared plots and serializes unavailable points as null', () => {
    const manifest: IndicatorManifest = {
      indicator_id: 'boll', name: 'BOLL', name_en: 'BOLL', overlay: true, execution: 'worker', needs_volume: false, inputs: [],
      plots: [
        { id: 'band', type: 'band', title: 'BOLL', pane: 'main', color: '#112233', lineWidth: 1, lineStyle: 'solid' },
        { id: 'basis', type: 'line', title: 'Basis', pane: 'main', color: '#112233', lineWidth: 1, lineStyle: 'dashed' },
      ],
    }
    const bars = [1, 3, 5].map((close, index) => ({
      open: close, high: close + 1, low: close - 1, close, volume: 100, timestamp: (index + 1) * 1000,
    }))
    const payload = computeIndicator({ manifest, bars, params: { length: 2, mult: 2, show_basis: false }, intraday: false })
    expect(payload.timestamps).toEqual([1000, 2000, 3000])
    expect(payload.plots).toHaveLength(1)
    expect(payload.plots[0].data).toEqual([null, { upper: 4, lower: 0 }, { upper: 6, lower: 2 }])
  })
})
