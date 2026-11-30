import { useEffect, useMemo, useRef, useState } from 'react'
import { Pause, Play, RotateCcw, SkipForward, X } from 'lucide-react'
import KLineChart from '../../../components/KLineChart'
import { useI18n } from '../../../i18n/I18nProvider'
import { requestJson, toErrorMessage } from '../../../services/api'
import type { IndicatorBar, IndicatorPayload, IndicatorPreference, IndicatorPreferences, PlotPayload } from '../../../types/indicator'
import type { Adjustment } from '../../../types/research'
import type { Timeframe } from '../chartPeriods'
import { STUDIO_HEADERS, type BacktestReport, type GeneratedSummary } from '../useIndicatorStudio'
import { useIndicators } from '../useIndicators'
import { chartRows } from '../useWorkspaceSeries'
import type { WorkspaceSymbol } from '../workspacePreferences'
import IndicatorCatalog from './IndicatorCatalog'
import ActiveStudies from './ActiveStudies'
import { BacktestResult } from './IndicatorStudio'

type Action = 'step' | 'reset' | 'finish' | 'cancel' | 'buy_close' | 'sell_close' | 'buy_open' | 'sell_open' | 'risk'
type State = {
  replay_id: string
  revision: number
  replace: boolean
  bars: IndicatorBar[]
  cutoff: number
  can_step: boolean
  tradable: boolean
  volume_unit: string
  cash: number
  quantity: number
  equity: number
  pending: 'buy' | 'sell' | null
  stop: number | null
  target: number | null
  fills: BacktestReport['fills']
  report: BacktestReport | null
}
const BUILTINS_ONLY: GeneratedSummary[] = []
const EMPTY: IndicatorBar[] = []
const SPEEDS = [1, 2, 5, 10]

interface Props {
  symbol: WorkspaceSymbol
  timeframe: Timeframe
  cutoff: number
  adjustment?: Adjustment
  prices: { up: string; down: string }
  preferences: IndicatorPreferences
  onIndicator: (id: string, value: IndicatorPreference | null) => void
  close: () => void
}

function replayRequest(path: string, body: object, signal?: AbortSignal) {
  return requestJson<State>(`/api/replay/${path}`, {
    method: 'POST', headers: STUDIO_HEADERS, body: JSON.stringify(body), signal,
  })
}

function markers(bars: IndicatorBar[], fills: State['fills'], prices: Props['prices']): IndicatorPayload[] {
  if (!fills.length) return []
  const plots = (['buy', 'sell'] as const).map((side): PlotPayload => {
    const buy = side === 'buy'
    const timestamps = new Set(fills.filter((fill) => fill.side === side).map((fill) => fill.timestamp))
    return {
      id: side, title: side, type: 'marker', pane: 'main', color: buy ? prices.up : prices.down,
      lineWidth: 1, lineStyle: 'solid', position: buy ? 'belowBar' : 'aboveBar', shape: buy ? 'arrowUp' : 'arrowDown',
      text: buy ? 'BUY' : 'SELL', data: bars.map((bar) => timestamps.has(bar.timestamp)),
    }
  })
  return [{ indicator_id: 'replay_fills', name: 'Replay fills', overlay: true, inputs: [], timestamps: bars.map((bar) => bar.timestamp), plots }]
}

