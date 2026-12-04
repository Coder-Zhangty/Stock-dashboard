import type { WorkspaceSymbol } from './workspacePreferences'

export const FUTU_VENUES = ['HK', 'US', 'SH', 'SZ', 'BJ', 'SG', 'JP', 'KR', 'AU', 'CA', 'BMS', 'BMD', 'FX', 'GI',
  'CC', 'KS', 'EC', 'BD', 'FD', 'FT', 'FTSN', 'FTSP', 'TFD'] as const
export const MACRO_CODE = /^MACRO\.(?:HK|US|JP|SG|AU|CA|MY|CN)\.[0-9]{1,12}$/
export const FUTU_CODE = new RegExp(`^(?:${FUTU_VENUES.join('|')})\\.[A-Za-z0-9.][A-Za-z0-9._+-]{0,126}$`)
export const FUTU_TYPES: Record<string, [string, string]> = {
  ALL: ['全部', 'All'], STOCK: ['股票', 'Stocks'], ETF: ['基金', 'Funds'], FUTURE: ['期货', 'Futures'],
  DRVT: ['期权', 'Options'], FOREX: ['外汇', 'Forex'], CRYPTO: ['加密货币', 'Crypto'], IDX: ['指数', 'Indices'],
  BOND: ['债券', 'Bonds'], PREDICTION: ['事件合约', 'Event contracts'], OTHER: ['其他', 'Other'],
  WARRANT: ['窝轮 / 牛熊证', 'Warrants / CBBCs'], PLATE: ['板块', 'Sectors'], EC: ['经济', 'Economy'],
  TOKENIZED_FUND: ['代币化基金', 'Tokenized funds'],
  WEALTH_MANAGE: ['财富管理基金', 'Wealth funds'], OTC_STRUCT_NOTES: ['结构化票据', 'Structured notes'],
  SECURITY_PORTFOLIO: ['证券组合', 'Security portfolios'], PLATESET: ['板块集合', 'Sector collections'],
}

export function futuCode(symbol: WorkspaceSymbol) {
  if (symbol.expression) return undefined
  if (symbol.market === 'FUTU') return FUTU_CODE.test(symbol.code) ? symbol.code : undefined
  if (symbol.market === 'HK' || symbol.market === 'US' && !symbol.code.startsWith('^')) return `${symbol.market}.${symbol.code}`
  if (symbol.market === 'CN') {
    const venue = /^(?:4|8|920)/.test(symbol.code) ? 'BJ' : /^[569]/.test(symbol.code) ? 'SH' : 'SZ'
    return `${venue}.${symbol.code}`
  }
  return undefined
}

export function searchKindMatches(kind: string, value: string) {
  if (kind === 'ALL') return true
  if (kind === 'ETF') return ['ETF', 'WEALTH_MANAGE', 'TOKENIZED_FUND'].includes(value)
  if (kind === 'OTHER') return !['STOCK', 'ETF', 'WEALTH_MANAGE', 'TOKENIZED_FUND', 'FUTURE', 'FOREX', 'CRYPTO',
    'IDX', 'BOND', 'EC', 'DRVT', 'PREDICTION'].includes(value)
  return kind === value
}

export interface FutuSearchRow {
  code: string
  market?: string
  name?: string
  sc_name?: string
  tc_name?: string
  sec_type?: string
  icon_url?: string
  underlying_code?: string
}

export function viewForFutu(row: FutuSearchRow): WorkspaceSymbol {
  const dot = row.code.indexOf('.')
  const venue = row.code.slice(0, dot)
  const code = row.code.slice(dot + 1)
  if (row.sec_type === 'STOCK' || row.sec_type === 'ETF') {
    if (venue === 'HK' && /^\d{5}$/.test(code)) return { market: 'HK', code }
    if (venue === 'US' && /^[A-Z][A-Z0-9]{0,11}(?:\.[A-Z0-9]{1,5})?$/.test(code)) return { market: 'US', code }
    if (['SH', 'SZ', 'BJ'].includes(venue) && /^\d{6}$/.test(code)) return { market: 'CN', code }
  }
  return { market: 'FUTU', code: row.code }
}
