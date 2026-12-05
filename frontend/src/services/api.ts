import type { KLineItem, StockQuote, StockSearchResult } from '../types'
import { nativeAccount, platformBridge } from './platformAccount'
import { rotateGatewayIdentity } from './clientGateway'

const configuredBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim() ?? ''
const fallbackBaseUrls = import.meta.env.VITE_NATIVE_TARGET ? [] : ['']

const getCandidateBaseUrls = () => {
  const values = [configuredBaseUrl, ...fallbackBaseUrls].filter(
    (value, index, array) => value.length >= 0 && array.indexOf(value) === index,
  )
  return values
}

export class ApiError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

export const toErrorMessage = (error: unknown, fallback = 'Request failed.') => {
  if (error instanceof Error && error.message.trim()) {
    return error.message
  }

  return normalizeApiDetail(error) ?? fallback
}

const normalizeApiDetail = (detail: unknown): string | null => {
  if (typeof detail === 'string') {
    return detail
  }

  if (Array.isArray(detail)) {
    const flattened = detail
      .map((item) => normalizeApiDetail(item))
      .filter((item): item is string => Boolean(item))
    return flattened.length ? flattened.join('\n') : null
  }

  if (detail && typeof detail === 'object') {
    const record = detail as Record<string, unknown>
    if (typeof record.msg === 'string') return record.msg
    if (typeof record.message === 'string') return record.message

    const loc = Array.isArray(record.loc)
      ? record.loc.map((item) => String(item)).join('.')
      : null
    const value =
      normalizeApiDetail(record.detail) ??
      normalizeApiDetail(record.error) ??
      normalizeApiDetail(record.reason)

    if (loc && value) {
      return `${loc}: ${value}`
    }
    if (value) {
      return value
    }

    const entries = Object.entries(record)
      .map(([key, value]) => {
        const next = normalizeApiDetail(value)
        return next ? `${key}: ${next}` : null
      })
      .filter((item): item is string => Boolean(item))

    return entries.length ? entries.join('\n') : null
  }

  return null
}

const toFriendlyNetworkError = (error: unknown) => {
  if (error instanceof ApiError) return error
  if (error instanceof Error && /fetch/i.test(error.message)) {
    return new Error('Cannot reach the API service. Make sure the backend is running.')
  }
  return error instanceof Error ? error : new Error('Request failed.')
}

type RequestOptions = RequestInit & {
  token?: string | null
}

const buildHeaders = (options: RequestOptions) => {
  return new Headers(options.headers)
}

export const getApiBaseUrl = () => configuredBaseUrl
export const WORKSPACE_HEADERS = { 'X-Workspace-Request': '1', 'Content-Type': 'application/json' }
export const SESSION_CHANGE = 'trade-dashboard:session-change'
let expectedUser: string | null = null
let refreshFlight: Promise<boolean> | undefined
let accessToken: string | null = null

export const currentAccessToken = () => nativeAccount()?.token ?? accessToken
export function acceptAccessToken(token?: string | null) {
  accessToken = token ?? null
}

export function authenticateWebSocket(socket: Pick<WebSocket, 'send'>, token = currentAccessToken()) {
  if (token) socket.send(new TextEncoder().encode(JSON.stringify({ type: 'AUTH', token })))
}

export function bindApiSession(userId: string | null) {
  const changed = expectedUser !== userId
  expectedUser = userId
  rotateGatewayIdentity(changed)
}

export function refreshSession(baseUrl = configuredBaseUrl) {
  if (!refreshFlight) {
    async function recover() {
      const native = nativeAccount()
      if (native) return !!(await native.renew(true))
      const desktop = await window.electronAPI?.account?.('refresh')
      if (desktop?.error) throw new Error(desktop.error)
      if (desktop?.ok) return true
      // Another tab may already have refreshed the shared cookies.
      const active = await fetch(`${baseUrl}/api/auth/session`, {
        credentials: 'include', cache: 'no-store', headers: accessToken ? { 'X-Trade-Access-Token': accessToken } : undefined,
      })
      if (active.ok) {
        const status = await active.json()
        if (status.authenticated) return true
        if (status.can_refresh === false) {
          acceptAccessToken()
          return false
        }
      }
      const response = await fetch(`${baseUrl}/api/auth/refresh`, {
        method: 'POST', credentials: 'include', headers: WORKSPACE_HEADERS, cache: 'no-store',
      })
      if (response.ok) acceptAccessToken((await response.json()).access_token)
      else if (response.status === 401) acceptAccessToken()
      if (response.status >= 500) throw new ApiError('Cannot renew the account session.', response.status)
      return response.ok
    }
    const pending = typeof navigator !== 'undefined' && navigator.locks
      ? navigator.locks.request('trade-dashboard-refresh-session', recover)
      : recover()
    refreshFlight = pending.finally(() => { refreshFlight = undefined })
  }
  return refreshFlight
}

