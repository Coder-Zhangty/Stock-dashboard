import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { ExternalLink, Plus, X } from 'lucide-react'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../services/api'
import type { WatchlistItem } from '../../types'
import { useCanvasAgentContext } from '../dashboard/useCanvasAgent'
import SymbolPicker from '../dashboard/components/SymbolPicker'
import InstrumentIcon from '../dashboard/components/InstrumentIcon'
import type { FactInput } from '../knowledge/contracts'
import { INSTRUMENT, isTarget, RESEARCH_API, TARGET_KEY, useResource, type Capabilities, type Compare, type Coverage, type EventRow,
  type Filing, type FilingCategory, type Industry, type Observation, type Page, type Period, type Summary, type Target } from './contracts'
import { CoverageLine, NumberCell, ResourceState, useResearchText } from './shared'
import { Financials, Overview, Valuations } from './F10Charts'
import { marketToday, observedValue, sessionReturn, type DailyPrice } from './F10NormalizedAdapter'

const GroundedResearchPanel = lazy(() => import('../knowledge/GroundedResearchPanel'))
const DeepResearchPanel = lazy(() => import('./DeepResearchPanel'))
const EventStudyPanel = lazy(() => import('./EventStudyPanel'))
const BacktestPanel = lazy(() => import('./BacktestPanel'))
const F10_TABS = ['overview', 'financials', 'valuation', 'filings', 'peers', 'report', 'deep', 'eventStudy', 'backtest'] as const
const COMPARE = ['pe_ttm', 'pb', 'roe', 'dividend_yield', 'revenue_yoy', 'net_income_yoy', 'revenue', 'net_income_attributable', 'market_cap']

function AnnouncementImpact({ target, filing, open }: { target: Target; filing: Filing; open: OpenEvent }) {
  const { tr, locale } = useResearchText()
  const params = new URLSearchParams({ symbol: target.code, market: target.market, timeframe: '1D', count: '500', adjustment: 'forward' })
  const result = useResource<{ bars: DailyPrice[]; source: string; adjustment: string }>(filing.session_date ? `/api/market/series?${params}` : null)
  const day = filing.session_date
  const adjusted = result?.data?.adjustment === 'forward' ? result.data : undefined
  const today = marketToday(target.market)
  const returns = day && adjusted ? sessionReturn(adjusted.bars.filter((bar) => new Date(bar.timestamp).toISOString().slice(0, 10) < today), day) : undefined
  const outside = day && adjusted?.bars.length && Date.parse(day) < adjusted.bars[0].timestamp
  const number = new Intl.NumberFormat(locale, { signDisplay: 'exceptZero', maximumFractionDigits: 2 })
  return <div className="f10-filing-details">
    <a href={filing.url} target="_blank" rel="noopener noreferrer">{tr('查看公告原文', 'Read original filing')} <ExternalLink size={13} /></a>
    <button type="button" className="workspace-tool" disabled={!day || day > today || !!outside}
      onClick={() => open(target, { event_id: filing.id, kind: 'announcement', title: filing.title, region: target.market, instrument: target,
       source: filing.source, url: filing.url, status: 'released', display_date: filing.published_date,
        occurred_date: filing.published_date, occurred_at: filing.published_at, chart_date: day,
        filing_returns: returns && adjusted ? { ...returns, source: adjusted.source } : undefined })}>{tr('在主 K 线查看', 'Show on main chart')}</button>
    {day && <p>{tr('反应交易日', 'First reaction session')}: {day}
      {!filing.published_at && ` · ${tr('未提供公告时刻，按下一交易日计算', 'Time unavailable; uses the next trading session')}`}</p>}
    {!!outside && <small>{tr('公告超出最近 500 根日线的查看范围。', 'The filing is outside the latest 500 daily bars.')}</small>}
    {day && !result ? <p role="status">{tr('正在读取公告前后行情…', 'Loading prices around the filing…')}</p> : <>
      <dl className="f10-impact">
        {[['before', tr('公告前 5 个交易日', '5 sessions before')], ['after', tr('反应日起 5 个交易日', '5 sessions from reaction day')]].map(([key, label]) => {
          const value = returns?.[key as 'before' | 'after']
          return <div key={key}><dt>{label}</dt><dd>{value === undefined ? '—' : `${number.format(value)}%`}</dd></div>
        })}
      </dl>
      <small>{adjusted ? `${adjusted.source} · ${tr('前复权收盘价；回报仅使用已结束的交易日。', 'Forward-adjusted closes from completed trading dates only.')}` :
        tr('缺少可验证的复权行情。', 'Verified adjusted prices are unavailable.')}</small>
    </>}
  </div>
}

