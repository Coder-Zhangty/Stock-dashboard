import { useEffect, useRef, useState } from 'react'
import { FlaskConical, Sparkles } from 'lucide-react'
import { useChatContext } from '../../../contexts/ChatContext'
import { useI18n } from '../../../i18n/I18nProvider'
import { requestJson, toErrorMessage } from '../../../services/api'
import type { IndicatorPreferences } from '../../../types/indicator'
import type { Adjustment } from '../../../types/research'
import type { Timeframe } from '../chartPeriods'
import { STUDIO_API, STUDIO_HEADERS, type BacktestReport, type GeneratedIndicator, type GeneratedSummary, type useIndicatorStudio } from '../useIndicatorStudio'
import { indicatorParams } from '../useIndicators'
import type { WorkspaceSymbol } from '../workspacePreferences'

type Props = {
  library: ReturnType<typeof useIndicatorStudio>
  symbol: WorkspaceSymbol
  timeframe: Timeframe
  preferences: IndicatorPreferences
  onInstalled: (entry: GeneratedSummary) => void
  signIn: () => void
  onAlert: (id: string) => void
  onScan: (id: string) => void
  adjustment?: Adjustment
}

function submit<T>(action: string, body: object, signal?: AbortSignal) {
  return requestJson<T>(`${STUDIO_API}/${action}`, {
    method: 'POST', headers: STUDIO_HEADERS, body: JSON.stringify(body), signal,
  })
}