export async function fetchWithSession(baseUrl: string, path: string, init: RequestInit) {
  const anonymous = path.startsWith('/api/auth/') && !/^\/api\/auth\/(?:devices|device-authorize|passkeys\/register)/.test(path)
  const headers = new Headers(init.headers)
  const owner = expectedUser
  if (!anonymous && owner && !headers.has('X-Workspace-User')) headers.set('X-Workspace-User', owner)
  const send = async () => {
    const native = nativeAccount()
    const platform = platformBridge()
    if (native && platform) {
      if (!baseUrl || new URL(baseUrl).origin !== new URL(configuredBaseUrl).origin) throw new Error('Unexpected API gateway.')
      const token = await native.renew()
      if (token) headers.set('Authorization', `Bearer ${token}`)
      else headers.delete('Authorization')
      headers.set('X-Trade-Client', 'native')
      const request = { ...init, redirect: 'error' as const, credentials: 'omit' as const, headers }
      return platform.gatewayFetch ? platform.gatewayFetch(`${baseUrl}${path}`, request) : fetch(`${baseUrl}${path}`, request)
    }
    if (accessToken) headers.set('X-Trade-Access-Token', accessToken)
    else headers.delete('X-Trade-Access-Token')
    return fetch(`${baseUrl}${path}`, { ...init, ...(accessToken ? { redirect: 'error' } : {}), credentials: 'include', headers })
  }
  let response = await send()
  if (!anonymous && response.status === 401 && !init.signal?.aborted) {
    if (await refreshSession(baseUrl)) response = await send()
    else if (owner) window.dispatchEvent(new Event(SESSION_CHANGE))
  }
  if (response.headers.get('X-Workspace-Account-Changed') === '1') window.dispatchEvent(new Event(SESSION_CHANGE))
  return response
}

// Simple request dedup: same GET URL within same tick shares the fetch
const _pending = new Map<string, Promise<any>>()

export const requestJson = async <T>(path: string, options: RequestOptions = {}) => {
  const method = options.method || 'GET'

  const deduplicate = method === 'GET' && options.cache !== 'no-store'
  if (deduplicate) {
    const dupKey = `GET:${path}`
    const pending = _pending.get(dupKey)
    if (pending) {
      try {
        return (await pending) as T
      } catch {
        _pending.delete(dupKey)
      }
    }
  }

  const fetchPromise = _doRequestJson<T>(path, options)
  if (deduplicate) {
    const dupKey = `GET:${path}`
    _pending.set(dupKey, fetchPromise)
    try {
      const result = await fetchPromise
      return result
    } finally {
      _pending.delete(dupKey)
    }
  }
  return fetchPromise
}

const _doRequestJson = async <T>(path: string, options: RequestOptions = {}) => {
  let lastError: unknown

  for (const baseUrl of getCandidateBaseUrls()) {
    try {
      const response = await fetchWithSession(baseUrl, path, {
        ...options,
        credentials: 'include',
        headers: buildHeaders(options),
      })

      if (!response.ok) {
        let message = 'Request failed.'
        try {
          const payload = (await response.json()) as { detail?: unknown; message?: unknown }
          message =
            normalizeApiDetail(payload.detail) ??
            normalizeApiDetail(payload.message) ??
            message
        } catch {
          // noop
        }
        throw new ApiError(message, response.status)
      }

      if (response.status === 204) {
        return undefined as T
      }

      return (await response.json()) as T
    } catch (error) {
      if (error instanceof ApiError) {
        throw error
      }
      lastError = error
    }
  }

  throw toFriendlyNetworkError(lastError)
}

interface StreamOptions<Result> {
  token?: string | null
  signal?: AbortSignal
  headers?: Record<string, string>
  onChunk: (chunk: string) => void
  onDone?: (payload: Result) => void
  onRoute?: (profile: string) => void
  onError?: (message: string, payload: Record<string, string>) => void
}

