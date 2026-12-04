import { useState, useEffect, useCallback, useRef } from 'react'
import type { StockQuote, KLineItem, NewsItem, WatchlistItem, StockSearchResult, StockBrief, MinuteBar, FundFlowItem, CyqData, IndexItem, SentimentResult } from '../types'
import type { Market } from '../components/MarketSwitcher'
import { useRealtimeQuotes } from './useRealtimeQuotes'
import { chooseNewerQuote } from '../lib/quoteSnapshot'
import { useCloudWorkspace } from '../contexts/CloudWorkspaceContext'
import {
  requestJson,
  fetchSpotList,
  fetchQuote,
  fetchKLine,
  fetchNews,
  fetchWatchlist,
  searchStocks,
  fetchStockBrief,
  fetchIndices,
  fetchBreadth,
  fetchNewsSummary,
  fetchNewsSummaryEnabled,
  setNewsSummaryEnabled,
  refreshNewsSummary,
  fetchStockSentiment,
  fetchMinuteLine,
  fetchFundFlow,
  fetchCyqData,
  fetchMarketTurnover,
  fetchNorthboundFlow,
  fetchHKQuote,
  fetchHKBatchQuotes,
  fetchHKIndices,
  fetchHKPopular,
  fetchUSQuote,
  fetchUSBatchQuotes,
  fetchUSIndices,
  fetchUSPopular,
  fetchHKKLine,
  fetchUSKLine,
  fetchHKSpot,
  fetchUSSpot,
} from '../services/api'

const SPOT_LOADERS = { CN: fetchSpotList, HK: fetchHKSpot, US: fetchUSSpot }
const KLINE_LOADERS = { CN: fetchKLine, HK: fetchHKKLine, US: fetchUSKLine }
const SPOT_PAGE_SIZE = 100
const EMPTY_SPOT = {
  query: '', data: [] as StockQuote[], page: 1, total: 0,
  loading: true, loadingMore: false, error: null as string | null,
}

export function useSpotList(market: Market, sortBy: string, sortOrder: string, filters: Record<string, number>, enabled = true) {
  const filterKey = market === 'CN' ? JSON.stringify(filters) : '{}'
  const query = `${market}:${sortBy}:${sortOrder}:${filterKey}`
  const [result, setResult] = useState(EMPTY_SPOT)
  const current = result.query === query ? result : EMPTY_SPOT
  const request = useRef(0)
  const paging = useRef(false)

  const load = useCallback(async (page: number, append = false) => {
    if (!enabled || (append && paging.current)) return
    paging.current = true
    const id = ++request.current
    setResult((previous) => ({
      ...(previous.query === query ? previous : EMPTY_SPOT),
      query, loading: !append, loadingMore: append, error: null,
    }))
    try {
      const response = await SPOT_LOADERS[market](page, SPOT_PAGE_SIZE, sortBy, sortOrder, JSON.parse(filterKey))
      if (request.current !== id) return
      setResult((previous) => ({
        query, page, total: response.total,
        data: append ? [...previous.data, ...response.data] : response.data,
        loading: false, loadingMore: false, error: null,
      }))
    } catch (error) {
      if (request.current === id) {
        setResult((previous) => ({
          ...previous, loading: false, loadingMore: false,
          error: error instanceof Error ? error.message : '获取行情失败',
        }))
      }
    } finally {
      if (request.current === id) paging.current = false
    }
  }, [enabled, filterKey, market, query, sortBy, sortOrder])

  useEffect(() => {
    void load(1)
    return () => { request.current++; paging.current = false }
  }, [load])

  return {
    ...current, pageSize: SPOT_PAGE_SIZE,
    loadPage: load,
    refresh: () => load(current.page),
    loadMore: () => {
      if (!current.loading && current.page * SPOT_PAGE_SIZE < current.total) {
        void load(current.page + 1, true)
      }
    },
  }
}

async function loadStockQuote(market: Market, code: string): Promise<StockQuote> {
  if (market === 'CN') {
    const quote = await fetchQuote(code)
    if ('error' in quote) throw new Error(quote.error)
    return quote
  }
  const response = await (market === 'HK' ? fetchHKQuote(code) : fetchUSQuote(code))
  if (!response.data) throw new Error(response.error ?? '获取报价失败')
  return response.data
}

