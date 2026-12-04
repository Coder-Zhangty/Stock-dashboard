import { useEffect, useRef, useState } from 'react'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../services/api'
import { useCanvasAgentContext } from '../dashboard/useCanvasAgent'
import { INSTITUTIONAL_API, TARGET_KEY, useResource, type Coverage, type MacroSeries, type Observation, type Target } from './contracts'
import { CoverageLine, NumberCell, ResourceState, TrendPlot, useResearchText } from './shared'

type Audit = { id: string; status: string; value?: string; threshold?: number; evidence: Observation[] }
type Review = { flags: Audit[]; commentary?: Answer; fundamentals: Record<string, Observation>; valuation: Record<string, { current: Observation; percentiles: Record<string,
  { rank: string | null; sample_size: number; first_date?: string }> }>; coverage: Record<string, Coverage> }
type RecordRow = { source: string; available_at: string; event_date?: string; period?: string; url: string; record_id: string; name: string;
  currency?: string; labels: Record<string, string>; numbers: Record<string, string> }
type Edge = { source_symbol: string; target_symbol: string; relation_type: string; segment_name: string;
  dependency_score?: string; evidence_summary: string; source: string; reference_url: string; published_at: string }
type Answer = { status: string; role?: string; text?: string; citations: string[] }
type Peer = { scope: string; name: string }
const AUDIT: Record<string, [string, string]> = {
  receivables_vs_revenue: ['应收增速高于营收', 'Receivables growth exceeds revenue growth'],
  inventory_days: ['存货周转天数恶化', 'Inventory days increased'],
  goodwill_to_equity: ['商誉占归母权益偏高', 'Goodwill concentration'],
  cash_profit_gap: ['经营现金流持续低于利润', 'Persistent operating cash flow gap'],
}
const SECTIONS = ['audit', 'ownership', 'edb', 'graph', 'consensus', 'flows', 'reports', 'committee', 'formula'] as const
const DATASETS = ['segments', 'ownership', 'pledges', 'lockups', 'etf_flows', 'convertibles', 'option_sweeps', 'dragon_tiger'] as const

