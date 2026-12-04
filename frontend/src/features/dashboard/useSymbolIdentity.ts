import { useEffect, useState } from 'react'
import { requestJson } from '../../services/api'
import type { StockQuote, WatchlistItem } from '../../types'
import { toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from './workspacePreferences'
import type { FutuSearchRow } from './futuSymbols'
import { MACRO_CODE } from './futuSymbols'

export type SymbolIdentity = { name?: string; exchange?: string; kind?: string; iconUrl?: string; underlyingCode?: string }
type DirectoryEntry = WorkspaceSymbol & SymbolIdentity
const catalog = new Map<string, Promise<DirectoryEntry | undefined>>()

async function withUnderlying(entry: DirectoryEntry) {
  if (entry.underlyingCode || !['DRVT', 'WARRANT'].includes(entry.kind ?? '')) return entry
  const endpoint = `/api/v1/market/futu/data/basics?${new URLSearchParams({ symbol: entry.code })}`
  try {
    const { data } = await requestJson<{ data?: { basic_list?: { code: string; stock_owner?: string }[] } }>(endpoint)
    const underlyingCode = data?.basic_list?.find((row) => row.code === entry.code)?.stock_owner
    return underlyingCode ? { ...entry, underlyingCode } : entry
  } catch {
    return entry
  }
}

export function rememberSymbolIdentity(entry: DirectoryEntry) {
  catalog.set(workspaceSymbolKey(entry), Promise.resolve(entry))
  if (catalog.size > 256) catalog.delete(catalog.keys().next().value!)
}

function lookup(market: WorkspaceSymbol['market'], code: string) {
  const key = `${market}:${code}`
  const known = catalog.get(key)
  if (known) return known
  const query = new URLSearchParams({ market, q: code, limit: '1' })
  if (market === 'FUTU' && /^(?:KS|EC)\./.test(code)) query.set('kind', 'PREDICTION')
  const pending = (market === 'FUTU'
    ? requestJson<FutuSearchRow[]>(`/api/v1/market/futu/search?${query}`).then((rows) => {
      const row = rows.find((entry) => entry.code === code)
      return row ? withUnderlying({ code, market, name: row.sc_name || row.name || code, exchange: row.market, kind: row.sec_type,
        iconUrl: row.icon_url, underlyingCode: row.underlying_code }) : undefined
    })
    : requestJson<DirectoryEntry[]>(`/api/market/symbols?${query}`)
      .then((rows) => rows.find((row) => row.market === market && row.code === code)))
    .catch(() => undefined)
  catalog.set(key, pending)
  if (catalog.size > 256) catalog.delete(catalog.keys().next().value!)
  void pending.then((entry) => { if (!entry && catalog.get(key) === pending) catalog.delete(key) })
  return pending
}

export function useSymbolIdentity(symbol: WorkspaceSymbol, watchlist: WatchlistItem[], quote?: StockQuote | null, english = false): SymbolIdentity {
  const { code, market, expression } = symbol
  const key = workspaceSymbolKey(symbol)
  const [result, setResult] = useState<{ key: string; entry?: DirectoryEntry }>()
  useEffect(() => {
    if (expression) return
    let current = true
    void lookup(market, code).then((entry) => { if (current) setResult({ key, entry }) })
    return () => { current = false }
  }, [market, code, key, expression])
  if (expression) return {}
  const entry = result?.key === key ? result.entry : undefined
  const saved = watchlist.find((item) => item.code === code && (item.market === market || toWorkspaceMarket(item.market) === market))
  const names = [english ? quote?.name_en : undefined, quote?.name, saved?.name, entry?.name]
  const option = quote?.futu_fields?.option_ex_data as { stock_owner?: unknown } | undefined
  return { name: names.find((name) => name?.trim() && name.trim().toUpperCase() !== code.toUpperCase()),
    exchange: entry?.exchange ?? (market === 'FUTU' ? code.split('.')[MACRO_CODE.test(code) ? 1 : 0] : market === 'HK' ? 'HKEX' : market === 'CN' && quote?.market !== 'CN' ? quote?.market : undefined),
    kind: entry?.kind ?? saved?.instrument_type, iconUrl: entry?.iconUrl ?? saved?.icon_url,
    underlyingCode: entry?.underlyingCode ?? saved?.underlying_code ?? (typeof option?.stock_owner === 'string' ? option.stock_owner : undefined) }
}
