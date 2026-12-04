import { useEffect, useMemo, useRef, useState } from 'react'
import { requestJson } from '../../services/api'
import type {
  IndicatorBar, IndicatorCatalogItem, IndicatorManifest, IndicatorParams, IndicatorPayload, IndicatorPreference,
  IndicatorPreferences, IndicatorWorkerBatch, IndicatorWorkerReply,
} from '../../types/indicator'
import { TIMEFRAMES, type Timeframe } from './chartPeriods'
import { INDICATORS_KEY, localLayoutKey, type WorkspaceSymbol } from './workspacePreferences'
import { STUDIO_API, STUDIO_HEADERS, type GeneratedSummary } from './useIndicatorStudio'
import type { Adjustment } from '../../types/research'
import type { Study } from '../../lib/realtime/protocol'
import { customStudy, nativeStudy } from '../../lib/realtime/kernel'

const ORDER = Object.values(TIMEFRAMES)
const DEFAULT_BARS: IndicatorBar[] = []
const COLOR = /^#[0-9a-f]{6}$/i
let catalogRequest: Promise<IndicatorCatalogItem[]> | undefined

function loadCatalog() {
  catalogRequest ??= requestJson<IndicatorCatalogItem[]>('/api/indicators').catch((cause: unknown) => {
    catalogRequest = undefined
    throw cause
  })
  return catalogRequest
}

export function inlineStudy(entry: IndicatorManifest) {
  return entry.execution === 'server' && !['Financials', 'Macro & EDB', 'Sentiment'].includes(entry.category ?? '')
    && !['confirmed_mtf', 'intrabar_mtf'].includes(entry.indicator_id) && !entry.indicator_id.startsWith('ai_')
}

export function indicatorAvailability(entry: IndicatorManifest, market: WorkspaceSymbol['market'], timeframe: Timeframe,
  volumeAvailable: boolean, higher: Timeframe[], synthetic = false) {
  if (entry.needs_volume && !volumeAvailable) return 'indicator.volumeUnavailable'
  if (entry.markets && (synthetic || market === 'FUTU' || !entry.markets.includes(market))) return 'catalog.marketUnavailable'
  if (entry.timeframes && !entry.timeframes.includes(timeframe) || ['confirmed_mtf', 'intrabar_mtf'].includes(entry.indicator_id) && !higher.length) {
    return 'indicator.timeframeUnavailable'
  }
  return null
}

export function readIndicatorPreferences(tab?: string): IndicatorPreferences {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(localLayoutKey(INDICATORS_KEY, tab)) ?? '{}')
    if (saved !== null && typeof saved === 'object' && !Array.isArray(saved)) return saved as IndicatorPreferences
  } catch {
    // Session remains usable with unavailable storage.
  }
  return {}
}

export function saveIndicatorPreferences(preferences: IndicatorPreferences, tab?: string) {
  try {
    localStorage.setItem(localLayoutKey(INDICATORS_KEY, tab), JSON.stringify(preferences))
  } catch {
    // Session remains usable with unavailable storage.
  }
}

export function changeIndicator(prefs: IndicatorPreferences, id: string, value: IndicatorPreference | null): IndicatorPreferences {
  if (value) return { ...prefs, [id]: value }
  const { [id]: removed, ...next } = prefs
  return next
}

export function higherTimeframes(symbol: WorkspaceSymbol, timeframe: Timeframe) {
  if (symbol.market === 'FUTU') return []
  const higher = ORDER.slice(ORDER.indexOf(timeframe) + 1)
  if (symbol.market === 'CRYPTO' || symbol.code.includes('CRYPTO:')) {
    return higher.filter((value) => ['15m', '1H', '1D'].includes(value))
  }
  return higher
}

export function inputOptions(id: string, options: string[] | undefined, higher: Timeframe[]) {
  return id === 'timeframe' ? (options ?? []).filter((option) => higher.some((period) => period === option)) : options ?? []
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
  key: string
  job: number
  payload?: IndicatorPayload
  error?: string
}

