import { useState } from 'react'
import { INSTITUTIONAL_API, useResource, type Coverage, type FinancialPeriod, type Observation, type Statement,
  type StatementPeriod, type Summary, type Target, type Valuation } from './contracts'
import { CoverageLine, NumberCell, ResourceState, TrendPlot, useResearchText, type PlotLine } from './shared'
import { marketToday, normalizePeriods, normalizeValuation, observation, observedValue, periodLabel, previousYear, quantile,
  yearChange, type DailyPrice, type F10Period } from './F10NormalizedAdapter'

const STATEMENTS: Record<Statement, string[]> = {
  income: ['revenue', 'gross_profit', 'operating_income', 'net_income_attributable', 'diluted_eps'],
  balance: ['total_assets', 'total_liabilities', 'equity_attributable', 'cash_and_equivalents'],
  cash_flow: ['operating_cash_flow', 'investing_cash_flow', 'financing_cash_flow', 'capital_expenditure'],
}
const VALUATIONS = ['pe_ttm', 'pb', 'dividend_yield', 'market_cap']
const TONES: Record<string, string> = {
  revenue: 'revenue', net_income_attributable: 'profit', roe: 'teal', revenue_yoy: 'revenue', net_income_yoy: 'profit',
  pe_ttm: 'valuation', gross_margin: 'teal', net_margin: 'profit', total_assets: 'revenue', total_liabilities: 'orange',
  equity_attributable: 'profit', debt_ratio: 'teal', operating_cash_flow: 'revenue', investing_cash_flow: 'orange',
  financing_cash_flow: 'profit', fcf: 'teal',
}
const AUDIT: Record<string, [string, string]> = {
  receivables_vs_revenue: ['应收账款增速明显超过营收', 'Receivables growth materially exceeds revenue growth'],
  inventory_days: ['存货周转天数明显增加', 'Inventory days rose materially'],
  goodwill_to_equity: ['商誉占归母权益偏高', 'High goodwill concentration'],
  cash_profit_gap: ['经营现金流持续低于归母利润', 'Persistent operating cash flow shortfall'],
  revenue_cash_divergence: ['营收同比上升，经营现金流却同比下降', 'Revenue rose but operating cash flow fell year over year'],
}

type Bars = { bars: DailyPrice[]; source: string; adjustment: string }
type ChartProps = { target: Target; url: string; snapshot?: string; reload: () => void }
type Derived = (period: F10Period) => { value: number; source: string } | undefined

function reading(value: number | undefined, source?: string) {
  return value !== undefined && source && Number.isFinite(value) ? { value, source } : undefined
}

function ratio(period: F10Period, numerator: string, denominator: string, fcf = false) {
  const n = observation(period, numerator), d = observation(period, denominator)
  const a = observedValue(n), b = observedValue(d)
  if (!n || !d || a === undefined || b === undefined || n.currency !== d.currency || n.source !== d.source ||
    n.standard !== d.standard || n.period_start !== d.period_start) return undefined
  return reading(fcf ? a - Math.abs(b) : b > 0 ? 100 * a / b : undefined, n.source)
}

function usePlot(target: Target, periods: F10Period[], basis: FinancialPeriod) {
  const { metric, locale, tr } = useResearchText()
  const currency = [...periods].reverse().flatMap((p) => p.observations).find((row) => row.currency)?.currency ??
    { CN: 'CNY', HK: 'HKD', US: 'USD' }[target.market]
  const dates = periods.map((period) => period.period_end)
  function line(id: string, options: { bar?: boolean; right?: boolean; unit?: string; derive?: Derived } = {}): PlotLine {
    const unit = options.unit ?? currency
    const values = new Map<string, number>(), sources = new Map<string, string>()
    for (const period of periods) {
      const row = observation(period, id)
      const info = options.derive ? options.derive(period) :
        row && (!row.currency || row.currency === currency) ? reading(observedValue(row), row.source) : undefined
      if (!info) continue
      values.set(period.period_end, info.value)
      sources.set(period.period_end, info.source)
    }
    return { label: metric(id), values, sources, dates, unit, kind: options.bar ? 'bar' : undefined,
      axis: options.right ? 'right' : undefined, tone: TONES[id] }
  }
  const labels = new Map(periods.map((period) => [period.period_end, periodLabel(period, target.market, basis, locale.startsWith('zh'))]))
  return { line, options: { uniform: true, labels, leftUnit: currency }, tr, metric }
}

