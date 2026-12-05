import { useEffect, useState } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { toErrorMessage } from '../../services/api'
import { autopilot, type Analogs, type IntelCard, type Memory, type PlaybookMatch, type Position, type SnapshotChart } from '../../services/autopilot'
import { useAutopilotContext } from '../dashboard/useAutopilot'
import { useCloudWorkspace } from '../../contexts/CloudWorkspaceContext'
import { readPrivate, savePrivate, type PrivateRule } from '../../services/offlinePlaybook'

const percent = (value?: number | null) => value == null ? '—' : `${(value * 100).toFixed(1)}%`

function ChartSnapshot({ chart, title }: { chart?: SnapshotChart | null; title: string }) {
  const { locale } = useI18n()
  const bars = chart?.bars.slice(-50) ?? []
  if (!chart || !bars.length) return <p>{locale.startsWith('zh') ? '图表快照缺数' : 'Chart snapshot unavailable'}</p>
  const low = Math.min(...bars.map((bar) => bar.low))
  const high = Math.max(...bars.map((bar) => bar.high))
  const y = (price: number) => 90 - (price - low) / (high - low || 1) * 78
  const levels = Object.entries(chart.annotations).filter((item): item is [string, number] => item[1] != null && item[1] >= low && item[1] <= high)
  return <figure className="rounded border border-border-color p-1">
    <figcaption>{title} · {chart.timeframe} · {chart.source}</figcaption>
    <svg viewBox="0 0 320 102" className="w-full max-w-sm" role="img" aria-label={title}>
      {bars.map((bar, index) => {
        const x = 5 + index * (260 / bars.length)
        const color = bar.close >= bar.open ? '#109c79' : '#e35363'
        return <g key={bar.timestamp} stroke={color}>
          <path d={`M${x},${y(bar.high)} V${y(bar.low)}`} />
          <path d={`M${x},${y(bar.open)} V${y(bar.close)}`} strokeWidth="3" />
        </g>
      })}
      {levels.map(([label, price], index) => <g key={label} className="text-text-secondary">
        <path d={`M3,${y(price)} H270`} stroke="currentColor" strokeDasharray="3 3" opacity=".65" />
        <text fontSize="9" fill="currentColor" x="271" y={Math.min(98, Math.max(10 + index * 9, y(price)))}>{label}</text>
      </g>)}
    </svg>
    <small>{Object.entries(chart.indicators).filter(([, value]) => typeof value === 'number')
      .map(([name, value]) => `${name} ${Number(value).toPrecision(5)}`).join(' · ')}</small>
  </figure>
}

export function AnalogsReadout({ data }: { data?: Analogs | null }) {
  if (!data) return null
  return <p>DTW · {data.top_matches_count} / {data.universe_size}
    {data.earliest_sample && ` · ${new Date(data.earliest_sample).toLocaleDateString()} →`}
    {data.horizons.map((row) => <span key={row.forward_bars}>{' · '}{row.forward_bars}D: {percent(row.win_rate_forward)} ({percent(row.median_return)})</span>)}
  </p>
}

export function PlaybookReadout({ matches }: { matches?: PlaybookMatch[] }) {
  if (!matches?.length) return null
  return <ul>{matches.map((item) => <li key={item.memory_id}>
    {item.title} · {percent(item.similarity)}
    {item.checks.map((check) => <div key={check.condition}>
      {check.condition}: {check.observed ?? '—'} / {check.expected} · {check.state}
    </div>)}
    {typeof item.historical.return_pct === 'number' && <div>历史收益 {percent(item.historical.return_pct)}
      {' · '}量比 {String(item.historical.volume_ratio ?? '—')} → {String(item.current.volume_ratio ?? '—')}</div>}
  </li>)}</ul>
}

