import { useEffect, useMemo, useRef, useState } from 'react'
import { requestJson } from '../../services/api'
import type {
  IndicatorBar, IndicatorJob, IndicatorManifest, IndicatorParams, IndicatorPayload, IndicatorPreferences, IndicatorWorkerReply,
} from '../../types/indicator'
import { TIMEFRAMES, type Timeframe } from './chartPeriods'
import type { WorkspaceSymbol } from './workspacePreferences'
import { STUDIO_API, STUDIO_HEADERS, type GeneratedSummary } from './useIndicatorStudio'
import type { Adjustment } from '../../types/research'

const STORAGE = 'trade-dashboard:indicators-v1'
const ORDER = Object.values(TIMEFRAMES)
const DEFAULT_BARS: IndicatorBar[] = []
const COLOR = /^#[0-9a-f]{6}$/i

export function readIndicatorPreferences(): IndicatorPreferences {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(STORAGE) ?? '{}')
    if (saved !== null && typeof saved === 'object' && !Array.isArray(saved)) return saved as IndicatorPreferences
  } catch {
    // Session remains usable with unavailable storage.
  }
  return {}
}

export function saveIndicatorPreferences(preferences: IndicatorPreferences) {
  try {
    localStorage.setItem(STORAGE, JSON.stringify(preferences))
  } catch {
    // Session remains usable with unavailable storage.
  }
}

export function higherTimeframes(symbol: WorkspaceSymbol, timeframe: Timeframe) {
  const higher = ORDER.slice(ORDER.indexOf(timeframe) + 1)
  if (symbol.market === 'CRYPTO' || symbol.code.includes('CRYPTO:')) {
    return higher.filter((value) => ['15m', '1H', '1D'].includes(value))
  }
  return higher
}

export function inputOptions(id: string, options: string[] | undefined, higher: Timeframe[]) {
  return id === 'timeframe' ? higher : options ?? []
}

export function indicatorParams(manifest: IndicatorManifest, supplied: IndicatorParams | undefined, higher: Timeframe[]) {
  return Object.fromEntries(manifest.inputs.map((input) => {
    const value = supplied?.[input.id]
    let resolved = input.default
    if (input.type === 'select' || input.type === 'source') {
      const options = inputOptions(input.id, input.options, higher)
      if (typeof value === 'string' && options.some((option) => option === value)) resolved = value
      else if (!options.some((option) => option === resolved) && options.length) resolved = options[0]
    } else if (input.type === 'bool') {
      if (typeof value === 'boolean') resolved = value
    } else if (typeof value === 'number' && Number.isFinite(value)
      && (input.type !== 'int' || Number.isInteger(value))
      && (input.min == null || value >= input.min) && (input.max == null || value <= input.max)
      && (!input.step || Math.abs((value - (input.min ?? 0)) / input.step - Math.round((value - (input.min ?? 0)) / input.step)) < 1e-7)) {
      resolved = value
    }
    return [input.id, resolved]
  }))
}

type Result = {
  bars: IndicatorBar[]
  job: number
  payload?: IndicatorPayload
  error?: string
}

