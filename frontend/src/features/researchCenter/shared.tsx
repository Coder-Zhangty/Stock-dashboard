import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import type { Coverage, Observation } from './contracts'

const METRICS: Record<string, readonly [string, string]> = {
  revenue: ['营收', 'Revenue'], gross_profit: ['毛利', 'Gross profit'], operating_income: ['营业利润', 'Operating income'],
  net_income_attributable: ['归母净利润', 'Net income attributable'], diluted_eps: ['稀释每股收益', 'Diluted EPS'],
  total_assets: ['总资产', 'Total assets'], total_liabilities: ['总负债', 'Total liabilities'], equity_attributable: ['归母净资产', 'Equity attributable'],
  cash_and_equivalents: ['现金及现金等价物', 'Cash and equivalents'], operating_cash_flow: ['经营现金流', 'Operating cash flow'],
  investing_cash_flow: ['投资现金流', 'Investing cash flow'], financing_cash_flow: ['筹资现金流', 'Financing cash flow'],
  capital_expenditure: ['资本开支', 'Capital expenditure'], dividend_yield: ['股息率', 'Dividend yield'], market_cap: ['市值', 'Market capitalization'],
  roe: ['净资产收益率', 'Return on equity'], pe_ttm: ['市盈率 TTM', 'P/E TTM'], pb: ['市净率', 'Price to book'],
  ps: ['市销率', 'Price to sales'], ev_ebitda: ['企业价值／EBITDA', 'EV / EBITDA'],
  revenue_yoy: ['营收同比', 'Revenue YoY'], net_income_yoy: ['利润同比', 'Net income YoY'],
  gross_margin: ['毛利率', 'Gross margin'], net_margin: ['净利率', 'Net margin'],
  debt_ratio: ['资产负债率', 'Liabilities / assets'], fcf: ['自由现金流', 'Free cash flow'],
}
const STATUS: Record<string, readonly [string, string]> = {
  partial: ['覆盖不完整', 'Partial coverage'], no_data: ['无可用数据', 'No observations'], unsupported: ['尚未核实支持', 'Support unverified'],
  permission_denied: ['未启用该来源的展示权限', 'Source not enabled for display'], unavailable: ['数据源暂不可用', 'Source unavailable'],
  stale: ['上次成功缓存', 'Last successful cache'], hk_disclosure_versions_unverified: ['港股历史披露版本尚未核实', 'Hong Kong disclosure vintages are unverified'],
  hk_filings_feed_unverified: ['港股公告接口尚未核实', 'Hong Kong filings feed is unverified'],
  period_coverage_incomplete: ['部分财期或指标缺失', 'Some periods or metrics are missing'],
  company_schedules_and_ipo_not_verified: ['公司未来排期和 IPO 覆盖尚未核实', 'Corporate schedules and IPO coverage are unverified'],
  vintage_unavailable: ['数据源仅提供当前历史版本', 'Only the current historical vintage is available'],
  us_pmi_not_verified: ['美国 PMI 覆盖待核实', 'US PMI coverage is unverified'],
  series_delayed: ['序列最近观测值较旧', 'Latest observation is delayed'],
  industry_indices_and_complete_constituents_not_verified: ['行业指数和完整成分覆盖待核实', 'Industry indices and full constituent coverage are unverified'],
  industry_constituents_incomplete: ['行业成分仅含已入库标的', 'Industry members are limited to collected instruments'],
}

export function useResearchText() {
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const tr = (chinese: string, english: string) => zh ? chinese : english
  const metric = (id: string) => METRICS[id]?.[zh ? 0 : 1] ?? id
  const reportTime = (value: string) => new Date(value).toLocaleString(locale)
  return { tr, metric, reportTime, locale }
}

export function CoverageLine({ data }: { data?: Coverage }) {
  const { reportTime, locale } = useResearchText()
  if (!data) return null
  const status = STATUS[data.reason ?? ''] || STATUS[data.state]
  return <p className="research-center-muted" data-state={data.state}>
    {[data.source, status?.[locale.startsWith('zh') ? 0 : 1], data.data_as_of && reportTime(data.data_as_of)].filter(Boolean).join(' · ')}
  </p>
}

export function ResourceState({ result, retry, children }: {
  result?: { data?: unknown; error?: string; status?: number }; retry: () => void; children: ReactNode
}) {
  const { tr } = useResearchText()
  if (!result) return <p role="status">{tr('正在读取…', 'Loading…')}</p>
  if (result.error) return <p role="alert">{result.status === 409 ? tr('数据快照已过期，请刷新。', 'This snapshot expired. Refresh to continue.') : result.error}
    <button type="button" className="workspace-tool" onClick={retry}>{tr('重试', 'Retry')}</button></p>
  return children
}

