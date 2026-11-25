import type { Market } from '../../components/MarketSwitcher'
import { chartPeriods } from './chartPeriods'

export interface WorkspaceSymbol {
  code: string
  market: Market | 'CRYPTO'
  expression?: true
}
export type ChartStyle = 'candles' | 'line'

const STORAGE_KEY = 'trade-dashboard:workspace'

export const toWorkspaceMarket = (market: string): Market => market === 'HK' || market === 'US' ? market : 'CN'
export const workspaceSymbolKey = ({ code, market }: WorkspaceSymbol) => `${market}:${code}`

export function parseWorkspaceCode(value: string, market: WorkspaceSymbol['market']): string | null {
  const code = value.trim().toUpperCase()
  if (market === 'HK') return /^\d{1,5}$/.test(code) ? code.padStart(5, '0') : null
  if (market === 'US') return /^(?:\^)?[A-Z][A-Z0-9]{0,11}(?:[.-][A-Z0-9]{1,5})?$/.test(code) ? code.replace('-', '.') : null
  if (market === 'CRYPTO') return /^[A-Z0-9]{2,12}-(USD|USDC|USDT|EUR|GBP|BTC)$/.test(code) ? code : null
  return /^\d{6}$/.test(code) ? code : null
}

export function parseWorkspaceSymbol(value: string, market: WorkspaceSymbol['market']): WorkspaceSymbol | null {
  const code = parseWorkspaceCode(value, market)
  if (code) return { market, code }
  const expression = value.trim().toUpperCase().replace(/\s+/g, ' ')
  if (expression.length > 160 || !/^[A-Z0-9^: .()+*/-]+$/.test(expression)) return null
  const prefixed = /^(CN|HK|US|CRYPTO):([A-Z0-9^.-]+)$/.exec(expression)
  if (prefixed) return parseWorkspaceSymbol(prefixed[2], prefixed[1] as WorkspaceSymbol['market'])
  if (!/[()+*/-]/.test(expression)) return null
  const defaultMarket = (market === 'CN' || market === 'HK') && /^\(*\^?[A-Z][A-Z0-9.]*\s*[-+*/]/.test(expression) ? 'US' : market
  return { code: expression, market: defaultMarket, expression: true }
}

export function readWorkspacePreferences() {
  const fallback = { symbol: { code: '600519', market: 'CN' } as WorkspaceSymbol, period: 'daily', redUp: false, style: 'candles' as ChartStyle }
  try {
    const value = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}')
    const market = value.symbol?.market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(value.symbol?.market)
    const symbol = parseWorkspaceSymbol(typeof value.symbol?.code === 'string' ? value.symbol.code : '', market) ?? fallback.symbol
    return {
      symbol,
      period: chartPeriods(symbol.market, true).includes(value.period) ? value.period as string : fallback.period,
      redUp: value.redUp === true,
      style: value.style === 'line' ? 'line' as const : fallback.style,
    }
  } catch {
    return fallback
  }
}

export function saveWorkspacePreferences(symbol: WorkspaceSymbol, period: string, redUp: boolean, style: ChartStyle) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ symbol, period, redUp, style }))
  } catch {
    // The workspace remains usable when storage is disabled.
  }
}