function AuditPanel({ base, target }: { base: string; target: Target }) {
  const { tr, metric, locale } = useResearchText()
  const [revision, refresh] = useState(0)
  const result = useResource<Review>(`${base}/review`, revision)
  const peers = useResource<{ classification?: RecordRow; items: Peer[] }>(`${base}/peers`, revision)
  const [extra, setExtra] = useState<string[]>([])
  const keys = [TARGET_KEY(target), ...extra]
  const extraData = extra.slice(0, 3)
  const one = useResource<Review>(peerURL(extraData[0]), revision)
  const two = useResource<Review>(peerURL(extraData[1]), revision)
  const three = useResource<Review>(peerURL(extraData[2]), revision)
  const rows = [result?.data, one?.data, two?.data, three?.data]
  function peerURL(scope?: string) {
    if (!scope) return null
    const [market, code] = scope.split(':')
    return `${INSTITUTIONAL_API}/instruments/${market}/${encodeURIComponent(code)}/review`
  }
  return <ResourceState result={result} retry={() => refresh(revision + 1)}>
    {Object.entries(result?.data?.coverage ?? {}).map(([id, data]) => <CoverageLine key={id} data={data} />)}
    <p>{tr('规则阈值仅供排查；点开可核对财期、修订与来源。', 'Rule thresholds flag readings for review; expand to inspect periods, revisions and sources.')}</p>
    <ul className="research-center-list">{result?.data?.flags.map((flag) => <li key={flag.id}>
      <details><summary>{AUDIT[flag.id]?.[locale.startsWith('zh') ? 0 : 1] ?? flag.id} · {flag.status === 'flag' ? tr('异常', 'Flagged') :
        flag.status === 'clear' ? tr('未触发', 'Clear') : tr('数据不足', 'Insufficient data')}</summary>
        <p>{flag.value == null ? '—' : Number(flag.value).toFixed(2)} / {flag.threshold ?? '—'}</p>
        {flag.evidence.map((item, index) => <div key={index}>{metric(item.metric_id)} <NumberCell observation={item} /></div>)}
      </details>
    </li>)}</ul>
    {result?.data?.commentary?.status === 'model' && <aside>
      <h4>{tr('财报审计解读', 'Filing audit commentary')}</h4>
      <p>{result.data.commentary.text}</p>
      <small>{result.data.commentary.citations.map((id) => AUDIT[id]?.[locale.startsWith('zh') ? 0 : 1] ?? id).join(' · ')}</small>
    </aside>}
    {result?.data?.commentary?.status === 'pending' && <p>{tr('模型解读等待已配置的定时审计。', 'Model commentary is pending a scheduled audit.')}</p>}
    <h4>{tr('同业估值及历史分位', 'Peer valuation and historical percentile')}</h4>
    <div className="research-center-controls">{peers?.data?.items.map((peer) => <button className="workspace-tool" key={peer.scope} type="button"
      disabled={extra.length >= 3 && !extra.includes(peer.scope)} aria-pressed={extra.includes(peer.scope)}
      onClick={() => setExtra(extra.includes(peer.scope) ? extra.filter((item) => item !== peer.scope) : [...extra, peer.scope])}>
      {peer.name} · {peer.scope}</button>)}
      {!peers?.data?.items.length && <small>{tr('暂无已核实的申万或 GICS 同业。', 'No verified SW or GICS peer matches.')}</small>}</div>
    <div className="research-center-scroll"><table><thead><tr>
      <th>{tr('指标', 'Metric')}</th>{keys.map((key) => <th scope="col" key={key}>{key}</th>)}
    </tr></thead><tbody>{['pe_ttm', 'pb', 'ps', 'ev_ebitda', 'roe', 'revenue_yoy', 'net_income_yoy'].map((id) => <tr key={id}><th scope="row">{metric(id)}</th>
      {keys.map((key, index) => <td key={key}>
        <NumberCell observation={rows[index]?.valuation[id]?.current ?? rows[index]?.fundamentals[id]} />
        {Object.entries(rows[index]?.valuation[id]?.percentiles ?? {}).map(([years, rank]) => <small key={years} title={rank.first_date}>
          {years}Y: {rank.rank == null ? '—' : `${(100 * Number(rank.rank)).toFixed(1)}%`} ({rank.sample_size})<br />
        </small>)}
      </td>)}</tr>)}</tbody></table></div>
  </ResourceState>
}