export function NumberCell({ observation, exact = false }: { observation?: Observation; exact?: boolean }) {
  const { locale, tr, reportTime } = useResearchText()
  if (observation?.value == null) return <span aria-label={tr('无数据', 'Unavailable')}>—</span>
  const number = Number(observation.value)
  const value = Number.isFinite(number) ? new Intl.NumberFormat(locale, exact ? { maximumFractionDigits: 4 } :
    { maximumFractionDigits: 2, notation: observation.unit === 'currency' ? 'compact' : 'standard' }).format(number) : observation.value
  const suff = observation.unit === 'percent' ? '%' : observation.unit === 'multiple' ? '×' : observation.currency ? ` ${observation.currency}` : ''
  return <details className="research-center-value">
    <summary>{value}{suff}</summary>
    <small>{[observation.value + suff, observation.source, observation.standard, observation.period_end, observation.valuation_date,
      observation.published_at ? reportTime(observation.published_at) : observation.published_date,
      observation.revision].filter(Boolean).join(' · ')}</small>
  </details>
}

export type PlotLine = { label: string; values: Map<string, number>; unit?: string; dates?: string[];
  kind?: 'bar'; axis?: 'right'; tone?: string; raw?: Map<string, number>; sources?: Map<string, string> }

function plotPaths(dates: string[], positions: number[], line: PlotLine, yFor: (value: number) => number) {
  const paths: string[][] = []
  let path: string[] = []
  for (const [index, day] of dates.entries()) {
    const value = line.values.get(day)
    if (value === undefined) {
      if (path.length) paths.push(path)
      path = []
    } else {
      const x = positions[index]
      const y = yFor(value)
      path.push(`${path.length ? 'L' : 'M'} ${x.toFixed(1)} ${y.toFixed(1)}${path.length ? '' : ' h 1'}`)
    }
  }
  if (path.length) paths.push(path)
  return paths.map((item) => item.join(' '))
}

type PlotOptions = {
  title: string; labels?: Map<string, string>; shortLabels?: Map<string, string>; uniform?: boolean;
  leftUnit?: string; rightUnit?: string; thresholds?: { value: number; label: string }[];
  anchor?: { date: string; value: number }; note?: string; spark?: boolean;
}

export function TrendPlot({ lines, options }: { lines: PlotLine[]; options?: PlotOptions }) {
  const { locale, tr } = useResearchText()
  const dates = [...new Set(lines.flatMap(({ values, dates }) => dates ?? [...values.keys()]))].sort()
  const values = lines.flatMap(({ values }) => [...values.values()]).filter(Number.isFinite)
  if (options) return <InteractiveTrend lines={lines} dates={dates} options={options} />
  if (!values.length) return <p className="research-center-muted">{tr('暂无可绘制数据', 'No observations to plot')}</p>
  const stamp = dates.map(Date.parse)
  const timeRange = Math.max(1, stamp.at(-1)! - stamp[0])
  const positions = stamp.map((time) => 18 + (time - stamp[0]) * 560 / timeRange)
  const lo = Math.min(...values), hi = Math.max(...values), span = Math.max(hi - lo, Math.abs(lo) * .001, 1e-8)
  const format = new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 2 })
  return <figure className="research-center-plot">
    <svg viewBox="0 0 600 180" role="img" aria-label={lines.map((line) => line.label).join(' · ')}>
      <path className="research-center-axis" d="M18 24 V156 H578 M18 89 H578" />
      <text x="25" y="18">{format.format(hi)}</text><text x="25" y="151">{format.format(lo)}</text>
      {lines.map((line, index) => plotPaths(dates, positions, line, (value) => 155 - (value - lo) * 132 / span).map((path, part) =>
        <path key={`${line.label}:${part}`} className="research-center-line" data-tone={index} d={path} />))}
      <text x="18" y="174">{dates[0]}</text><text x="578" y="174" textAnchor="end">{dates.at(-1)}</text>
    </svg>
    <figcaption>{lines.map((line, index) => <span key={line.label} data-tone={index}>{line.label} {line.unit}</span>)}</figcaption>
  </figure>
}