async function loadWorkspaceQuotes(market: Market | 'FUTU', codes: string[]) {
  const query = new URLSearchParams({ market, codes: codes.join(',') })
  const path = market === 'FUTU' ? '/api/v1/market/futu/quotes' : '/api/v1/market/quotes'
  try {
    return (await requestJson<{ data: Record<string, StockQuote> }>(`${path}?${query}`, { cache: 'no-store' })).data
  } catch {
    return {}
  }
}

export function useStockQuote(market: Market | 'FUTU', code: string, enabled = true, workspace = false, pushedAt?: number) {
  const key = `${market}:${code}`
  const lastPush = useRef(pushedAt)
  lastPush.current = pushedAt
  const [result, setResult] = useState<{ key: string; quote: StockQuote | null; error: string | null }>()

  useEffect(() => {
    if (!enabled) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const load = async () => {
      try {
        const preferred = workspace && market !== 'CN' ? (await loadWorkspaceQuotes(market, [code]))[code] : undefined
        if (market === 'FUTU' && !preferred) throw new Error('Futu quote unavailable')
        let quote = preferred
        if (!quote && market !== 'FUTU') quote = await loadStockQuote(market, code)
        else if (quote?.stale && market !== 'FUTU') {
          const fallback = await loadStockQuote(market, code).catch(() => null)
          if (fallback) quote = chooseNewerQuote(quote, fallback)
        }
        if (active) setResult((previous) => ({
          key, quote: quote ? chooseNewerQuote(previous?.key === key ? previous.quote : null, quote) : null, error: null,
        }))
      } catch (error) {
        if (active) setResult((previous) => ({
          key, quote: previous?.key === key ? previous.quote : null,
          error: error instanceof Error ? error.message : '获取报价失败',
        }))
      } finally {
        if (active) timer = setTimeout(refresh, workspace ? 3000 : market === 'US' ? 10000 : 5000)
      }
    }
    let lastLoad = 0
    async function refresh() {
      if (Date.now() - (lastPush.current ?? 0) < 15_000 && Date.now() - lastLoad < 45_000) {
        timer = setTimeout(refresh, 3000)
        return
      }
      lastLoad = Date.now()
      await load()
    }
    void refresh()
    return () => { active = false; clearTimeout(timer) }
  }, [market, code, key, enabled, workspace])

  return enabled && result?.key === key ? { ...result, loading: false } : { quote: null, error: null, loading: enabled }
}

export function useKLine(market: Market, code: string, period: string, enabled = true, count = 120) {
  const key = `${market}:${code}:${period}:${count}`
  const [result, setResult] = useState<{ key: string; data: KLineItem[]; error: string | null }>()

  useEffect(() => {
    if (!enabled) return
    let active = true
    KLINE_LOADERS[market](code, period, count).then((response) => {
      if (active) setResult({ key, data: response.data ?? [], error: null })
    }).catch((error) => {
      if (active) setResult({ key, data: [], error: error instanceof Error ? error.message : '获取K线失败' })
    })
    return () => { active = false }
  }, [market, code, period, count, key, enabled])

  return result?.key === key ? { ...result, loading: false } : { data: [], error: null, loading: enabled }
}

export function useNews(enabled = true) {
  const [data, setData] = useState<NewsItem[]>([])
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [hasMore, setHasMore] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    setError(null)
    try {
      const res = await fetchNews(50, 0)
      setData(res || [])
      setHasMore((res || []).length >= 50)
    } catch (e) {
      setError(e instanceof Error ? e.message : '获取新闻失败')
    } finally {
      setLoading(false)
    }
  }, [])

  const loadMore = useCallback(async () => {
    if (loadingMore || !hasMore) return
    setLoadingMore(true)
    try {
      const res = await fetchNews(50, data.length)
      if (res && res.length > 0) {
        setData(prev => [...prev, ...res])
        setHasMore(res.length >= 50)
      } else {
        setHasMore(false)
      }
    } catch {
      // silent
    } finally {
      setLoadingMore(false)
    }
  }, [data.length, loadingMore, hasMore])

  useEffect(() => { if (enabled) void load() }, [enabled, load])

  const silentReload = useCallback(async () => {
    setRefreshing(true)
    try {
      await load(true)
    } finally {
      setRefreshing(false)
    }
  }, [load])

  return { data, loading, loadingMore, refreshing, hasMore, error, reload: silentReload, loadMore }
}