function DatasetPanel({ scope, flow }: { scope: string; flow: boolean }) {
  const { tr, reportTime } = useResearchText()
  const [kind, setKind] = useState<typeof DATASETS[number]>(flow ? 'etf_flows' : 'segments')
  const [revision, refresh] = useState(0)
  const choices = flow ? DATASETS.slice(4) : DATASETS.slice(0, 4)
  const labels = {
    segments: tr('主营业务和地域', 'Business segments and geography'), ownership: tr('流通股东与机构持仓', 'Holders and institutional ownership'),
    pledges: tr('股权质押', 'Pledges'), lockups: tr('未来 12 个月解禁', 'Unlocks in the next 12 months'),
    etf_flows: tr('ETF 净申赎', 'ETF subscriptions'), convertibles: tr('可转债', 'Convertible bonds'),
    option_sweeps: tr('期权大单', 'Options sweeps'), dragon_tiger: tr('龙虎榜', 'Dragon Tiger seats'),
  }
  const result = useResource<{ items: RecordRow[]; state: string }>(
    `${INSTITUTIONAL_API}/datasets/${kind}?${new URLSearchParams({ scope })}`, revision)
  return <>
    <select aria-label={tr('数据组', 'Dataset')} value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
      {choices.map((item) => <option value={item} key={item}>{labels[item]}</option>)}</select>
    <ResourceState result={result} retry={() => refresh(revision + 1)}>
      {!result?.data?.items.length && <p>{tr('此标的暂无授权数据。', 'No approved data for this instrument.')}</p>}
      <ul className="research-center-list">{result?.data?.items.map((row) => <li key={`${row.source}:${row.record_id}`}>
        <a href={row.url} target="_blank" rel="noopener noreferrer">{row.name}</a>
        <small>{[row.event_date ?? row.period, row.source, reportTime(row.available_at), row.currency].filter(Boolean).join(' · ')}</small>
        <dl>{Object.entries(row.numbers).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
        {Object.values(row.labels).join(' · ')}
      </li>)}</ul>
    </ResourceState>
  </>
}

function EDB({ mount }: { mount: (indicator: string) => void }) {
  const { tr } = useResearchText()
  const [revision, refresh] = useState(0)
  const [query, setQuery] = useState('')
  const [selection, select] = useState('US.TREASURY.10Y')
  const catalog = useResource<{ items: (MacroSeries['series'] & { indicator_id: string })[] }>(`${INSTITUTIONAL_API}/edb`, revision)
  const reading = useResource<MacroSeries>(`${INSTITUTIONAL_API}/edb/${encodeURIComponent(selection)}`, revision)
  const choices = catalog?.data?.items.filter((item) => `${item.id} ${item.title}`.toLowerCase().includes(query.trim().toLowerCase())) ?? []
  const active = catalog?.data?.items.find((item) => item.id === selection)
  const series = reading?.data?.series
  return <>
    <label>{tr('搜索序列代码或名称', 'Find a series by code or name')}
      <input value={query} onChange={(e) => setQuery(e.target.value)} maxLength={80} /></label>
    <ResourceState result={catalog} retry={() => refresh(revision + 1)}>
      <label>{tr('经济序列', 'Economic series')} <select value={choices.some((item) => item.id === selection) ? selection : ''}
        onChange={(e) => select(e.target.value)}>
        <option value="" disabled>{tr('选择序列', 'Select a series')}</option>
        {choices.map((item) => <option value={item.id} key={item.id}>{item.title} · {item.id}</option>)}
      </select></label>
    </ResourceState>
    <ResourceState result={reading} retry={() => refresh(revision + 1)}>
      <h4>{series?.title}</h4>
      <CoverageLine data={reading?.data?.coverage} />
      <p>{series?.vintage === 'point_in_time' ? tr('包含截至查询时点可用的披露版本。', 'Includes versions available at the query cutoff.') :
        tr('展示最新序列。无法验证公布时点的观测不会出现在历史 K 线上。', 'Latest series. Observations without verified publication dates are excluded from historical overlays.')}</p>
      {active && <button type="button" className="workspace-tool"
        disabled={!reading?.data?.points.some((point) => point.available_at || point.published_date)}
        onClick={() => mount(active.indicator_id)}>{tr('添加到 K 线副图', 'Add to chart pane')}</button>}
      {!!series && !!reading?.data?.points.length && <TrendPlot lines={[{
        label: series.title, unit: series.unit, values: new Map(reading.data.points.map((point) => [point.period_start, Number(point.value)])),
      }]} />}
    </ResourceState>
  </>
}

function Graph({ scope, signedIn, model }: { scope: string; signedIn: boolean; model?: string | null }) {
  const { tr } = useResearchText()
  const [depth, setDepth] = useState('2')
  const [current, setCurrent] = useState('')
  const [revision, refresh] = useState(0)
  const [event, setEvent] = useState('')
  const [assessment, setAssessment] = useState<{ assessment?: Answer; paths: (Edge & { id: string })[] }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])
  const result = useResource<{ edges: Edge[] }>(`${INSTITUTIONAL_API}/graph?${new URLSearchParams({ scope, depth })}`, revision)
  const edges = result?.data?.edges ?? []
  const nodes = [...new Set(edges.flatMap((item) => [item.target_symbol, item.source_symbol]))].filter((item) => item !== scope).slice(0, 16)
  const position = new Map(nodes.map((key, index) => [key, [310 + Math.cos(index * Math.PI * 2 / nodes.length) * 240,
    135 + Math.sin(index * Math.PI * 2 / nodes.length) * 100]]))
  position.set(scope, [310, 135])
  async function assess() {
    const controller = new AbortController()
    running.current = controller
    setError(''); setBusy(true); setAssessment(undefined)
    try {
      const result = await requestJson<NonNullable<typeof assessment>>(`${INSTITUTIONAL_API}/graph/transmission`, {
        method: 'POST', headers: WORKSPACE_HEADERS, signal: controller.signal,
        body: JSON.stringify({ scope, question: event.trim(), model: model || undefined }),
      })
      setAssessment(result)
    } catch (cause) {
      if (!controller.signal.aborted) setError(toErrorMessage(cause))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return <>
    <label>{tr('关系层级', 'Graph depth')} <select value={depth} onChange={(e) => setDepth(e.target.value)}>
      {[1, 2, 3].map((item) => <option key={item}>{item}</option>)}
    </select></label>
    <ResourceState result={result} retry={() => refresh(revision + 1)}>
      {!edges.length ? <p>{tr('暂无可追溯的产业链关系。', 'No documented supply-chain edges.')}</p> :
        <figure className="research-center-plot"><svg viewBox="0 0 620 265" aria-label={tr('产业链关系图', 'Supply chain graph')}>
          {edges.map((edge, index) => {
            const a = position.get(edge.source_symbol), b = position.get(edge.target_symbol)
            return a && b ? <line key={index} x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke="currentColor" opacity=".3" /> : null
          })}
          {[...position].map(([key, [x, y]]) => <g key={key} role="button" tabIndex={0} aria-label={key}
            onClick={() => setCurrent(current === key ? '' : key)} onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setCurrent(current === key ? '' : key) }
            }}>
            <circle cx={x} cy={y} r={key === scope ? 12 : 9} fill={key === current ? '#d98b39' : '#6289e9'} />
            <text x={x} y={y - 14} textAnchor="middle">{key}</text>
          </g>)}
        </svg><figcaption>{tr('选择节点查阅有披露依据的传导路径。', 'Select a node to inspect sourced paths.')}</figcaption></figure>}
      <ul className="research-center-list">{edges.filter((edge) => !current || [edge.source_symbol, edge.target_symbol].includes(current)).map((edge, index) =>
        <li key={index}><strong>{edge.source_symbol} → {edge.target_symbol} · {edge.relation_type}</strong>
          <p>{edge.segment_name} · {edge.evidence_summary}
            {edge.dependency_score != null && ` · ${tr('披露依赖度', 'Disclosed dependency')}: ${(Number(edge.dependency_score) * 100).toFixed(1)}%`}</p>
          <a href={edge.reference_url} target="_blank" rel="noopener noreferrer">{edge.source} · {edge.published_at.slice(0, 10)}</a></li>)}</ul>
    </ResourceState>
    {signedIn && !!edges.length && <form onSubmit={(e) => { e.preventDefault(); void assess() }}>
      <label>{tr('待评估的产业事件', 'Event to assess')} <textarea rows={3} maxLength={1200} value={event} onChange={(e) => setEvent(e.target.value)} /></label>
      <button type="submit" className="workspace-tool" disabled={busy || event.trim().length < 2}>{tr('推演事件传导', 'Assess transmission')}</button>
    </form>}
    {error && <p role="alert">{error}</p>}
    {assessment?.assessment && <aside>
      <p>{assessment.assessment.status} · {assessment.assessment.text}</p>
      <ul className="research-center-list">{assessment.paths.filter((path) => assessment.assessment?.citations.includes(path.id)).map((path) =>
        <li key={path.id}><a href={path.reference_url} target="_blank" rel="noopener noreferrer">
          {path.source_symbol} → {path.target_symbol} · {path.source} · {path.published_at.slice(0, 10)}
        </a><small>{path.evidence_summary}</small></li>)}</ul>
    </aside>}
  </>
}

