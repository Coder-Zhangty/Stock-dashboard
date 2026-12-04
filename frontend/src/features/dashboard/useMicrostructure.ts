import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { PROFILE_BUCKETS, VolumeProfileIndex } from '../../lib/volumeProfile'
import { requestJson, toErrorMessage } from '../../services/api'
import type { IndicatorBar, IndicatorPayload, PlotPayload } from '../../types/indicator'
import type { OptionWalls, OrderFlow, PatternMatching } from '../../types/microstructure'
import type { Adjustment } from '../../types/research'
import type { Timeframe } from './chartPeriods'
import type { WorkspaceSymbol } from './workspacePreferences'

export const MICRO = '/api/microstructure'
export const EMPTY_BARS: IndicatorBar[] = []

export function useMicrostructure(symbol: WorkspaceSymbol, timeframe: Timeframe, bars: IndicatorBar[], adjustment?: Adjustment) {
  const [profileMode, setProfileMode] = useState<'off' | 'visible' | 'fixed'>('off')
  const [visible, setVisible] = useState<[number, number]>()
  const [fixed, setFixed] = useState<[number, number] | null>(null)
  const [anchor, setAnchor] = useState<number>()
  const [selecting, setSelecting] = useState(false)
  const [showCvd, setCvd] = useState(false)
  const [flowMode, setFlowMode] = useState<'minutes' | 'ticks'>('minutes')
  const [showOptions, setShowOptions] = useState(false)
  const [expiry, setExpiry] = useState('')
  const [flowResult, setFlow] = useState<{ key: string; data?: OrderFlow; error?: string }>()
  const [optionsResult, setOptions] = useState<{ key: string; data?: OptionWalls; error?: string }>()
  const [projection, setProjection] = useState<PatternMatching>()
  const [showCone, setShowCone] = useState(true)
  const [count, setCount] = useState(PROFILE_BUCKETS)
  const { code, market, expression } = symbol
  const flowKey = !expression && market !== 'FUTU' && (showCvd || profileMode !== 'off') ? `${market}:${code}:${timeframe}:${flowMode}` : ''
  const optionKey = !expression && showOptions && (market === 'US' || market === 'CRYPTO' && /^(BTC|ETH)-USD$/.test(code))
    ? `${market}:${code}` : ''

  useEffect(() => {
    if (!flowKey) return
    let stopped = false
    let timer: number
    async function load() {
      const query = new URLSearchParams({ market, symbol: code, timeframe, ticks: String(flowMode === 'ticks') })
      try {
        const data = await requestJson<OrderFlow>(`${MICRO}/flow?${query}`, { cache: 'no-store' })
        if (!stopped) setFlow({ key: flowKey, data })
      } catch (cause) {
        if (!stopped) setFlow((prior) => ({ key: flowKey, data: prior?.key === flowKey ? prior.data : undefined, error: toErrorMessage(cause) }))
      } finally {
        if (!stopped) timer = window.setTimeout(() => void load(), 45_000)
      }
    }
    void load()
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [flowKey, flowMode, code, market, timeframe])

  useEffect(() => {
    if (!optionKey) return
    let stopped = false
    let timer: number
    async function load() {
      const query = new URLSearchParams({ market, symbol: code })
      try {
        const data = await requestJson<OptionWalls>(`${MICRO}/options?${query}`, { cache: 'no-store' })
        if (!stopped) setOptions({ key: optionKey, data })
      } catch (cause) {
        if (!stopped) setOptions((prior) => ({ key: optionKey, data: prior?.key === optionKey ? prior.data : undefined, error: toErrorMessage(cause) }))
      } finally {
        if (!stopped) timer = window.setTimeout(() => void load(), 120_000)
      }
    }
    void load()
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [optionKey, market, code])

  const flow = flowResult?.key === flowKey ? flowResult.data : undefined
  const options = optionsResult?.key === optionKey ? optionsResult.data : undefined
  const optionWall = options?.expirations.find((item) => item.expiration === expiry) ?? options?.expirations[0]
  const bounds = profileMode === 'fixed' ? fixed : visible
  const profileEnabled = profileMode !== 'off' || selecting
  const previousProfile = useRef<VolumeProfileIndex | null>(null)
  const profileIndex = useMemo(() => profileEnabled && bars.length
    ? new VolumeProfileIndex(bars, count, adjustment === 'forward' || market === 'CN' && adjustment === undefined ? undefined : flow,
      previousProfile.current)
    : null, [profileEnabled, bars, count, adjustment, market, flow])
  useEffect(() => { previousProfile.current = profileIndex }, [profileIndex])
  const profile = useMemo(() => {
    if (profileMode === 'off' || profileMode === 'fixed' && !bounds) return null
    const window: [number, number] | undefined = bounds ?? (bars.length
      ? [bars[Math.max(0, bars.length - 100)].timestamp, bars[bars.length - 1].timestamp] : undefined)
    return profileIndex?.profile(window) ?? null
  }, [profileMode, bounds, bars, profileIndex])
  const payload = useMemo((): IndicatorPayload[] => {
    if (!showCvd || !flow?.bars.length || !bars.length) return []
    const byTime = new Map(flow.bars.map((item) => [item.timestamp, item]))
    const timestamps = bars.map((item) => item.timestamp)
    const plots: PlotPayload[] = [{ id: 'cvd', title: 'CVD', type: 'line', pane: 'sub_1', color: '#86aafb',
      lineWidth: 2, lineStyle: 'solid', data: timestamps.map((stamp) => byTime.get(stamp)?.cvd ?? null) },
    { id: 'delta', title: 'Delta', type: 'histogram', pane: 'sub_2', color: '#3db69f', negative_color: '#df7181',
      lineWidth: 1, lineStyle: 'solid', data: timestamps.map((stamp) => byTime.get(stamp)?.delta ?? null) }]
    for (const side of ['bullish', 'bearish'] as const) {
      plots.push({ id: side, title: side, type: 'marker', pane: 'main', position: side === 'bullish' ? 'belowBar' : 'aboveBar',
        shape: side === 'bullish' ? 'arrowUp' : 'arrowDown', text: 'CVD', color: side === 'bullish' ? '#3db69f' : '#df7181',
        lineWidth: 1, lineStyle: 'solid', data: timestamps.map((stamp) => byTime.get(stamp)?.divergence === side) })
    }
    return [{ indicator_id: 'cvd_flow', name: 'CVD', overlay: true, inputs: [], timestamps, plots }]
  }, [showCvd, flow, bars])

  const onVisible = useCallback((next: [number, number]) => {
    setVisible((old) => old?.[0] === next[0] && old[1] === next[1] ? old : next)
  }, [])
  function beginRange() {
    setAnchor(undefined)
    setSelecting(true)
  }
  function pickRange(stamp: number) {
    if (anchor === undefined) {
      setAnchor(stamp)
    } else if (stamp !== anchor) {
      setFixed([Math.min(anchor, stamp), Math.max(anchor, stamp)])
      setProfileMode('fixed')
      setSelecting(false)
      setAnchor(undefined)
    }
  }
  function cancelRange() { setSelecting(false); setAnchor(undefined) }

  return {
    profileMode, setProfileMode, count, setCount, profile, fixed, selecting, anchor, beginRange, pickRange, cancelRange, onVisible,
    flowMode, setFlowMode, showCvd, setCvd, flow, payload, flowError: flowResult?.key === flowKey ? flowResult.error : undefined,
    showOptions, setShowOptions, options, setExpiry, optionWall, optionsError: optionsResult?.key === optionKey ? optionsResult.error : undefined,
    projection, setProjection, showCone, setShowCone,
  }
}
