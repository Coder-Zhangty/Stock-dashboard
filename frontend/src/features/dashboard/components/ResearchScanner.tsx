import { useEffect, useRef, useState } from 'react'
import { ListFilter, Plus, X } from 'lucide-react'
import { useChatContext } from '../../../contexts/ChatContext'
import { useI18n } from '../../../i18n/I18nProvider'
import { fetchWithSession, getApiBaseUrl, requestJson, toErrorMessage } from '../../../services/api'
import type { IndicatorManifest } from '../../../types/indicator'
import type { ScanFactor, ScanMatch, ScanOperator, ScanSelection, ScanUpdate } from '../../../types/research'
import type { Timeframe } from '../chartPeriods'
import { STUDIO_HEADERS, useIndicatorStudio } from '../useIndicatorStudio'
import { indicatorParams, readIndicatorPreferences } from '../useIndicators'
import type { WorkspaceSymbol } from '../workspacePreferences'

const PERIODS: Timeframe[] = ['1D', '1H', '30m', '15m', '5m']
const POOLS = ['custom', 'cn_all', 'sp500', 'nasdaq100', 'crypto_usd'] as const
const NUMERIC = ['gte', 'gt', 'lte', 'lt'] as const
const BOOLEAN = ['true', 'false'] as const
type Draft = { key: number; indicator: string; plot: string; operator: ScanOperator; threshold: string }
type Choice = { manifest: IndicatorManifest; plots: { id: string; title: string; marker: boolean }[] }