export function useWatchlist() {
  const cloud = useCloudWorkspace()
  const storage = 'trade-dashboard:guest-watchlist'
  const [data, setData] = useState<WatchlistItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    if (cloud.userId) return
    setLoading(true)
    setError(null)
    try {
      let local: WatchlistItem[] | null = null
      try { local = JSON.parse(localStorage.getItem(storage) ?? 'null') } catch { /* use the legacy local list */ }
      const result = local ?? await fetchWatchlist()
      setData(result || [])
    } catch (e) {
      setError(e instanceof Error ? e.message : '获取自选股失败')
    } finally {
      setLoading(false)
    }
  }, [cloud.userId])

  useEffect(() => { load() }, [load])

  function saveGuest(next: WatchlistItem[]) {
    localStorage.setItem(storage, JSON.stringify(next))
    setData(next)
    window.dispatchEvent(new Event(storage))
  }

  useEffect(() => {
    window.addEventListener(storage, load)
    return () => window.removeEventListener(storage, load)
  }, [load])

  const add = async (code: string, name: string, market = 'SH', instrument_type?: string,
    artwork?: Pick<WatchlistItem, 'icon_url' | 'underlying_code'>) => {
    const item = { code, name, market, notes: '', added_at: new Date().toISOString(), instrument_type, ...artwork }
    const addUnique = (items: WatchlistItem[]) => items.some((old) => old.code === code && old.market === market) ? items : [item, ...items]
    if (cloud.userId) {
      if (!cloud.assets) throw new Error('Cloud watchlist is loading.')
      cloud.editAssets((current) => ({ ...current, watch_groups: current.watch_groups.map((group, index) =>
        index === 0 ? { ...group, items: addUnique(group.items) } : group) }))
    } else saveGuest(addUnique(data))
  }

  const remove = async (code: string) => {
    if (cloud.userId) cloud.editAssets((current) => ({ ...current,
      watch_groups: current.watch_groups.map((group) => ({ ...group, items: group.items.filter((item) => item.code !== code) })) }))
    else saveGuest(data.filter((item) => item.code !== code))
  }

  const cloudItems = [...new Map(cloud.assets?.watch_groups.flatMap((group) =>
    group.items.map((item) => [`${item.market}:${item.code}`, item] as const))).values()]
  return { data: cloud.userId ? cloudItems : data, loading: cloud.userId ? !cloud.assets : loading,
    error: cloud.userId ? cloud.sync.assetError ?? cloud.sync.error : error, add, remove, reload: cloud.userId ? cloud.reload : load }
}

export function useWatchlistQuotes(items: WatchlistItem[], workspace = false, live?: (code: string, market: string) => boolean) {
  const liveQuote = useRef(live)
  liveQuote.current = live
  const cnCodes = items.filter((item) => !['HK', 'US', 'FUTU', 'CRYPTO'].includes(item.market)).map((item) => item.code)
  const hk = items.filter((item) => item.market === 'HK').map((item) => item.code).join(',')
  const us = items.filter((item) => item.market === 'US').map((item) => item.code).join(',')
  const futu = items.filter((item) => item.market === 'FUTU' && !item.code.startsWith('MACRO.')).map((item) => item.code).join(',')
  const cn = useRealtimeQuotes(cnCodes)
  const [quotes, setQuotes] = useState<Record<string, Partial<StockQuote>>>({})

  useEffect(() => {
    let active = true
    const timers: ReturnType<typeof setTimeout>[] = []
    setQuotes({})
    const poll = (market: 'HK' | 'US' | 'FUTU', list: string, index: number) => {
      if (!list) return
      const symbols = list.split(',')
      let lastFullFetch = 0
      const load = async () => {
        const now = Date.now()
        const codes = now - lastFullFetch > 45_000 ? symbols : symbols.filter((code) => !liveQuote.current?.(code, market))
        if (codes.length === symbols.length) lastFullFetch = now
        const delay = workspace ? 3000 : 10000
        if (!codes.length) {
          timers[index] = setTimeout(load, delay)
          return
        }
        const preferred = workspace ? await loadWorkspaceQuotes(market, codes) : {}
        const remaining = codes.filter((code) => !preferred[code] || preferred[code].stale)
        const fallback = remaining.length && market !== 'FUTU'
          ? (await (market === 'HK' ? fetchHKBatchQuotes : fetchUSBatchQuotes)(remaining).catch(() => null))?.data
          : undefined
        if (!active) return
        setQuotes((previous) => {
          const next = { ...previous }
          for (const code of codes) {
            const snapshot = fallback?.[code] ? chooseNewerQuote(preferred[code], fallback[code]) : preferred[code]
            if (snapshot) next[code] = chooseNewerQuote(previous[code], snapshot)
            else if (previous[code]) next[code] = { ...previous[code], stale: true }
          }
          return next
        })
        timers[index] = setTimeout(load, delay)
      }
      void load()
    }
    poll('HK', hk, 0)
    poll('US', us, 1)
    if (workspace) poll('FUTU', futu, 2)
    return () => { active = false; timers.forEach(clearTimeout) }
  }, [hk, us, futu, workspace])

  return { quotes: { ...quotes, ...cn.quotes }, connected: cn.connected }
}

