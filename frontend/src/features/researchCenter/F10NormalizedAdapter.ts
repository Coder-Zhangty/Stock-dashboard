import type { FinancialPeriod, Market, Observation, StatementPeriod, Valuation } from './contracts'

export type F10Period = StatementPeriod & { is_missing: boolean; start?: string }
const DAY = 86_400_000
const PERIOD_END_METRICS = new Set(['total_assets', 'total_liabilities', 'equity_attributable', 'cash_and_equivalents', 'roe'])

export function observedValue(reading?: Observation) {
  if (reading?.value == null || !String(reading.value).trim()) return undefined
  const value = Number(reading.value)
  return Number.isFinite(value) ? value : undefined
}

function shiftMonths(day: string, months: number) {
  const date = new Date(`${day.slice(0, 7)}-01T00:00:00Z`)
  date.setUTCMonth(date.getUTCMonth() + months)
  const last = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0)).getUTCDate()
  date.setUTCDate(Math.min(Number(day.slice(8)), last))
  return date.toISOString().slice(0, 10)
}

function daysBetween(first: string, last: string) {
  return (Date.parse(last) - Date.parse(first)) / DAY
}

function suitable(reading: Observation, basis: FinancialPeriod) {
  if (PERIOD_END_METRICS.has(reading.metric_id)) return true
  if (!reading.period_start || !reading.period_end) return false
  const days = daysBetween(reading.period_start, reading.period_end) + 1
  return basis === 'quarter' ? days >= 65 && days <= 122 : days >= 325 && days <= 390
}

export function normalizePeriods(raw: StatementPeriod[], basis: FinancialPeriod, slots?: number): F10Period[] {
  const ordered = [...raw].sort((a, b) => a.period_end.localeCompare(b.period_end))
  const result: F10Period[] = []
  const months = basis === 'annual' ? 12 : 3
  const missingGap = basis === 'annual' ? 420 : 135
  for (const item of ordered) {
    const before = result.at(-1)?.period_end
    if (before) {
      // Fill bounded gaps without replacing observed fiscal dates (including 52/53-week US quarters).
      for (let steps = 1; steps <= 20 && daysBetween(shiftMonths(before, (steps - 1) * months), item.period_end) > missingGap; steps++) {
        result.push({ period_end: shiftMonths(before, steps * months), observations: [], is_missing: true })
      }
    }
    const observations = item.observations.filter((row) => suitable(row, basis))
    const start = observations.find((row) => row.metric_id === 'revenue' && row.period_start)?.period_start ??
      observations.find((row) => row.period_start)?.period_start
    result.push({ period_end: item.period_end, observations, start, is_missing: !observations.some((row) => observedValue(row) !== undefined) })
  }
  if (slots && result.length) {
    const first = result[0].period_end
    for (let i = 1; result.length < slots; i++) {
      result.unshift({ period_end: shiftMonths(first, -i * months), observations: [], is_missing: true })
    }
    return result.slice(-slots)
  }
  return result
}

export function observation(period: F10Period | undefined, id: string) {
  return period?.observations.find((row) => row.metric_id === id)
}

export function previousYear<T extends { period_end: string }>(periods: T[], day: string) {
  return periods.findLast((row) => {
    const gap = daysBetween(row.period_end, day)
    return gap >= 345 && gap <= 385
  })
}

export function yearChange(current?: Observation, prior?: Observation, points = false) {
  const value = observedValue(current), old = observedValue(prior)
  if (value == null || old == null || !current || !prior || current.currency !== prior.currency ||
    current.standard !== prior.standard || current.source !== prior.source || current.unit !== prior.unit) return undefined
  return points ? value - old : old > 0 ? (value / old - 1) * 100 : undefined
}

export function periodLabel(period: F10Period, market: Market, basis: FinancialPeriod, zh: boolean) {
  const { period_end: end, start, is_missing: missing } = period
  if (missing) return `${end} · ${zh ? '缺期' : 'Missing period'}`
  if (start) return `${market === 'US' ? (zh ? (basis === 'quarter' ? '财季实际区间 ' : '实际财期 ') : 'Fiscal period ') : ''}${start} — ${end}`
  return `${end}${basis === 'ttm' ? (zh ? ' · 期末值' : ' · As of period end') : ''}`
}

export function quantile(sorted: number[], fraction: number) {
  if (!sorted.length) return undefined
  const index = (sorted.length - 1) * fraction
  const lower = Math.floor(index), upper = Math.ceil(index)
  return sorted[lower] + (sorted[upper] - sorted[lower]) * (index - lower)
}

export function normalizeValuation(rows: Valuation['points'], metric: string, current?: Observation) {
  const dates = [...new Set(rows.map((row) => row.date))].sort()
  const valid = new Map<string, number>(), shown = new Map<string, number>(), sources = new Map<string, string>()
  const excluded = new Map<string, number>()
  for (const row of rows) {
    const reading = row.observations.find((item) => item.metric_id === metric)
    const raw = observedValue(reading)
    if (raw === undefined || !reading || (current?.method && current.method !== reading.method)) continue
    sources.set(row.date, reading.source)
    if (metric === 'pe_ttm' && raw <= 0) { excluded.set(row.date, raw); continue }
    if (metric === 'pe_ttm' && raw > 100) excluded.set(row.date, raw)
    valid.set(row.date, raw)
    shown.set(row.date, metric === 'pe_ttm' ? Math.min(100, raw) : raw)
  }
  const currentDate = current?.valuation_date
  const anchor = currentDate && shown.has(currentDate) ? { date: currentDate, value: shown.get(currentDate)! } : undefined
  const sample = [...valid].filter(([day]) => !currentDate || day < currentDate).map(([, value]) => value).sort((a, b) => a - b)
  return { dates, valid, shown, sources, excluded, sample, anchor }
}

export type DailyPrice = { timestamp: number; close: number }
export function sessionReturn(bars: DailyPrice[], day: string) {
  const index = bars.findIndex((bar) => new Date(bar.timestamp).toISOString().slice(0, 10) === day)
  const change = (start: number, end: number) => {
    const from = bars[start], to = bars[end]
    return from && to && from.close > 0 ? (to.close / from.close - 1) * 100 : undefined
  }
  return index < 0 ? undefined : { before: change(index - 6, index - 1), after: change(index - 1, index + 4) }
}

export function marketToday(market: Market) {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: { CN:'Asia/Shanghai', HK:'Asia/Hong_Kong', US:'America/New_York' }[market],
    year: 'numeric', month: '2-digit', day: '2-digit' }).format(Date.now())
}