function InteractiveTrend({ lines, dates, options }: { lines: PlotLine[]; dates: string[]; options: PlotOptions }) {
  const { tr, locale } = useResearchText()
  const [selected, select] = useState<string>()
  const touch = useRef<{ id: number; startX: number; startY: number; active: boolean; timer: number } | undefined>(undefined)
  const svg = useRef<SVGSVGElement>(null)
  const spark = !!options.spark
  const W = spark ? 150 : 600, H = spark ? 32 : 246
  const left = spark ? 3 : 56, right = spark ? 147 : 548
  const top = spark ? 4 : 16, bottom = spark ? 27 : 210
  const values = (axis: 'left' | 'right') => lines.filter((line) => (line.axis ?? 'left') === axis)
    .flatMap(({ values }) => [...values.values()])
  const primary = values('left'), secondary = values('right')
  const bars = lines.filter((line) => line.kind === 'bar')
  const range = (numbers: number[]) => {
    const lo = Math.min(...numbers), hi = Math.max(...numbers)
    return lo === hi ? [lo - Math.max(Math.abs(lo) * .08, .1), hi + Math.max(Math.abs(hi) * .08, .1)] : [lo, hi]
  }
  const [lo, hi] = range([...primary, ...(bars.length ? [0] : []), ...(options.thresholds?.map((row) => row.value) ?? [])])
  const [lo2, hi2] = range(secondary)
  const y = (n: number, second = false) => bottom - (n - (second ? lo2 : lo)) * (bottom - top) / (second ? hi2 - lo2 : hi - lo)
  const slots = Math.max(1, dates.length)
  const t0 = Date.parse(dates[0]), duration = Math.max(1, Date.parse(dates.at(-1)!) - t0)
  const x = dates.map((day, i) => left + (right - left) * (options.uniform ? (i + .5) / slots :
    dates.length === 1 ? .5 : (Date.parse(day) - t0) / duration))
  const active = selected ? dates.indexOf(selected) : -1
  const cleanup = () => {
    if (!touch.current) return
    window.clearTimeout(touch.current.timer)
    touch.current = undefined
  }
  useEffect(() => cleanup, [])

  function read(clientX: number, clientY: number) {
    const matrix = svg.current?.getScreenCTM()
    if (!matrix || !x.length) return
    const where = new DOMPoint(clientX, clientY).matrixTransform(matrix.inverse()).x
    const nearest = x.reduce((best, value, i) => Math.abs(value - where) < Math.abs(x[best] - where) ? i : best, 0)
    select(dates[nearest])
  }
  function pointerDown(event: PointerEvent<SVGSVGElement>) {
    if (event.pointerType !== 'touch') { read(event.clientX, event.clientY); return }
    cleanup()
    const { pointerId: id, clientX: startX, clientY: startY } = event
    touch.current = { id, startX, startY, active: false, timer: window.setTimeout(() => {
      if (touch.current?.id !== id) return
      touch.current.active = true
      read(startX, startY)
    }, 360) }
  }
  function pointerMove(event: PointerEvent<SVGSVGElement>) {
    if (event.pointerType !== 'touch' || touch.current?.active) { read(event.clientX, event.clientY); return }
    if (touch.current && Math.hypot(event.clientX - touch.current.startX, event.clientY - touch.current.startY) > 10) cleanup()
  }
  const format = new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 2 })
  const detailed = new Intl.NumberFormat(locale, { maximumFractionDigits: 4 })
  if (!primary.length && !secondary.length) return <p className="research-center-muted">{tr('暂无可绘制数据', 'No observations to plot')}</p>
  const anchorX = options.anchor ? x[dates.indexOf(options.anchor.date)] : undefined
  const band = options.thresholds ?? []
  const Wrapper = spark ? 'span' : 'figure'
  const ticks = dates.length > 5 ? [...new Set([0, Math.floor((dates.length-1)/3), Math.round((dates.length-1)*2/3), dates.length-1])] :
    dates.map((_, i) => i)
  const width = Math.min(30, (right - left) / slots * .72 / Math.max(1, bars.length))
  return <Wrapper className={spark ? 'f10-spark' : 'research-center-plot f10-trend'}>
    <svg ref={svg} viewBox={`0 0 ${W} ${H}`} aria-label={options.title} role={spark ? 'img' : 'group'}
      tabIndex={spark ? undefined : 0} onPointerDown={spark ? undefined : pointerDown} onPointerMove={spark ? undefined : pointerMove}
      onPointerUp={cleanup} onPointerCancel={cleanup} onContextMenu={(event) => { if (touch.current) event.preventDefault() }}
      onKeyDown={spark ? undefined : (event) => {
        if (event.key === 'Escape') { select(undefined); return }
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
        event.preventDefault()
        select(dates[Math.max(0, Math.min(dates.length - 1, active < 0 ? 0 : active + (event.key === 'ArrowLeft' ? -1 : 1)))])
      }}>
      {!spark && <>
        {band.map((level, i) => {
          const below = i ? band[i-1].value : lo
          return <g key={level.label} className="f10-quantile">
            <rect x={left} y={y(level.value)} width={right-left} height={Math.max(0, y(below) - y(level.value))} data-band={i} />
            <path className="research-center-axis" d={`M${left},${y(level.value)} H${right}`} />
            <text x={right - 5} y={Math.max(top + 11, y(level.value) - 3 - 11 * band.slice(i+1).filter((row) => Math.abs(y(row.value)-y(level.value)) < 12).length)}
              textAnchor="end">{level.label}</text>
          </g>
        })}
        {[0, .5, 1].map((fraction) => <g key={fraction}>
          <path className="research-center-axis" d={`M${left},${top + fraction * (bottom-top)} H${right}`} />
          {primary.length > 0 && <text x={left - 6} y={top + 4 + fraction * (bottom-top)} textAnchor="end">{format.format(hi - fraction * (hi-lo))}</text>}
          {secondary.length > 0 && <text x={right + 6} y={top + 4 + fraction * (bottom-top)}>{format.format(hi2 - fraction * (hi2-lo2))}</text>}
        </g>)}
        {bars.length > 0 && <path className="f10-zero" d={`M${left},${y(0)} H${right}`} />}
        {ticks.map((index) => <text key={dates[index]} x={x[index]} y={H-9}
          textAnchor={index === 0 ? 'start' : index === dates.length-1 ? 'end' : 'middle'}>
          {options.shortLabels?.get(dates[index]) ?? dates[index].slice(0, 7)}
        </text>)}
      </>}
      {bars.map((line, group) => <g key={line.label} data-series={line.tone ?? 'neutral'}>
        {dates.map((day, i) => {
          const value = line.values.get(day)
          if (value == null) return null
          return <rect key={day} x={x[i] + (group - bars.length / 2) * width} y={Math.min(y(0), y(value))}
            width={Math.max(1, width-2)} height={Math.max(1, Math.abs(y(0) - y(value)))} rx={2} fill="currentColor" />
        })}
      </g>)}
      {lines.filter((line) => line.kind !== 'bar').map((line) => plotPaths(dates, x, line, (value) => y(value, line.axis === 'right'))
        .map((path, index) => <path key={`${line.label}:${index}`} className="research-center-line" d={path} data-series={line.tone ?? 'neutral'} />))}
      {anchorX !== undefined && options.anchor && <circle cx={anchorX} cy={y(options.anchor.value)} r={5}
        data-series="valuation" fill="currentColor" className="f10-anchor" />}
      {!spark && active >= 0 && <path className="f10-crosshair" d={`M${x[active]},${top} V${bottom}`} />}
    </svg>
    {!spark && <>
      <figcaption>{lines.map((line) => <span key={line.label} data-series={line.tone ?? 'neutral'}>● {line.label}{line.unit ? ` · ${line.unit}` : ''}</span>)}</figcaption>
      {(options.leftUnit || options.rightUnit) && <small>{[options.leftUnit && `${tr('左轴', 'Left')}: ${options.leftUnit}`, options.rightUnit && `${tr('右轴', 'Right')}: ${options.rightUnit}`].filter(Boolean).join(' · ')}</small>}
      <div className="f10-readout" aria-live="off">
        {active >= 0 ? <>
          <strong>{options.labels?.get(dates[active]) ?? dates[active]}</strong>
          {lines.map((line) => {
            const day = dates[active], value = line.raw?.get(day) ?? line.values.get(day)
            const note = value !== undefined && line.values.get(day) !== value ?
              (line.values.has(day) ? tr('已截断', 'Clipped') : tr('不可绘制', 'Not plotted')) : ''
            return <span key={line.label}>{line.label}: {value === undefined ? '—' : detailed.format(value)}
              {value !== undefined && line.unit ? ` ${line.unit}` : ''}{note && ` · ${note}`}
              {line.sources?.get(day) && <small> · {line.sources.get(day)}</small>}</span>
          })}
        </> : <small>{tr('悬停或按方向键读数；触屏长按后滑动。', 'Hover or use arrow keys. On touch, hold and slide.')}</small>}
      </div>
      {options.note && <small>{options.note}</small>}
    </>}
  </Wrapper>
}