function Consensus({ base }: { base: string }) {
  const { tr } = useResearchText()
  const [revision, refresh] = useState(0)
  const result = useResource<{ years: { period: string; currency: string; eps_basis?: string; readings: Record<string,
    { median: string; firms: number } | null> }[]; revisions_30d: Record<string, number | null>;
    surprise?: { actual: Observation; estimate: string; result: string; firms: number } }>(`${base}/consensus`, revision)
  return <ResourceState result={result} retry={() => refresh(revision + 1)}>
    {!result?.data?.years.length && <p>{tr('暂无同口径且有多家来源的一致预期。', 'No comparable multi-firm estimates are available.')}</p>}
    <ul className="research-center-list">{result?.data?.years.map((row) => <li key={`${row.period}:${row.currency}:${row.eps_basis}`}>
      <strong>{row.period} · {row.currency} · {row.eps_basis}</strong>
      <dl>{Object.entries(row.readings).map(([key, value]) => <div key={key}><dt>{key}</dt>
        <dd>{value ? `${value.median} (${value.firms})` : '—'}</dd></div>)}</dl></li>)}</ul>
    {result?.data?.revisions_30d && <p>{tr('30 天评级上调／下调', '30-day upgrades / downgrades')}: {
      result.data.revisions_30d.upgrades ?? '—'} / {result.data.revisions_30d.downgrades ?? '—'}</p>}
    {result?.data?.surprise && <p>{result.data.surprise.result} · {tr('披露前预期', 'Pre-release estimate')}: {result.data.surprise.estimate}
      <NumberCell observation={result.data.surprise.actual} /></p>}
  </ResourceState>
}

