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
const F10_TABS = ['overview', 'financials', 'valuation', 'filings', 'peers', 'report'] as const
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

export default function F10({ symbol, capabilities, watchlist, signedIn, signIn, model, open }: {
  symbol: Target; capabilities: Capabilities; watchlist: WatchlistItem[]; signedIn: boolean; signIn: () => void; model?: string | null; open: OpenEvent
}) {
  const { tr } = useResearchText()
  const canvas = useCanvasAgentContext()
  const [tab, setTab] = useState<typeof F10_TABS[number]>('overview')
  const [focusMetric, setFocusMetric] = useState<string>()
  const [revision, setRevision] = useState(0)
  const jumpToChart = useRef(false)
  const content = useRef<HTMLDivElement>(null)
  const names = {
    overview: tr('概览', 'Overview'), financials: tr('财务', 'Financials'), valuation: tr('估值', 'Valuation'),
    filings: tr('公告', 'Filings'), peers: tr('同业对比', 'Peer comparison'), report: tr('数据锚定研报', 'Grounded report'),
  }
  const url = INSTRUMENT(symbol)
  const outcome = useResource<Summary>(`${url}/summary`, revision)
  const summary = outcome?.data
  const refresh = () => setRevision(revision + 1)
  const tabs = F10_TABS.filter((entry) => entry !== 'report' || capabilities.report_markets.includes(symbol.market))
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
      {tab === 'overview' && <ResourceState result={outcome} retry={refresh}>
        {summary && <Overview summary={summary} target={symbol} url={url} reload={refresh} institutional={capabilities.features.institutional}
          jump={(next, id) => { jumpToChart.current = true; setFocusMetric(id); setTab(next) }} />}
      </ResourceState>}
      {tab === 'financials' && <Financials {...chartProps} roePeriods={focusMetric === 'roe' ? summary?.overview?.periods : undefined} />}
      {tab === 'valuation' && <Valuations {...chartProps} latest={summary?.valuation ?? []}
        peReason={summary?.overview?.pe_reason} initial={focusMetric} />}
      {tab === 'filings' && <Announcements url={url} target={symbol} open={open} />}
      {tab === 'peers' && <Peers symbol={symbol} watchlist={watchlist} industry={summary?.instrument.industry_id} />}
      {tab === 'report' && (signedIn ? <ResourceState result={outcome} retry={refresh}><Suspense fallback={null}>
        <GroundedResearchPanel current={input} model={model} /></Suspense></ResourceState> :
        <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录以生成研报', 'Sign in to generate a report')}</button>)}
    </div>
  </>
}
