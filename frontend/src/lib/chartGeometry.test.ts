import { expect, it } from 'vitest'
import { segmentHit, snapPrice } from './chartDrawings'
import { OHLCVIndex } from './denseCandles'

it('hits only the projected segment or forward ray within six pixels', () => {
  const start = { x: 10, y: 20 }, end = { x: 30, y: 20 }
  expect(segmentHit({ x: 20, y: 26 }, start, end)).toBe(6)
  expect(segmentHit({ x: 33, y: 20 }, start, end)).toBe(Infinity)
  expect(segmentHit({ x: 33, y: 20 }, start, end, true)).toBe(0)
  expect(segmentHit({ x: 8, y: 20 }, start, end, true)).toBe(Infinity)
})

it('snaps to the nearest OHLC pixel strictly inside the eight-pixel radius', () => {
  const values = [10, 13, 9, 11], project = (price: number) => 100 - 4 * price
  expect(snapPrice(12.8, { x: 20, y: 50 }, 26, values, project)).toBe(13)
  expect(snapPrice(12.8, { x: 20, y: 48 }, 28, values, project)).toBe(12.8)
})

it('aggregates exactly the requested OHLCV half-open interval', () => {
  const bars = [
    [5, 8, 4, 6, 300], [6, 10, 3, 9, 350], [9, 11, 7, 8, 220], [8, 23, 2, 19, 130],
  ].map(([open, high, low, close, volume], index) => ({
    open, high, low, close, volume, timestamp: index * 60_000, trade_date: '', amount: 0,
  }))
  const index = new OHLCVIndex(bars)
  expect(index.range(1, 3)).toEqual({ open: 6, high: 11, low: 3, close: 8, volume: 570 })
})