export default function IndicatorStudio({ library, symbol, timeframe, preferences, onInstalled, signIn, onAlert, onScan, adjustment }: Props) {
  const { isLoggedIn, activeModel, catalog, modelGroups, permissions } = useChatContext()
  const { t, locale } = useI18n()
  const [prompt, setPrompt] = useState('')
  const [model, setModel] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [refine, setRefine] = useState(false)
  const [busy, setBusy] = useState<'generate' | 'example' | 'backtest' | 'source' | 'delete' | null>(null)
  const [error, setError] = useState('')
  const [source, setSource] = useState<GeneratedIndicator>()
  const [remove, setRemove] = useState(false)
  const [cash, setCash] = useState('100000')
  const [fee, setFee] = useState('10')
  const [slippage, setSlippage] = useState('5')
  const [count, setCount] = useState('390')
  const [report, setReport] = useState<{ key: string; data: BacktestReport }>()
  const session = useRef<AbortController | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    session.current = controller
    return () => controller.abort()
  }, [])

  if (!isLoggedIn) return <div className="workspace-studio">
    <p>{t('studio.signInHint')}</p>
    <button className="workspace-tool studio-primary" type="button" onClick={signIn}>{t('studio.signIn')}</button>
  </div>

  const selected = library.entries.find((item) => item.manifest.indicator_id === selectedId) ?? library.entries[0]
  const id = selected?.manifest.indicator_id
  const name = (entry: GeneratedSummary) => locale === 'zh-CN' ? entry.manifest.name : entry.manifest.name_en
  const context = { symbol: symbol.code, market: symbol.market, timeframe }
  const params = selected ? indicatorParams(selected.manifest, preferences[selected.manifest.indicator_id]?.params, []) : {}
  const settings = { ...context, indicator_id: id, params, adjustment, count: Number(count),
    initial_cash: Number(cash), fee_bps: Number(fee), slippage_bps: Number(slippage) }
  const reportKey = JSON.stringify(settings)
  const strategyReport = report?.key === reportKey ? report.data : undefined
  const models = modelGroups.filter(({ providerId }) => providerId !== 'mock').map((group) => ({
    ...group, models: group.models.filter(({ type }) => type === 'chat' || type === 'vision'),
  })).filter((group) => group.models.length > 0)
  const canChooseModel = !!catalog?.allowUserModelSwitch && models.some((group) => group.models.length > 0)

  async function run(action: NonNullable<typeof busy>, work: (signal: AbortSignal) => Promise<void>) {
    const signal = session.current?.signal
    if (!signal || busy) return
    setError('')
    setBusy(action)
    try {
      await work(signal)
    } catch (cause) {
      if (!signal.aborted) setError(toErrorMessage(cause))
    } finally {
      if (!signal.aborted) setBusy(null)
    }
  }

  function install(action: 'generate' | 'example') {
    void run(action, async (signal) => {
      // The build can finish and update the chart even if the panel is closed.
      const entry = await submit<GeneratedIndicator>(action, action === 'example' ? context : {
        ...context, prompt: prompt.trim(), model: model || activeModel,
        ...(refine && id ? { parent_id: id } : {}),
      })
      onInstalled(entry)
      if (!signal.aborted) {
        setSelectedId(entry.manifest.indicator_id)
        setSource(undefined)
        setRemove(false)
      }
    })
  }

  return <div className="workspace-studio">
    <form className="studio-section" onSubmit={(event) => { event.preventDefault(); install('generate') }}>
      <div className="studio-context"><Sparkles size={15} /><span>{symbol.code} · {timeframe}</span></div>
      <label className="studio-field">
        <span>{t('studio.rule')}</span>
        <textarea value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder={t('studio.placeholder')}
          required minLength={5} maxLength={1800} rows={4} />
      </label>
      {canChooseModel && <label className="studio-field">
        <span>{t('studio.model')}</span>
        <select value={model} onChange={(event) => setModel(event.target.value)}>
          <option value="">{t('studio.defaultModel')}</option>
          {models.map((group) => <optgroup key={group.providerId} label={group.providerLabel}>
            {group.models.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
          </optgroup>)}
        </select>
      </label>}
      {selected && <label className="studio-refine"><input type="checkbox" checked={refine}
        onChange={(event) => setRefine(event.target.checked)} />{t('studio.refine')}</label>}
      <div className="studio-actions">
        <button className="workspace-tool studio-primary" type="submit" disabled={!!busy || library.loading || !permissions.allowAgentMode || prompt.trim().length < 5}>
          <Sparkles size={14} />{t('studio.generate')}
        </button>
        <button className="workspace-tool" type="button" disabled={!!busy || library.loading}
          onClick={() => install('example')}>{t('studio.example')}</button>
      </div>
      {!permissions.allowAgentMode && <p>{t('studio.disabled')}</p>}
    </form>
    {busy && <p role="status">{t(busy === 'generate' || busy === 'example' ? 'studio.generating' : 'studio.running')}</p>}
    {error && <p className="studio-error" role="alert">{error}</p>}
    {library.error && <p className="studio-error" role="alert">{library.error} <button className="workspace-tool"
      type="button" onClick={library.refresh}>{t('workspace.retryDrawings')}</button></p>}
    {selected && id && <div className="studio-section">
      <label className="studio-field">
        <span>{t('studio.saved')}</span>
        <select value={id} disabled={!!busy} onChange={(event) => {
          setSelectedId(event.target.value)
          setSource(undefined)
          setRemove(false)
          setError('')
        }}>
          {library.entries.map((item) => <option key={item.manifest.indicator_id} value={item.manifest.indicator_id}>{name(item)}</option>)}
        </select>
      </label>
      <p>{selected.description}</p>
      <p className="studio-meta">{selected.provider_model === 'example' ? t('studio.exampleLabel') : selected.provider_model} · {
        t(preferences[id]?.enabled ? 'studio.onChart' : 'studio.offChart')}</p>
      <div className="studio-actions">
        <button type="button" className="workspace-tool" disabled={!!busy} aria-expanded={source?.manifest.indicator_id === id}
          onClick={() => source?.manifest.indicator_id === id ? setSource(undefined) : void run('source', async (signal) => {
            const entry = await requestJson<GeneratedIndicator>(`${STUDIO_API}/${id}`, { signal, cache: 'no-store' })
            if (!signal.aborted) setSource(entry)
          })}>{t('studio.source')}</button>
        <button type="button" className="workspace-tool" disabled={!!busy}
          onClick={() => setRemove(!remove)}>{t(remove ? 'studio.cancel' : 'studio.delete')}</button>
        {(selected.has_strategy || selected.manifest.plots.some((plot) => plot.type === 'marker')) &&
          <button type="button" className="workspace-tool" disabled={!!busy} onClick={() => onAlert(id)}>{t('alerts.bind')}</button>}
        {(selected.has_strategy || selected.manifest.plots.some((plot) => plot.type !== 'band')) &&
          <button type="button" className="workspace-tool" disabled={!!busy} onClick={() => onScan(id)}>{t('research.scan')}</button>}
        {remove && <button type="button" className="workspace-tool studio-error" disabled={!!busy}
          onClick={() => void run('delete', async () => {
            await requestJson(`${STUDIO_API}/${id}`, { method: 'DELETE', headers: STUDIO_HEADERS })
            library.remove(id)
            setRemove(false)
          })}>{t('studio.confirmDelete')}</button>}
      </div>
      {source?.manifest.indicator_id === id && <pre className="studio-source"><code>{source.code}</code></pre>}
    </div>}
    {selected?.has_strategy && id && <form className="studio-section" onSubmit={(event) => {
      event.preventDefault()
      void run('backtest', async (signal) => {
        setReport(undefined)
        const data = await submit<BacktestReport>('backtest', settings, signal)
        if (!signal.aborted) setReport({ key: reportKey, data })
      })
    }}>
      <h3>{t('studio.backtest')}</h3>
      <p>{t(symbol.expression ? 'studio.synthetic' : 'studio.fillRule')}</p>
      <div className="studio-settings">
        <label className="studio-field">{t('studio.cash')}<input required type="number" min={100} max={100000000} value={cash} onChange={(e) => setCash(e.target.value)} /></label>
        <label className="studio-field">{t('studio.count')}<input required type="number" min={2} max={500} value={count} onChange={(e) => setCount(e.target.value)} /></label>
        <label className="studio-field">{t('studio.fee')}<input required type="number" min={0} max={500} step="any" value={fee} onChange={(e) => setFee(e.target.value)} /></label>
        <label className="studio-field">{t('studio.slippage')}<input required type="number" min={0} max={500} step="any" value={slippage} onChange={(e) => setSlippage(e.target.value)} /></label>
      </div>
      <button className="workspace-tool studio-primary" type="submit" disabled={!!busy || !!symbol.expression}>
        <FlaskConical size={14} />{t('studio.run')}</button>
    </form>}
    {strategyReport && <BacktestResult report={strategyReport} />}
  </div>
}

