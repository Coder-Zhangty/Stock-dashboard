import type { StockQuote } from '../types'

export function chooseNewerQuote<T extends Partial<StockQuote>>(previous: T | undefined | null, incoming: T): T {
  if (!previous) return incoming
  const previousTime = Date.parse(previous.quote_at ?? '')
  const incomingTime = Date.parse(incoming.quote_at ?? '')
  if (Number.isFinite(previousTime) && (!Number.isFinite(incomingTime) || incomingTime < previousTime)) {
    return { ...previous, stale: true }
  }
  if (!Number.isFinite(incomingTime) && incoming.stale && !previous.stale) return { ...previous, stale: true }
  return incoming
}