type OpenEvent = (target: Target, event: EventRow) => void

type EarningsPreview = {
  local_timezone: string
  schedule: { event_date: string; source: string; url: string; labels: { status: string } } | null
  expected_eps: { low: string; high: string; median: string; currency: string; period: string; firms: number; sources: string[] } | null
  actual_eps: Observation | null
  alternative_dates: string[]
  surprise: { estimate: string; difference: string; firms: number; result: 'BEAT' | 'MISS' | 'INLINE' } | null
}

function EarningsOutlook({ url, revision }: { url: string; revision: number }) {
  const { tr } = useResearchText()
  const result = useResource<EarningsPreview>(`${url}/earnings-preview`, revision)
  const data = result?.data
  const release = data?.schedule
  const expected = data?.expected_eps
  const surprise = data?.surprise
  return <section className="deep-research-proof">
    <h4>{tr('财报前瞻与预期差', 'Earnings outlook and surprise')}</h4>
    {!result && <p role="status">{tr('正在读取财报日程…', 'Loading earnings schedule…')}</p>}
    {result?.error && <p>{tr('财报日程来源暂不可用。', 'Earnings schedule sources are unavailable.')}</p>}
    {data && <>
      {release ? <p>{release.labels.status === 'estimated' ? tr('预计发布', 'Estimated release') :
        release.labels.status === 'rescheduled' ? tr('已确认改期', 'Confirmed new date') : tr('已确认发布日', 'Confirmed release')} ·{' '}
        <time dateTime={release.event_date}>{release.event_date}</time> ({data.local_timezone}) ·{' '}
        <a href={release.url} target="_blank" rel="noopener noreferrer">{release.source}</a>
        {!!data.alternative_dates.length && <> · {tr('来源日期有分歧', 'Sources disagree on the date')}: {data.alternative_dates.join(', ')}</>}
      </p> : <p>{tr('没有可核对的下次发布日期。', 'No verifiable next release date.')}</p>}
      {expected ? <p>{tr('稀释每股收益预期', 'Diluted EPS estimate')} · {expected.period} · {expected.low} ～ {expected.high} {expected.currency}
        {' · '}{tr('中位数', 'Median')} {expected.median} · {expected.firms} {tr('家机构', 'firms')} · {expected.sources.join(', ')}</p> :
        <p>{tr('同财期同口径的预期样本不足。', 'Too few estimates on the same period and basis.')}</p>}
      {data.actual_eps && <p>{tr('最近首披稀释每股收益', 'Latest first-reported diluted EPS')} ·{' '}
        {data.actual_eps.period_end} · <NumberCell observation={data.actual_eps} /></p>}
      {surprise && <p>{tr('发布前中位数', 'Pre-release median')} {surprise.estimate} ({surprise.firms} {tr('家机构', 'firms')}) ·{' '}
        {surprise.result === 'BEAT' ? tr('高于预期', 'Beat estimate') : surprise.result === 'MISS' ?
          tr('低于预期', 'Missed estimate') : tr('符合预期', 'In line')} · Δ {surprise.difference}</p>}
    </>}
  </section>
}

