import { useEffect, useRef, useState } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../services/api'
import type { Claim, FactInput, GroundedReport } from './contracts'
import KnowledgeLibrary from './KnowledgeLibrary'

export default function GroundedResearchPanel({ current, model }: { current: () => FactInput | null; model?: string | null }) {
  const { t, locale } = useI18n()
  const [question, setQuestion] = useState('')
  const [pending, setPending] = useState(false)
  const [report, setReport] = useState<GroundedReport>()
  const [error, setError] = useState('')
  const [card, setCard] = useState<string>()
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])
  const format = new Intl.NumberFormat(locale, { maximumSignificantDigits: 10 })
  const time = (stamp: number) => new Date(stamp).toLocaleString(locale)
  function calculate() {
    const input = current()
    if (!input) { setError(t('agent.noSnapshot')); return }
    if (running.current) return
    const controller = new AbortController()
    running.current = controller
    setPending(true)
    setError('')
    setReport(undefined)
    void requestJson<GroundedReport>('/api/v1/research/report', {
      method: 'POST', headers: WORKSPACE_HEADERS, signal: controller.signal,
      body: JSON.stringify({ ...input, question: question.trim(), model: model || undefined, locale }),
    }).then((result) => {
      if (!controller.signal.aborted) setReport(result)
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setError(toErrorMessage(error))
    }).finally(() => {
      if (running.current === controller) {
        running.current = null
        if (!controller.signal.aborted) setPending(false)
      }
    })
  }

  function linked(id: string) {
    const source = report?.knowledge.find((value) => value.card_id === id)
    return <button key={id} type="button" className="workspace-tool" onClick={() => setCard(id)}>
      {source ? locale.startsWith('zh') ? source.name_zh : source.name_en : id}</button>
  }
  function claim(item: Claim, key: number) {
    const anchors = report!.fact_sheet.anchors
    return <li key={key}>
      <p>{item.text}</p>
      <dl>{item.anchor_ids.map((id) => <div key={id}><dt>{anchors[id].label} <small>{time(anchors[id].timestamp)}</small></dt>
        <dd>{format.format(anchors[id].value)} <small>{anchors[id].period_end ? `${anchors[id].source} · ${anchors[id].period_end}` :
          t(`knowledge.${anchors[id].status}`)}</small></dd></div>)}</dl>
      {!!item.comparisons.length && <small>{item.comparisons.map(({ left, operator, right }) =>
        `${format.format(anchors[left].value)} ${operator === 'ABOVE' ? '>' : operator === 'BELOW' ? '<' : '='} ${format.format(anchors[right].value)}`).join(' · ')}</small>}
      {item.level_id && item.trigger && <p><strong>{t(`knowledge.${item.trigger}`)} {format.format(anchors[item.level_id].value)}</strong></p>}
      {!!item.card_ids.length && <div className="grounded-cards">{item.card_ids.map(linked)}</div>}
    </li>
  }
  return <div className="grounded-report">
    <form onSubmit={(event) => { event.preventDefault(); if (question.trim().length >= 2) calculate() }}>
      <label>{t('knowledge.question')}<textarea aria-label={t('knowledge.question')} value={question}
        onChange={(event) => setQuestion(event.target.value)} maxLength={1200} rows={3} /></label>
      <div className="knowledge-actions">
        <button className="workspace-tool" type="submit" disabled={pending || question.trim().length < 2}>{t('knowledge.generate')}</button>
        {pending && <button className="workspace-tool" type="button" onClick={() => {
          running.current?.abort(); running.current = null; setPending(false)
        }}>{t('studio.cancel')}</button>}
      </div>
    </form>
    {pending && <p role="status">{t('knowledge.calculating')}</p>}
    {error && <p role="alert" className="studio-error">{error}</p>}
    {report && <article aria-label={t('knowledge.report')}>
      <header><h3>{report.fact_sheet.symbol} · {report.fact_sheet.timeframe}</h3><small>
        {t(`knowledge.${report.retrieval}`)} · {report.model ?? t('knowledge.deterministic')}{report.note && ` · ${report.note.split(',').map((item) => t(`knowledge.${item}`)).join(' · ')}`}
      </small></header>
      {(['diagnosis', 'confluence', 'invalidation'] as const).map((section) => <section key={section}><h4>{t(`knowledge.${section}`)}</h4>
        <ol>{report[section].map(claim)}</ol></section>)}
      <section><h4>{t('knowledge.freshness')}</h4>
        <p>{time(report.freshness.as_of_timestamp)} · {t(`knowledge.${report.freshness.latest_bar_status}`)}</p>
        <small>{report.freshness.source} · {report.freshness.adjustment}</small>
        {report.freshness.latest_bar_close_at != null && <small>{t('knowledge.barCloseAt')}: {time(report.freshness.latest_bar_close_at)}</small>}
        <small>{t('knowledge.computedAt')}: {time(report.freshness.computed_at)}</small>
        {report.freshness.last_confirmed_timestamp != null && <small>{t('knowledge.lastConfirmed')}: {time(report.freshness.last_confirmed_timestamp)}</small>}
        {!!report.freshness.gaps.length && <small>{report.freshness.gaps.map((gap) => t(`knowledge.${gap}`)).join(' · ')}</small>}
      </section>
      <details><summary>{t('knowledge.factSheet')}</summary>
        <p>{t('knowledge.alignment')}: {t(`knowledge.${report.fact_sheet.moving_average_alignment}`)}</p>
        <dl>{Object.values(report.fact_sheet.anchors).filter(({ id }) => id.startsWith('level.') || id.startsWith('fundamental.')).map((level) =>
          <div key={level.id}><dt>{level.label}</dt><dd>{format.format(level.value)}
            {level.period_end && <small> · {level.source} · {level.period_end}</small>}</dd></div>)}</dl>
        {report.fact_sheet.structural_levels.profile_window && <small>{t('knowledge.profileWindow')}: {
          report.fact_sheet.structural_levels.profile_window.map(time).join(' – ')}</small>}
        {report.fact_sheet.active_indicators.map((study) => <section key={study.instance_id}>
          <h4>{study.name} · {study.instance_id}</h4>
          {study.issue && <p>{t(`knowledge.${study.issue}`)}</p>}
          {study.plots.map((plot) => <p key={plot.plot_id}><strong>{plot.title}</strong> · {t(`knowledge.${plot.slope}`)}
            <br />{plot.reads.map((row, index) => {
              const values = Object.values(row ?? {}).map((value) => typeof value === 'boolean' ? value ? '✓' : '—' :
                format.format(report.fact_sheet.anchors[value].value))
              return <span title={time(study.timestamps[index])} key={study.timestamps[index]}>{index > 0 ? ' · ' : ''}{values.join(' / ') || '—'}</span>
            })}</p>)}
        </section>)}
        {report.fact_sheet.detected_patterns.map((pattern) => <p key={`${pattern.card_id}:${pattern.anchor_bar_timestamp}`}>
          {linked(pattern.card_id)} <small>{time(pattern.anchor_bar_timestamp)} · {t(`knowledge.${pattern.status}`)}</small></p>)}
        {report.fact_sheet.recent_events.map((event) => <p key={`${event.instance_id}:${event.kind}:${event.timestamp}`}>
          {event.kind} · {event.instance_id} <small>{time(event.timestamp)} · {t(`knowledge.${event.status}`)}</small></p>)}
      </details>
    </article>}
    {card && <KnowledgeLibrary initial={card} close={() => setCard(undefined)} />}
  </div>
}
