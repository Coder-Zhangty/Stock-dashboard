import { useEffect, useRef, useState } from 'react'
import { fetchWithSession, getApiBaseUrl, requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, TARGET_KEY, usePrivateResource, useResource, type Industry, type Observation, type Page, type Target } from './contracts'
import { NumberCell, useResearchText } from './shared'

const POOLS = ['cn_all', 'hk_listed', 'sp500', 'nasdaq100', 'custom', 'watchlist', 'holdings'] as const
const FIELDS = ['pe_ttm', 'pb', 'dividend_yield', 'roe', 'revenue_yoy', 'net_income_yoy'] as const
const OPERATORS = ['gte', 'gt', 'lte', 'lt'] as const
type Filter = { key: number; metric_id: typeof FIELDS[number]; operator: typeof OPERATORS[number]; value: string }
type CheckState = 'pass' | 'fail' | 'unknown'
type Check = { id: string; metric_id: string; state: CheckState; value: string | number | boolean | null; operator?: string;
  threshold?: string | number | boolean | string[]; source?: string; available_at?: string; reason?: string }
type Row = Target & { name: string; industry?: string; metrics: Record<string, Observation>; currency: string; confirmed_at?: number;
  values: (number | boolean)[]; result?: CheckState; checks?: Check[] }
type Scan = Page<Row> & { status?: string; snapshot_id: string; universe_total: number; unavailable: number; excluded_by_filter: number; matched: number; as_of: string;
  missing_metrics: Record<string, number>; pools: { id: string; count: number; source: string }[]; processed?: number; candidates?: number; explain?: boolean }

async function submit(body: object, signal: AbortSignal, update: (result: Scan) => void) {
  const response = await fetchWithSession(getApiBaseUrl(), `${RESEARCH_API}/screen`, {
    method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify(body), signal,
  })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  if (!response.headers.get('content-type')?.includes('ndjson')) { update(await response.json()); return }
  if (!response.body) throw new Error('No scan stream')
  const stream = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let tail = ''
  let done = false
  try {
    while (true) {
      const next = await stream.read()
      if (next.done) break
      const segments = (tail + next.value).split('\n')
      tail = segments.pop() ?? ''
      for (const line of segments) {
        if (!line) continue
        const result = JSON.parse(line) as Scan
        if (result.status === 'error') throw new Error('Scan could not be completed')
        update(result)
        done = result.status === 'done'
      }
    }
    if (!done) throw new Error('Scan stream closed before completion')
  } finally {
    await stream.cancel().catch(() => {})
    stream.releaseLock()
  }
}