export function useIndicators(symbol: WorkspaceSymbol, timeframe: Timeframe, barsInput: IndicatorBar[] | undefined,
  volumeUnit: string | undefined, preferences: IndicatorPreferences, generated: GeneratedSummary[], localOnly = false, adjustment?: Adjustment) {
  const bars = barsInput ?? DEFAULT_BARS
  const [catalog, setCatalog] = useState<IndicatorManifest[]>([])
  const [catalogError, setCatalogError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [results, setResults] = useState<Record<string, Result>>({})
  const sequence = useRef(0)
  const pending = useRef(new Map<string, { key: string; bars: IndicatorBar[]; job: number; abort?: AbortController }>())
  const worker = useRef<Worker | null>(null)
  const active = useRef(false)
  const { code, market } = symbol

  useEffect(() => {
    active.current = true
    return () => {
      active.current = false
      pending.current.forEach((request) => request.abort?.abort())
      pending.current.clear()
      worker.current?.terminate()
      worker.current = null
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    setCatalogError(false)
    requestJson<IndicatorManifest[]>('/api/indicators').then((entries) => {
      if (!cancelled) {
        if (Array.isArray(entries)) setCatalog(entries)
        else setCatalogError(true)
      }
    }).catch(() => { if (!cancelled) setCatalogError(true) })
    return () => { cancelled = true }
  }, [attempt])

  const higher = useMemo(() => higherTimeframes({ code, market }, timeframe), [code, market, timeframe])
  const volumeAvailable = volumeUnit === 'shares' || volumeUnit === 'base_asset'
  const entries = useMemo(() => localOnly ? catalog.filter((entry) => entry.execution === 'worker')
    : [...catalog, ...generated.map((entry) => entry.manifest)], [catalog, generated, localOnly])
  const selected = useMemo(() => entries.filter((entry) => preferences[entry.indicator_id]?.enabled
    && (!entry.needs_volume || volumeAvailable) && (entry.indicator_id !== 'confirmed_mtf' || higher.length > 0)),
  [entries, preferences, higher, volumeAvailable])

  useEffect(() => {
    const jobs = pending.current
    const enabled = new Set(selected.map((entry) => entry.indicator_id))
    for (const [id, request] of jobs) {
      if (!enabled.has(id) || !bars.length) {
        request.abort?.abort()
        jobs.delete(id)
      }
    }
    if (!bars.length || !selected.length) return

    const save = (reply: IndicatorWorkerReply) => {
      if (!active.current) return
      const entry = [...jobs.entries()].find(([, request]) => request.job === reply.job)
      if (!entry) return
      const [id, request] = entry
      setResults((previous) => ({ ...previous, [id]: { ...reply, bars: request.bars } }))
    }
    for (const manifest of selected) {
      const id = manifest.indicator_id
      const params = indicatorParams(manifest, preferences[id]?.params, higher)
      const key = JSON.stringify([market, code, timeframe, params, adjustment])
      const existing = jobs.get(id)
      if (existing?.key === key && existing.bars === bars) continue
      existing?.abort?.abort()
      const job = ++sequence.current
      if (manifest.execution === 'server') {
        const abort = new AbortController()
        jobs.set(id, { job, bars, key, abort })
        const custom = id.startsWith('ai_')
        const calculate = () => requestJson<IndicatorPayload>(`${custom ? STUDIO_API : '/api/indicators'}/calculate`, {
          method: 'POST', signal: abort.signal, headers: custom ? STUDIO_HEADERS : { 'Content-Type': 'application/json' },
          body: JSON.stringify({ indicator_id: id, symbol: code, market, timeframe, params, adjustment }),
        }).then((payload) => save({ job, payload })).catch((error: Error) => {
          if (!abort.signal.aborted) save({ job, error: error.message })
        })
        if (custom) {
          const timer = window.setTimeout(() => void calculate(), 180)
          abort.signal.addEventListener('abort', () => window.clearTimeout(timer), { once: true })
        } else {
          void calculate()
        }
      } else {
        jobs.set(id, { job, bars, key })
        try {
          if (!worker.current) {
            const instance = new Worker(new URL('../../lib/indicators/indicator.worker.ts', import.meta.url), { type: 'module' })
            instance.onmessage = ({ data }: MessageEvent<IndicatorWorkerReply>) => save(data)
            instance.onerror = () => {
              for (const request of jobs.values()) {
                if (!request.abort) save({ job: request.job, error: 'Indicator worker unavailable' })
              }
              instance.terminate()
              worker.current = null
            }
            worker.current = instance
          }
          const input: IndicatorJob = { job, manifest, params, bars, intraday: ORDER.indexOf(timeframe) < ORDER.indexOf('1D') }
          worker.current.postMessage(input)
        } catch (error) {
          save({ job, error: error instanceof Error ? error.message : String(error) })
        }
      }
    }
  }, [selected, bars, code, market, timeframe, preferences, higher, adjustment])

  const payloads = useMemo(() => selected.flatMap(({ indicator_id: id }) => {
    const result = results[id]
    if (result?.bars !== bars || !result.payload) return []
    const colors = preferences[id]?.colors
    return [{
      ...result.payload,
      plots: result.payload.plots.map((plot) => {
        const color = colors?.[plot.id]
        return color && COLOR.test(color) ? { ...plot, color } : plot
      }),
    }]
  }), [selected, results, bars, preferences])

  const errors = selected.flatMap((entry) => {
    const result = results[entry.indicator_id]
    return result?.bars === bars && result.error ? [{ entry, message: result.error }] : []
  })
  const noData = payloads.filter((payload) => payload.plots.every((plot) => plot.data.every((value) => value === null)))
  return { catalog: entries, catalogError, retryCatalog: () => setAttempt((value) => value + 1), higher, volumeAvailable,
    payloads, errors, noData, activeCount: selected.length }
}