export const streamSse = async <Result = Record<string, string>>(
  path: string,
  body: unknown,
  options: StreamOptions<Result>,
) => {
  let response: Response | null = null
  let lastError: unknown

  for (const baseUrl of getCandidateBaseUrls()) {
    try {
      response = await fetchWithSession(baseUrl, path, {
        method: 'POST',
        signal: options.signal,
        credentials: 'include',
        headers: buildHeaders({
          token: options.token,
          headers: {
            'Content-Type': 'application/json',
            ...options.headers,
          },
        }),
        body: JSON.stringify(body),
      })

      if (!response.ok || !response.body) {
        throw new Error(`Request failed with status ${response.status}.`)
      }

      break
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        throw error
      }
      lastError = error
      response = null
    }
  }

  if (!response || !response.body) {
    throw toFriendlyNetworkError(lastError)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const events = buffer.split('\n\n')
      buffer = events.pop() ?? ''

      for (const rawEvent of events) {
        const lines = rawEvent.split('\n')
        const eventLine = lines.find((line) => line.startsWith('event:'))
        const dataLine = lines.find((line) => line.startsWith('data:'))
        const eventName = eventLine?.replace('event:', '').trim() ?? 'message'
        const data = dataLine?.replace('data:', '').trim()
        if (!data) continue

        const payload = JSON.parse(data) as Record<string, string>

        if (eventName === 'chunk' && payload.delta) {
          options.onChunk(payload.delta)
        }
        if (eventName === 'route' && payload.profile) options.onRoute?.(payload.profile)
        if (eventName === 'done') {
          options.onDone?.(payload as Result)
        }
        if (eventName === 'error') {
          options.onError?.(payload.message ?? 'Streaming failed.', payload)
        }
      }
    }
  } finally {
    try {
      await reader.cancel()
    } catch {
      // reader already released
    }
  }
}

// ── Convenience wrappers ──

async function get<T>(path: string): Promise<T> {
  return requestJson<T>(path)
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  return requestJson<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  })
}

async function del<T>(path: string): Promise<T> {
  return requestJson<T>(path, { method: 'DELETE' })
}

// ── Market API ──

export const fetchSpotList = (page = 1, page_size = 100, sort_by = '', sort_order = 'desc', filters: Record<string, number> = {}) => {
  const params = new URLSearchParams({ page: String(page), page_size: String(page_size) })
  if (sort_by) { params.set('sort_by', sort_by); params.set('sort_order', sort_order) }
  Object.entries(filters).forEach(([k, v]) => { if (v !== undefined && v !== null) params.set(k, String(v)) })
  return get<{ total: number; page: number; page_size: number; data: any[] }>(`/api/market/spot?${params.toString()}`)
}
export const fetchQuote = (code: string) =>
  get<StockQuote | { error: string }>(`/api/market/quote/${encodeURIComponent(code)}`)
export const fetchKLine = (code: string, period = 'daily', count = 120) =>
  get<{ code: string; count: number; data: KLineItem[] }>(`/api/market/kline/${encodeURIComponent(code)}?period=${period}&count=${count}`)
export const fetchBatchQuotes = (codes: string[]) =>
  get<Record<string, Partial<StockQuote>>>(`/api/market/batch?codes=${encodeURIComponent(codes.join(','))}`)
export const searchStocks = (q: string) => get<StockSearchResult[]>(`/api/market/search?q=${encodeURIComponent(q)}`)
export const fetchMinuteLine = (code: string) => get<any>(`/api/market/minute/${code}`)
export const fetchStockBrief = (code: string) => get<any>(`/api/market/brief/${code}`)
export const fetchIndices = () => get<any[]>('/api/market/index')
export const fetchBreadth = () => get<{ up: number; down: number; flat: number; total: number }>('/api/market/breadth')
export const fetchSectors = (type = 'industry') => get<any[]>(`/api/market/sectors?type=${type}`)

// ── News API ──

export const fetchNews = (limit = 50, offset = 0) => get<any[]>(`/api/news/latest?limit=${limit}&offset=${offset}`)
export const refreshNews = () => post<{ sina: number; total: number }>('/api/news/refresh')
export const searchNews = (q: string) => get<any[]>(`/api/news/search?q=${encodeURIComponent(q)}`)
export const fetchNewsSummary = () => get<{ summary: string; enabled?: boolean; cached?: boolean }>('/api/news/summary')
export const fetchNewsSummaryEnabled = () => get<{ enabled: boolean }>('/api/news/summary/enabled')
export const setNewsSummaryEnabled = (enabled: boolean) => post<{ enabled: boolean }>('/api/news/summary/enabled', { enabled })
export const refreshNewsSummary = () => post<{ summary: string }>('/api/news/summary/refresh')
export const fetchCyqData = (code: string, period = 'daily') =>
  get<import('../types').CyqData>(`/api/market/cyq/${code}?period=${period}`)