export function useIndicators(symbol: WorkspaceSymbol, timeframe: Timeframe, barsInput: IndicatorBar[] | undefined,
  volumeUnit: string | undefined, preferences: IndicatorPreferences, generated: GeneratedSummary[], localOnly = false, adjustment?: Adjustment,
  streamOwnsStudies = false) {
  const bars = barsInput ?? DEFAULT_BARS
  const [catalog, setCatalog] = useState<IndicatorManifest[]>([])
  const [catalogError, setCatalogError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [results, setResults] = useState<Record<string, Result>>({})
  const sequence = useRef(0)
  const pending = useRef(new Map<string, {
    key: string; bars: IndicatorBar[]; job: number; abort?: AbortController; batch?: AbortController; worker?: boolean
  }>())
  const worker = useRef<Worker | null>(null)
  const workerHistory = useRef<{ series: string; bars: IndicatorBar[] } | null>(null)
  const flights = useRef(new Set<AbortController>())
  const active = useRef(false)
  const { code, market } = symbol

  useEffect(() => {
    active.current = true
    return () => {
      active.current = false
      pending.current.forEach((request) => request.abort?.abort())
      pending.current.clear()
      for (const abort of flights.current) abort.abort()
      flights.current.clear()
      worker.current?.terminate()
      worker.current = null
      workerHistory.current = null
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    setCatalogError(false)
    loadCatalog().then((entries) => {
      if (!cancelled) {
        if (Array.isArray(entries)) setCatalog(entries)
        else setCatalogError(true)
      }
    }).catch(() => { if (!cancelled) setCatalogError(true) })
    return () => { cancelled = true }
  }, [attempt])

  const higher = useMemo(() => higherTimeframes({ code, market }, timeframe), [code, market, timeframe])
  const volumeAvailable = volumeUnit === 'shares' || volumeUnit === 'base_asset'
  const entries = useMemo(() => localOnly ? catalog.filter((entry) => entry.execution === 'worker' || inlineStudy(entry))
    : [...catalog, ...generated.map((entry): IndicatorManifest => ({
      ...entry.manifest, category: 'My Scripts', subcategory: entry.has_strategy ? 'Strategies' : 'Indicators',
      provider: entry.provider_model === 'manual' ? 'Manual' : 'My Scripts', description: entry.description,
      description_en: entry.description, has_signals: entry.has_strategy || entry.manifest.plots.some((plot) => plot.type === 'marker'),
    }))], [catalog, generated, localOnly])
  const byId = useMemo(() => new Map(entries.map((entry) => [entry.indicator_id, entry])), [entries])
  const availability = (entry: IndicatorManifest) => indicatorAvailability(entry, market, timeframe, volumeAvailable, higher, symbol.expression)
  const selected = useMemo(() => Object.entries(preferences).flatMap(([id, config]) => {
    const entry = byId.get(config.indicatorId ?? id)
    return entry && config.enabled && !indicatorAvailability(entry, market, timeframe, volumeAvailable, higher, symbol.expression)
      ? [{ id, entry }] : []
  }), [byId, preferences, higher, volumeAvailable, market, timeframe, symbol.expression])
  const configurations = useMemo(() => selected.map(({ id, entry }) => {
    const params = indicatorParams(entry, preferences[id]?.params, higher)
    return { id, entry, params, key: JSON.stringify([market, code, timeframe, entry.indicator_id, params, adjustment, volumeUnit]) }
  }), [selected, preferences, higher, market, code, timeframe, adjustment, volumeUnit])
  const streamStudies = useMemo(() => configurations.map(({ id, entry, params }): Study => ({
    id, params, manifest: { ...entry, plots: entry.plots.map((plot) => {
      const color = preferences[id]?.colors?.[plot.id]
      return color && COLOR.test(color) ? { ...plot, color } : plot
    }) },
  })).filter((study) => nativeStudy(study) || customStudy(study)), [configurations, preferences])
  const streaming = useMemo(() => streamOwnsStudies ? new Set(streamStudies.map(({ id }) => id)) : new Set<string>(),
    [streamOwnsStudies, streamStudies])

  useEffect(() => {
    const jobs = pending.current
    const enabled = new Set(configurations.filter((item) => !streaming.has(item.id)).map((item) => item.id))
    const retired: string[] = []
    for (const [id, request] of jobs) {
      if (!enabled.has(id) || !bars.length) {
        request.abort?.abort()
        jobs.delete(id)
        retired.push(id)
      }
    }
    if (retired.length) setResults((current) => {
      const next = { ...current }
      for (const id of retired) delete next[id]
      return next
    })
    if (!bars.length || !configurations.length) {
      for (const abort of flights.current) abort.abort()
      return
    }

    const save = (reply: IndicatorWorkerReply) => {
      if (!active.current) return
      const entry = [...jobs.entries()].find(([, request]) => request.job === reply.job)
      if (!entry) return
      const [id, request] = entry
      setResults((previous) => ({ ...previous, [id]: { ...reply, bars: request.bars, key: request.key } }))
    }
    const inline: { instance_id: string; indicator_id: string; params: IndicatorParams; job: number }[] = []
    const local: IndicatorWorkerBatch['studies'] = []
    for (const { id, entry: manifest, params, key } of configurations) {
      if (streaming.has(id)) continue
      const existing = jobs.get(id)
      if (existing?.key === key && existing.bars === bars) continue
      existing?.abort?.abort()
      const job = ++sequence.current
      if (inlineStudy(manifest)) {
        jobs.set(id, { job, bars, key })
        inline.push({ instance_id: id, indicator_id: manifest.indicator_id, params, job })
      } else if (manifest.execution === 'server') {
        const abort = new AbortController()
        jobs.set(id, { job, bars, key, abort })
        const custom = manifest.indicator_id.startsWith('ai_')
        const calculate = () => requestJson<IndicatorPayload>(`${custom ? STUDIO_API : '/api/indicators'}/calculate`, {
          method: 'POST', signal: abort.signal, headers: custom ? STUDIO_HEADERS : { 'Content-Type': 'application/json' },
          body: JSON.stringify({ indicator_id: manifest.indicator_id, symbol: code, market, timeframe, params, adjustment,
            count: Math.min(bars.length, 500) }),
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
        jobs.set(id, { job, bars, key, worker: true })
        local.push({ job, manifest, params })
      }
    }
    if (local.length) {
      try {
        if (!worker.current) {
          const instance = new Worker(new URL('../../lib/indicators/indicator.worker.ts', import.meta.url), { type: 'module' })
          instance.onmessage = ({ data }: MessageEvent<IndicatorWorkerReply[]>) => data.forEach(save)
          instance.onerror = () => {
            for (const request of jobs.values()) {
              if (request.worker) save({ job: request.job, error: 'Indicator worker unavailable' })
            }
            instance.terminate()
            worker.current = null
            workerHistory.current = null
          }
          worker.current = instance
        }
        const series = JSON.stringify([market, code, timeframe, adjustment, volumeUnit])
        const prior = workerHistory.current?.series === series ? workerHistory.current.bars : undefined
        let from = prior === bars ? bars.length : 0
        if (prior && prior !== bars) {
          const limit = Math.min(prior.length, bars.length)
          while (from < limit && sameBar(prior[from], bars[from])) from++
        }
        const input: IndicatorWorkerBatch = { series, from, studies: local, bars: bars.slice(from),
          intraday: ORDER.indexOf(timeframe) < ORDER.indexOf('1D') }
        worker.current.postMessage(input)
        workerHistory.current = { series, bars }
      } catch (error) {
        for (const { job } of local) save({ job, error: error instanceof Error ? error.message : String(error) })
      }
    }
    for (let start = 0; start < inline.length; start += 16) {
      const group = inline.slice(start, start + 16)
      const abort = new AbortController()
      flights.current.add(abort)
      for (const study of group) {
        const request = jobs.get(study.instance_id)
        if (request) request.batch = abort
      }
      void requestJson<Array<{ instance_id: string; payload?: IndicatorPayload; error?: string }>>('/api/indicators/evaluate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: abort.signal,
        body: JSON.stringify({ symbol: code, market, timeframe, volume_unit: volumeUnit ?? 'none', bars: bars.slice(-500),
          studies: group.map(({ job, ...study }) => study) }),
      }).then((rows) => {
        const byInstance = new Map(rows.map((row) => [row.instance_id, row]))
        for (const { instance_id, job } of group) {
          const result = byInstance.get(instance_id)
          if (result?.payload) save({ job, payload: result.payload })
          else save({ job, error: result?.error ?? 'Missing indicator result' })
        }
      }).catch((cause: Error) => {
        if (!abort.signal.aborted) for (const { job } of group) save({ job, error: cause.message })
      }).finally(() => flights.current.delete(abort))
    }
    const live = new Set([...jobs.values()].map((request) => request.batch))
    for (const abort of flights.current) if (!live.has(abort)) abort.abort()
  }, [configurations, bars, code, market, timeframe, adjustment, volumeUnit, streaming])

  const payloads = useMemo(() => configurations.flatMap(({ id, key }) => {
    const result = results[id]
    if (result?.bars !== bars || result.key !== key || !result.payload) return []
    const colors = preferences[id]?.colors
    return [{
      ...result.payload,
      instance_id: id,
      plots: result.payload.plots.map((plot) => {
        const color = colors?.[plot.id]
        return color && COLOR.test(color) ? { ...plot, color } : plot
      }),
    }]
  }), [configurations, results, bars, preferences])

  const errors = configurations.flatMap(({ id, entry, key }) => {
    const result = results[id]
    return result?.bars === bars && result.key === key && result.error ? [{ id, entry, message: result.error }] : []
  })
  const noData = payloads.filter((payload) => payload.plots.every((plot) => plot.data.every((value) => value === null)))
  return { catalog: entries, catalogError, retryCatalog: () => setAttempt((value) => value + 1), higher, volumeAvailable,
    payloads, errors, noData, activeCount: selected.length, availability, streamStudies }
}

function sameBar(a: IndicatorBar, b: IndicatorBar) {
  return a === b || a.timestamp === b.timestamp && a.open === b.open && a.high === b.high
    && a.low === b.low && a.close === b.close && a.volume === b.volume
}
