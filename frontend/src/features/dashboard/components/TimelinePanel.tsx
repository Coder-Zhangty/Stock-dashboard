import { useEffect, useState } from 'react'
import { Sparkles } from 'lucide-react'
import { useChatContext } from '../../../contexts/ChatContext'
import { useI18n } from '../../../i18n/I18nProvider'
import { chartPeriodEnd } from '../../../lib/chartSync'
import { requestJson, toErrorMessage } from '../../../services/api'
import type { IndicatorPayload, PlotPayload } from '../../../types/indicator'
import type { Attribution, Timeline, TimelineEvent } from '../../../types/research'
import { isIntradayTimeframe, type Timeframe } from '../chartPeriods'
import { STUDIO_HEADERS } from '../useIndicatorStudio'
import type { WorkspaceSymbol } from '../workspacePreferences'
import { INSTITUTIONAL_API, isTarget, TARGET_KEY, useResource } from '../../researchCenter/contracts'

export const IMPORTANCE = ['high', 'medium', 'low'] as const
const MARKERS = {
  earnings: { color: '#b59ef2', label: 'E' },
  macro: { color: '#f0ae68', label: 'M' },
  dividend: { color: '#3db69f', label: 'D' },
  split: { color: '#819cf5', label: 'S' },
  announcement: { color: '#8994a2', label: 'A' },
}

export function useEventTimeline(symbol: WorkspaceSymbol, timeframe: Timeframe, first?: number, last?: number) {
  const [result, setResult] = useState<{ query: string; data?: Timeline; error?: string }>()
  const query = first != null && last != null && !symbol.expression && symbol.market !== 'FUTU'
    ? new URLSearchParams({ symbol: symbol.code, market: symbol.market, timeframe, start: String(first - Math.min(first, 2 * 86_400_000)),
      end: String(isIntradayTimeframe(timeframe) ? last + 86_400_000 : chartPeriodEnd(last / 1000, timeframe) * 1000) }).toString()
    : ''
  useEffect(() => {
    if (!query) return
    let active = true
    requestJson<Timeline>(`/api/research/timeline?${query}`).then((data) => {
      if (active) setResult({ query, data })
    }).catch((cause) => {
      if (active) setResult({ query, error: toErrorMessage(cause) })
    })
    return () => { active = false }
  }, [query])
  const current = result?.query === query ? result : undefined
  return { data: current?.data, error: current?.error, loading: !!query && !current }
}

export function timelinePlots(events: TimelineEvent[], timestamps: number[]): IndicatorPayload[] {
  if (!events.length || !timestamps.length) return []
  const plots: PlotPayload[] = []
  for (const [kind, spec] of Object.entries(MARKERS)) {
    const anchors = new Set(events.filter((event) => event.kind === kind && event.bar_timestamp != null).map((event) => event.bar_timestamp))
    if (anchors.size) plots.push({
      id: kind, title: kind, type: 'marker', pane: 'main', position: 'belowBar', shape: 'circle',
      text: spec.label, lineWidth: 1, lineStyle: 'solid', color: spec.color,
      data: timestamps.map((timestamp) => anchors.has(timestamp)),
    })
  }
  return plots.length ? [{ indicator_id: 'event_timeline', name: 'Events', overlay: true, inputs: [], timestamps, plots }] : []
}

interface Props {
  data?: Timeline
  loading: boolean
  error?: string
  events: TimelineEvent[]
  active: ReadonlySet<string>
  toggle: (level: string) => void
  selected: number | null
  symbol: WorkspaceSymbol
  timeframe: Timeframe
  onJump: (timestamp: number) => void
  institutional?: boolean
}

