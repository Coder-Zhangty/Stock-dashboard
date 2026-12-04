import { useEffect, useMemo, useState } from 'react'
import { requestJson } from '../../services/api'
import { cached, updateCache } from '../../services/workspaceSync'
import type { KLineItem } from '../../types'
import type { IndicatorBar } from '../../types/indicator'
import type { Adjustment } from '../../types/research'
import { isIntradayTimeframe, toTimeframe, type Timeframe } from './chartPeriods'
import type { WorkspaceSymbol } from './workspacePreferences'

export interface MarketSeries {
  symbol: string
  market: WorkspaceSymbol['market'] | 'SYNTHETIC'
  timeframe: Timeframe
  adjustment: 'forward' | 'unadjusted' | 'provider' | 'synthetic'
  source: string
  volume_unit: 'shares' | 'base_asset' | 'provider' | 'none'
  bars: (Pick<KLineItem, 'open' | 'high' | 'low' | 'close' | 'volume'> & { timestamp: number })[]
  breaks?: number[]
}

const EMPTY: KLineItem[] = []
const LIVE_HISTORY_LIMIT = 10_000
const MARKET_CACHE_KEY = 'public-market-series'

export function chartRows(bars: IndicatorBar[], timeframe: Timeframe): KLineItem[] {
  return bars.map((bar) => {
    const iso = new Date(bar.timestamp).toISOString()
    const trade_date = isIntradayTimeframe(timeframe) ? iso.slice(0, 16).replace('T', ' ') : iso.slice(0, 10)
    return { ...bar, trade_date, amount: 0 }
  })
}

export function useWorkspaceSeries(
  symbol: WorkspaceSymbol | null, period: string, adjustment?: Adjustment, live = false, workspace = live, count?: number,
) {
  const market = symbol?.market
  const code = symbol?.code
  const timeframe = toTimeframe(period)
  const path = market === 'FUTU' ? '/api/v1/market/futu/series' : '/api/market/series'
  const preferred = workspace && (market === 'HK' || market === 'US') && !symbol?.expression &&
    ['5m', '15m', '30m', '1H', '1D'].includes(timeframe)
  const query = market && code ? new URLSearchParams({
    market, symbol: code, timeframe, ...(adjustment ? { adjustment } : {}), ...(preferred ? { workspace: 'true' } : {}),
    ...(count ? { count: String(count) } : {}),
  }).toString() : ''
  const [result, setResult] = useState<{ query: string; series?: MarketSeries; error: string | null }>()
  useEffect(() => {
    if (!query) return
    const abort = new AbortController()
    let timer: number | undefined
    let pending = false
    function poll() {
      if (live && !abort.signal.aborted) {
        window.clearTimeout(timer)
        const delay = code?.startsWith('MACRO.') ? 300_000 : market === 'FUTU' ? 5000 : preferred && adjustment !== 'forward' ? 10_000 : 30_000
        timer = window.setTimeout(() => { if (document.hidden) poll(); else void load() }, delay)
      }
    }
    async function load() {
      if (pending) return
      pending = true
      try {
        const series = await requestJson<MarketSeries>(`${path}?${query}`, { signal: abort.signal, cache: 'no-store' })
        if (abort.signal.aborted) return
        if (series.bars.length && series.bars.length <= 500) {
          void updateCache<Record<string, MarketSeries>>(MARKET_CACHE_KEY, () => ({}), (stored) => {
            delete stored[query]
            return Object.fromEntries([...Object.entries(stored), [query, series]].slice(-24))
          }).catch(() => {})
        }
        setResult((current) => {
          const previous = current?.query === query ? current.series : undefined
          if (previous?.source === 'futu' && series.source !== 'futu' &&
              (series.bars.at(-1)?.timestamp ?? 0) <= (previous.bars.at(-1)?.timestamp ?? 0)) return current
          if (previous?.source === series.source && previous.adjustment === series.adjustment && previous.volume_unit === series.volume_unit) {
            if (previous.bars.length === series.bars.length && previous.bars.every((bar, index) => sameBar(bar, series.bars[index]))) return current
            if (live) return { query, series: mergeLatest(previous, series), error: null }
          }
          return { query, series, error: null }
        })
      } catch (error) {
        const saved = (await cached<Record<string, MarketSeries>>(MARKET_CACHE_KEY).catch(() => undefined))?.[query]
        if (!abort.signal.aborted) setResult((current) => current?.query === query && current.series
          ? current : saved ? { query, series: saved, error: null }
            : { query, error: error instanceof Error ? error.message : String(error) })
      } finally {
        pending = false
        poll()
      }
    }
    const online = () => {
      window.clearTimeout(timer)
      if (live && document.hidden) poll()
      else void load()
    }
    window.addEventListener('online', online)
    const visible = () => { if (live && !document.hidden) online() }
    document.addEventListener('visibilitychange', visible)
    void load()
    return () => {
      abort.abort()
      window.clearTimeout(timer)
      window.removeEventListener('online', online)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [path, query, live, preferred, market, adjustment])
  const current = result?.query === query ? result : undefined
  const series = current?.series
  const data = useMemo(() => series ? chartRows(series.bars, series.timeframe) : EMPTY, [series])
  return { data, series, loading: Boolean(query && !current), error: current?.error ?? null }
}

function sameBar(a: IndicatorBar, b: IndicatorBar) {
  return a.timestamp === b.timestamp && a.open === b.open && a.high === b.high && a.low === b.low && a.close === b.close && a.volume === b.volume
}

function mergeLatest(previous: MarketSeries, next: MarketSeries): MarketSeries {
  const prior = previous.bars, incoming = next.bars
  if (!prior.length || !incoming.length || incoming.length > LIVE_HISTORY_LIMIT) return next
  const head = prior.findIndex((bar) => bar.timestamp === incoming[0].timestamp)
  const overlap = prior.length - head
  if (head <= 0 || overlap < 2 || incoming.length < overlap || prior.at(-1)?.timestamp !== incoming[overlap - 1].timestamp) return next
  // An adjusted history correction has to replace the snapshot, including its warm-up.
  for (let i = 0; i < overlap - 1; i++) if (!sameBar(prior[head + i], incoming[i])) return next
  const bars = [...prior.slice(Math.max(0, head + incoming.length - LIVE_HISTORY_LIMIT), head), ...incoming]
  if (bars.length === prior.length && sameBar(bars.at(-1)!, prior.at(-1)!)) return previous
  const prefixBreaks = previous.breaks?.filter((stamp) => stamp > bars[0].timestamp && stamp <= incoming[0].timestamp) ?? []
  return { ...next, bars, breaks: [...new Set([...prefixBreaks, ...(next.breaks ?? [])])] }
}
