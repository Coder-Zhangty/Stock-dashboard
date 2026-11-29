import { describe, expect, it } from 'vitest'
import type { IndicatorManifest } from '../../types/indicator'
import { computeIndicator } from './compute'
import { IndicatorStream } from './stream'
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

  it('keeps all worker studies batch-equivalent after repeated replacement of an open bar', () => {
    const entries = [
      ['ma', { method: 'SMA', length: 16 }, ['average']], ['ma', { method: 'EMA', length: 16 }, ['average']],
      ['ma', { method: 'WMA', length: 16 }, ['average']], ['rsi', { length: 14 }, ['rsi']],
      ['boll', { show_basis: true, mult: 2, length: 16 }, ['band', 'basis']],
      ['atr', { length: 14 }, ['atr']], ['macd', { fast: 16, slow: 26, signal: 9 }, ['difference', 'signal', 'histogram']],
      ['ma_cross', { fast: 7, slow: 16 }, ['up', 'down']], ['channel', { length: 14 }, ['channel']],
      ['kdj', { k: 14, d: 3, smooth: 3 }, ['k', 'd', 'j']], ['vwap', {}, ['vwap']], ['volume', {}, ['volume']],
    ] as const
    const studies = entries.map(([id, params, names]) => ({
      manifest: { indicator_id: id, name: id, name_en: id, overlay: true, execution: 'worker', needs_volume: false,
        inputs: [], plots: names.map((name) => ({ id: name, title: name, type: 'line', pane: 'main', color: '#112233', lineWidth: 1, lineStyle: 'solid' })),
      } as IndicatorManifest, params,
    }))
    const bars = Array.from({ length: 270 }, (_, index) => {
      const close = 80 + Math.sin(index / 9) * 10 + Math.cos(index / 30) + index * .04
      return { timestamp: index * 900_000, open: close - .3, high: close + .8, low: close - 1.1, close, volume: 100 + index }
    })
    const graph = new IndicatorStream(studies, true)
    expect(graph.nodeCount).toBeLessThan(studies.reduce((total, item) => total + new IndicatorStream([item], true).nodeCount, 0))
    for (const bar of bars) {
      graph.push({ ...bar, close: bar.close + .3, volume: bar.volume / 2 })
      graph.push(bar)
    }
    studies.forEach((study, index) => {
      const actual = graph.payload(index)
      const reference = computeIndicator({ ...study, bars, intraday: true })
      expect(actual.timestamps).toEqual(reference.timestamps)
      actual.plots.forEach((plot, i) => plot.data.forEach((point, j) => {
        const expected = reference.plots[i].data[j]
        if (typeof point === 'number' && typeof expected === 'number') expect(Math.abs(point - expected)).toBeLessThan(1e-9)
        else if (point && expected && typeof point === 'object' && typeof expected === 'object' && 'upper' in point && 'upper' in expected) {
          expect(Math.abs(point.upper - expected.upper)).toBeLessThan(1e-9)
          expect(Math.abs(point.lower - expected.lower)).toBeLessThan(1e-9)
        } else expect(point).toEqual(expected)
      }))
    })
  })

  it('bounds WMA rounding drift across a 100,000-bar history', () => {
    const prices = Array.from({ length: 100_000 }, (_, i) => 140 + 10 * Math.sin(i / 145) + 3 * Math.cos(i / 21) + i * .0002)
    const manifest = { indicator_id: 'ma', plots: [{ id: 'average' }] } as IndicatorManifest
    const graph = new IndicatorStream([{ manifest, params: { method: 'WMA', length: 16 } }], false)
    prices.forEach((close, i) => graph.push({ timestamp: i + 1, open: close, high: close, low: close, close, volume: 0 }))
    const reference = wma(prices, 16)
    const plot = graph.payload(0).plots[0]
    let maximum = 0
    plot.data.forEach((value, i) => { if (typeof value === 'number') maximum = Math.max(maximum, Math.abs(value - reference[i])) })
    expect(maximum).toBeLessThan(1e-9)
  })
})
