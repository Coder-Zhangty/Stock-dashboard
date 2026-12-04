import { Fragment, useState } from 'react'
import { RESEARCH_API, useResource, type Coverage, type Industry, type MacroSeries, type SeriesInfo, type Target } from './contracts'
import { CoverageLine, ResourceState, TrendPlot, useResearchText, type PlotLine } from './shared'

type Mode = 'value' | 'percentile' | 'rebase' | 'yoy' | 'mom'
type Hook = ReturnType<typeof useResource<MacroSeries>>

function earlier(day: string, months: number) {
  const date = new Date(`${day.slice(0, 7)}-01T00:00:00Z`)
  date.setUTCMonth(date.getUTCMonth() - months)
  return date.toISOString().slice(0, 10)
}

function makeLine(data: MacroSeries, mode: Mode, baseline?: string): PlotLine {
  const raw = new Map(data.points.map(({ period_start, value }) => [period_start, Number(value)]))
  const values = new Map<string, number>()
  const { series } = data
  const percent = ['yoy', 'mom'].includes(mode)
  const unit = mode === 'percentile' ? '% rank' : mode === 'rebase' ? '100' : percent ? series.unit === 'percent' ? 'pp' : '%' : series.unit
  for (const point of data.points) {
    const value = Number(point.value)
    let shown: number | undefined = value
    if (mode === 'percentile') shown = point.percentile_3y != null ? Number(point.percentile_3y) : undefined
    if (mode === 'rebase') {
      const base = baseline && raw.get(baseline)
      shown = base && point.period_start >= baseline ? value * 100 / base : undefined
    }
    if (percent) {
      const prior = series.frequency === 'monthly' ? raw.get(earlier(point.period_start, mode === 'yoy' ? 12 : 1)) : undefined
      shown = prior == null ? undefined : series.unit === 'percent' ? value - prior : prior === 0 ? undefined : (value / prior - 1) * 100
    }
    if (shown != null && Number.isFinite(shown)) values.set(point.period_start, shown)
  }
  return { label: series.title, values, unit }
}

