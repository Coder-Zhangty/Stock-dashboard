import { lazy, Suspense, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { RESEARCH_API, usePrivateResource, useResource, type Coverage, type EventRow, type Market, type Page, type Target } from './contracts'
import { CoverageLine, ResourceState, useResearchText } from './shared'

const ZONES = ['Asia/Shanghai', 'Asia/Hong_Kong', 'America/New_York', 'UTC']
const KINDS = ['earnings', 'dividend', 'macro', 'ipo']
const MARKETS: Market[] = ['CN', 'HK', 'US']
const CriteriaPanel = lazy(() => import('./CriteriaPanel'))

export default function Calendar({ signedIn, open, criteriaAvailable, pushAvailable, portfolioAvailable, target, initialCriterion }: {
  signedIn: boolean; criteriaAvailable?: boolean; pushAvailable?: boolean; portfolioAvailable?: boolean
  target?: Target; initialCriterion?: string; open: (target: Target, event?: EventRow) => void
}) {
  const { tr, locale } = useResearchText()
  const [zone, setZone] = useState(ZONES[0])
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [region, setRegion] = useState('')
  const [kind, setKind] = useState('')
  const [status, setStatus] = useState('')
  const [watchlist, setWatchlist] = useState(false)
  const [portfolio, setPortfolio] = useState('')
  const [week, setWeek] = useState(true)
  const [cursor, setCursor] = useState<string>()
  const [retry, setRetry] = useState(0)
  const portfolios = usePrivateResource<{ items: { portfolio_id: string; name: string }[] }>(
    signedIn && portfolioAvailable ? '/api/v1/portfolios' : null, retry)
  const params = new URLSearchParams({ timezone: zone, watchlist_only: String(signedIn && watchlist) })
  if (from) params.set('from', from)
  if (to) params.set('to', to)
  if (region) params.set('regions', region)
  if (kind) params.set('kinds', kind)
  if (status) params.set('status', status)
  if (cursor) params.set('cursor', cursor)
  if (portfolio && signedIn && portfolioAvailable) params.set('portfolio_id', portfolio)
  const result = useResource<Page<EventRow> & { coverage: Coverage[] }>(
    `${RESEARCH_API}/events?${params}`, retry, signedIn && (watchlist || params.has('portfolio_id')))
  const items = result?.data?.items ?? []
  const labels: Record<string, string> = {
    earnings: tr('业绩', 'Earnings'), dividend: tr('除息', 'Ex-dividend'), macro: tr('宏观', 'Macro'), ipo: 'IPO',
    tentative: tr('暂定', 'Tentative'), confirmed: tr('已安排', 'Scheduled'), rescheduled: tr('已改期', 'Rescheduled'),
    cancelled: tr('已取消', 'Cancelled'), released: tr('已发布', 'Released'),
  }
  function select(value: string, change: (value: string) => void) { setCursor(undefined); change(value) }
  function eventCard(row: EventRow) {
    const time = row.display_time ? new Intl.DateTimeFormat(locale, { timeZone: zone, hour: '2-digit', minute: '2-digit' })
      .format(new Date(row.display_time)) : tr('日期级', 'Date only')
    return <li key={row.event_id}>
      <strong>{row.title}</strong>
      <small>{[row.display_date, time, row.region, labels[row.kind], labels[row.status], row.report_period, row.source].filter(Boolean).join(' · ')}</small>
      {([['actual', tr('实际', 'Actual')], ['estimate', tr('预期', 'Estimate')], ['previous', tr('前值', 'Previous')]] as const)
        .map(([key, label]) => row[key] != null && <span key={key}>{label}: {row[key]} {row.unit} </span>)}
      <div className="research-center-controls">
        {row.instrument && <button type="button" className="workspace-tool" onClick={() => open(row.instrument!, row)}>
          {row.status === 'released' ? tr('查看图表事件', 'View chart event') : tr('打开图表', 'Open chart')}</button>}
        {row.url && <a href={row.url} target="_blank" rel="noopener noreferrer">
          {tr('查看来源', 'Source')} <ExternalLink size={13} aria-hidden="true" /></a>}
      </div>
    </li>
  }
  return <>
    <div className="research-center-controls">
      <label>{tr('开始', 'From')} <input type="date" value={from} onChange={(e) => select(e.target.value, setFrom)} /></label>
      <label>{tr('结束', 'To')} <input type="date" value={to} onChange={(e) => select(e.target.value, setTo)} /></label>
      <label>{tr('时区', 'Time zone')} <select aria-label={tr('时区', 'Time zone')} value={zone} onChange={(e) => select(e.target.value, setZone)}>
        {ZONES.map((value) => <option key={value}>{value}</option>)}</select></label>
      <label>{tr('市场', 'Market')} <select value={region} onChange={(e) => select(e.target.value, setRegion)}>
        <option value="">{tr('全部', 'All')}</option>{MARKETS.map((value) => <option key={value}>{value}</option>)}</select></label>
      <label>{tr('事件类型', 'Type')} <select value={kind} onChange={(e) => select(e.target.value, setKind)}>
        <option value="">{tr('全部', 'All')}</option>{KINDS.map((value) => <option key={value} value={value}>{labels[value]}</option>)}</select></label>
      <label>{tr('状态', 'Status')} <select value={status} onChange={(e) => select(e.target.value, setStatus)}>
        <option value="">{tr('全部', 'All')}</option>{Object.keys(labels).filter((value) => !KINDS.includes(value)).map((value) =>
          <option key={value} value={value}>{labels[value]}</option>)}</select></label>
      <label><input type="checkbox" checked={signedIn && watchlist} disabled={!signedIn}
        onChange={(e) => { setWatchlist(e.target.checked); setPortfolio(''); setCursor(undefined) }} /> {tr('仅自选', 'Watchlist only')}</label>
      {signedIn && portfolioAvailable && <label>{tr('仅组合持仓', 'Portfolio holdings only')} <select value={portfolio} onChange={(event) => {
        select(event.currentTarget.value, setPortfolio); setWatchlist(false)
      }}><option value="">—</option>{portfolios?.data?.items.map((row) =>
        <option value={row.portfolio_id} key={row.portfolio_id}>{row.name}</option>)}</select></label>}
      <button type="button" className="workspace-tool" aria-pressed={week} onClick={() => setWeek(!week)}>
        {week ? tr('分日视图', 'Grouped by day') : tr('列表视图', 'List view')}</button>
    </div>
    <ResourceState result={result} retry={() => { setCursor(undefined); setRetry(retry + 1) }}>
      {result?.data?.coverage.map((entry) => <CoverageLine key={entry.source} data={entry} />)}
      {!items.length && <p>{tr('当前筛选没有已收录事件。', 'No covered events match these filters.')}</p>}
      {week ? [...new Set(items.map((item) => item.display_date))].map((day) => <section key={day}>
        <h3>{day}</h3><ul className="research-center-list">{items.filter((item) => item.display_date === day).map(eventCard)}</ul>
      </section>) : <ul className="research-center-list">{items.map(eventCard)}</ul>}
      {cursor && <button type="button" className="workspace-tool" onClick={() => setCursor(undefined)}>{tr('首页', 'First page')}</button>}
      {result?.data?.cursor && <button type="button" className="workspace-tool" onClick={() => setCursor(result.data?.cursor ?? undefined)}>
        {tr('下一页', 'Next page')}</button>}
    </ResourceState>
    {signedIn && criteriaAvailable && <Suspense fallback={null}>
      <CriteriaPanel target={target} pushAvailable={pushAvailable} initialCriterion={initialCriterion} />
    </Suspense>}
  </>
}
