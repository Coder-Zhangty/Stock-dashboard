import { useEffect, useMemo, useState } from 'react'
import { requestJson } from '../../services/api'
import type { KLineItem } from '../../types'
import type { IndicatorBar } from '../../types/indicator'
import type { Adjustment } from '../../types/research'
import { toTimeframe, type Timeframe } from './chartPeriods'
import type { WorkspaceSymbol } from './workspacePreferences'

interface MarketSeries {
  symbol: string
  market: WorkspaceSymbol['market'] | 'SYNTHETIC'
  timeframe: Timeframe
  adjustment: 'forward' | 'unadjusted' | 'provider' | 'synthetic'
  source: string
  volume_unit: 'shares' | 'base_asset' | 'provider' | 'none'
  bars: (Pick<KLineItem, 'open' | 'high' | 'low' | 'close' | 'volume'> & { timestamp: number })[]
}

const EMPTY: KLineItem[] = []

export function chartRows(bars: IndicatorBar[], timeframe: Timeframe): KLineItem[] {
  return bars.map((bar) => {
    const iso = new Date(bar.timestamp).toISOString()
    const trade_date = ['1D', '1W', '1M'].includes(timeframe) ? iso.slice(0, 10) : iso.slice(0, 16).replace('T', ' ')
    return { ...bar, trade_date, amount: 0 }
  })
}

export function useWorkspaceSeries(symbol: WorkspaceSymbol | null, period: string, adjustment?: Adjustment) {
  const market = symbol?.market
  const code = symbol?.code
  const timeframe = toTimeframe(period)
  const query = market && code ? new URLSearchParams({ market, symbol: code, timeframe, ...(adjustment ? { adjustment } : {}) }).toString() : ''
  const [result, setResult] = useState<{ query: string; series?: MarketSeries; error: string | null }>()
  useEffect(() => {
    if (!query) return
    let active = true
    requestJson<MarketSeries>(`/api/market/series?${query}`).then((series) => {
      if (active) setResult({ query, series, error: null })
    }).catch((error: Error) => {
      if (active) setResult({ query, error: error.message })
    })
    return () => { active = false }
  }, [query])
  const current = result?.query === query ? result : undefined
  const series = current?.series
  const data = useMemo(() => series ? chartRows(series.bars, series.timeframe) : EMPTY, [series])
  return { data, series, loading: Boolean(query && !current), error: current?.error ?? null }
}