export default function Screener({ target, signedIn, industry, explainAvailable, portfolioAvailable, open, add }: {
  target?: Target; signedIn: boolean; industry?: string; explainAvailable?: boolean; portfolioAvailable?: boolean
  open: (target: Target, research?: boolean) => void; add: (target: Target, name: string) => Promise<void>
}) {
  const { tr, metric, reportTime } = useResearchText()
  const [pools, setPools] = useState<typeof POOLS[number][]>(['custom'])
  const [symbols, setSymbols] = useState(target ? TARGET_KEY(target) : '')
  const [sector, setSector] = useState(industry ?? '')
  const [filters, setFilters] = useState<Filter[]>([])
  const [sort, setSort] = useState('symbol')
  const [descending, setDescending] = useState(false)
  const [explain, setExplain] = useState(false)
  const [portfolio, setPortfolio] = useState('')
  const [rsi, setRsi] = useState('')
  const [macd, setMacd] = useState(false)
  const [timeframe, setTimeframe] = useState('1D')
  const [result, setResult] = useState<Scan>()
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [selected, setSelected] = useState<Row[]>([])
  const [adding, setAdding] = useState(false)
  const [notice, setNotice] = useState('')
  const controller = useRef<AbortController | null>(null)
  const nextFilter = useRef(0)
  const industryList = useResource<{ items: Industry[] }>(`${RESEARCH_API}/industries`)?.data?.items ?? []
  const canSelectOwnerPools = signedIn && !!explainAvailable && explain
  const portfolios = usePrivateResource<{ items: { portfolio_id: string; name: string }[] }>(
    canSelectOwnerPools && portfolioAvailable && pools.includes('holdings') ? '/api/v1/portfolios' : null)
  useEffect(() => () => controller.current?.abort(), [])
  const names = { cn_all: tr('A 股目录', 'Mainland listed'), hk_listed: tr('港股目录', 'Hong Kong listed'),
    sp500: 'S&P 500', nasdaq100: 'NASDAQ 100', custom: tr('自定义', 'Custom'), watchlist: tr('自选', 'Watchlist'),
    holdings: tr('组合持仓', 'Portfolio holdings') }
  const states = { pass: tr('满足', 'Pass'), fail: tr('不满足', 'Fail'), unknown: tr('缺数据', 'Unknown') }
  const operators: Record<string, string> = { gt: '>', gte: '≥', lt: '<', lte: '≤' }

  function start() {
    controller.current?.abort()
    const active = new AbortController()
    controller.current = active
    setPending(true); setResult(undefined); setError(''); setSelected([]); setNotice('')
    const targets = pools.includes('custom') ? symbols.split(/[\s,，]+/).filter(Boolean).map((item) => {
      const [market, code] = item.toUpperCase().split(':')
      return { market, code }
    }) : []
    const request = { universes: pools, symbols: targets, timeframe, sort, descending,
      ...(explain && explainAvailable ? { explain: true } : {}),
      ...(pools.includes('holdings') ? { portfolio_id: portfolio } : {}),
      industry_ids: sector ? [sector] : [], fundamental_filters: filters.map(({ key: _key, ...filter }) => filter),
      technical_factors: [
        ...(rsi !== '' ? [{ indicator_id: 'rsi', plot_id: 'rsi', operator: 'gte', threshold: Number(rsi), params: {} }] : []),
        ...(macd ? [{ indicator_id: 'macd', plot_id: 'histogram', operator: 'gt', threshold: 0, params: {} }] : []),
      ] }
    void submit(request, active.signal, (data) => { if (!active.signal.aborted) setResult(data) })
      .catch((cause: unknown) => { if (!active.signal.aborted) setError(toErrorMessage(cause)) })
      .finally(() => { if (controller.current === active) setPending(false) })
  }
  async function page(cursor: string) {
    if (!result?.snapshot_id) return
    const active = new AbortController()
    controller.current?.abort(); controller.current = active
    setPending(true)
    try {
      const data = await requestJson<Scan>(`${RESEARCH_API}/screen/${result.snapshot_id}?${new URLSearchParams({ cursor })}`,
        { signal: active.signal, cache: 'no-store' })
      if (!active.signal.aborted) setResult(data)
    } catch (cause) {
      if (!active.signal.aborted) setError(toErrorMessage(cause))
    } finally {
      if (controller.current === active) setPending(false)
    }
  }
  async function addSelected() {
    setAdding(true); setNotice('')
    const failed: Row[] = []
    for (const row of selected) {
      try { await add(row, row.name) } catch { failed.push(row) }
    }
    setNotice(tr(`已加入 ${selected.length - failed.length} 只；失败 ${failed.length} 只。`, `${selected.length - failed.length} added; ${failed.length} failed.`))
    setSelected(failed)
    setAdding(false)
  }
  const patch = (key: number, input: Partial<Filter>) => setFilters(filters.map((row) => row.key === key ? { ...row, ...input } : row))
  return <>
    <form onSubmit={(event) => { event.preventDefault(); start() }}>
      <div className="research-center-controls">
        {POOLS.filter((pool) => pool === 'watchlist' ? canSelectOwnerPools : pool === 'holdings' ? canSelectOwnerPools && portfolioAvailable : true)
          .map((pool) => <label key={pool}><input type="checkbox" checked={pools.includes(pool)} onChange={(event) => {
          setPools(event.target.checked ? [...pools, pool] : pools.filter((item) => item !== pool))
        }} /> {names[pool]}</label>)}
      </div>
      <div className="research-center-controls">
        {pools.includes('custom') && <label>{tr('代码', 'Symbols')} <input placeholder="US:AAPL, HK:00700" required value={symbols} onChange={(e) => setSymbols(e.target.value)} /></label>}
        {pools.includes('holdings') && <label>{tr('选择组合', 'Choose portfolio')} <select value={portfolio} required
          onChange={(event) => setPortfolio(event.currentTarget.value)}><option value="">—</option>{portfolios?.data?.items.map((row) =>
            <option value={row.portfolio_id} key={row.portfolio_id}>{row.name}</option>)}</select></label>}
        <label>{tr('行业', 'Industry')} <select value={sector} onChange={(e) => setSector(e.target.value)}>
          <option value="">{tr('全部', 'All')}</option>
          {sector && !industryList.some((item) => item.id === sector) && <option>{sector}</option>}
          {industryList.map((item) => <option key={item.id} value={item.id}>{item.system} · {item.name}</option>)}</select></label>
        <label>{tr('排序', 'Sort')} <select value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="symbol">{tr('代码', 'Symbol')}</option>{FIELDS.map((id) => <option value={id} key={id}>{metric(id)}</option>)}</select></label>
        <label><input type="checkbox" checked={descending} onChange={(e) => setDescending(e.target.checked)} /> {tr('降序', 'Descending')}</label>
        {explainAvailable && <label><input type="checkbox" checked={explain} onChange={(event) => {
          setExplain(event.target.checked)
          if (!event.target.checked) setPools((current) => current.filter((pool) => pool !== 'holdings' && pool !== 'watchlist'))
        }} />
          {tr('逐条核对并显示缺失项', 'Explain each condition, including missing data')}</label>}
      </div>
      {filters.map((filter) => <div className="research-center-controls" key={filter.key}>
        <select value={filter.metric_id} aria-label={tr('财务指标', 'Fundamental metric')} onChange={(e) => patch(filter.key, { metric_id: e.target.value as Filter['metric_id'] })}>
          {FIELDS.map((id) => <option key={id} value={id}>{metric(id)}</option>)}</select>
        <select value={filter.operator} aria-label={tr('条件', 'Operator')} onChange={(e) => patch(filter.key, { operator: e.target.value as Filter['operator'] })}>
          {OPERATORS.map((id, index) => <option key={id} value={id}>{['≥', '>', '≤', '<'][index]}</option>)}</select>
        <input type="number" step="any" required aria-label={tr('阈值', 'Threshold')} value={filter.value} onChange={(e) => patch(filter.key, { value: e.target.value })} />
        <button type="button" className="workspace-tool" onClick={() => setFilters(filters.filter((item) => item.key !== filter.key))}>{tr('移除', 'Remove')}</button>
      </div>)}
      <div className="research-center-controls">
        <button type="button" className="workspace-tool" disabled={filters.length >= 12} onClick={() => setFilters([...filters,
          { key: nextFilter.current++, metric_id: 'pe_ttm', operator: 'gte', value: '' }])}>{tr('添加财务条件', 'Add fundamental filter')}</button>
        <label>RSI ≥ <input type="number" min="0" max="100" step="any" value={rsi} placeholder="—" onChange={(e) => setRsi(e.target.value)} /></label>
        <label><input type="checkbox" checked={macd} onChange={(e) => setMacd(e.target.checked)} /> {tr('MACD 柱为正', 'Positive MACD histogram')}</label>
        <label>{tr('技术周期', 'Timeframe')} <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
          {['1D', '1H', '30m', '15m', '5m'].map((value) => <option key={value}>{value}</option>)}</select></label>
        <button type="submit" className="workspace-tool" disabled={pending || !pools.length}>{tr('运行筛选', 'Run screen')}</button>
        {pending && <button type="button" className="workspace-tool" onClick={() => { controller.current?.abort(); setPending(false) }}>
          {tr('取消', 'Cancel')}</button>}
      </div>
    </form>
    {pending && <p role="status">{tr('正在筛选', 'Screening')} {result?.processed != null && `${result.processed} / ${result.candidates}`}</p>}
    {error && <p role="alert">{error}</p>}
    {result?.items && <>
      <p>{tr('命中 / 样本 / 筛除 / 不可用', 'Matched / universe / excluded / unavailable')}: {result.matched} / {result.universe_total} / {result.excluded_by_filter} / {result.unavailable}</p>
      <small>{reportTime(result.as_of)} · {result.pools.map((pool) => `${pool.source} (${pool.count})`).join(' · ')}</small>
      {Object.entries(result.missing_metrics).map(([key, count]) => <p key={key}>{metric(key)}: {tr('缺失', 'Missing')} {count}</p>)}
      <div className="research-center-scroll"><table><thead><tr>
        <th scope="col">{tr('代码', 'Symbol')}</th><th scope="col">{tr('最近确认 K 线', 'Last confirmed bar')}</th>
        {FIELDS.map((id) => <th scope="col" key={id}>{metric(id)}</th>)}
        {result.explain && <th scope="col">{tr('条件核对', 'Conditions')}</th>}<th scope="col">F10</th>
      </tr></thead><tbody>{result.items.map((row) => <tr key={TARGET_KEY(row)}>
        <td>{signedIn && <input type="checkbox" aria-label={`${tr('选择', 'Select')} ${row.code}`} checked={selected.some((item) => TARGET_KEY(item) === TARGET_KEY(row))}
          onChange={(e) => setSelected(e.target.checked ? [...selected, row] : selected.filter((item) => TARGET_KEY(item) !== TARGET_KEY(row)))} />}
          <button type="button" className="workspace-tool" onClick={() => open(row)}>{TARGET_KEY(row)} · {row.name}</button>
          <small>{row.industry} {row.currency}</small></td>
        <td>{row.confirmed_at == null ? '—' : reportTime(new Date(row.confirmed_at).toISOString())}{row.values.length ? ` · ${row.values.join(', ')}` : ''}</td>
        {FIELDS.map((id) => <td key={id}><NumberCell observation={row.metrics[id]} /></td>)}
        {result.explain && <td><details>
          <summary>{row.result ? states[row.result] : '—'}</summary>
          <ul>{row.checks?.map((check) => <li key={check.id}>
            {metric(check.metric_id)} · {states[check.state]} · {check.value == null ? '—' : String(check.value)}
            {check.operator && ` ${operators[check.operator] ?? check.operator} ${check.threshold ?? ''}`}
            {check.source && <small> · {check.source}</small>}{check.available_at && <small> · {reportTime(check.available_at)}</small>}
            {check.reason && <small> · {tr('此条件没有可用数据', 'Data unavailable for this condition')}</small>}
          </li>)}</ul>
        </details></td>}
        <td><button type="button" className="workspace-tool" onClick={() => open(row, true)}>F10</button></td>
      </tr>)}</tbody></table></div>
      {signedIn && <button type="button" className="workspace-tool" disabled={!selected.length || adding} onClick={() => void addSelected()}>
        {tr('加入自选', 'Add to watchlist')} ({selected.length})</button>}
      {notice && <p role="status">{notice}</p>}
      {result.cursor && <button type="button" className="workspace-tool" disabled={pending} onClick={() => void page(result.cursor!)}>
        {tr('下一页', 'Next page')}</button>}
    </>}
  </>
}