function FinancialGraph({ target, periods, basis, statement, overview = false, deep = !overview }: {
  target: Target; periods: F10Period[]; basis: FinancialPeriod; statement: Statement; overview?: boolean; deep?: boolean
}) {
  const { line, options, tr } = usePlot(target, periods, basis)
  const percent = { right: true, unit: '%' }
  let lines: PlotLine[]
  let title: string
  if (statement === 'income') {
    title = overview ? tr('近 8 个单季营收、净利与同比', 'Last 8 quarters: revenue, profit and YoY') : tr('营收、利润与利润率', 'Revenue, profit and margins')
    lines = [line('revenue', { bar: true }), line('net_income_attributable', { bar: true })]
    if (overview) {
      for (const [id, source] of [['revenue_yoy', 'revenue'], ['net_income_yoy', 'net_income_attributable']]) {
        lines.push(line(id, { ...percent, derive: (p) => reading(
          yearChange(observation(p, source), observation(previousYear(periods, p.period_end), source)), observation(p, source)?.source),
        }))
      }
      const shown = periods.slice(-8).map((p) => p.period_end)
      for (const series of lines) {
        series.dates = shown
        series.values = new Map([...series.values].filter(([date]) => shown.includes(date)))
      }
    } else {
      lines.push(line('gross_margin', { ...percent, derive: (p) => ratio(p, 'gross_profit', 'revenue') }),
        line('net_margin', { ...percent, derive: (p) => ratio(p, 'net_income_attributable', 'revenue') }))
    }
  } else if (statement === 'balance') {
    title = tr('资产、负债与权益（期末值）', 'Assets, liabilities and equity at period end')
    lines = ['total_assets', 'total_liabilities', 'equity_attributable'].map((id) => line(id, { bar: true }))
    lines.push(line('debt_ratio', { ...percent, derive: (p) => ratio(p, 'total_liabilities', 'total_assets') }))
  } else {
    title = tr('现金流与自由现金流', 'Cash flow and free cash flow')
    lines = ['operating_cash_flow', 'investing_cash_flow', 'financing_cash_flow'].map((id) => line(id, { bar: true }))
    lines.push(line('fcf', { derive: (p) => ratio(p, 'operating_cash_flow', 'capital_expenditure', true) }))
  }
  return <section className="f10-panel" id={deep ? 'f10-deep-chart' : undefined} tabIndex={deep ? -1 : undefined}>
    <h4>{title}</h4>
    <TrendPlot lines={lines} options={{ ...options, title, rightUnit: statement === 'cash_flow' ? undefined : '%',
      note: statement === 'cash_flow' ? tr('自由现金流 = 经营现金流 − 资本开支绝对值。', 'Free cash flow = operating cash flow minus absolute capital expenditure.') : undefined }} />
  </section>
}

function ReturnOnEquity({ target, raw }: { target: Target; raw: StatementPeriod[] }) {
  const { tr, metric, line, options } = usePlot(target, normalizePeriods(raw, 'quarter').slice(-8), 'quarter')
  return <section className="f10-panel" id="f10-deep-chart" tabIndex={-1}>
    <h4>{metric('roe')} · TTM</h4>
    <TrendPlot lines={[line('roe', { unit: '%' })]} options={{ ...options, title: `${metric('roe')} · TTM`, leftUnit: '%',
      note: tr('用 TTM 归母净利除以本期与上年同期的平均归母权益。', 'TTM attributable profit divided by average current and prior-year attributable equity.') }} />
  </section>
}