export function BacktestResult({ report, title }: { report: BacktestReport; title?: string }) {
  const { t, locale } = useI18n()
  const numbers = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })
  const pct = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 })
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' })
  const dateTime = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short', timeZone: 'UTC' })
  const values = report.points.map(({ equity }) => equity)
  const low = Math.min(report.starting_cash, ...values)
  const high = Math.max(report.starting_cash, ...values)
  const y = (value: number) => high === low ? 44 : 82 - ((value - low) / (high - low)) * 76
  const path = values.map((value, index) => `${(index / Math.max(1, values.length - 1) * 294 + 3).toFixed(2)},${y(value).toFixed(2)}`).join(' ')
  const stats = [
    ['studio.totalReturn', pct.format(report.total_return)],
    ['studio.winRate', report.win_rate == null ? '—' : pct.format(report.win_rate)],
    ['studio.drawdown', pct.format(report.max_drawdown)],
    ['studio.payoff', report.payoff_ratio == null ? '—' : numbers.format(report.payoff_ratio)],
    ['studio.equity', numbers.format(report.ending_equity)],
    ['studio.trades', numbers.format(report.closed_trades)],
  ]
  const heading = title ?? t('studio.report')
  return <section className="studio-section" aria-label={heading}>
    <h3>{heading}</h3>
    <p className="studio-meta">{date.format(report.points[0].timestamp)} – {date.format(report.points.at(-1)!.timestamp)} · {
      report.points.length} {t('studio.bars')} · {report.source} / {t(`studio.adjustment.${report.adjustment}`)}</p>
    <dl className="studio-stats">{stats.map(([label, value]) => <div key={label}><dt>{t(label)}</dt><dd>{value}</dd></div>)}</dl>
    <svg viewBox="0 0 300 88" role="img" aria-label={t('studio.curve')} className="studio-curve">
      <line x1="0" x2="300" y1={y(report.starting_cash)} y2={y(report.starting_cash)} stroke="#625b70" strokeDasharray="4 4" />
      <polyline points={path} fill="none" stroke="currentColor" strokeWidth="1.5" />
    </svg>
    {report.has_open_position && <p>{t('studio.openPosition')}</p>}
    {!!report.fills.length && <details>
      <summary>{t('studio.fills')} ({report.fills.length})</summary>
      <div className="studio-fills"><table>
        <thead><tr><th>UTC</th><th>{t('studio.side')}</th><th>{t('studio.price')}</th></tr></thead>
        <tbody>{report.fills.map((fill) => <tr key={`${fill.timestamp}-${fill.side}-${fill.reason ?? 'strategy'}`}>
          <td>{dateTime.format(fill.executed_at)}</td><td>{t(`studio.${fill.side}`)}{fill.reason && ` · ${t(`replay.fill.${fill.reason}`)}`}</td><td>{numbers.format(fill.price)}</td>
        </tr>)}</tbody>
      </table></div>
    </details>}
  </section>
}