function Ask({ scope, target, mode, model, signIn, signedIn }: {
  scope: string; target: Target; mode: 'reports' | 'committee'; model?: string | null; signIn: () => void; signedIn: boolean
}) {
  const { tr } = useResearchText()
  const canvas = useCanvasAgentContext()
  const [question, setQuestion] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [result, setResult] = useState<{ reviews: Answer[]; evidence?: { id: string; firm: string; published_at: string; reference_url: string; body: string }[] }>()
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])
  async function submit() {
    const input = canvas?.factInput()
    const base = input?.symbol === target.code && input.market === target.market ? input :
      { symbol: target.code, market: target.market, timeframe: '1D' }
    active.current?.abort()
    const controller = new AbortController()
    active.current = controller
    setPending(true); setError(''); setResult(undefined)
    const data = { question: question.trim(), model: model || undefined }
    try {
      if (mode === 'reports') {
        const value = await requestJson<Answer & { evidence: NonNullable<typeof result>['evidence'] }>(`${INSTITUTIONAL_API}/reports/query`, {
          method: 'POST', headers: WORKSPACE_HEADERS, signal: controller.signal, body: JSON.stringify({ ...data, scope }),
        })
        setResult({ reviews: [value], evidence: value.evidence })
      } else {
        setResult(await requestJson(`${INSTITUTIONAL_API}/committee`, {
          method: 'POST', headers: WORKSPACE_HEADERS, signal: controller.signal, body: JSON.stringify({ ...data, ...base }),
        }))
      }
    } catch (cause) {
      if (!controller.signal.aborted) setError(toErrorMessage(cause))
    } finally {
      if (active.current === controller) setPending(false)
    }
  }
  if (!signedIn) return <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录以使用投研问答', 'Sign in for research Q&A')}</button>
  return <>
    <form onSubmit={(event) => { event.preventDefault(); void submit() }}>
      <label>{tr('问题', 'Question')}<textarea rows={3} maxLength={1200} value={question} onChange={(e) => setQuestion(e.target.value)} /></label>
      <button type="submit" className="workspace-tool" disabled={pending || question.trim().length < 2}>{tr('生成', 'Generate')}</button>
      {pending && <button type="button" className="workspace-tool" onClick={() => active.current?.abort()}>{tr('取消', 'Cancel')}</button>}
    </form>
    {error && <p role="alert">{error}</p>}
    <ul className="research-center-list">{result?.reviews.map((answer, index) => <li key={index}>
      <strong>{answer.role} · {answer.status}</strong><p>{answer.text}</p><small>{answer.citations.join(' · ')}</small>
    </li>)}</ul>
    <ul className="research-center-list">{result?.evidence?.map((item) => <li key={item.id}>
      <a href={item.reference_url} target="_blank" rel="noopener noreferrer">{item.id} · {item.firm} · {item.published_at.slice(0, 10)}</a>
      <p>{item.body}</p>
    </li>)}</ul>
  </>
}