export default function AutopilotDesk() {
  const agent = useAutopilotContext()
  const { userId: owner, delta } = useCloudWorkspace()
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const [view, setView] = useState<'intel' | 'journal' | 'playbook'>('intel')
  const [cards, setCards] = useState<IntelCard[]>([])
  const [positions, setPositions] = useState<Position[]>([])
  const [memories, setMemories] = useState<Memory[]>([])
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [saving, setSaving] = useState(false)
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [annotation, setAnnotation] = useState<{ id: string; notes: string; kind: 'WINNING_SETUP' | 'LOSING_LESSON' }>()
  const [cachedPlaybook, setCachedPlaybook] = useState(false)
  const [queued, setQueued] = useState<(PrivateRule & { key: string; error?: string | null })[]>([])
  const playbookRevision = Math.max(0, ...Object.values(delta?.store.entities ?? {})
    .filter((item) => item.entity_type === 'PLAYBOOK').map((item) => item.cursor))
  const playbookAvailable = !!agent?.capabilities?.playbook_available || cachedPlaybook

  useEffect(() => {
    if (!owner || view !== 'playbook') return
    let active = true
    const edits = (delta?.store.outbox ?? []).filter(({ op }) => op.entity_type === 'PLAYBOOK')
    void Promise.all(edits.map(async ({ op, failure }) => {
      const value = await readPrivate<PrivateRule>(owner, op.entity_id)
      return value && { ...value, key: op.entity_id, error: failure?.reason }
    })).then((values) => { if (active) setQueued(values.filter((value) => value !== undefined)) }).catch(() => {})
    return () => { active = false }
  }, [owner, view, delta?.store.outbox])

  useEffect(() => {
    const abort = new AbortController()
    const available = view !== 'playbook' || owner
    let timer: number
    async function load() {
      try {
        if (view === 'intel') setCards(await autopilot<IntelCard[]>('intelligence', 'GET', undefined, abort.signal))
        if (view === 'journal') {
          const [active, closed] = await Promise.all([autopilot<Position[]>('positions', 'GET', undefined, abort.signal),
            autopilot<Position[]>('positions?closed=true', 'GET', undefined, abort.signal)])
          if (!abort.signal.aborted) setPositions([...active, ...closed])
        }
        if (view === 'playbook' && owner) {
          const local = await readPrivate<Memory[]>(owner, 'known').catch(() => undefined)
          if (local && !abort.signal.aborted) { setMemories(local); setCachedPlaybook(true) }
          if (!navigator.onLine || !agent?.capabilities?.playbook_available) return
          const latest = await autopilot<Memory[]>('playbook', 'GET', undefined, abort.signal)
          if (!abort.signal.aborted) {
            setMemories(latest)
            setCachedPlaybook(true)
            void savePrivate(owner, 'known', latest).catch(() => {})
          }
        }
      } catch (cause) {
        if (!abort.signal.aborted) setError(toErrorMessage(cause))
      } finally {
        if (!abort.signal.aborted && view === 'intel') timer = window.setTimeout(() => void load(), 5_000)
      }
    }
    setError('')
    if (available) void load()
    return () => { abort.abort(); clearTimeout(timer) }
  }, [view, reload, owner, playbookRevision, agent?.capabilities?.playbook_available])

  async function write(action: () => Promise<unknown>) {
    setSaving(true)
    setError('')
    try { await action(); setReload((value) => value + 1) }
    catch (cause) { setError(toErrorMessage(cause)) }
    finally { setSaving(false) }
  }

  return <section className="space-y-3 text-sm">
    <nav className="flex flex-wrap gap-1" aria-label={zh ? '自主运营与复盘' : 'Autopilot operations and journal'}>
      {(['intel', 'journal', 'playbook'] as const).map((mode, index) => <button key={mode} type="button" className="workspace-tool"
        aria-pressed={view === mode} onClick={() => setView(mode)}>
        {(zh ? ['情报流', '持仓与交易日志', '私有 Playbook'] : ['Intelligence', 'Positions and journal', 'Private Playbook'])[index]}
      </button>)}
      <button type="button" className="workspace-tool" onClick={() => setReload((value) => value + 1)}>{zh ? '刷新' : 'Refresh'}</button>
    </nav>
    {error && <p role="alert">{error}</p>}
    {view === 'intel' && <>
      {!agent?.capabilities?.daemon_available && <p>{zh ? '此环境未配置 Redis 事件流。' : 'The Redis event stream is not configured.'}</p>}
      {!cards.length && <p>{zh ? '暂无巡检情报' : 'No intelligence cards yet'}</p>}
      {cards.map((card) => <article key={card.id} className="space-y-2 rounded border border-border-color p-2">
        <header><strong>{card.headline}</strong> · {card.priority} · <time>{new Date(card.occurred_at).toLocaleString()}</time></header>
        {card.summary && <p>{card.summary}</p>}
        {card.original_thesis && <p>{card.original_thesis}</p>}
        {card.current_deviations?.map((item) => <p key={item}>{item}</p>)}
        {card.recommended_actions?.map((item) => <button key={item.action_id} className="workspace-tool" type="button" disabled={saving}
          onClick={() => {
            if (window.confirm(`${card.symbol ?? ''} · ${item.label}${item.target_price ? ` ${item.target_price}` : ''}`)) {
              void write(() => autopilot(`intelligence/${card.id}/guardian`, 'POST', { kind: item.action_type, confirmed: true }))
            }
          }}>{item.label}</button>)}
        {card.release && <p>Actual {card.release.actual ?? '—'} · Consensus {card.release.consensus ?? '—'} · Δ {card.surprise ?? '—'}
          {' · '}Gap {percent(card.opening_gap)} · IV {percent(card.options?.value)} · {card.release.source}</p>}
        {card.market_mappings?.map((row) => <p key={row.symbol}>{row.symbol} {percent(row.return_pct)} · {row.source ?? '—'}</p>)}
        {card.edb?.map((row) => <p key={row.code}>{row.code} {percent(row.change_pct)} · {row.source ?? '—'}</p>)}
        {card.calendar?.map((row) => <p key={row.event_id}>{row.display_time ?? row.display_date} · {row.title}</p>)}
        {([['opportunities', zh ? '机会' : 'Opportunities'], ['risks', zh ? '风险' : 'Risks'], ['related', zh ? '联动标的' : 'Related']] as const)
          .map(([group, label]) => card[group]?.length ? <details key={group}>
            <summary>{label} · {card[group].length}</summary>
            {card[group].map((row) => <div key={`${row.market}:${row.symbol}`}>
              <ChartSnapshot chart={row.chart} title={row.symbol} />
              {row.flags?.length ? <p>{row.flags.join(' · ')}</p> : null}
              {row.unlocks?.map((unlock) => <p key={`${unlock.name}:${unlock.event_date}`}>{unlock.event_date} · {unlock.name}</p>)}
            </div>)}
          </details> : null)}
        {card.related && card.related.length >= 2 && <button className="workspace-tool" type="button"
          disabled={agent?.busy} onClick={() => void agent?.linkedLayout(card.id)}>{zh ? '一键切换至联动分析布局' : 'Open linked analysis layout'}</button>}
        {card.related_reason && <small>{card.related_reason === 'VERIFYING_PEERS'
          ? (zh ? '正在核验联动标的…' : 'Verifying related instruments…')
          : (zh ? '已核验的联动标的不足两只' : 'Fewer than two related instruments verified')}</small>}
        <AnalogsReadout data={card.historical_analogs} />
        <PlaybookReadout matches={card.playbook_matches} />
        {card.audit && <div>
          <p>{zh ? '情绪过热追涨胜率' : 'Overheated chase win rate'}: {percent(card.audit.chase.win_rate)} / {percent(card.audit.chase.comparison_win_rate)}
            {' · n='}{card.audit.chase.overheated_count}/{card.audit.chase.comparison_count}</p>
          <p>{zh ? '大亏后回撤倍数' : 'Drawdown multiple after a large loss'}: {card.audit.after_loss.drawdown_multiple?.toFixed(2) ?? '—'}
            {' · n='}{card.audit.after_loss.exposed_count}/{card.audit.after_loss.comparison_count}</p>
          {card.audit.recommended_controls.map((action) => <button key={action.kind} type="button" className="workspace-tool" disabled={saving}
            onClick={() => void write(() => autopilot(`intelligence/${card.id}/bias`, 'POST', { kind: action.kind, confirmed: true }))}>{action.label}</button>)}
        </div>}
      </article>)}
    </>}
    {view === 'journal' && (!positions.length ? <p>{zh ? '暂无可核验的成交记录' : 'No verified fills yet'}</p> : positions.map((row) => <article
      key={row.position_id} className="space-y-2 rounded border border-border-color p-2">
      <strong>{row.symbol} · {row.broker} · {row.status}</strong>
      <p>{new Date(row.opened_at).toLocaleString()} · {row.basis} · MFE {percent(row.mfe)} · MAE {percent(row.mae)}</p>
      {row.entry.thesis && <p>{row.entry.thesis}</p>}
      <p>SL {row.entry.stop ?? '—'} · TP {row.entry.target ?? '—'} · Fear/Greed {row.entry.fear_greed ?? '—'}</p>
      <details><summary>{zh ? '成交快照与复盘' : 'Fill snapshot and review'}</summary>
        <ChartSnapshot chart={row.entry.intraday_chart ?? row.entry.chart} title={zh ? '开仓' : 'Entry'} />
        {row.archive && <>
          <ChartSnapshot chart={row.archive.exit.intraday_chart ?? row.archive.exit.chart} title={zh ? '平仓' : 'Exit'} />
          <p>{percent(row.archive.return_pct)} · {row.archive.classification} · {row.archive.comment}</p>
          <p>F10 · {row.entry.f10?.flags.map((item) => `${item.id}: ${item.status}`).join(' · ') || '—'}</p>
          {agent?.capabilities?.playbook_available && <button className="workspace-tool" type="button" onClick={() => setAnnotation({
            id: row.position_id, notes: '', kind: row.archive && row.archive.return_pct > 0 ? 'WINNING_SETUP' : 'LOSING_LESSON',
          })}>{zh ? '保存为 Playbook 战例' : 'Save as Playbook example'}</button>}
        </>}
        {annotation?.id === row.position_id && <form className="space-y-1" onSubmit={(event) => {
          event.preventDefault()
          void write(async () => {
            await autopilot(`playbook/trades/${row.position_id}`, 'PUT', { memory_type: annotation.kind, comments: annotation.notes })
            setAnnotation(undefined)
          })
        }}>
          <label className="studio-field">{zh ? '战例分类' : 'Example type'}<select value={annotation.kind}
            onChange={(event) => setAnnotation({ ...annotation, kind: event.target.value as typeof annotation.kind })}>
            <option value="WINNING_SETUP">{zh ? '得意之作' : 'Winning setup'}</option>
            <option value="LOSING_LESSON">{zh ? '亏损教训' : 'Losing lesson'}</option>
          </select></label>
          <textarea className="w-full rounded border border-border-color bg-bg-card p-1" maxLength={1500}
            aria-label={zh ? '复盘心得' : 'Review notes'} value={annotation.notes} onChange={(event) => setAnnotation({ ...annotation, notes: event.target.value })} />
          <button className="workspace-tool" disabled={saving}>{zh ? '保存战例' : 'Save example'}</button>
        </form>}
      </details>
    </article>))}
    {view === 'playbook' && (playbookAvailable ? <>
      <form className="space-y-2" onSubmit={(event) => {
        event.preventDefault()
        void write(async () => {
          const rule = { title: title.trim(), content_markdown: text.trim() }
          if (!rule.title || !rule.content_markdown) return
          if (owner && delta?.enabled) {
            const id = crypto.randomUUID()
            await savePrivate(owner, id, rule)
            try {
              await delta.enqueue([{ kind: 'PLAYBOOK', id, value: { queued: true }, before: null }])
            } catch (error) { await savePrivate(owner, id, null); throw error }
          } else await autopilot('playbook/rules', 'POST', rule)
          setTitle(''); setText('')
        })
      }}>
        <label className="studio-field">{zh ? '交易铁律标题' : 'Trading rule title'}
          <input value={title} required maxLength={128} onChange={(event) => setTitle(event.target.value)} /></label>
        <textarea className="w-full rounded border border-border-color bg-bg-card p-2" value={text} required maxLength={2000}
          aria-label={zh ? '交易铁律正文' : 'Trading rule text'} placeholder={zh ? '例如：财报前 3 日不新开仓，量比至少 2.0' : 'Example: avoid new positions within 3 days of earnings'} onChange={(event) => setText(event.target.value)} />
        <button className="workspace-tool" disabled={saving}>{zh ? '保存交易铁律' : 'Save trading rule'}</button>
      </form>
      {queued.map((rule) => <article key={rule.key} className="rounded border border-border-color p-2">
        <strong>{rule.title}</strong><p>{rule.content_markdown}</p>
        <small>{rule.error || (zh ? '待同步' : 'Pending sync')}</small>
        {rule.error && owner && delta && <button type="button" className="workspace-tool ml-2" disabled={saving}
          onClick={() => void write(async () => {
            await delta.resolve('PLAYBOOK', rule.key, false)
            await savePrivate(owner, rule.key, null)
          })}>{zh ? '移除失败的草稿' : 'Discard failed draft'}</button>}
      </article>)}
      {memories.map((memory) => <article key={memory.memory_id} className="rounded border border-border-color p-2">
        <strong>{memory.title}</strong> · {memory.memory_type}<p>{memory.content_markdown}</p>
        {Object.entries(memory.structured_conditions).map(([key, value]) => <p key={key}>{key}: {String(value ?? '—')}</p>)}
        <button type="button" className="workspace-tool" disabled={saving} onClick={() => {
          if (window.confirm(zh ? '删除这条私有记忆？' : 'Delete this private memory?')) {
            void write(() => autopilot(`playbook/${memory.memory_id}`, 'DELETE'))
          }
        }}>{zh ? '删除' : 'Delete'}</button>
      </article>)}
    </> : <p>{zh ? '此环境尚未配置加密向量库。' : 'Encrypted vector storage is not configured.'}</p>)}
  </section>
}
