import { useEffect, useState } from 'react'
import { useCloudWorkspace } from '../../../contexts/CloudWorkspaceContext'
import { BellPlus, RefreshCw } from 'lucide-react'
import { useChatContext } from '../../../contexts/ChatContext'
import { useI18n } from '../../../i18n/I18nProvider'
import type { Drawing } from '../../../lib/chartDrawings'
import { requestJson, toErrorMessage } from '../../../services/api'
import type { IndicatorParams, IndicatorPreferences } from '../../../types/indicator'
import type { Timeframe } from '../chartPeriods'
import { STUDIO_HEADERS, type GeneratedSummary } from '../useIndicatorStudio'
import { indicatorParams, type useIndicators } from '../useIndicators'
import type { WorkspaceSymbol } from '../workspacePreferences'

export type AlertSeed = { kind: 'drawing'; id: string } | { kind: 'indicator'; id: string }

type PriceOperator = 'cross_up' | 'cross_down' | 'enter_channel' | 'leave_channel'
type DrawingOperator = 'cross_up' | 'cross_down' | 'touch'
type Condition =
  | { kind: 'price'; operator: PriceOperator; level: number; upper: number | null }
  | { kind: 'drawing'; operator: DrawingOperator; drawing_id: string }
  | { kind: 'indicator'; indicator_id: string; signal: string; params: IndicatorParams }
type AlertRecord = {
  id: string; name: string; symbol: string; market: string; timeframe: Timeframe; condition: Condition
  enabled: boolean; webhook_host: string | null; last_error: string | null; last_triggered_at: number | null
}
type Event = {
  id: string; alert_id: string; timestamp: number; symbol: string; timeframe: string; condition_name: string
  message: string; price: number; status: string; attempts: number; error: string | null
}
const API = '/api/workspace-alerts'
const PRICE_OPERATORS: PriceOperator[] = ['cross_up', 'cross_down', 'enter_channel', 'leave_channel']
const DRAWING_OPERATORS: DrawingOperator[] = ['touch', 'cross_up', 'cross_down']

type Props = {
  symbol: WorkspaceSymbol
  timeframe: Timeframe
  engine: ReturnType<typeof useIndicators>
  generated: GeneratedSummary[]
  preferences: IndicatorPreferences
  drawings: Drawing[]
  seed: AlertSeed | null
  signIn: () => void
}