export default function Macro({ open, filter }: { open: (target: Target) => void; filter: (industry: string) => void }) {
  const { tr } = useResearchText()
  const [selected, setSelected] = useState(['US.CPI.SA', 'CN.CPI.NSA'])
  const [region, setRegion] = useState('')
  const [frequency, setFrequency] = useState('')
  const [theme, setTheme] = useState('')
  const [mode, setMode] = useState<Mode>('value')
  const [revision, setRevision] = useState(0)
  const params = new URLSearchParams()
  if (region) params.set('region', region)
  if (frequency) params.set('frequency', frequency)
  if (theme) params.set('theme', theme)
  const registry = useResource<{ items: SeriesInfo[]; coverage: Coverage }>(`${RESEARCH_API}/macro/series?${params}`, revision)
  const industries = useResource<{ items: Industry[]; coverage: Coverage }>(`${RESEARCH_API}/industries`, revision)
  const url = (id?: string) => id ? `${RESEARCH_API}/macro/series/${id}/observations` : null
  const first = useResource<MacroSeries>(url(selected[0]), revision)
  const second = useResource<MacroSeries>(url(selected[1]), revision)
  const third = useResource<MacroSeries>(url(selected[2]), revision)
  const fourth = useResource<MacroSeries>(url(selected[3]), revision)
  const queries = [first, second, third, fourth].slice(0, selected.length)
  const data = queries.flatMap((result: Hook) => result?.data ? [result.data] : [])
  const groups = new Map<string, MacroSeries[]>()
  for (const item of data) {
    const key = `${item.series.frequency}:${mode === 'rebase' || mode === 'percentile' ? mode : item.series.unit}`
    groups.set(key, [...(groups.get(key) ?? []), item])
  }
  const retry = () => setRevision(revision + 1)
  return <>
    <div className="research-center-controls">
      <label>{tr('地区', 'Region')} <select value={region} onChange={(e) => setRegion(e.target.value)}>
        <option value="">{tr('全部', 'All')}</option><option>CN</option><option>HK</option><option>US</option></select></label>
      <label>{tr('频率', 'Frequency')} <select value={frequency} onChange={(e) => setFrequency(e.target.value)}>
        <option value="">{tr('全部', 'All')}</option><option value="daily">{tr('日', 'Daily')}</option><option value="monthly">{tr('月', 'Monthly')}</option></select></label>
      <label>{tr('主题', 'Theme')} <select value={theme} onChange={(e) => setTheme(e.target.value)}>
        <option value="">{tr('全部', 'All')}</option><option value="inflation">{tr('通胀', 'Inflation')}</option>
        <option value="rates">{tr('利率', 'Rates')}</option><option value="fx">{tr('汇率', 'FX')}</option>
        <option value="activity">{tr('经济活动', 'Activity')}</option><option value="industry">{tr('行业指数', 'Industry indices')}</option></select></label>
      <label>{tr('口径', 'Display')} <select value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
        <option value="value">{tr('原值', 'Raw')}</option><option value="percentile">{tr('三年分位', '3-year percentile')}</option>
        <option value="rebase">{tr('共同基准 100', 'Common base 100')}</option>
        <option value="yoy">{tr('同比（月频）', 'YoY (monthly)')}</option><option value="mom">{tr('环比（月频）', 'MoM (monthly)')}</option>
      </select></label>
    </div>
    <ResourceState result={registry} retry={retry}>
      <CoverageLine data={registry?.data?.coverage} />
      <div className="research-center-controls">{registry?.data?.items.map((item) => <label key={item.id}>
        <input type="checkbox" disabled={selected.length >= 4 && !selected.includes(item.id)} checked={selected.includes(item.id)}
          onChange={(event) => setSelected(event.target.checked ? [...selected, item.id] : selected.filter((id) => id !== item.id))} /> {item.title}
      </label>)}</div>
    </ResourceState>
    <p className="research-center-muted">{tr('同频率、同单位分组；当前历史版本，不填补缺失期。', 'Grouped by frequency and unit. Current vintage; missing observations are not filled.')}</p>
    <div className="research-center-controls">{selected.map((id) => <button key={id} type="button" className="workspace-tool"
      onClick={() => setSelected(selected.filter((item) => item !== id))}>× {id}</button>)}</div>
    {queries.map((result, index) => <ResourceState key={selected[index]} result={result} retry={retry}>
      <CoverageLine data={result?.data?.coverage} />
    </ResourceState>)}
    {[...groups].map(([key, items]) => {
      const common = items[0].points.find((point) => items.every((item) => item.points.some((row) => row.period_start === point.period_start)))?.period_start
      return <Fragment key={key}><TrendPlot lines={items.map((item) => makeLine(item, mode, common))} /></Fragment>
    })}
    {data.map(({ series, points }) => <details key={series.id}>
      <summary>{series.title} · {series.unit} · {series.seasonal_adjustment ?? series.frequency}</summary>
      <a href={series.url} target="_blank" rel="noopener noreferrer">{series.source}</a>
      <ul className="research-center-list">{points.slice(-12).reverse().map((point) => <li key={point.period_start}>
        {point.period_start} · {point.value} · {point.published_date && `${tr('公布', 'Published')} ${point.published_date} · `}
        {tr('三年分位', '3-year percentile')}: {point.percentile_3y != null
          ? `${Number(point.percentile_3y).toFixed(1)}% (${point.sample_size})` : '—'}
      </li>)}</ul>
    </details>)}
    <h3>{tr('行业与成分', 'Industries and members')}</h3>
    <ResourceState result={industries} retry={retry}>
      <CoverageLine data={industries?.data?.coverage} />
      {industries?.data?.items.map((item) => <details key={item.id}><summary>{item.system} · {item.name}</summary>
        <button type="button" className="workspace-tool" onClick={() => filter(item.id)}>{tr('筛选该行业', 'Screen this industry')}</button>
        <ul className="research-center-list">{item.symbols.map((symbol) => <li key={`${symbol.market}:${symbol.code}`}>
          <button type="button" className="workspace-tool" onClick={() => open(symbol)}>{symbol.code} · {symbol.name}</button>
        </li>)}</ul>
      </details>)}
    </ResourceState>
  </>
}
