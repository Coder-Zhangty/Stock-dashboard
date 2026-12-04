import { expect, test } from 'vitest'
import type { StockQuote } from '../types'
import { chooseNewerQuote } from './quoteSnapshot'

test('an older or undated quote cannot replace a timestamped fallback', () => {
  const latest: Partial<StockQuote> = { quote_at: '2026-12-01T03:59:57Z', latest_price: 86.9, stale: false }
  expect(chooseNewerQuote(latest, { ...latest, quote_at: '2026-12-01T03:51:00Z', latest_price: 86.8 }))
    .toEqual({ ...latest, stale: true })
  expect(chooseNewerQuote(latest, { latest_price: 86.8 })).toEqual({ ...latest, stale: true })
  const arriving = { quote_at: '2026-12-01T05:01:00Z', latest_price: 87, stale: true }
  expect(chooseNewerQuote(latest, arriving)).toBe(arriving)
})
