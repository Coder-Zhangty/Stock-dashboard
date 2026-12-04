import { useEffect, useMemo, useState } from 'react'
import { liveEnabled, type LiveRequest, type Study } from '../../lib/realtime/protocol'
import type { LiveStatus } from '../../lib/realtime/useLiveWorker'
import type { WorkspaceSymbol } from './workspacePreferences'
import { requestJson } from '../../services/api'
import type { Adjustment } from '../../types/research'

type Capabilities = { licensed_markets: string[]; equity_timeframes: string[] }
let capabilities: Promise<Capabilities> | undefined

export function useChartStream(view: WorkspaceSymbol, timeframe: string, enabled = true, adjustment?: Adjustment) {
  const [status, setStatus] = useState<{ key: string; value: LiveStatus }>()
  const [equities, setEquities] = useState<Capabilities>()
  const stock = view.market !== 'CRYPTO' && view.market !== 'FUTU' && !view.expression
  useEffect(() => {
    if (!enabled || !stock) return
    let live = true
    capabilities ??= requestJson<Capabilities>('/api/v1/market/capabilities').catch((error: unknown) => {
      capabilities = undefined
      throw error
    })
    void capabilities.then((value) => { if (live) setEquities(value) }).catch(() => {})
    return () => { live = false }
  }, [stock, enabled])
  const key = `${view.market}:${view.code}:${timeframe}`
  const supported = enabled && (liveEnabled(view.code, view.market, timeframe) || !!(
    stock && adjustment !== 'forward' && equities?.licensed_markets.includes(view.market)
    && equities.equity_timeframes.includes(timeframe)))
  const current = status?.key === key && supported ? status.value : undefined
  return {
    supported,
    current,
    ownsStudies: current?.status === 'live' || current?.status === 'recovering',
    update: (value: LiveStatus) => setStatus({ key, value }),
  }
}

export function useChartStreamRequest(view: WorkspaceSymbol, timeframe: string, supported: boolean, studies: Study[], owner?: string | null) {
  const { code, market } = view
  return useMemo((): LiveRequest | undefined => supported && market !== 'FUTU' ?
    { symbol: code, market, timeframe, owner: owner ?? undefined, studies } : undefined,
  [code, market, timeframe, owner, studies, supported])
}