export function useStockBrief(code: string | null) {
  const [brief, setBrief] = useState<StockBrief | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!code) return
    let active = true
    setLoading(true)
    setError(null)
    fetchStockBrief(code).then((data) => {
      if (active) setBrief(data)
      if (active) setLoading(false)
    }).catch((e) => {
      if (active) setError(e instanceof Error ? e.message : '获取基本面失败')
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [code])

  return { brief, loading, error }
}

export function useStockSearch() {
  const [results, setResults] = useState<StockSearchResult[]>([])

  const search = useCallback(async (query: string) => {
    if (!query.trim()) {
      setResults([])
      return
    }
    try {
      const res = await searchStocks(query)
      setResults(res || [])
    } catch {
      setResults([])
    }
  }, [])

  return { results, search, clear: () => setResults([]) }
}

export function useIndices(enabled = true) {
  const [data, setData] = useState<IndexItem[]>([])
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    if (!enabled) return
    setLoading(true)
    try {
      const res = await fetchIndices()
      setData(res || [])
    } catch {
      // silent
    } finally {
      setLoading(false)
    }
  }, [enabled])

  useEffect(() => { load() }, [load])

  return { data, loading, reload: load }
}

export function useBreadth(enabled = true) {
  const [data, setData] = useState<{ up: number; down: number; flat: number; total: number }>({ up: 0, down: 0, flat: 0, total: 0 })
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    if (!enabled) return
    setLoading(true)
    try {
      const res = await fetchBreadth()
      setData(res || { up: 0, down: 0, flat: 0, total: 0 })
    } catch {
      // silent
    } finally {
      setLoading(false)
    }
  }, [enabled])

  useEffect(() => { load() }, [load])

  return { data, loading, reload: load }
}

export function useMarketTurnover(enabled = true) {
  const [data, setData] = useState<{ sh_total: number; sz_total: number; total: number }>({ sh_total: 0, sz_total: 0, total: 0 })

  useEffect(() => {
    if (!enabled) return
    let active = true
    const load = async () => {
      try {
        const res = await fetchMarketTurnover()
        if (active) setData(res || { sh_total: 0, sz_total: 0, total: 0 })
      } catch { /* silent */ }
    }
    load()
    const interval = setInterval(load, 60000)
    return () => { active = false; clearInterval(interval) }
  }, [enabled])

  return { data }
}

export function useNorthboundFlow(enabled = true) {
  const [data, setData] = useState<{ sh_net: number; sz_net: number; total_net: number; date: string }>({ sh_net: 0, sz_net: 0, total_net: 0, date: '' })

  useEffect(() => {
    if (!enabled) return
    let active = true
    const load = async () => {
      try {
        const res = await fetchNorthboundFlow()
        if (active) setData(res || { sh_net: 0, sz_net: 0, total_net: 0, date: '' })
      } catch { /* silent */ }
    }
    load()
    const interval = setInterval(load, 60000)
    return () => { active = false; clearInterval(interval) }
  }, [enabled])

  return { data }
}

