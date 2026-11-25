import { useEffect, useRef, useState } from 'react'
import { requestJson } from '../../services/api'
import type { IndicatorManifest } from '../../types/indicator'
import type { Timeframe } from './chartPeriods'

export const STUDIO_API = '/api/indicator-studio'
export const STUDIO_HEADERS = { 'Content-Type': 'application/json', 'X-Workspace-Request': '1' }

export interface GeneratedSummary {
  manifest: IndicatorManifest
  description: string
  has_strategy: boolean
  provider_model: string
}

export interface GeneratedIndicator extends GeneratedSummary {
  code: string
}

export interface BacktestReport {
  symbol: string
  timeframe: Timeframe
  source: string
  adjustment: string
  starting_cash: number
  ending_equity: number
  total_return: number
  win_rate: number | null
  max_drawdown: number
  payoff_ratio: number | null
  closed_trades: number
  has_open_position: boolean
  points: { timestamp: number; equity: number }[]
  fills: { timestamp: number; executed_at: number; side: 'buy' | 'sell'; price: number; quantity: number; fee: number
    reason?: 'close' | 'open' | 'stop' | 'target' | null }[]
}

const EMPTY: GeneratedSummary[] = []

export function useIndicatorStudio(userId: string | null) {
  const [result, setResult] = useState<{ userId: string; entries: GeneratedSummary[]; error?: string }>()
  const [revision, setRevision] = useState(0)
  const active = useRef<string | null>(userId)
  const loadVersion = useRef(0)

  useEffect(() => {
    active.current = userId
    return () => { active.current = null }
  }, [userId])

  useEffect(() => {
    if (!userId) return
    const abort = new AbortController()
    const version = ++loadVersion.current
    const isCurrent = () => !abort.signal.aborted && loadVersion.current === version
    requestJson<GeneratedSummary[]>(STUDIO_API, { cache: 'no-store', signal: abort.signal }).then((entries) => {
      if (isCurrent()) setResult({ userId, entries })
    }).catch((error: Error) => {
      if (isCurrent()) setResult((prior) => ({
        userId, entries: prior?.userId === userId ? prior.entries : EMPTY, error: error.message,
      }))
    })
    return () => abort.abort()
  }, [userId, revision])

  const current = result?.userId === userId ? result : undefined
  return {
    entries: current?.entries ?? EMPTY,
    loading: !!userId && !current,
    error: current?.error,
    refresh: () => setRevision((value) => value + 1),
    add: (entry: GeneratedSummary) => {
      if (!userId || active.current !== userId) return false
      loadVersion.current++
      setResult((prior) => {
        const existing = prior?.userId === userId ? prior.entries : EMPTY
        return { userId, entries: [entry, ...existing.filter((item) => item.manifest.indicator_id !== entry.manifest.indicator_id)] }
      })
      return true
    },
    remove: (id: string) => {
      if (!userId || active.current !== userId) return
      loadVersion.current++
      setResult((prior) => prior?.userId === userId
        ? { ...prior, entries: prior.entries.filter((item) => item.manifest.indicator_id !== id) } : prior)
    },
  }
}
