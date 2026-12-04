import { describe, expect, it } from 'vitest'
import { normalizePeriods, normalizeValuation, periodLabel, quantile, sessionReturn, yearChange } from './F10NormalizedAdapter'
import type { Observation } from './contracts'

const revenue = (start: string, end: string, value: string): Observation => ({
  metric_id: 'revenue', period_start: start, period_end: end, value, currency: 'USD', source: 'SEC EDGAR', unit: 'currency',
})

describe('F10 normalization', () => {
  it('preserves fiscal dates, inserts missing quarters, and rejects cumulative values in the quarterly view', () => {
    const march = revenue('2024-12-29', '2025-03-29', '89')
    const september = revenue('2025-06-29', '2025-09-27', '102')
    const annual = revenue('2024-09-29', '2025-09-27', '406')
    const entries = [{ period_end: march.period_end!, observations: [march] },
      { period_end: september.period_end!, observations: [september, annual] }]
    const result = normalizePeriods(entries, 'quarter')
    expect(result.map((part) => part.is_missing)).toEqual([false, true, false])
    expect(result[2].observations).toEqual([september])
    expect(periodLabel(result[2], 'US', 'quarter', false)).toContain('2025-06-29 — 2025-09-27')
    expect(normalizePeriods(entries, 'ttm')[2].observations).toEqual([annual])
  })

  it('leaves year-over-year growth empty on a negative base or across currencies', () => {
    const current = revenue('2025-06-29', '2025-09-27', '120')
    const previous = revenue('2024-06-30', '2024-09-28', '100')
    expect(yearChange(current, previous)).toBeCloseTo(20)
    expect(yearChange(current, { ...previous, value: '-100' })).toBeUndefined()
    expect(yearChange(current, { ...previous, currency: 'CNY' })).toBeUndefined()
  })

  it('leaves non-positive P/E blank and clips the chart without changing the raw historical sample', () => {
    const pe = (value: string, date: string): Observation => ({ metric_id: 'pe_ttm', source: 'fixture', unit: 'multiple',
      value, valuation_date: date, method: 'one_basis' })
    const raw = [pe('20', '2025-01-03'), pe('-12', '2025-01-10'), pe('240', '2025-01-17'), pe('30', '2025-01-24')]
    const data = normalizeValuation(raw.map((row) => ({ date: row.valuation_date!, observations: [row] })), 'pe_ttm', raw[3])
    expect(data.shown.has('2025-01-10')).toBe(false)
    expect(data.shown.get('2025-01-17')).toBe(100)
    expect(data.excluded.get('2025-01-17')).toBe(240)
    expect(data.sample).toEqual([20, 240])
    expect(quantile(data.sample, .5)).toBe(130)
    expect(data.anchor).toEqual({ date: '2025-01-24', value: 30 })
  })

  it('leaves the post-event return empty until the fifth session is present', () => {
    const origin = Date.parse('2025-08-01')
    const bars = Array.from({ length: 11 }, (_, index) => ({ timestamp: origin + index * 86_400_000, close: 100 + index }))
    const full = sessionReturn(bars, '2025-08-07')
    expect(full?.before).toBeCloseTo(5)
    expect(full?.after).toBeCloseTo((110 / 105 - 1) * 100)
    expect(sessionReturn(bars.slice(0, -1), '2025-08-07')?.after).toBeUndefined()
    expect(sessionReturn(bars, '2025-08-18')).toBeUndefined()
  })
})