export default function ReplayWorkspace({ symbol, timeframe, cutoff, adjustment, prices, preferences, onIndicator, close }: Props) {
  const { t, locale } = useI18n()
  const [state, setState] = useState<State>()
  const [bars, setBars] = useState(EMPTY)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const [volume, setVolume] = useState(true)
  const [indicatorsOpen, setIndicatorsOpen] = useState(false)
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.defaultPrevented || event.repeat || event.ctrlKey || event.metaKey || event.altKey) return
      if (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, [contenteditable], dialog')) return
      event.preventDefault()
      setIndicatorsOpen(true)
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  const [stop, setStop] = useState('')
  const [target, setTarget] = useState('')
  const [height, setHeight] = useState(420)
  const surface = useRef<HTMLDivElement>(null)
  const lifecycle = useRef<AbortController | null>(null)
  const locked = useRef(false)
  const { code, market } = symbol

  function receive(next: State) {
    setState(next)
    if (next.bars.length) setBars((old) => next.replace ? next.bars : [...old, ...next.bars])
    setStop(next.stop == null ? '' : String(next.stop))
    setTarget(next.target == null ? '' : String(next.target))
    if (!next.can_step) setPlaying(false)
  }

  useEffect(() => {
    const controller = new AbortController()
    lifecycle.current = controller
    replayRequest('start', { symbol: code, market, timeframe, cutoff, adjustment }, controller.signal).then((result) => {
      if (!controller.signal.aborted) receive(result)
    }).catch((cause) => {
      if (!controller.signal.aborted) setError(toErrorMessage(cause))
    })
    return () => controller.abort()
  }, [code, market, timeframe, cutoff, adjustment])

  useEffect(() => {
    if (!surface.current) return
    const observer = new ResizeObserver(([entry]) => setHeight(Math.max(180, Math.floor(entry.contentRect.height))))
    observer.observe(surface.current)
    return () => observer.disconnect()
  }, [])

  const engine = useIndicators(symbol, timeframe, bars, state?.volume_unit, preferences, BUILTINS_ONLY, true)
  const data = useMemo(() => chartRows(bars, timeframe), [bars, timeframe])
  const fills = state?.fills
  const plotPayloads = useMemo(() => [...engine.payloads, ...markers(bars, fills ?? [], prices)], [engine.payloads, bars, fills, prices])

  async function act(action: Action, risk?: { stop: number | null; target: number | null }) {
    const signal = lifecycle.current?.signal
    if (!state || !signal || locked.current) return
    locked.current = true
    setBusy(true)
    setError('')
    try {
      const next = await replayRequest('action', { replay_id: state.replay_id, revision: state.revision, action, ...risk }, signal)
      if (!signal.aborted) {
        receive(next)
      }
    } catch (cause) {
      if (!signal.aborted) { setError(toErrorMessage(cause)); setPlaying(false) }
    } finally {
      locked.current = false
      if (!signal.aborted) setBusy(false)
    }
  }

  useEffect(() => {
    if (!playing || busy || !state?.can_step) return
    const timer = window.setTimeout(() => void act('step'), 1000 / speed)
    return () => window.clearTimeout(timer)
  }, [playing, busy, state, speed])

  const format = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })
  const cutoffText = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', ...(timeframe.endsWith('m') || timeframe.endsWith('H') ? { timeStyle: 'short' } : {}),
    timeZone: 'UTC' }).format(state?.cutoff ?? cutoff)
  const actionDisabled = busy || playing || !state || !!state.report
  const side = state?.quantity ? 'sell' : 'buy'

  return <>
    <header className="workspace-toolbar replay-toolbar">
      <strong>{t('replay.title')} · {symbol.code} · {timeframe}</strong>
      <span className="replay-date">{cutoffText}{(timeframe.endsWith('m') || timeframe.endsWith('H')) && ' UTC'}</span>
      <button className="workspace-tool" type="button" disabled={!state?.can_step || !playing && busy}
        onClick={() => setPlaying(!playing)} aria-label={t(playing ? 'replay.pause' : 'replay.play')}>
        {playing ? <Pause size={15} /> : <Play size={15} />}{t(playing ? 'replay.pause' : 'replay.play')}
      </button>
      <button className="workspace-tool" type="button" disabled={!state?.can_step || busy || playing}
        onClick={() => void act('step')}><SkipForward size={15} />{t('replay.step')}</button>
      <label className="replay-speed">{t('replay.speed')} <select value={speed} onChange={(event) => setSpeed(Number(event.target.value))}>
        {SPEEDS.map((value) => <option key={value} value={value}>{value}×</option>)}</select></label>
      <button className="workspace-tool" type="button" disabled={!state || busy} onClick={() => { setPlaying(false); void act('reset') }}>
        <RotateCcw size={14} />{t('replay.reset')}</button>
       <button className="workspace-tool" type="button" aria-label={t('catalog.title')} onClick={() => setIndicatorsOpen(true)}>
         <span className="catalog-fx">ƒx</span>{t('stockdetail.chart.indicator')}</button>
      <button className="workspace-tool replay-close" type="button" onClick={close}><X size={15} />{t('replay.close')}</button>
    </header>
    <div className="workspace-body replay-body">
      <div className="workspace-canvas replay-canvas" ref={surface}>
        {data.length ? <KLineChart data={data} height={height} priceColors={prices} terminal preserveRangeOnAppend
           showVolume={volume && state?.volume_unit !== 'none'} showMA={false} showBoll={false} subIndicators={[]} plotPayloads={plotPayloads}
           legend={<ActiveStudies preferences={preferences} catalog={engine.catalog} change={onIndicator}
             removeAll={() => Object.keys(preferences).forEach((id) => onIndicator(id, null))} />} />
          : <div className="workspace-chart-placeholder">{error || t('replay.loading')}</div>}
      </div>
      <aside className="workspace-sidebar replay-sidebar" aria-label={t('replay.broker')}>
        <header className="workspace-sidebar-heading"><h2>{t('replay.broker')}</h2></header>
        <div className="workspace-studio">
          {error && state && <p className="studio-error" role="alert">{error}</p>}
          {state && <>
            <dl className="studio-stats">
              <div><dt>{t('studio.equity')}</dt><dd>{format.format(state.equity)}</dd></div>
              <div><dt>{t('replay.cash')}</dt><dd>{format.format(state.cash)}</dd></div>
              <div><dt>{t('replay.position')}</dt><dd>{format.format(state.quantity)}</dd></div>
              <div><dt>{t('replay.lastClose')}</dt><dd>{format.format(bars.at(-1)?.close ?? 0)}</dd></div>
            </dl>
            {!state.tradable && <p>{t('studio.synthetic')}</p>}
            {state.tradable && !state.report && <div className="studio-section">
              <div className="studio-actions">
                <button className="workspace-tool studio-primary" type="button" disabled={actionDisabled || !!state.pending}
                  onClick={() => void act(`${side}_close`)}>{t(`replay.${side}Close`)}</button>
                <button className="workspace-tool" type="button" disabled={actionDisabled || !!state.pending || !state.can_step}
                  onClick={() => void act(`${side}_open`)}>{t(`replay.${side}Open`)}</button>
              </div>
              {state.pending && <div className="studio-actions"><span>{t('replay.pending')} · {t(`studio.${state.pending}`)}</span>
                <button className="workspace-tool" type="button" disabled={actionDisabled} onClick={() => void act('cancel')}>{t('studio.cancel')}</button></div>}
              <form className="studio-section replay-risk" onSubmit={(event) => {
                event.preventDefault()
                void act('risk', { stop: stop ? Number(stop) : null, target: target ? Number(target) : null })
              }}>
                <div className="studio-settings">
                  <label className="studio-field">{t('replay.stop')}<input type="number" min="0.00000001" step="any" value={stop} onChange={(e) => setStop(e.target.value)} /></label>
                  <label className="studio-field">{t('replay.target')}<input type="number" min="0.00000001" step="any" value={target} onChange={(e) => setTarget(e.target.value)} /></label>
                </div>
                <button className="workspace-tool" type="submit" disabled={actionDisabled || !(state.quantity || state.pending === 'buy')}>
                  {t('replay.applyRisk')}</button>
              </form>
            </div>}
            {!state.report && <button className="workspace-tool" type="button" disabled={busy}
              onClick={() => { setPlaying(false); void act('finish') }}>{t('replay.finish')}</button>}
            {state.report && <BacktestResult report={state.report} title={t('replay.report')} />}
          </>}
        </div>
      </aside>
    </div>
    {indicatorsOpen && <IndicatorCatalog engine={engine} preferences={preferences} onChange={onIndicator}
      pane={0} close={() => setIndicatorsOpen(false)} showVolume={volume} onVolume={setVolume} />}
  </>
}