export const fetchFundFlow = (code: string, days = 30) => get<any[]>(`/api/market/fundflow/${code}?days=${days}`)
export const fetchMarketTurnover = () => get<{ sh_total: number; sz_total: number; total: number }>('/api/market/market-turnover')
export const fetchNorthboundFlow = () => get<{ sh_net: number; sz_net: number; total_net: number; date: string }>('/api/market/northbound')

// ── HK Market API ──

export const fetchHKQuote = (code: string) =>
  get<{ data?: StockQuote; error?: string }>(`/api/market/hk/quote/${encodeURIComponent(code)}`)
export const fetchHKBatchQuotes = (codes: string[]) =>
  get<{ data: Record<string, Partial<StockQuote>> }>(`/api/market/hk/batch?codes=${encodeURIComponent(codes.join(','))}`)
export const fetchHKIndices = () => get<{ data: any[] }>('/api/market/hk/indices')
export const fetchHKPopular = () => get<{ data: any[] }>('/api/market/hk/popular')
export const fetchHKSpot = (page = 1, page_size = 100, sort_by = '', sort_order = 'desc', filters: Record<string, number> = {}) => {
  const params = new URLSearchParams({ page: String(page), page_size: String(page_size) })
  if (sort_by) { params.set('sort_by', sort_by); params.set('sort_order', sort_order) }
  Object.entries(filters).forEach(([k, v]) => { if (v !== undefined && v !== null) params.set(k, String(v)) })
  return get<{ total: number; page: number; page_size: number; data: any[] }>(`/api/market/hk/spot?${params.toString()}`)
}
export const fetchHKKLine = (code: string, period = 'daily', count = 120) =>
  get<{ data: KLineItem[] }>(`/api/market/hk/kline/${encodeURIComponent(code)}?period=${period}&count=${count}`)

// ── US Market API ──

export const fetchUSQuote = (symbol: string) =>
  get<{ data?: StockQuote; error?: string }>(`/api/market/us/quote/${encodeURIComponent(symbol)}`)
export const fetchUSBatchQuotes = (symbols: string[]) =>
  get<{ data: Record<string, Partial<StockQuote>> }>(`/api/market/us/batch?symbols=${encodeURIComponent(symbols.join(','))}`)
export const fetchUSIndices = () => get<{ data: any[] }>('/api/market/us/indices')
export const fetchUSPopular = () => get<{ data: any[] }>('/api/market/us/popular')
export const fetchUSKLine = (symbol: string, period = 'daily', count = 120) =>
  get<{ data: KLineItem[] }>(`/api/market/us/kline/${encodeURIComponent(symbol)}?period=${period}&count=${count}`)
export const fetchUSSpot = (page = 1, page_size = 100, sort_by = '', sort_order = 'desc', filters: Record<string, number> = {}) => {
  const params = new URLSearchParams({ page: String(page), page_size: String(page_size) })
  if (sort_by) { params.set('sort_by', sort_by); params.set('sort_order', sort_order) }
  Object.entries(filters).forEach(([k, v]) => { if (v !== undefined && v !== null) params.set(k, String(v)) })
  return get<{ total: number; page: number; page_size: number; data: any[] }>(`/api/market/us/spot?${params.toString()}`)
}

export const fetchStockSentiment = (code: string, name: string) =>
  get<{ sentiment: string; summary: string; news: any[] }>(`/api/news/sentiment/${code}?name=${encodeURIComponent(name)}`)

export const fetchExtractedNews = (url: string) =>
  get<{ title: string; content: string; source_url: string }>(`/api/news/extract?url=${encodeURIComponent(url)}`)

// ── Watchlist API ──

export const fetchWatchlist = () => get<any[]>('/api/watchlist')
export const addToWatchlist = (code: string, name: string, market = 'SH') =>
  post<{ ok: boolean; error?: string }>('/api/watchlist', { code, name, market })
export const removeFromWatchlist = (code: string) => del<any>(`/api/watchlist/${code}`)
