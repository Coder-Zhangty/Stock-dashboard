import { useEffect, useState } from 'react'
import { fetchBatchQuotes, getApiBaseUrl } from '../services/api'
import { openClientSocket } from '../services/clientGateway'
import type { StockQuote } from '../types'
import { chooseNewerQuote } from '../lib/quoteSnapshot'

type QuoteMap = Record<string, Partial<StockQuote>>

export function useRealtimeQuotes(codes: string[]) {
  const keys = [...new Set(codes)].sort().join(',')
  const [result, setResult] = useState<{ keys: string; quotes: QuoteMap; connected: boolean }>()

  useEffect(() => {
    if (!keys) return
    const symbols = keys.split(',')
    const requested = new Set(symbols)
    let active = true
    let socket: WebSocket | undefined
    let reconnect: ReturnType<typeof setTimeout>
    let poll: ReturnType<typeof setTimeout>
    const pushedAt = new Map<string, number>()
    let pushCount = 0

    const update = (updates: QuoteMap, connected: boolean, missing: string[] = []) => {
      if (!active) return
      setResult((previous) => {
        const quotes = { ...(previous?.keys === keys ? previous.quotes : {}) }
        for (const [code, quote] of Object.entries(updates)) quotes[code] = chooseNewerQuote(quotes[code], quote)
        for (const code of missing) {
          if (quotes[code]) quotes[code] = { ...quotes[code], stale: true }
        }
        return { keys, connected, quotes }
      })
    }

    const fallback = async () => {
      // A live socket alone does not mean the upstream is supplying data.
      const now = Date.now()
      const pending = symbols.filter((symbol) => now - (pushedAt.get(symbol) ?? 0) > 10000)
      if (pending.length) {
        const lastPush = pushCount
        let quotes: QuoteMap = {}
        try {
          quotes = await fetchBatchQuotes(pending)
        } catch {
          // Keep the previous price and show it as cached until a source recovers.
        }
        const updates: QuoteMap = {}
        const missing = []
        for (const symbol of pending) {
          if (lastPush !== pushCount && (pushedAt.get(symbol) ?? 0) >= now) continue
          if (quotes[symbol]) updates[symbol] = quotes[symbol]
          else missing.push(symbol)
        }
        update(updates, symbols.some((symbol) => Date.now() - (pushedAt.get(symbol) ?? 0) <= 10000), missing)
      }
      if (active) poll = setTimeout(fallback, 5000)
    }

    const connect = () => {
      try {
        socket = openClientSocket(new URL('/api/ws/quotes', getApiBaseUrl() || location.origin))
      } catch {
        return
      }
      socket.onopen = () => socket?.send(JSON.stringify({ type: 'subscribe', codes: symbols.slice(0, 100) }))
      socket.onmessage = ({ data }) => {
        try {
          const message = JSON.parse(data)
          if (message.type === 'quote_update' && requested.has(message.code) && message.quote) {
            pushCount++
            pushedAt.set(message.code, Date.now())
            update({ [message.code]: message.quote }, true)
          }
        } catch {
          // Ignore malformed messages and keep the polling fallback available.
        }
      }
      socket.onerror = () => socket?.close()
      socket.onclose = () => {
        pushedAt.clear()
        update({}, false)
        reconnect = setTimeout(connect, 5000)
      }
    }

    if (typeof WebSocket !== 'undefined') connect()
    void fallback()
    return () => {
      active = false
      clearTimeout(reconnect)
      clearTimeout(poll)
      if (socket) {
        socket.onclose = null
        socket.close()
      }
    }
  }, [keys])

  return result?.keys === keys ? result : { quotes: {}, connected: false }
}