export default function AlertsPanel({ symbol, timeframe, engine, generated, preferences, drawings, seed, signIn }: Props) {
  const { t, locale } = useI18n()
  const { userId } = useChatContext()
  const [kind, setKind] = useState<Condition['kind']>(seed?.kind ?? 'price')
  const [priceOp, setPriceOp] = useState<PriceOperator>('cross_up')
  const [drawingOp, setDrawingOp] = useState<DrawingOperator>('touch')
  const [drawingId, setDrawingId] = useState(seed?.kind === 'drawing' ? seed.id : '')
  const [indicatorId, setIndicatorId] = useState(seed?.kind === 'indicator' ? seed.id : '')
  const [signal, setSignal] = useState('')
  const [level, setLevel] = useState('')
  const [upper, setUpper] = useState('')
  const [name, setName] = useState('')
  const [message, setMessage] = useState('')
  const [webhook, setWebhook] = useState('')
  const [accountWebhook, setAccountWebhook] = useState(false)
  const [secret, setSecret] = useState('')
  const [ruleIdToDelete, setRuleIdToDelete] = useState('')
  const [rules, setRules] = useState<AlertRecord[]>([])
  const [events, setEvents] = useState<Event[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [revision, setRevision] = useState(0)
  const { subscribe } = useCloudWorkspace()
  useEffect(() => subscribe((delta) => {
    if (delta.kind === 'alerts') setRevision((value) => value + 1)
  }), [subscribe])

  useEffect(() => {
    if (!userId) return
    const controller = new AbortController()
    let timer: number
    async function refresh() {
      const options = { signal: controller.signal, cache: 'no-store' as const }
      try {
        const [list, recent] = await Promise.all([
          requestJson<AlertRecord[]>(API, options),
          requestJson<Event[]>(`${API}/events`, options),
        ])
        if (!controller.signal.aborted) { setRules(list); setEvents(recent); setLoadError('') }
      } catch (cause) {
        if (!controller.signal.aborted) setLoadError(toErrorMessage(cause))
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(() => void refresh(), 10_000)
      }
    }
    void refresh()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [userId, revision])

  if (!userId) return <div className="workspace-studio">
    <p>{t('alerts.signIn')}</p>
    <button className="workspace-tool studio-primary" type="button" onClick={signIn}>{t('studio.signIn')}</button>
  </div>

  const lines = drawings.filter((drawing) => drawing.id && ['horizontal', 'trend', 'ray'].includes(drawing.kind))
  const line = lines.find((item) => item.id === drawingId) ?? lines[0]
  const indicators = engine.catalog.flatMap((manifest) => {
    const signals = manifest.plots.filter((plot) => plot.type === 'marker').map((plot) => ({ id: plot.id, title: plot.title }))
    if (generated.some((item) => item.manifest.indicator_id === manifest.indicator_id && item.has_strategy)) {
      signals.push({ id: 'entry', title: t('alerts.entry') }, { id: 'exit', title: t('alerts.exit') })
    }
    return signals.length ? [{ manifest, signals }] : []
  })
  const indicator = indicators.find((item) => item.manifest.indicator_id === indicatorId) ?? indicators[0]
  const selectedSignal = indicator?.signals.find((item) => item.id === signal) ?? indicator?.signals[0]
  const channel = priceOp === 'enter_channel' || priceOp === 'leave_channel'
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' })
  const refresh = () => setRevision((value) => value + 1)
  const indicatorName = (item: (typeof indicators)[number]) => locale === 'zh-CN' ? item.manifest.name : item.manifest.name_en

  async function mutate(work: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try { await work(); refresh() }
    catch (cause) { setError(toErrorMessage(cause)) }
    finally { setBusy(false) }
  }

  function create() {
    let condition: Condition
    if (kind === 'drawing' && line?.id) {
      condition = { kind, operator: drawingOp, drawing_id: line.id }
    } else if (kind === 'indicator' && indicator && selectedSignal) {
      const id = indicator.manifest.indicator_id
      condition = { kind, indicator_id: id, signal: selectedSignal.id,
        params: indicatorParams(indicator.manifest, preferences[id]?.params, engine.higher) }
    } else if (kind === 'price') {
      condition = { kind, operator: priceOp, level: Number(level), upper: channel ? Number(upper) : null }
    } else {
      return
    }
    void mutate(async () => {
      const result = await requestJson<AlertRecord & { webhook_secret: string | null }>(API, {
        method: 'POST', headers: STUDIO_HEADERS, body: JSON.stringify({
          market: symbol.market, symbol: symbol.code, timeframe, condition,
          name: name.trim(), message: message.trim(), webhook_url: accountWebhook ? null : webhook.trim() || null,
          use_account_webhook: accountWebhook,
        }),
      })
      setRules((old) => [result, ...old])
      setSecret(result.webhook_secret ?? '')
      setName('')
      setWebhook('')
    })
  }

  return <div className="workspace-studio">
    <form className="studio-section" onSubmit={(event) => { event.preventDefault(); create() }}>
      <div className="studio-context"><BellPlus size={15} />{symbol.code} · {timeframe}</div>
      <p>{t('alerts.confirmed')}</p>
      <label className="studio-field">{t('alerts.name')}<input required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} /></label>
      <label className="studio-field">{t('alerts.condition')}<select value={kind} onChange={(e) => setKind(e.target.value as Condition['kind'])}>
        {(['price', 'drawing', 'indicator'] as const).map((value) => <option key={value} value={value}>{t(`alerts.${value}`)}</option>)}
      </select></label>
      {kind === 'price' && <>
        <label className="studio-field">{t('alerts.operator')}<select value={priceOp} onChange={(e) => setPriceOp(e.target.value as PriceOperator)}>
          {PRICE_OPERATORS.map((op) => <option value={op} key={op}>{t(`alerts.${op}`)}</option>)}
        </select></label>
        <div className={channel ? 'studio-settings' : undefined}>
          <label className="studio-field">{t(channel ? 'alerts.lower' : 'alerts.level')}
            <input type="number" step="any" required value={level} onChange={(e) => setLevel(e.target.value)} /></label>
          {channel && <label className="studio-field">{t('alerts.upper')}
            <input type="number" step="any" required value={upper} onChange={(e) => setUpper(e.target.value)} /></label>}
        </div>
      </>}
      {kind === 'drawing' && <>
        {line ? <label className="studio-field">{t('alerts.drawing')}<select value={line.id} onChange={(e) => setDrawingId(e.target.value)}>
          {lines.map((item, index) => <option key={item.id} value={item.id}>{t(`chart.${item.kind}`)} #{index + 1}</option>)}
        </select></label> : <p>{t('alerts.noDrawing')}</p>}
        <label className="studio-field">{t('alerts.operator')}<select value={drawingOp} onChange={(e) => setDrawingOp(e.target.value as DrawingOperator)}>
          {DRAWING_OPERATORS.map((op) => <option value={op} key={op}>{t(`alerts.${op}`)}</option>)}
        </select></label>
      </>}
      {kind === 'indicator' && (indicator ?
        <>
          <label className="studio-field">{t('alerts.indicator')}<select value={indicator.manifest.indicator_id}
            onChange={(e) => { setIndicatorId(e.target.value); setSignal('') }}>
            {indicators.map((item) => <option key={item.manifest.indicator_id} value={item.manifest.indicator_id}>{indicatorName(item)}</option>)}
          </select></label>
          <label className="studio-field">{t('alerts.signal')}<select value={selectedSignal?.id} onChange={(e) => setSignal(e.target.value)}>
            {indicator.signals.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>
          <p>{t('alerts.snapshot')}</p>
        </> : <p>{t('alerts.noSignal')}</p>)}
      <label className="studio-field">{t('alerts.message')}
        <input value={message} maxLength={500} placeholder="{symbol} {timeframe} {close}" onChange={(e) => setMessage(e.target.value)} /></label>
       <label className="studio-field">{t('alerts.webhook')}
         <input type="url" disabled={accountWebhook} value={webhook} maxLength={1800} placeholder="https://" onChange={(e) => setWebhook(e.target.value)} /></label>
       <label><input type="checkbox" checked={accountWebhook} onChange={(event) => setAccountWebhook(event.target.checked)} />{' '}
         {locale.startsWith('zh') ? '使用账户设置中的默认 Webhook' : 'Use my account’s default webhook'}</label>
      <button className="workspace-tool studio-primary" type="submit" disabled={busy || !name.trim()
        || kind === 'drawing' && !line || kind === 'indicator' && !indicator}>
        <BellPlus size={14} />{t('alerts.create')}</button>
    </form>
    {secret && <label className="studio-section studio-field" role="status">{t('alerts.secret')}
      <input readOnly value={secret} onFocus={(event) => event.target.select()} /></label>}
    {error && <p className="studio-error" role="alert">{error}</p>}
    {loadError && <p className="studio-error" role="alert">{loadError}</p>}
    <section className="studio-section" aria-label={t('alerts.rules')}>
      <div className="alert-heading"><h3>{t('alerts.rules')} <small>{rules.length}</small></h3>
        <button className="workspace-tool" type="button" onClick={refresh} aria-label={t('alerts.refresh')}><RefreshCw size={14} /></button></div>
      {!rules.length && <p>{t('alerts.noRules')}</p>}
      {rules.map((rule) => <article key={rule.id} className="alert-card">
        <strong>{rule.name}</strong>
        <p>{rule.symbol} · {rule.timeframe} · {t(`alerts.${rule.condition.kind}`)} · {rule.webhook_host ?? t('alerts.local')}</p>
        {rule.last_triggered_at != null && <p>{t('alerts.last')} {date.format(rule.last_triggered_at)}</p>}
        {rule.last_error && <p className="studio-error">{rule.last_error}</p>}
        <div className="studio-actions">
          <button className="workspace-tool" type="button" disabled={busy} onClick={() => void mutate(async () => {
            const updated = await requestJson<AlertRecord>(`${API}/${rule.id}`, { method: 'PATCH', headers: STUDIO_HEADERS,
              body: JSON.stringify({ enabled: !rule.enabled }) })
            setRules((old) => old.map((item) => item.id === updated.id ? updated : item))
          })}>{t(rule.enabled ? 'alerts.pause' : 'alerts.enable')}</button>
          <button className="workspace-tool" type="button" disabled={busy}
            onClick={() => setRuleIdToDelete(ruleIdToDelete === rule.id ? '' : rule.id)}>{t(ruleIdToDelete === rule.id ? 'studio.cancel' : 'studio.delete')}</button>
          {ruleIdToDelete === rule.id && <button className="workspace-tool studio-error" type="button" disabled={busy} onClick={() => void mutate(async () => {
            await requestJson(`${API}/${rule.id}`, { method: 'DELETE', headers: STUDIO_HEADERS })
            setRules((old) => old.filter((item) => item.id !== rule.id))
            setEvents((old) => old.filter((item) => item.alert_id !== rule.id))
            setRuleIdToDelete('')
          })}>{t('studio.confirmDelete')}</button>}
        </div>
      </article>)}
    </section>
    <section className="studio-section" aria-label={t('alerts.events')}>
      <h3>{t('alerts.events')}</h3>
      {!events.length && <p>{t('alerts.noEvents')}</p>}
      {events.map((event) => <article className="alert-card" key={event.id}>
        <strong>{event.condition_name}</strong>
        <p>{date.format(event.timestamp)} · {t(`alerts.status.${event.status}`)}{event.attempts ? ` (${event.attempts})` : ''}</p>
        <p>{event.message}</p>
        {event.error && <p className="studio-error">{event.error}</p>}
      </article>)}
    </section>
  </div>
}