export function useNewsSummary(loadOnMount = true) {
  const [summary, setSummary] = useState<string>('')
  const [enabled, setEnabled] = useState<boolean>(true)
  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [toggling, setToggling] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const enabledRes = await fetchNewsSummaryEnabled()
      setEnabled(enabledRes.enabled)
      if (!enabledRes.enabled) { setLoading(false); return }
      const res = await fetchNewsSummary()
      setSummary(res.summary || '')
    } catch {
      // silent
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { if (loadOnMount) void load() }, [loadOnMount, load])

  const toggle = useCallback(async () => {
    setToggling(true)
    try {
      const res = await setNewsSummaryEnabled(!enabled)
      setEnabled(res.enabled)
      if (res.enabled) {
        const summaryRes = await fetchNewsSummary()
        setSummary(summaryRes.summary || '')
      } else {
        setSummary('')
      }
    } catch {
      // silent
    } finally {
      setToggling(false)
    }
  }, [enabled])

  const refresh = useCallback(async () => {
    setRefreshing(true)
    try {
      const res = await refreshNewsSummary()
      setSummary(res.summary || '')
    } catch {
      // silent
    } finally {
      setRefreshing(false)
    }
  }, [])

  return { summary, enabled, loading, refreshing, toggling, reload: load, toggle, refresh }
}

export function useStockSentiment(code: string | null, name: string) {
  const [sentiment, setSentiment] = useState<SentimentResult | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!code || !name) return
    let active = true
    setLoading(true)
    fetchStockSentiment(code, name).then((data) => {
      if (active) setSentiment(Array.isArray(data?.news) ? data : null)
      if (active) setLoading(false)
    }).catch(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [code, name])

  return { sentiment, loading }
}

export function useMinuteLine(code: string | null) {
  const [data, setData] = useState<MinuteBar[]>([])
  const [prevClose, setPrevClose] = useState(0)
  const [minuteDate, setMinuteDate] = useState('')
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!code) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    setLoading(true)

    const load = async (isPoll: boolean) => {
      try {
        const res = await fetchMinuteLine(code)
        if (!active) return
        setData(res.data || [])
        setPrevClose(res.prev_close || 0)
        setMinuteDate(res.date || '')
      } catch {
        // silent on poll errors
      } finally {
        if (active) {
          if (!isPoll) setLoading(false)
          timer = setTimeout(() => void load(true), 3000)
        }
      }
    }

    load(false)
    return () => { active = false; clearTimeout(timer) }
  }, [code])

  return { data, prevClose, minuteDate, loading }
}

export function useFundFlow(code: string | null) {
  const [data, setData] = useState<FundFlowItem[]>([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!code) return
    let active = true
    setLoading(true)
    fetchFundFlow(code).then((res) => {
      if (active) setData(res || [])
      if (active) setLoading(false)
    }).catch(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [code])

  return { data, loading }
}

export function useCyqData(code: string | null, period = 'daily') {
  const [data, setData] = useState<CyqData | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!code) return
    let active = true
    setLoading(true)
    fetchCyqData(code, period).then((res) => {
      if (active) setData(res)
      if (active) setLoading(false)
    }).catch(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [code, period])

  return { data, loading }
}

// ── HK Market Hooks ──

export function useHKPopular() {
  const [data, setData] = useState<StockQuote[]>([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    let active = true
    setLoading(true)
    fetchHKPopular().then((res) => {
      if (active) setData(res?.data ?? [])
    }).catch(() => {}).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [])

  return { data, loading }
}

export function useHKIndices(enabled = true) {
  const [data, setData] = useState<IndexItem[]>([])
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    if (!enabled) return
    setLoading(true)
    try {
      const res = await fetchHKIndices()
      setData(res?.data ?? [])
    } catch { /* silent */ } finally {
      setLoading(false)
    }
  }, [enabled])

  useEffect(() => { load() }, [load])

  return { data, loading, reload: load }
}

// ── US Market Hooks ──

export function useUSPopular() {
  const [data, setData] = useState<StockQuote[]>([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    let active = true
    setLoading(true)
    fetchUSPopular().then((res) => {
      if (active) setData(res?.data ?? [])
    }).catch(() => {}).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [])

  return { data, loading }
}

export function useUSIndices(enabled = true) {
  const [data, setData] = useState<IndexItem[]>([])
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    if (!enabled) return
    setLoading(true)
    try {
      const res = await fetchUSIndices()
      setData(res?.data ?? [])
    } catch { /* silent */ } finally {
      setLoading(false)
    }
  }, [enabled])

  useEffect(() => { load() }, [load])

  return { data, loading, reload: load }
}
