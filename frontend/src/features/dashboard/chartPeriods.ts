export const TIMEFRAMES = {
  '5min': '5m', '15min': '15m', '30min': '30m', '60min': '1H', daily: '1D', weekly: '1W', monthly: '1M',
} as const

export type Timeframe = (typeof TIMEFRAMES)[keyof typeof TIMEFRAMES]

export function chartPeriods(market: string, unified = false): string[] {
  if (!unified && market !== 'CN') return ['daily', 'weekly', 'monthly']
  if (market === 'CRYPTO') return ['5min', '15min', '60min', 'daily']
  return Object.keys(TIMEFRAMES)
}

export function toTimeframe(period: string): Timeframe {
  return TIMEFRAMES[period as keyof typeof TIMEFRAMES] ?? '1D'
}
