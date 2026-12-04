import { expect, test } from 'vitest'
import type { StockQuote } from '../types'
import { latestFutuQuote } from './useFutuQuoteStream'

test('keeps the most recent price during a disconnect and preserves REST-only fields', () => {
  const baseline: Partial<StockQuote> = {
    quote_at: '2026-12-01T03:59:57Z', latest_price: 86.9, prev_close: 86,
    futu_fields: { option_ex_data: { lot_size: 500 } },
  }
  const update = { data_time_ms: Date.parse('2026-12-01T03:59:58Z'), last_price: 87, option_data: { delta: 0.4 } }
  expect(latestFutuQuote(baseline, update)).toMatchObject({
    latest_price: 87, change_amount: 1, pushed: true, futu_fields: { option_ex_data: { lot_size: 500, delta: 0.4 } },
  })
  expect(latestFutuQuote(baseline, { ...update, disconnected: true })).toMatchObject({
    latest_price: 87, stale: true, pushed: false,
  })
  const recovered = { ...baseline, quote_at: '2026-12-01T03:59:58Z' }
  expect(latestFutuQuote(recovered, { ...update, disconnected: true })).toBe(recovered)
})
