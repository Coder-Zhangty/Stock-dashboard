import type { Market } from '../../components/MarketSwitcher'
import type { Adjustment } from '../../types/research'
import { chartPeriods } from './chartPeriods'
import { FUTU_CODE, MACRO_CODE } from './futuSymbols'
import { defaultPeriod } from '../../components/settings/terminalPreferences'

export interface WorkspaceSymbol {
  code: string
  market: Market | 'CRYPTO' | 'FUTU'
  expression?: true
}
export type ChartStyle = 'candles' | 'line'
type LocalChartSettings = { showVolume: boolean; ratio?: number; adjustment?: Adjustment }

const STORAGE_KEY = 'trade-dashboard:workspace'
export const GRID_KEY = 'trade-dashboard:chart-grid'
export const INDICATORS_KEY = 'trade-dashboard:indicators-v1'
const chartViewStorage = (pane: number) => `trade-dashboard:desktop-viewport-${pane}`
const LOCAL_LAYOUT_KEYS = [STORAGE_KEY, GRID_KEY, INDICATORS_KEY, ...Array.from({ length: 8 }, (_, pane) => chartViewStorage(pane))]

export const localLayoutKey = (key: string, tab?: string) => tab ? `${key}:${tab}` : key
export const desktopViewportKey = (tab: string, pane: number) => localLayoutKey(chartViewStorage(pane), tab)

export function clearLocalLayout(tab: string) {
  try {
    for (const key of LOCAL_LAYOUT_KEYS) localStorage.removeItem(localLayoutKey(key, tab))
  } catch { /* Storage may be disabled. */ }
}

export function copyLocalLayout(source: string, target: string, primary: boolean) {
  try {
    for (const key of LOCAL_LAYOUT_KEYS) {
      const value = localStorage.getItem(localLayoutKey(key, source)) ?? (primary ? localStorage.getItem(key) : null)
      if (value !== null) localStorage.setItem(localLayoutKey(key, target), value)
    }
  } catch { /* Storage may be disabled. */ }
}

export const toWorkspaceMarket = (market: string): Market | 'FUTU' => market === 'HK' || market === 'US' || market === 'FUTU' ? market : 'CN'
export const workspaceSymbolKey = ({ code, market }: WorkspaceSymbol) => `${market}:${code}`

export function parseWorkspaceCode(value: string, market: WorkspaceSymbol['market']): string | null {
  if (market === 'FUTU') return FUTU_CODE.test(value.trim()) || MACRO_CODE.test(value.trim()) ? value.trim() : null
  const code = value.trim().toUpperCase()
  if (market === 'HK') return /^\d{1,5}$/.test(code) ? code.padStart(5, '0') : null
  if (market === 'US') return /^(?:\^)?[A-Z][A-Z0-9]{0,11}(?:[.-][A-Z0-9]{1,5})?$/.test(code) ? code.replace('-', '.') : null
  if (market === 'CRYPTO') return /^[A-Z0-9]{2,12}-(USD|USDC|USDT|EUR|GBP|BTC)$/.test(code) ? code : null
  return /^\d{6}$/.test(code) ? code : null
}

export function parseWorkspaceSymbol(value: string, market: WorkspaceSymbol['market']): WorkspaceSymbol | null {
  const code = parseWorkspaceCode(value, market)
  if (code) return { market, code }
  if (market === 'FUTU') return null
  const expression = value.trim().toUpperCase().replace(/\s+/g, ' ')
  if (expression.length > 160 || !/^[A-Z0-9^: .()+*/-]+$/.test(expression)) return null
  const prefixed = /^(CN|HK|US|CRYPTO):([A-Z0-9^.-]+)$/.exec(expression)
  if (prefixed) return parseWorkspaceSymbol(prefixed[2], prefixed[1] as WorkspaceSymbol['market'])
  if (!/[()+*/-]/.test(expression)) return null
  const defaultMarket = (market === 'CN' || market === 'HK') && /^\(*\^?[A-Z][A-Z0-9.]*\s*[-+*/]/.test(expression) ? 'US' : market
  return { code: expression, market: defaultMarket, expression: true }
}

export function readWorkspacePreferences(tab?: string) {
  const fallback = { symbol: { code: '600519', market: 'CN' } as WorkspaceSymbol, period: defaultPeriod({ code: '600519', market: 'CN' }), redUp: false,
    style: 'candles' as ChartStyle, chart: undefined as LocalChartSettings | undefined }
  try {
    const value = JSON.parse(localStorage.getItem(localLayoutKey(STORAGE_KEY, tab)) ?? '{}')
    const market = value.symbol?.market === 'CRYPTO' || value.symbol?.market === 'FUTU'
      ? value.symbol.market : toWorkspaceMarket(value.symbol?.market)
    const symbol = parseWorkspaceSymbol(typeof value.symbol?.code === 'string' ? value.symbol.code : '', market) ?? fallback.symbol
    return {
      symbol,
      period: chartPeriods(symbol, true).includes(value.period) ? value.period as string : defaultPeriod(symbol),
      redUp: value.redUp === true,
      style: value.style === 'line' ? 'line' as const : fallback.style,
      chart: tab && value.chart ? {
        showVolume: value.chart.showVolume !== false,
        ratio: typeof value.chart.ratio === 'number' && value.chart.ratio >= .45 && value.chart.ratio <= .9 ? value.chart.ratio : undefined,
        adjustment: value.chart.adjustment === 'forward' || value.chart.adjustment === 'unadjusted' ? value.chart.adjustment as Adjustment : undefined,
      } : undefined,
    }
  } catch {
    return fallback
  }
}

export function saveWorkspacePreferences(symbol: WorkspaceSymbol, period: string, redUp: boolean, style: ChartStyle, tab?: string, chart?: LocalChartSettings) {
  try {
    localStorage.setItem(localLayoutKey(STORAGE_KEY, tab), JSON.stringify({ symbol, period, redUp, style, chart }))
  } catch {
    // The workspace remains usable when storage is disabled.
  }
}
