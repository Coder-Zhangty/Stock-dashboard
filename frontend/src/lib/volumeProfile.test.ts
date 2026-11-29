import { describe, expect, it } from 'vitest'
import type { OrderFlow } from '../types/microstructure'
import { buildVolumeProfile, VolumeProfileIndex } from './volumeProfile'

const candle = { timestamp: 1000, open: 10, high: 14, low: 10, close: 13, volume: 100 }
const source: OrderFlow = {
  symbol: 'BTC-USD', market: 'CRYPTO', timeframe: '5m', source: 'fixture', method: 'aggressor', partial: true,
  bars: [{ timestamp: 1000, buy_vol: 75, sell_vol: 25, cvd: 50, delta: 50, divergence: null }],
  points: [
    { timestamp: 1010, bar_timestamp: 1000, price: 12, buy_vol: 75, sell_vol: 0 },
    { timestamp: 1020, bar_timestamp: 1000, price: 11, buy_vol: 0, sell_vol: 25 },
    { timestamp: 2000, bar_timestamp: 2000, price: 13, buy_vol: 100, sell_vol: 0 },
  ],
}

describe('volume profile', () => {
  it('uses complete selected trade data even when overall history is partial', () => {
    const profile = buildVolumeProfile([candle], source, 4)!
    expect(profile.method).toBe('aggressor')
    expect(profile.poc_price).toBe(12.5)
    expect(profile.value_area).toBe(.75)
    expect(profile.bins.reduce((total, bin) => total + bin.buy_vol + bin.sell_vol, 0)).toBe(100)
  })

  it('conserves candle volume when the points are truncated', () => {
    const profile = buildVolumeProfile([candle], { ...source, points: source.points.slice(1) }, 4)!
    expect(profile.method).toBe('bar_estimate')
    expect(profile.bins.reduce((total, bin) => total + bin.buy_vol + bin.sell_vol, 0)).toBe(100)
    expect(profile.value_area).toBeGreaterThanOrEqual(.7)
  })

  it('queries checkpointed interior bins and both uneven window edges on the same grid', () => {
    const bars = Array.from({ length: 410 }, (_, index) => ({
      timestamp: index * 60_000, open: 11, high: 11 + (index % 29) / 7, low: 10 - (index % 15) / 13,
      close: 10 + (index % 20) / 16, volume: 11 + index % 81,
    }))
    const index = new VolumeProfileIndex(bars)
    const window = bars.slice(59, 279)
    const result = index.profile([window[0].timestamp, window.at(-1)!.timestamp])!
    expect(result.total_volume).toBeCloseTo(window.reduce((total, bar) => total + bar.volume, 0), 9)
    for (const bin of result.bins) {
      const expected = window.reduce((sum, bar) => sum + bar.volume
        * Math.max(0, Math.min(bin.price_high, bar.high) - Math.max(bin.price_low, bar.low)) / (bar.high - bar.low), 0)
      expect(bin.buy_vol + bin.sell_vol).toBeCloseTo(expected, 8)
    }
    expect(index.profile([bars.at(-1)!.timestamp + 1, bars.at(-1)!.timestamp + 2])).toBeNull()
  })

  it('finds one POC, the contiguous 70% value band, and separate local high and low nodes', () => {
    const bars = [100, 30, 85, 5, 65, 10, 40, 2].map((volume, i) => ({
      timestamp: i + 1, low: i, high: i + 1, open: i + .5, close: i + .5, volume,
    }))
    const profile = buildVolumeProfile(bars, undefined, 8)!
    expect([profile.poc_price, profile.val_price, profile.vah_price]).toEqual([.5, 0, 5])
    expect(profile.bins.map(({ node_type }) => node_type)).toEqual(['POC', null, 'HVN', 'LVN', 'HVN', 'LVN', null, null])
    expect(profile.value_area).toBeCloseTo(285 / 337)
    expect(buildVolumeProfile([{ ...candle, low: 10, high: 10, open: 10, close: 10 }])?.poc_price).toBeCloseTo(10, 13)
  })

  it('corrects the last complete checkpoint and appends a new block without changing old results', () => {
    const bars = Array.from({ length: 192 }, (_, i) => ({
      timestamp: i + 1, open: 10, high: i === 0 ? 20 : 14, low: i === 0 ? 5 : 8, close: 11, volume: i + 120,
    }))
    const before = new VolumeProfileIndex(bars.slice(0, 128))
    const tail = bars.map((bar, i) => i === 127 ? { ...bar, volume: 0, close: 13 } : bar)
    const appended = new VolumeProfileIndex(tail, 200, undefined, before)
    const independently = new VolumeProfileIndex(tail)
    expect(appended.profile([59, 183])).toEqual(independently.profile([59, 183]))
    expect(appended.profile([1, 120])).toEqual(before.profile([1, 120]))
    const newPrice = [...tail, { ...tail[0], timestamp: 300, low: 1, high: 25 }]
    const rebased = new VolumeProfileIndex(newPrice, 200, undefined, appended)
    expect(rebased.profile()).toEqual(new VolumeProfileIndex(newPrice).profile())
  })
})