export default function TimelinePanel({ data, loading, error, events, active, toggle, selected, symbol, timeframe, onJump, institutional }: Props) {
  const { t, locale } = useI18n()
  const { isLoggedIn } = useChatContext()
  const [result, setResult] = useState<{ query: string; data?: Attribution; error?: string }>()
  const [pending, setPending] = useState<string>()
  const query = `${symbol.market}:${symbol.code}:${timeframe}:${selected}`
  const attribution = result?.query === query ? result.data : undefined
  const attributionError = result?.query === query ? result.error : undefined
  const nearby = selected === null ? [] : events.filter((event) => event.bar_timestamp === selected)
  const visible = nearby.length ? nearby : events.slice(-20).reverse()
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 2, notation: 'compact' })
  const percent = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 })
  const unlocks = useResource<{ items: { record_id: string; name: string; event_date: string; url: string; numbers: Record<string, string> }[] }>(
    institutional && isTarget(symbol) ? `${INSTITUTIONAL_API}/datasets/lockups?${new URLSearchParams({ scope: TARGET_KEY(symbol) })}` : null)
  const date = (stamp: number, precision: TimelineEvent['precision']) => new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium', ...(precision === 'minute' ? { timeStyle: 'short' as const } : {}), timeZone: 'UTC',
  }).format(stamp)
  const compare = (actual: number | null, estimate: number | null) => `${actual == null ? '—' : number.format(actual)} / ${estimate == null ? '—' : number.format(estimate)}`

  async function attribute() {
    if (selected == null || !isLoggedIn || pending) return
    setPending(query)
    try {
      const reply = await requestJson<Attribution>('/api/research/attribute', {
        method: 'POST', headers: STUDIO_HEADERS,
        body: JSON.stringify({ symbol: symbol.code, market: symbol.market, timeframe, timestamp: selected }),
      })
      setResult({ query, data: reply })
    } catch (cause) {
      setResult({ query, error: toErrorMessage(cause) })
    } finally {
      setPending(undefined)
    }
  }

  return <div className="workspace-studio">
    {institutional && !!unlocks?.data?.items.length && <section className="studio-section">
      <h3>{locale.startsWith('zh') ? '未来 12 个月限售解禁' : 'Anticipated share unlocks: next 12 months'}</h3>
      {unlocks.data.items.slice(0, 20).map((event) => <article key={`${event.record_id}:${event.url}`} className="alert-card">
        <a href={event.url} target="_blank" rel="noopener noreferrer">{event.event_date} · {event.name}</a>
        {event.numbers.float_fraction != null && <small> · {percent.format(Number(event.numbers.float_fraction))}</small>}
      </article>)}
    </section>}
    <section className="studio-section">
      <p>{t('research.eventsHint')}</p>
      <div className="studio-actions">
        {IMPORTANCE.map((level) => <button key={level} type="button" className="workspace-tool"
          aria-pressed={active.has(level)} onClick={() => toggle(level)}>{t(`research.importance.${level}`)}</button>)}
      </div>
      {data?.sources.length ? <p className="studio-meta">{data.sources.join(' · ')}</p> : null}
      {loading && <p role="status">{t('indicator.loading')}</p>}
      {error && <p role="alert" className="studio-error">{error}</p>}
      {!loading && !visible.length && <p>{t('research.noEvents')}</p>}
      {visible.map((event) => <article className="alert-card" key={event.id}>
        <strong>{event.title}</strong>
        <p>{date(event.timestamp, event.precision)}{event.precision === 'minute' ? ' UTC' : ''} · {event.source}</p>
        {event.kind === 'earnings' && (event.actual !== null || event.estimate !== null || event.revenue_actual !== null || event.revenue_estimate !== null)
          && <p>EPS {compare(event.actual, event.estimate)}{event.actual !== null && event.estimate !== null
            && ` · ${t(event.actual > event.estimate ? 'research.kind.earnings_beat' : event.actual < event.estimate ? 'research.earningsMiss' : 'research.earningsInline')}`}
            {' · '}{t('research.revenue')} {compare(event.revenue_actual, event.revenue_estimate)}</p>}
        <div className="studio-actions">
          {event.bar_timestamp !== null && <button className="workspace-tool" type="button" onClick={() => onJump(event.bar_timestamp!)}>
            {t('research.locate')}</button>}
          {event.url?.startsWith('https://') && <a className="workspace-tool" href={event.url} target="_blank" rel="noreferrer">{t('research.source')}</a>}
        </div>
      </article>)}
    </section>
    <section className="studio-section">
      <h3>{t('research.attribution')}</h3>
      <p>{selected == null ? t('research.selectBar') : date(selected, isIntradayTimeframe(timeframe) ? 'minute' : 'date')}</p>
      <button type="button" className="workspace-tool studio-primary" disabled={!isLoggedIn || selected == null || !!pending} onClick={() => void attribute()}>
        <Sparkles size={14} />{t(pending === query ? 'studio.running' : 'research.attribute')}</button>
      {!isLoggedIn && <p>{t('research.login')}</p>}
      {attributionError && <p role="alert" className="studio-error">{attributionError}</p>}
      {attribution && <div>
        <p>{attribution.summary || t(`research.attribution.${attribution.status}`)}</p>
        {attribution.evidence.map((event) => <p key={event.id}>
          {event.url?.startsWith('https://') ? <a href={event.url} target="_blank" rel="noreferrer">{event.title}</a> : event.title}
          {' · '}{event.source}
        </p>)}
      </div>}
    </section>
    <section className="studio-section">
      <h3>{t('research.study')}</h3>
      {data?.studies.map((study) => <article key={study.kind} className="alert-card">
        <strong>{t(`research.kind.${study.kind}`)} · {study.completed}</strong>
        <dl className="studio-stats">
          {(['average_gap', 'fade_rate', 'median_five_day_return'] as const).map((name) => <div key={name}>
            <dt>{t(`research.study.${name}`)}</dt><dd>{study[name] == null ? '—' : percent.format(study[name]!)}</dd>
          </div>)}
        </dl>
      </article>)}
      {!data?.studies.length && <p>{t('research.noStudy')}</p>}
    </section>
  </div>
}
