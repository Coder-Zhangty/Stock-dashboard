import { useEffect, useState } from 'react'
import { getApiBaseUrl } from '../services/api'
import { openClientSocket } from '../services/clientGateway'
import type { StockQuote } from '../types'

type PushQuote = {
  data_time_ms: number
  last_price: number
  prev_close_price?: number
  open_price?: number
  high_price?: number
  low_price?: number
  volume?: number
  turnover?: number
  suspension?: boolean
  pre_market?: object
  after_market?: object
  overnight?: object
  option_data?: object
  future_data?: object
  event_contract_ex_data?: object
  disconnected?: boolean
}
export type FutuPushQuotes = Record<string, PushQuote>

export function useFutuQuoteStream(codes: string[]) {
  let size = 0
  const key = [...new Set(codes)].slice(0, 400).filter((code) => {
    size += code.length + 1
    return size <= 5900
  }).sort().join(',')
  const [result, setResult] = useState<{ key: string; quotes: FutuPushQuotes }>()
  useEffect(() => {
    if (!key || typeof WebSocket === 'undefined') return
    const url = new URL(`${getApiBaseUrl()}/api/v1/market/quote-stream`, location.href)
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    url.searchParams.set('codes', key)
    let active = true, delay = 1_000
    let socket: WebSocket
    let timer: ReturnType<typeof setTimeout>
    const disconnected = (previous: typeof result): FutuPushQuotes => Object.fromEntries(
      Object.entries(previous?.key === key ? previous.quotes : {}).map(([code, quote]) => [code, { ...quote, disconnected: true }]),
    )
    function connect() {
      socket = openClientSocket(url)
      socket.onmessage = ({ data }) => {
        if (!active || typeof data !== 'string') return
        try {
          const payload = JSON.parse(data) as { quotes: FutuPushQuotes; connected: boolean }
          delay = 1_000
          setResult((previous) => ({
            key,
            quotes: payload.connected ? { ...(previous?.key === key ? previous.quotes : {}), ...payload.quotes } : disconnected(previous),
          }))
        } catch { /* HTTP refresh remains available. */ }
      }
      socket.onclose = (event) => {
        if (!active) return
        setResult((previous) => ({ key, quotes: disconnected(previous) }))
        if (event.code === 1008) return
        timer = setTimeout(connect, delay)
        delay = Math.min(20_000, delay * 2)
      }
    }
    connect()
    return () => { active = false; clearTimeout(timer); socket?.close() }
  }, [key])
  return result?.key === key ? result.quotes : {}
}

export function latestFutuQuote<T extends Partial<StockQuote>>(base: T, pushed?: PushQuote): T {
  const snapshotAt = Date.parse(base.quote_at ?? '')
  if (!pushed || !Number.isFinite(pushed.data_time_ms) || pushed.data_time_ms <= 0 ||
      pushed.data_time_ms < snapshotAt || pushed.disconnected && pushed.data_time_ms === snapshotAt ||
      !Number.isFinite(pushed.last_price)) return base
  const previous = pushed.prev_close_price ?? base.prev_close
  const changes = previous && previous > 0 ? {
    change_amount: pushed.last_price - previous,
    change_pct: (pushed.last_price / previous - 1) * 100,
  } : {}
  return {
    ...base,
    latest_price: pushed.last_price,
    prev_close: previous,
    ...changes,
    open: pushed.open_price || base.open,
    high: pushed.high_price || base.high,
    low: pushed.low_price || base.low,
    volume: base.code?.startsWith('CC.') ? base.volume : pushed.volume ?? base.volume,
    amount: pushed.turnover ?? base.amount,
    suspended: pushed.suspension ?? base.suspended,
    quote_at: new Date(pushed.data_time_ms).toISOString(),
    source: 'futu',
    stale: pushed.disconnected || base.regular_open === true && Date.now() - pushed.data_time_ms > 90_000,
    pushed: !pushed.disconnected,
    futu_fields: {
      ...base.futu_fields,
      ...(pushed.pre_market && { pre_market: pushed.pre_market }),
      ...(pushed.after_market && { after_market: pushed.after_market }),
      ...(pushed.overnight && { overnight: pushed.overnight }),
      ...(pushed.option_data && { option_ex_data: { ...base.futu_fields?.option_ex_data as object, ...pushed.option_data } }),
      ...(pushed.future_data && { future_ex_data: { ...base.futu_fields?.future_ex_data as object, ...pushed.future_data } }),
      ...(pushed.event_contract_ex_data && { event_contract_ex_data: pushed.event_contract_ex_data }),
    },
  }
}