async function readScan(body: object, signal: AbortSignal, receive: (update: ScanUpdate) => void) {
  const response = await fetchWithSession(getApiBaseUrl(), '/api/research/scan', {
    method: 'POST', headers: STUDIO_HEADERS, credentials: 'include', body: JSON.stringify(body), signal,
  })
  if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let remaining = ''
  let complete = false
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      remaining += value
      let split = remaining.indexOf('\n')
      while (split >= 0) {
        const line = remaining.slice(0, split)
        remaining = remaining.slice(split + 1)
        if (line) {
          const update: ScanUpdate = JSON.parse(line)
          if (update.status === 'error') throw new Error(update.message || 'Scan failed')
          receive(update)
          complete = update.status === 'done'
        }
        split = remaining.indexOf('\n')
      }
    }
    if (!complete) throw new Error('Scan connection closed before completion.')
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export default function ResearchScanner({ onSelection, watchlist, initialIndicator }: {
  onSelection: (selection: ScanSelection) => void; watchlist: WorkspaceSymbol[]; initialIndicator?: string
}) {
  const { userId } = useChatContext()
  const { t, locale } = useI18n()
  const library = useIndicatorStudio(userId)
  const [builtins, setBuiltins] = useState<IndicatorManifest[]>([])
  const [pool, setPool] = useState<(typeof POOLS)[number]>('custom')
  const [symbols, setSymbols] = useState('CN:600519, US:NVDA, US:QQQ, CRYPTO:BTC-USD')
  const [timeframe, setTimeframe] = useState<Timeframe>('1D')
  const [minCap, setMinCap] = useState('')
  const [refresh, setRefresh] = useState(true)
  const [drafts, setDrafts] = useState<Draft[]>([{ key: 0, indicator: initialIndicator ?? 'rsi', plot: initialIndicator ? '' : 'rsi',
    operator: 'gte', threshold: initialIndicator ? '0' : '50' }])
  const [run, setRun] = useState<{ timeframe: Timeframe; factors: ScanFactor[] }>()
  const [progress, setProgress] = useState<ScanUpdate>()
  const [rows, setRows] = useState<ScanMatch[]>([])
  const [error, setError] = useState('')
  const [catalogError, setCatalogError] = useState('')
  const [busy, setBusy] = useState(false)
  const [page, setPage] = useState(0)
  const request = useRef<AbortController | null>(null)
  const nextKey = useRef(1)
  const preferences = readIndicatorPreferences()

  useEffect(() => {
    let active = true
    requestJson<IndicatorManifest[]>('/api/indicators').then((entries) => {
      if (active) setBuiltins(entries)
    }).catch((cause) => { if (active) setCatalogError(toErrorMessage(cause)) })
    return () => { active = false; request.current?.abort() }
  }, [])

  const choices: Choice[] = [...builtins, ...library.entries.map((entry) => entry.manifest)]
    .filter((item) => !['confirmed_mtf', 'intrabar_mtf'].includes(item.indicator_id) &&
      (!item.category || ['Technicals', 'My Scripts'].includes(item.category)))
    .flatMap((manifest) => {
      const plots = manifest.plots.filter((plot) => !['band', 'segments', 'zones'].includes(plot.type)).map((plot) => ({
        id: plot.id, title: plot.title, marker: plot.type === 'marker',
      }))
      if (library.entries.some((entry) => entry.manifest.indicator_id === manifest.indicator_id && entry.has_strategy)) {
        plots.push({ id: 'entry', title: t('alerts.entry'), marker: true }, { id: 'exit', title: t('alerts.exit'), marker: true })
      }
      return plots.length ? [{ manifest, plots }] : []
    })
  const title = (item: Choice) => locale === 'zh-CN' ? item.manifest.name : item.manifest.name_en
  const displayed = rows.slice(page * 40, (page + 1) * 40)
  const fmt = new Intl.NumberFormat(locale, { maximumFractionDigits: 3 })
  const stamp = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' })

  function patch(key: number, changes: Partial<Draft>) {
    setDrafts((current) => current.map((draft) => draft.key === key ? { ...draft, ...changes } : draft))
  }

  async function submit() {
    if (busy || !choices.length) return
    const factors: ScanFactor[] = drafts.map((draft) => {
      const choice = choices.find((item) => item.manifest.indicator_id === draft.indicator) ?? choices[0]
      const plot = choice.plots.find((item) => item.id === draft.plot) ?? choice.plots[0]
      const operators: readonly ScanOperator[] = plot.marker ? BOOLEAN : NUMERIC
      return {
        indicator_id: choice.manifest.indicator_id, plot_id: plot.id,
        operator: operators.includes(draft.operator) ? draft.operator : operators[0], threshold: Number(draft.threshold),
        params: indicatorParams(choice.manifest, preferences[choice.manifest.indicator_id]?.params, []),
      }
    })
    const members = pool === 'custom' ? symbols.trim().split(/[\s,，]+/).filter(Boolean).map((value) => {
      const token = value.toUpperCase()
      const [market, symbol] = token.includes(':') ? token.split(':', 2) : ['US', token]
      return { market, symbol, timeframe }
    }) : []
    if (pool === 'custom' && (!members.length || members.length > 100 || members.some((item) =>
      !['US', 'CN', 'HK', 'CRYPTO'].includes(item.market) || !item.symbol))) {
      setError(t('research.symbolError'))
      return
    }
    const controller = new AbortController()
    request.current = controller
    setError('')
    setBusy(true)
    setProgress(undefined)
    setRows([])
    setPage(0)
    setRun({ timeframe, factors })
    try {
      await readScan({ pool, timeframe, symbols: members, factors, refresh_missing: refresh,
        min_float_cap_cny: minCap ? Number(minCap) * 100_000_000 : null }, controller.signal, (update) => {
        setProgress(update)
        if (update.matches.length) setRows((old) => [...old, ...update.matches])
      })
    } catch (cause) {
      if (!controller.signal.aborted) setError(toErrorMessage(cause))
    } finally {
      if (request.current === controller) setBusy(false)
    }
  }

  return <div className="research-surface">
    <form className="research-form" onSubmit={(event) => { event.preventDefault(); void submit() }}>
      <p>{t('research.scanHint')}</p>
      <div className="research-fields">
        <label className="studio-field">{t('research.pool')}<select value={pool} onChange={(event) => setPool(event.target.value as typeof pool)}>
          {POOLS.map((value) => <option key={value} value={value}>{t(`research.pool.${value}`)}</option>)}
        </select></label>
        <label className="studio-field">{t('workspace.interval')}<select value={timeframe} onChange={(event) => setTimeframe(event.target.value as Timeframe)}>
          {PERIODS.map((value) => <option key={value} value={value}>{value}</option>)}
        </select></label>
        <label className="studio-field">{t('research.floatCap')}<input type="number" min="0.01" step="any" value={minCap} onChange={(event) => setMinCap(event.target.value)} /></label>
      </div>
      {pool === 'custom' && <div className="research-symbols">
        <label className="studio-field">{t('research.symbols')}<input value={symbols} required maxLength={1900} onChange={(event) => setSymbols(event.target.value)} /></label>
        <button type="button" className="workspace-tool" disabled={!watchlist.length} onClick={() => setSymbols(watchlist.slice(0, 100).map((item) => `${item.market}:${item.code}`).join(', '))}>
          {t('research.useWatchlist')}</button>
      </div>}
      {drafts.map((draft) => {
        const choice = choices.find((item) => item.manifest.indicator_id === draft.indicator) ?? choices[0]
        const plot = choice?.plots.find((item) => item.id === draft.plot) ?? choice?.plots[0]
        return <div key={draft.key} className="research-factor">
          <label className="studio-field">{t('alerts.indicator')}<select value={choice?.manifest.indicator_id ?? ''} onChange={(event) => {
            const selected = choices.find((item) => item.manifest.indicator_id === event.target.value)!
            patch(draft.key, { indicator: selected.manifest.indicator_id, plot: selected.plots[0].id,
              operator: selected.plots[0].marker ? 'true' : 'gte' })
          }}>{choices.map((item) => <option key={item.manifest.indicator_id} value={item.manifest.indicator_id}>{title(item)}</option>)}</select></label>
          <label className="studio-field">{t('research.output')}<select value={plot?.id ?? ''} onChange={(event) => {
            const selected = choice.plots.find((item) => item.id === event.target.value)!
            patch(draft.key, { plot: selected.id, operator: selected.marker ? 'true' : 'gte' })
          }}>{choice?.plots.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
          <label className="studio-field">{t('alerts.operator')}<select value={(plot?.marker ? draft.operator === 'false' ? 'false' : 'true'
            : draft.operator === 'true' || draft.operator === 'false' ? 'gte' : draft.operator)} onChange={(event) => patch(draft.key, { operator: event.target.value as ScanOperator })}>
            {(plot?.marker ? BOOLEAN : NUMERIC).map((operator) => <option value={operator} key={operator}>{t(`research.op.${operator}`)}</option>)}
          </select></label>
          {!plot?.marker && <label className="studio-field">{t('research.threshold')}<input type="number" step="any" required value={draft.threshold} onChange={(event) => patch(draft.key, { threshold: event.target.value })} /></label>}
          <button type="button" className="workspace-tool" aria-label={t('studio.delete')} disabled={drafts.length < 2} onClick={() => setDrafts(drafts.filter((item) => item.key !== draft.key))}><X size={15} /></button>
        </div>
      })}
      <div className="studio-actions">
        <button type="button" className="workspace-tool" disabled={drafts.length >= 6}
          onClick={() => setDrafts([...drafts, { key: nextKey.current++, indicator: 'rsi', plot: 'rsi', operator: 'gte', threshold: '50' }])}>
          <Plus size={15} />{t('research.addFactor')}</button>
        <label className="studio-refine"><input type="checkbox" checked={refresh} onChange={(event) => setRefresh(event.target.checked)} />{t('research.refreshMissing')}</label>
        {busy ? <button type="button" className="workspace-tool" onClick={() => request.current?.abort()}>{t('studio.cancel')}</button>
          : <button className="workspace-tool research-primary" type="submit" disabled={!choices.length || !!initialIndicator && library.loading}><ListFilter size={15} />{t('research.run')}</button>}
      </div>
    </form>
    {(error || catalogError || library.error) && <p role="alert" className="studio-error">{error || catalogError || library.error}</p>}
    <p role="status">{progress ? `${progress.processed} / ${progress.total} · ${t('research.matches')} ${rows.length} · ${t('research.unavailable')} ${progress.unavailable}`
      : busy ? t('research.loading') : ''}</p>
    {!!rows.length && run && <>
      <ul className="research-results">
        {displayed.map((row) => <li key={`${row.market}:${row.symbol}`}>
          <button type="button" className="workspace-tool" onClick={() => onSelection({ row, rows, ...run })}>
            <strong>{row.symbol}</strong><span>{row.name}</span>
            <span>{row.values.map((value) => typeof value === 'boolean' ? t(`research.op.${value}`) : fmt.format(value)).join(' · ')}</span>
            <time>{stamp.format(row.confirmed_at)}</time>
          </button>
        </li>)}
      </ul>
      <div className="studio-actions">
        <button type="button" className="workspace-tool" disabled={!page} onClick={() => setPage(page - 1)}>{t('terminal.previousPage')}</button>
        <button type="button" className="workspace-tool" disabled={(page + 1) * 40 >= rows.length} onClick={() => setPage(page + 1)}>{t('terminal.nextPage')}</button>
      </div>
    </>}
  </div>
}