function Announcements({ url, target, open }: { url: string; target: Target; open: OpenEvent }) {
  const { tr, reportTime } = useResearchText()
  const [category, setCategory] = useState('')
  const [cursor, setCursor] = useState<string>()
  const [expanded, setExpanded] = useState('')
  const [retry, setRetry] = useState(0)
  const params = new URLSearchParams()
  if (category) params.set('category', category)
  if (cursor) params.set('cursor', cursor)
  const result = useResource<Page<Filing> & { coverage: Coverage }>(`${url}/filings?${params}`, retry)
  const categories: Record<FilingCategory, string> = {
    periodic: tr('财报', 'Periodic report'), earnings: tr('业绩预告／发布', 'Earnings release or forecast'),
    payout: tr('分红回购', 'Dividends & buybacks'), ownership: tr('股权变动', 'Ownership changes'), other: tr('其他', 'Other'),
  }
  return <>
    <label>{tr('公告分类', 'Filing type')} <select aria-label={tr('公告分类', 'Filing type')} value={category} onChange={(e) => {
      setCategory(e.target.value); setCursor(undefined); setExpanded('')
    }}>
      <option value="">{tr('全部', 'All')}</option>
      {Object.entries(categories).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select></label>
    <ResourceState result={result} retry={() => { setCursor(undefined); setRetry(retry + 1) }}>
      <CoverageLine data={result?.data?.coverage} />
      {!result?.data?.items.length && <p>{tr('暂无符合条件的公告。', 'No matching filings.')}</p>}
      <ol className="f10-timeline">{result?.data?.items.map((filing) => <li key={filing.id} data-category={filing.category}>
        <button type="button" className="f10-filing-toggle" aria-expanded={expanded === filing.id}
          onClick={() => setExpanded(expanded === filing.id ? '' : filing.id)}>
          <span><time dateTime={filing.published_date}>{filing.published_date}</time> · {categories[filing.category] ?? categories.other}</span>
          <strong>{filing.summary || filing.title}</strong>
          <small>{[filing.source, filing.published_at && reportTime(filing.published_at), filing.amended && tr('修订', 'Amended')].filter(Boolean).join(' · ')}</small>
        </button>
        {expanded === filing.id && <AnnouncementImpact target={target} filing={filing} open={open} />}
      </li>)}</ol>
      <div className="research-center-controls">
        {cursor && <button type="button" className="workspace-tool" onClick={() => { setCursor(undefined); setExpanded('') }}>{tr('首页', 'First page')}</button>}
        {result?.data?.cursor && <button type="button" className="workspace-tool" onClick={() => {
          setCursor(result.data?.cursor ?? undefined); setExpanded('')
        }}>{tr('下一页', 'Next page')}</button>}
      </div>
    </ResourceState>
  </>
}

function PeerBars({ data, selected }: { data: Compare; selected: string }) {
  const { tr, locale, metric } = useResearchText()
  const format = new Intl.NumberFormat(locale, { maximumFractionDigits: 2, notation: 'compact' })
  const groups = new Map<string, { name: string; size?: Observation; value?: number; unit: string; base: boolean; code: string; source?: string }[]>()
  const reference = data.industry_medians?.[selected]
  for (const [index, row] of data.rows.entries()) {
    const reading = row.metrics[selected]
    const unit = reading?.unit === 'percent' ? '%' : reading?.unit === 'multiple' ? '×' :
      reading?.currency ?? (['pe_ttm','pb'].includes(selected) ? '×' : ['roe','dividend_yield','revenue_yoy','net_income_yoy'].includes(selected) ?
        '%' : row.instrument.currency)
    const currency = reading?.currency ?? row.instrument.currency
    const indexRows = groups.get(currency) ?? []
    indexRows.push({ name: row.instrument.name, code: TARGET_KEY(row.instrument), base: index === 0, value: observedValue(reading),
      unit, size: row.metrics.market_cap, source: reading?.source })
    groups.set(currency, indexRows)
  }
  return <div className="f10-peer-groups">{[...groups].map(([currency, rows]) => {
    const unit = rows[0].unit
    const benchmark = rows.some((row) => row.base) && reference ? Number(reference.value) : undefined
    const values = rows.flatMap((row) => row.value === undefined ? [] : [row.value])
    const bounds = benchmark != null ? [...values, benchmark] : values
    const lo = Math.min(0, ...bounds), hi = Math.max(0, ...bounds)
    const percent = (value: number) => (value - lo) * 100 / (hi - lo || 1)
    return <section className="f10-panel" key={currency} aria-label={`${metric(selected)} · ${currency}`}>
      <h4>{metric(selected)} · {currency}{currency !== unit && ` (${unit})`}</h4>
      <small>{benchmark === undefined ? tr('行业中位数：可比样本不足', 'Industry median: insufficient comparable peers') :
        `${tr('行业中位数', 'Industry median')} ${format.format(benchmark)} ${unit} · ${reference!.count} ${tr('家已覆盖同业', 'covered peers')}`}</small>
      <ul className="f10-peer-bars">{rows.map(({ code, name, size, value, source, base }) => <li key={code}>
        <div><strong>{name}</strong><small>{code} · {tr('市值', 'Market cap')} {observedValue(size) == null ? '—' :
          `${format.format(observedValue(size)!)} ${size?.currency ?? ''}`}</small></div>
        <div className="f10-peer-track" data-base={base} aria-hidden="true">
          {value != null && <i style={{ left: `${percent(Math.min(0, value))}%`, width: `${Math.abs(percent(value)-percent(0))}%` }} />}
          {benchmark !== undefined && <b style={{ left: `${percent(benchmark)}%` }} />}
        </div>
        <span title={source}>{value == null ? '—' : `${format.format(value)} ${unit}`}</span>
      </li>)}</ul>
    </section>
  })}</div>
}

function Peers({ symbol, watchlist, industry }: { symbol: Target; watchlist: WatchlistItem[]; industry?: string }) {
  const { metric, tr } = useResearchText()
  const [peers, setPeers] = useState<Target[]>([])
  const [period, setPeriod] = useState<Period>('quarter')
  const [picker, setPicker] = useState(false)
  const [retry, setRetry] = useState(0)
  const [selected, select] = useState('pe_ttm')
  const [state, setState] = useState<{ key: string; data?: Compare; error?: string }>()
  const suggestions = useResource<{ items: Industry['symbols'] }>(industry ?
    `${RESEARCH_API}/industries/${encodeURIComponent(industry)}/constituents?limit=20` : null)?.data?.items ?? []
  const possible = peers.length > 0
  const body = JSON.stringify({ instruments: [symbol, ...peers].map(({ market, code }) => ({ market, code })), period, metric_ids: COMPARE })
  const key = `${body}:${retry}`
  useEffect(() => {
    if (!possible) return
    const controller = new AbortController()
    void requestJson<Compare>(`${RESEARCH_API}/compare`, { method: 'POST', headers: WORKSPACE_HEADERS, body, signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setState({ key, data }) })
      .catch((error: unknown) => { if (!controller.signal.aborted) setState({ key, error: toErrorMessage(error) }) })
    return () => controller.abort()
  }, [body, possible, key])
  const data = state?.key === key ? state.data : undefined
  const isSelected = (item: Target) => [symbol, ...peers].some((peer) => TARGET_KEY(peer) === TARGET_KEY(item))
  return <>
    <div className="research-center-controls">
      <button type="button" className="workspace-tool" disabled={peers.length >= 3} onClick={() => setPicker(true)}>
        <Plus size={15} />{tr('添加同行', 'Add peer')}</button>
      <label>{tr('指标', 'Metric')} <select aria-label={tr('指标', 'Metric')} value={selected} onChange={(e) => select(e.target.value)}>
        {COMPARE.map((id) => <option value={id} key={id}>{metric(id)}</option>)}
      </select></label>
      <label>{tr('财期', 'Period')} <select aria-label={tr('财期', 'Period')} value={period} onChange={(e) => setPeriod(e.target.value as Period)}>
        <option value="quarter">{tr('单季', 'Quarter')}</option><option value="semiannual">{tr('半年', 'Half-year')}</option>
        <option value="annual">{tr('年度', 'Annual')}</option></select></label>
      {peers.map((item) => <span key={TARGET_KEY(item)} className="research-center-tag">{TARGET_KEY(item)}
        <button type="button" className="workspace-tool" aria-label={`${tr('移除', 'Remove')} ${item.code}`}
          onClick={() => setPeers(peers.filter((peer) => peer !== item))}><X size={13} /></button></span>)}
    </div>
    {suggestions.some((item) => !isSelected(item)) && <div className="research-center-controls">
      {suggestions.filter((item) => !isSelected(item)).slice(0, 5).map((item) => <button key={TARGET_KEY(item)} type="button" disabled={peers.length >= 3}
        className="workspace-tool" onClick={() => setPeers([...peers, item])}>{item.name} · {item.code}</button>)}
    </div>}
    {picker && <SymbolPicker symbol={symbol} watchlist={watchlist} onClose={() => setPicker(false)} onSelect={(item) => {
      if (isTarget(item) && !isSelected(item)) setPeers([...peers, item])
    }} />}
    {possible ? <ResourceState result={state?.key === key ? state : undefined} retry={() => setRetry(retry + 1)}>
      {data && <>
        <p className="research-center-muted">{tr('不同币种的金额分别展示。', 'Monetary readings are grouped by currency.')}
          {!data.comparable[selected] && ` ${tr('部分财期、来源或估值口径未确认可比。', 'Some periods, sources or valuation methods may not be comparable.')}`}</p>
        <PeerBars data={data} selected={selected} />
        <details className="f10-panel"><summary>{tr('查看对比明细', 'View comparison details')}</summary>
          <div className="research-center-scroll"><table><thead><tr><th scope="col">{tr('指标', 'Metric')}</th>
            {data.rows.map((row) => <th key={TARGET_KEY(row.instrument)}>{row.instrument.name}</th>)}</tr></thead>
          <tbody>{COMPARE.map((id) => <tr key={id}><th scope="row">{metric(id)}</th>
            {data.rows.map((row) => <td key={TARGET_KEY(row.instrument)}><NumberCell observation={row.metrics[id]} /></td>)}</tr>)}</tbody></table></div>
          {data.rows.flatMap((row) => Object.entries(row.coverage).map(([id, coverage]) => <CoverageLine key={`${TARGET_KEY(row.instrument)}:${id}`} data={coverage} />))}
        </details>
      </>}
    </ResourceState> : <p>{tr('添加一至三只同行股票以绘制横向对比。', 'Add up to three peers for a horizontal comparison.')}</p>}
  </>
}

export default function F10({ symbol, capabilities, watchlist, signedIn, signIn, model, open, archivedRun }: {
  symbol: Target; capabilities: Capabilities; watchlist: WatchlistItem[]; signedIn: boolean; signIn: () => void; model?: string | null; open: OpenEvent
  archivedRun?: { id: string; tab: 'deep' | 'eventStudy' | 'backtest' }
}) {
  const { tr } = useResearchText()
  const canvas = useCanvasAgentContext()
  const [tab, setTab] = useState<typeof F10_TABS[number]>(archivedRun?.tab ?? 'overview')
  const [focusMetric, setFocusMetric] = useState<string>()
  const [revision, setRevision] = useState(0)
  const jumpToChart = useRef(false)
  const content = useRef<HTMLDivElement>(null)
  const names = {
    overview: tr('概览', 'Overview'), financials: tr('财务', 'Financials'), valuation: tr('估值', 'Valuation'),
    filings: tr('公告', 'Filings'), peers: tr('同业对比', 'Peer comparison'), report: tr('数据锚定研报', 'Grounded report'),
    deep: tr('深度研究', 'Deep research'),
    eventStudy: tr('事件回看', 'Event study'),
    backtest: tr('策略回测', 'Backtest'),
  }
  const url = INSTRUMENT(symbol)
  const outcome = useResource<Summary>(capabilities.features.f10 ? `${url}/summary` : null, revision)
  const summary = outcome?.data
  const refresh = () => setRevision(revision + 1)
  const canStart = (entry: typeof F10_TABS[number]) => {
    if (entry === 'report') return capabilities.features.f10 && capabilities.report_markets.includes(symbol.market)
    if (entry === 'deep') return capabilities.workflow?.enabled && capabilities.workflow.markets.includes(symbol.market)
    if (entry === 'eventStudy') return capabilities.workflow?.event_study_markets?.includes(symbol.market)
    if (entry === 'backtest') return capabilities.workflow?.backtest_markets?.includes(symbol.market)
    return capabilities.features.f10
  }
  const tabs = F10_TABS.filter((entry) => entry === archivedRun?.tab || canStart(entry))
  const input = (): FactInput | null => {
    if (!summary?.snapshot_id) return null
    const active = canvas?.factInput()
    return { ...(active?.market === symbol.market && active.symbol === symbol.code ? active : {
      market: symbol.market, symbol: symbol.code, timeframe: '1D' as const, indicators: [],
    }), research_snapshot_id: summary.snapshot_id }
  }
  useEffect(() => {
    if (!jumpToChart.current || !content.current) return
    const region = content.current
    const observer = new MutationObserver(scroll)
    function scroll() {
      const destination = region.querySelector<HTMLElement>('#f10-deep-chart')
      if (!destination) return
      const reduced = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches
      destination.focus({ preventScroll: true })
      destination.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth', block: 'nearest' })
      jumpToChart.current = false
      observer.disconnect()
    }
    observer.observe(region, { childList: true, subtree: true })
    scroll()
    return () => observer.disconnect()
  }, [tab])
  const chartProps = { url, target: symbol, snapshot: summary?.snapshot_id, reload: refresh }
  return <>
    <header className="research-center-company"><InstrumentIcon symbol={symbol} size={32} />
      <div><h3>{summary?.instrument.name ?? symbol.code}</h3>
        <small>{[TARGET_KEY(symbol), summary?.instrument.currency, summary?.instrument.industry, summary?.instrument.industry_system].filter(Boolean).join(' · ')}</small></div>
      <button type="button" className="workspace-tool" onClick={refresh}>{tr('刷新数据', 'Refresh data')}</button>
    </header>
    <nav className="research-center-controls f10-tabs" aria-label={tr('F10 分组', 'F10 sections')}>
      {tabs.map((entry) => <button key={entry} type="button" className="workspace-tool" aria-pressed={tab === entry}
        onClick={() => { jumpToChart.current = false; setFocusMetric(undefined); setTab(entry) }}>{names[entry]}</button>)}
    </nav>
    <div ref={content} className="f10-content">
      {tab === 'overview' && <>
        {capabilities.earnings_preview && <EarningsOutlook url={url} revision={revision} />}
        <ResourceState result={outcome} retry={refresh}>
          {summary && <Overview summary={summary} target={symbol} url={url} reload={refresh} institutional={capabilities.features.institutional}
            jump={(next, id) => { jumpToChart.current = true; setFocusMetric(id); setTab(next) }} />}
        </ResourceState>
      </>}
      {tab === 'financials' && <Financials {...chartProps} roePeriods={focusMetric === 'roe' ? summary?.overview?.periods : undefined} />}
      {tab === 'valuation' && <Valuations {...chartProps} latest={summary?.valuation ?? []}
        peReason={summary?.overview?.pe_reason} initial={focusMetric} />}
      {tab === 'filings' && <Announcements url={url} target={symbol} open={open} />}
      {tab === 'peers' && <Peers symbol={symbol} watchlist={watchlist} industry={summary?.instrument.industry_id} />}
      {tab === 'report' && (signedIn ? <ResourceState result={outcome} retry={refresh}><Suspense fallback={null}>
        <GroundedResearchPanel current={input} model={model} /></Suspense></ResourceState> :
        <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录以生成研报', 'Sign in to generate a report')}</button>)}
      {tab === 'deep' && tabs.includes('deep') && (signedIn ? <Suspense fallback={<p role="status">{tr('正在加载研究记录…', 'Loading research…')}</p>}>
        <DeepResearchPanel symbol={symbol} modelAvailable={capabilities.workflow?.model_analysis} debateAvailable={capabilities.workflow?.debate}
          exportAvailable={capabilities.workflow?.share_cards} initialRun={archivedRun?.tab === tab ? archivedRun.id : undefined}
          readOnly={!canStart(tab)} />
      </Suspense> : <button type="button" className="workspace-tool" onClick={signIn}>
        {tr('登录以开始深度研究', 'Sign in to run deep research')}</button>)}
      {tab === 'eventStudy' && tabs.includes('eventStudy') && (signedIn ? <Suspense fallback={null}>
        <EventStudyPanel symbol={symbol} open={open} unlockAvailable={capabilities.workflow?.unlock_study}
          initialRun={archivedRun?.tab === tab ? archivedRun.id : undefined} readOnly={!canStart(tab)} />
      </Suspense> : <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录以回看事件', 'Sign in to study events')}</button>)}
      {tab === 'backtest' && tabs.includes('backtest') && (signedIn ? <Suspense fallback={null}>
        <BacktestPanel symbol={symbol} initialRun={archivedRun?.tab === tab ? archivedRun.id : undefined} readOnly={!canStart(tab)}
          allowDraft={capabilities.workflow?.backtest_model} />
      </Suspense> : <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录以运行回测', 'Sign in to backtest')}</button>)}
    </div>
  </>
}