export function Financials({ target, url, snapshot, reload, roePeriods }: ChartProps & { roePeriods?: StatementPeriod[] }) {
  const { tr, metric, locale } = useResearchText()
  const [statement, setStatement] = useState<Statement>('income')
  const [period, setPeriod] = useState<FinancialPeriod>('quarter')
  const [retry, setRetry] = useState(0)
  const result = useResource<{ periods: StatementPeriod[]; coverage: Coverage }>(
    `${url}/financials?statement=${statement}&period=${period}&limit=12${snapshot ? `&snapshot_id=${snapshot}` : ''}`, retry)
  const periods = normalizePeriods(result?.data?.periods ?? [], period)
  const metrics = STATEMENTS[statement].filter((id) => period !== 'ttm' || id !== 'diluted_eps')
  const bases = { quarter: tr('单季', 'Quarter'), ttm: tr('TTM 滚动四季', 'TTM · Four quarters'), annual: tr('年度', 'Annual') }
  return <>
    {roePeriods && <ReturnOnEquity target={target} raw={roePeriods} />}
    <div className="research-center-controls">
      <label>{tr('报表', 'Statement')} <select aria-label={tr('报表', 'Statement')} value={statement} onChange={(e) => setStatement(e.target.value as Statement)}>
        <option value="income">{tr('损益表', 'Income statement')}</option>
        <option value="balance">{tr('资产负债表', 'Balance sheet')}</option>
        <option value="cash_flow">{tr('现金流量表', 'Cash flow statement')}</option>
      </select></label>
      <label>{tr('财期', 'Period')} <select aria-label={tr('财期', 'Period')} value={period} onChange={(e) => setPeriod(e.target.value as FinancialPeriod)}>
        {Object.entries(bases).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
      </select></label>
      {statement === 'balance' && <small>{tr('资产负债表为期末快照，不做滚动加总。', 'Balance sheet items are period-end readings and are never summed.')}</small>}
    </div>
    <ResourceState result={result} retry={() => result?.status === 409 ? reload() : setRetry(retry + 1)}>
      <CoverageLine data={result?.data?.coverage} />
      <FinancialGraph target={target} periods={periods.slice(-8)} basis={period} statement={statement} deep={!roePeriods} />
      {!!periods.length && <details className="f10-panel">
        <summary>{tr('查看明细', 'View details')}</summary>
        <p className="research-center-muted">{tr('高亮表示同口径同比绝对变化 ≥50% 或金额跨零，并不自动判定为财务异常。', 'Highlighted readings changed by at least 50% year over year or crossed zero on a comparable basis.')}</p>
        <div className="research-center-scroll"><table>
          <thead><tr><th scope="col">{tr('财期', 'Period')}</th>{metrics.map((id) => <th scope="col" key={id}>{metric(id)}</th>)}</tr></thead>
          <tbody>{[...periods].reverse().map((p) => <tr key={p.period_end}><th scope="row">{periodLabel(p, target.market, period, locale.startsWith('zh'))}</th>
            {metrics.map((id) => {
              const current = observation(p, id), prior = observation(previousYear(periods, p.period_end), id)
              const a = observedValue(current), b = observedValue(prior)
              const delta = yearChange(current, prior, true)
              const atypical = a != null && b != null && delta != null && (a*b < 0 || b !== 0 && Math.abs(delta/b) >= .5)
              return <td key={id} data-atypical={atypical || undefined}>
                <NumberCell observation={current} />{atypical && <small>{tr('同比变动较大', 'Large YoY change')}</small>}
              </td>
            })}
          </tr>)}</tbody>
        </table></div>
      </details>}
    </ResourceState>
  </>
}

function week(day: string) {
  const date = new Date(`${day}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() - (date.getUTCDay() + 6) % 7)
  return date.toISOString().slice(0, 10)
}

type ValuationResult = ReturnType<typeof useResource<Valuation>>

export function Valuations({ target, url, snapshot, latest, peReason, reload, initial, overview = false, shared }: ChartProps & {
  latest: Observation[]; peReason?: string; initial?: string; overview?: boolean; shared?: ValuationResult
}) {
  const { metric, tr } = useResearchText()
  const [range, setRange] = useState('5y')
  const [selection, select] = useState(initial)
  const [comparePrice, setComparePrice] = useState(false)
  const [retry, setRetry] = useState(0)
  const fetched = useResource<Valuation>(overview ? null : `${url}/valuation?range=${range}${snapshot ? `&snapshot_id=${snapshot}` : ''}`, retry)
  const result = overview ? shared : fetched
  const windowRows = result?.data?.points ?? []
  const years = Number(range[0])
  const historicalPE = latest.find((row) => row.metric_id === 'pe_ttm')
  const peHistory = normalizeValuation(windowRows, 'pe_ttm', historicalPE)
  const selected = selection ?? (peHistory.sample.length < years * 38 && latest.some((row) => row.metric_id === 'pb') ? 'pb' : 'pe_ttm')
  const prices = useResource<Bars>(comparePrice ? `/api/market/series?${new URLSearchParams({
    symbol: target.code, market: target.market, timeframe: '1W', count: '270', adjustment: 'forward',
  })}` : null, retry)
  const current = latest.find((row) => row.metric_id === selected)
  const data = selected === 'pe_ttm' ? peHistory : normalizeValuation(windowRows, selected, current)
  const sources = [...new Set(data.sources.values())]
  const raw = new Map([...data.valid, ...data.excluded])
  const unit = selected === 'dividend_yield' ? '%' : selected === 'market_cap' ?
    (current?.currency ?? {CN:'CNY', HK:'HKD', US:'USD'}[target.market]) : '×'
  const firstValid = data.dates.find((day) => data.valid.has(day))
  const last = data.dates.at(-1)
  const start = (last ? Date.parse(last) : Date.now()) - years * 365.2425 * 86_400_000
  const hasBaseline = data.sample.length >= years * 38 && !!firstValid && Date.parse(firstValid) - start <= 75 * 86_400_000
  const thresholds = [.2, .5, .8].flatMap((p) => {
    const q = hasBaseline ? quantile(data.sample, p) : undefined
    return q === undefined ? [] : [{ value: selected === 'pe_ttm' ? Math.min(100, q) : q, label: `P${Math.round(p*100)}` }]
  })
  const lines: PlotLine[] = [{ label: metric(selected), values: data.shown, dates: data.dates, unit, tone: 'revenue', raw, sources: data.sources }]
  if (prices?.data?.adjustment === 'forward') {
    const weekly = new Map(prices.data.bars.map((bar) => [week(new Date(bar.timestamp).toISOString().slice(0, 10)), bar.close]))
    const presentWeek = week(marketToday(target.market))
    const values = new Map(data.dates.flatMap((day) => {
      const key = week(day), value = weekly.get(key)
      return key !== presentWeek && value !== undefined ? [[day, value] as const] : []
    }))
    lines.push({ label: tr('前复权股价', 'Forward-adjusted price'), unit: { CN:'CNY', HK:'HKD', US:'USD' }[target.market],
      tone: 'teal', axis: 'right', values, sources: new Map([...values.keys()].map((date) => [date, prices.data!.source])) })
  }
  const title = tr('历史估值与当前位置', 'Historical valuation and today’s position')
  return <section className="f10-panel" id={overview ? undefined : 'f10-deep-chart'} tabIndex={overview ? undefined : -1}>
    <h4>{title} {overview && '· 5Y'}</h4>
    <div className="research-center-controls">
      {!overview && <label>{tr('区间', 'Range')} <select aria-label={tr('区间', 'Range')} value={range} onChange={(e) => setRange(e.target.value)}>
        <option value="1y">1Y</option><option value="3y">3Y</option><option value="5y">5Y</option></select></label>}
      <label>{tr('指标', 'Metric')} <select aria-label={tr('指标', 'Metric')} value={selected} onChange={(e) => select(e.target.value)}>
        {VALUATIONS.map((id) => <option key={id} value={id}>{metric(id)}</option>)}</select></label>
      {!overview && <label><input type="checkbox" checked={comparePrice} onChange={(e) => setComparePrice(e.target.checked)} />
        {tr('叠加前复权股价', 'Overlay forward-adjusted price')}</label>}
    </div>
    {comparePrice && (!prices ? <p role="status">{tr('正在读取复权股价…', 'Loading adjusted prices…')}</p> :
      !lines[1]?.values.size && <p role="status">{tr('此区间暂无可对齐的前复权股价。', 'No comparable forward-adjusted prices are available for this window.')}</p>)}
    <ResourceState result={result} retry={() => overview || result?.status === 409 ? reload() : setRetry(retry + 1)}>
      {selected === 'pe_ttm' && peReason === 'nonpositive_earnings' && !current &&
        <p role="status">{tr('当前 PE：亏损不适用（TTM 盈利非正）', 'Current P/E: not applicable (non-positive TTM earnings)')}</p>}
      <TrendPlot lines={lines} options={{ title, thresholds, anchor: data.anchor, leftUnit: unit, rightUnit: lines[1]?.values.size ? lines[1].unit : undefined }} />
      {data.anchor && current && <p data-series="valuation"><strong>{tr('当前值', 'Current value')} </strong><NumberCell observation={current} /></p>}
      <small>{tr('所选区间', 'Selected window')} {range.toUpperCase()} · {data.dates[0] ?? '—'} — {data.dates.at(-1) ?? '—'} ·
        {' '}{tr('有效历史样本', 'Valid historical samples')}: {data.sample.length}{thresholds.length === 0 && ` · ${tr('分位样本不足', 'Insufficient percentile sample')}`}</small>
      {selected === 'pe_ttm' && <p className="research-center-muted">{tr('PE 大于 100× 的点绘制在 100×，读数保留原值；非正 PE 留空。历史分位基于有效原值。', 'P/E above 100× is plotted at 100× with the raw value in the readout. Non-positive values are omitted; quantiles use valid raw values.')}</p>}
      {!!sources.length && <small className="f10-sources">{tr('数据来源', 'Source')}: {sources.join(' · ')}</small>}
      <CoverageLine data={result?.data?.coverage} />
    </ResourceState>
  </section>
}

export function Overview({ summary, target, url, reload, institutional, jump }: {
  summary: Summary; target: Target; url: string; reload: () => void; institutional: boolean
  jump: (tab: 'financials' | 'valuation', metric: string) => void
}) {
  const { tr, metric, locale } = useResearchText()
  const periods = normalizePeriods(summary.overview?.periods ?? [], 'quarter', 12)
  const { line } = usePlot(target, periods, 'quarter')
  const { snapshot_id: snapshot, valuation: latest } = summary
  const history = useResource<Valuation>(`${url}/valuation?range=5y&snapshot_id=${snapshot}`)
  const base = `${INSTITUTIONAL_API}/instruments/${target.market}/${encodeURIComponent(target.code)}`
  const forecasts = useResource<{ surprise?: { result: string; percent?: string; actual: Observation } }>(institutional ? `${base}/consensus` : null)
  const review = useResource<{ commentary?: { status: string; text?: string } }>(institutional && summary.overview?.flags.length ? `${base}/review` : null)
  const flags = summary.overview?.flags ?? []
  const modelText = review?.data?.commentary?.status === 'model' ? review.data.commentary.text : undefined
  const surprise = forecasts?.data?.surprise
  const surpriseLabel = surprise?.result === 'BEAT' ? tr('业绩高于预期', 'Earnings beat') : surprise?.result === 'MISS' ?
    tr('业绩低于预期', 'Earnings miss') : surprise ? tr('业绩符合预期', 'Earnings in line') : undefined
  const flagLabel = (id: string) => AUDIT[id]?.[locale.startsWith('zh') ? 0 : 1] ?? id
  const headline = [flags[0] && flagLabel(flags[0].id), flags.length > 1 && `+${flags.length - 1}`, surpriseLabel].filter(Boolean).join(' · ')
  const pe = latest.find((row) => row.metric_id === 'pe_ttm')
  const peTrend = normalizeValuation(history?.data?.points ?? [], 'pe_ttm', pe)
  const peDate = pe?.valuation_date
  const pePrevious = peDate && previousYear((history?.data?.points ?? []).map((row) => ({
    period_end: row.date, observations: row.observations,
  })), peDate)?.observations.find((row) => row.metric_id === 'pe_ttm' && row.method === pe.method)
  const formatter = new Intl.NumberFormat(locale, { maximumFractionDigits: 2, notation: 'compact' })
  const percent = new Intl.NumberFormat(locale, { maximumFractionDigits: 1, signDisplay: 'exceptZero' })
  return <>
    <details className="f10-panel f10-health">
      <summary><strong>{tr('AI 财务体检与预期差', 'AI financial check & earnings surprise')}</strong>
        <span>{headline || tr('暂无已确认预警或预期差', 'No confirmed flags or surprises')}</span>
      </summary>
      <ul className="research-center-list">
        {flags.map((flag) => <li key={flag.id}>
          {flagLabel(flag.id)}
          <small>{[...new Set(flag.evidence.map((item) => item.source))].join(' · ')}</small>
        </li>)}
        {surprise && <li>{surpriseLabel} · {surprise.actual.period_end}
          {surprise.percent != null && ` · ${percent.format(Number(surprise.percent))}%`}</li>}
      </ul>
      {modelText ? <p>{modelText}</p> : <small>{tr('规则基于已披露数据。AI 解读和一致预期仅在获准且有数据时显示。',
        'Rules use disclosed figures. AI commentary and consensus appear only when authorized and available.')}</small>}
    </details>
    <div className="f10-kpis">
      {['revenue', 'net_income_attributable', 'roe', 'pe_ttm'].map((id) => {
        const isPE = id === 'pe_ttm', points = id === 'roe'
        const reading = isPE ? pe : summary.financials.find((row) => row.metric_id === id)
        const value = observedValue(reading)
        const prior = isPE ? pePrevious || undefined : reading?.period_end ?
          observation(previousYear(periods, reading.period_end), id) : undefined
        const growth = yearChange(reading, prior, points)
        const spark = isPE ? { label: metric(id), values: peTrend.shown, dates: peTrend.dates, tone: TONES[id] } :
          line(id, { unit: points ? '%' : undefined })
        const unit = reading?.unit === 'multiple' ? '×' : reading?.unit === 'percent' ? '%' : reading?.currency
        return <button type="button" className="f10-kpi" data-series={TONES[id]} key={id}
          title={reading?.value != null ? `${reading.value}${unit ? ` ${unit}` : ''} · ${reading.source}` : undefined}
          onClick={() => jump(isPE ? 'valuation' : 'financials', id)}>
          <span>{metric(id)}{!points && !isPE && ` · ${tr('单季', 'Quarter')}`}{points && ' · TTM'}</span>
          <strong>{value == null ? (isPE && summary.overview?.pe_reason ? tr('亏损不适用', 'N/A: loss') : '—') : `${formatter.format(value)}${unit ? ` ${unit}` : ''}`}</strong>
          <small data-change={growth != null && growth !== 0 ? (growth > 0 ? 'up' : 'down') : undefined}>
            {growth == null ? tr('同比暂无可比值', 'YoY unavailable') : `${tr('同比', 'YoY')} ${percent.format(growth)}${points ? ' pp' : '%'}`}
          </small>
          <TrendPlot lines={[spark]} options={{ title: metric(id), spark: true }} />
        </button>
      })}
    </div>
    <div className="f10-overview-grid">
      <FinancialGraph target={target} periods={periods} basis="quarter" statement="income" overview />
      <Valuations target={target} url={url} snapshot={snapshot} reload={reload} latest={latest} peReason={summary.overview?.pe_reason} shared={history} overview />
    </div>
    <CoverageLine data={summary.coverage.financials} />
    {summary.instrument.description && <details className="f10-panel">
      <summary>{tr('公司简介', 'Company profile')}</summary><p>{summary.instrument.description}</p>
    </details>}
  </>
}