function Formula({ target }: { target: Target }) {
  const { tr, metric } = useResearchText()
  const [formula, setFormula] = useState(`=TSD("${TARGET_KEY(target)}", "PE_TTM,ROE", "2024-01-01", "${new Date().toISOString().slice(0, 10)}")`)
  const [request, setRequest] = useState<{ url: string; fields: string[]; symbols: string[] }>()
  const [error, setError] = useState('')
  const result = useResource<{ rows: { scope: string; date: string; metrics: Record<string, string> }[] }>(request?.url ?? null)
  return <>
    <form onSubmit={(event) => {
      event.preventDefault()
      const match = /^=TSD\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*"(\d{4}-\d\d-\d\d)"\s*,\s*"(\d{4}-\d\d-\d\d)"\s*\)$/i.exec(formula.trim())
      if (!match) { setRequest(undefined); setError(tr('TSD 公式格式错误。', 'Invalid TSD formula.')); return }
      const symbols = match[1].split(',').map((item) => item.includes(':') ? item.trim().toUpperCase() : `US:${item.trim().toUpperCase()}`)
      const fields = match[2].split(',').map((item) => item.trim().toLowerCase())
      const params = new URLSearchParams({ symbols: symbols.join(','), fields: fields.join(','), start: match[3], end: match[4] })
      setError(''); setRequest({ url: `${INSTITUTIONAL_API}/table?${params}`, fields, symbols })
    }}>
      <label>TSD <input className="research-formula" value={formula} onChange={(e) => setFormula(e.target.value)} maxLength={600} /></label>
      <button type="submit" className="workspace-tool">{tr('计算', 'Evaluate')}</button>
    </form>
    {(error || result?.error) && <p role="alert">{error || result?.error}</p>}
    {result?.data && <div className="research-center-scroll"><table><thead><tr>
      <th>{tr('标的', 'Symbol')}</th><th>{tr('日期', 'Date')}</th>{request?.fields.map((key) => <th key={key}>{metric(key)}</th>)}
    </tr></thead><tbody>{result.data.rows.map((row) => <tr key={`${row.scope}:${row.date}`}><td>{row.scope}</td><td>{row.date}</td>
      {request?.fields.map((key) => <td key={key}>{row.metrics[key] ?? '—'}</td>)}</tr>)}</tbody></table></div>}
  </>
}

export default function Institutional({ target, signedIn, signIn, model, mount }: {
  target: Target; signedIn: boolean; signIn: () => void; model?: string | null; mount: (indicator: string) => void
}) {
  const { tr } = useResearchText()
  const [tab, setTab] = useState<typeof SECTIONS[number]>('audit')
  const scope = TARGET_KEY(target)
  const base = `${INSTITUTIONAL_API}/instruments/${target.market}/${encodeURIComponent(target.code)}`
  const labels = { audit: tr('财务排雷与估值', 'Audit and valuation'), ownership: tr('主营与股权', 'Segments and ownership'), edb: 'EDB',
    graph: tr('产业链', 'Supply chain'), consensus: tr('一致预期', 'Consensus'), flows: tr('跨资产资金', 'Cross-asset flows'),
    reports: tr('研报问答', 'Research Q&A'), committee: tr('四角色会诊', 'Research committee'), formula: tr('表格公式', 'Formula table') }
  return <>
    <h3>{scope}</h3>
    <nav className="research-center-controls" aria-label={tr('机构投研模块', 'Institutional modules')}>
      {SECTIONS.map((item) => <button className="workspace-tool" type="button" key={item} aria-pressed={tab === item}
        onClick={() => setTab(item)}>{labels[item]}</button>)}
    </nav>
    {tab === 'audit' && <AuditPanel base={base} target={target} />}
    {tab === 'edb' && <EDB mount={mount} />}
    {tab === 'ownership' && <DatasetPanel key="company" scope={scope} flow={false} />}
    {tab === 'flows' && <DatasetPanel key="flow" scope={scope} flow />}
    {tab === 'graph' && <Graph scope={scope} signedIn={signedIn} model={model} />}
    {tab === 'consensus' && <Consensus base={base} />}
    {(tab === 'reports' || tab === 'committee') && <Ask key={tab} mode={tab} scope={scope} target={target} signedIn={signedIn} signIn={signIn} model={model} />}
    {tab === 'formula' && <Formula target={target} />}
  </>
}
