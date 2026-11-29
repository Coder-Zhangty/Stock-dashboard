import { useEffect, useMemo, useState } from 'react'
import { useCloudWorkspace } from '../../contexts/CloudWorkspaceContext'
import { requestJson, toErrorMessage } from '../../services/api'
import type { AccountSnapshot, Broker, ChartOrder, TradingLine } from '../../types/trading'
import { STUDIO_HEADERS } from './useIndicatorStudio'
import type { WorkspaceSymbol } from './workspacePreferences'

export const TRADE = '/api/trading'
export const ACTIVE_ORDERS = new Set(['OPEN', 'PARTIAL', 'NEEDS_CONFIRMATION', 'SENDING', 'UNKNOWN', 'CANCEL_PENDING'])

export function tradePost<T>(path: string, body: object, signal?: AbortSignal) {
  return requestJson<T>(`${TRADE}/${path}`, {
    method: 'POST', headers: STUDIO_HEADERS, body: JSON.stringify(body), signal,
  })
}

export function useTrading(userId: string | null, symbol: WorkspaceSymbol, open: boolean) {
  const [active, setActive] = useState(false)
  const { assets, editAssets } = useCloudWorkspace()
  const [fallbackBroker, setFallbackBroker] = useState<Broker>('PAPER')
  const [brokers, setBrokers] = useState<Broker[]>(['PAPER'])
  const preferredBroker = assets?.trading.broker ?? fallbackBroker
  const broker = brokers.includes(preferredBroker) ? preferredBroker : 'PAPER'
  const [data, setData] = useState<{ key: string; account?: AccountSnapshot; orders?: ChartOrder[]; error?: string }>()
  const [version, setVersion] = useState(0)
  const [edit, setEdit] = useState<{ order: ChartOrder; price?: number; kind: 'modify' | 'cancel' | 'acknowledge' }>()
  const key = `${userId}:${broker}`
  const enabled = !!userId && (active || open)

  useEffect(() => { if (open) setActive(true) }, [open])
  useEffect(() => {
    if (!enabled) return
    const abort = new AbortController()
    requestJson<Broker[]>(`${TRADE}/brokers`, { signal: abort.signal, cache: 'no-store' }).then((result) => {
      if (!abort.signal.aborted) {
        setBrokers(result)
      }
    }).catch(() => {})
    return () => abort.abort()
  }, [enabled, userId])

  useEffect(() => {
    if (!enabled) return
    const abort = new AbortController()
    let timer: number
    const options = { signal: abort.signal, cache: 'no-store' as const }
    async function load() {
      try {
        const [account, orders] = await Promise.all([
          requestJson<AccountSnapshot>(`${TRADE}/account?broker=${broker}`, options),
          requestJson<ChartOrder[]>(`${TRADE}/orders?broker=${broker}`, options),
        ])
        if (!abort.signal.aborted) setData({ key, account, orders })
      } catch (cause) {
        if (!abort.signal.aborted) setData((current) => current?.key === key
          ? { ...current, error: toErrorMessage(cause) } : { key, error: toErrorMessage(cause) })
      } finally {
        if (!abort.signal.aborted) timer = window.setTimeout(() => void load(), broker === 'PAPER' ? 8_000 : 12_000)
      }
    }
    void load()
    return () => { abort.abort(); window.clearTimeout(timer) }
  }, [enabled, broker, key, version])

  const current = enabled && data?.key === key ? data : undefined
  const lines = useMemo((): TradingLine[] => {
    if (!current || symbol.expression) return []
    const result: TradingLine[] = []
    const same = (item: { market: string; symbol: string }) => item.market === symbol.market && item.symbol === symbol.code
    for (const position of current.account?.positions.filter(same) ?? []) {
      if (position.average_price <= 0) continue
      const pnl = position.unrealized_pnl
      result.push({ id: 'position', price: position.average_price, color: pnl != null && pnl < 0 ? '#dd8f9e' : '#77caad',
        title: `${position.quantity > 0 ? 'LONG' : 'SHORT'} ${position.quantity}${pnl != null ? ` · ${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} ${position.currency}` : ''}${position.pnl_pct != null ? ` (${(position.pnl_pct * 100).toFixed(2)}%)` : ''}` })
    }
    for (const order of current.orders?.filter((item) => same(item) && ACTIVE_ORDERS.has(item.status)) ?? []) {
      if (order.entry_price != null && order.order_type !== 'MARKET') result.push({
        id: order.order_id, price: order.entry_price,
        title: `${order.bracket ?? `${order.side} ${order.order_type}`} · ${order.quantity}`,
        color: order.bracket === 'SL' ? '#de7e95' : order.bracket === 'TP' ? '#7bc6a6' : '#99aef3',
        draggable: !current.error && !order.read_only && (order.status === 'OPEN' || order.status === 'PARTIAL'),
      })
      if (!order.reduce_only && order.status === 'OPEN') {
        if (order.stop_loss_price != null) result.push({ id: `draft-sl-${order.order_id}`, price: order.stop_loss_price, title: 'SL · pending', color: '#bd789c' })
        if (order.take_profit_price != null) result.push({ id: `draft-tp-${order.order_id}`, price: order.take_profit_price, title: 'TP · pending', color: '#6aaf96' })
      }
    }
    return result
  }, [current, symbol])
  function amend(id: string, price?: number) {
    const order = current?.orders?.find((item) => item.order_id === id)
    if (order) setEdit({ order, price: price ?? order.entry_price ?? undefined, kind: 'modify' })
  }
  return { broker, setBroker: (next: Broker) => {
    setEdit(undefined)
    if (assets) editAssets((previous) => ({ ...previous, trading: { ...previous.trading, broker: next } }))
    else setFallbackBroker(next)
  }, brokers, current, lines, amend,
    edit, setEdit, reload: () => setVersion((old) => old + 1) }
}
