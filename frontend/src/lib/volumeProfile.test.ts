import { describe, expect, it } from 'vitest'
import type { OrderFlow } from '../types/microstructure'
import { buildVolumeProfile } from './volumeProfile'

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
})
