import type { WorkspaceSymbol } from './workspacePreferences'
import { MACRO_CODE } from './futuSymbols'

export const TIMEFRAMES = {
  '1min': '1m', '2min': '2m', '3min': '3m', '5min': '5m', '10min': '10m', '15min': '15m', '30min': '30m', '45min': '45m',
  '60min': '1H', '120min': '2H', '180min': '3H', '240min': '4H',
  daily: '1D', weekly: '1W', monthly: '1M', quarterly: '3M', semiannual: '6M', yearly: '12M',
} as const

export type ChartPeriod = keyof typeof TIMEFRAMES
export type Timeframe = (typeof TIMEFRAMES)[ChartPeriod]

export const TIMEFRAME_MINUTES: Partial<Record<Timeframe, number>> = {
  '1m': 1, '2m': 2, '3m': 3, '5m': 5, '10m': 10, '15m': 15, '30m': 30, '45m': 45,
  '1H': 60, '2H': 120, '3H': 180, '4H': 240,
}
export const TIMEFRAME_MONTHS: Partial<Record<Timeframe, number>> = { '1M': 1, '3M': 3, '6M': 6, '12M': 12 }

export function isIntradayTimeframe(timeframe: Timeframe) {
  return TIMEFRAME_MINUTES[timeframe] !== undefined
}

const LEGACY_CALENDAR = ['daily', 'weekly', 'monthly']
const LEGACY_CN = ['5min', '15min', '30min', '60min', ...LEGACY_CALENDAR]
const ONE_MINUTE_PERIODS = ['1min', '2min', '3min']

function includesChina(symbol: string | WorkspaceSymbol) {
  if (typeof symbol === 'string') return symbol === 'CN'
  if (!symbol.expression) return symbol.market === 'CN'
  if (/\bCN:/.test(symbol.code)) return true
  const remainder = symbol.code.replace(/\b(?:CRYPTO:[A-Z0-9]+-[A-Z0-9]+|(?:CN|HK|US):[\^A-Z0-9.]+)/g, '')
  return symbol.market === 'CN' && /[A-Z0-9]/.test(remainder)
}

export function chartPeriods(symbol: string | WorkspaceSymbol, unified = false): string[] {
  if (typeof symbol !== 'string' && symbol.market === 'FUTU') {
    if (MACRO_CODE.test(symbol.code)) return ['daily']
    return Object.keys(TIMEFRAMES).filter((period) => !['2min', '45min', 'semiannual'].includes(period))
  }
  if (!unified) return [...(includesChina(symbol) ? LEGACY_CN : LEGACY_CALENDAR)]
  const periods = Object.keys(TIMEFRAMES)
  return includesChina(symbol) ? periods.filter((period) => !ONE_MINUTE_PERIODS.includes(period)) : periods
}

export function chartPeriodLabel(period: string): string {
  return Object.prototype.hasOwnProperty.call(TIMEFRAMES, period) ? TIMEFRAMES[period as ChartPeriod] : period
}

export function toTimeframe(period: string): Timeframe {
  return Object.prototype.hasOwnProperty.call(TIMEFRAMES, period) ? TIMEFRAMES[period as ChartPeriod] : '1D'
}
