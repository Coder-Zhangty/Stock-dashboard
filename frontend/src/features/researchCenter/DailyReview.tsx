import { useState } from 'react'
import { RESEARCH_API, useResource, type Target } from './contracts'
import { ResourceState, useResearchText } from './shared'

type Review = {
  session_date: string; state: string; observed_at: string; index_source: string; limit_source: string
  indices: { code: string; close: string; return_pct: string; above: Record<string, boolean | null> }[]
  limit_counts: Record<string, number | null>; previous_dates: string[]; gaps: string[]
  breadth?: { up: number; down: number; flat: number; count: number; as_of: string; source: string } | null
  session_metrics?: { source: string; method_version: string; as_of: string; url: string; turnover_cny: string | null
    turnover_vs_prior: Record<string, { count: number; mean: string | null; ratio: string | null }>
    margin_balance_cny: string | null; breadth: { up: number; down: number; flat: number; unknown: number; count: number } | null }[]
  industry_flows?: { name: string; source: string; as_of: string; url: string; method_version?: string; net_flow_cny?: string | null }[]
  dragon_tiger?: Review['industry_flows']
  previous_limit_up_followthrough?: { date: string; count: number; total: number; mean_pct: string | null } | null
  industry_groups: { industry: string; tier: string; size: number; prior: (number | null)[]; ladder: Record<string, number>
    members: { code: string; name: string; streak: number; seal?: string }[] }[]
}
const INDEX_LABELS: Record<string, [string, string]> = {
  sh000001: ['上证指数', 'Shanghai Composite'], sz399001: ['深证成指', 'Shenzhen Component'],
  sz399006: ['创业板指', 'ChiNext'], sh000300: ['沪深 300', 'CSI 300'], sh000688: ['科创 50', 'STAR 50'],
}

export default function DailyReview({ open }: { open: (target: Target) => void }) {
  const { tr, reportTime, locale } = useResearchText()
  const format = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })
  const [day, setDay] = useState('')
  const [revision, setRevision] = useState(0)
  const state = useResource<Review>(`${RESEARCH_API}/reviews/daily${day ? `?session_date=${encodeURIComponent(day)}` : ''}`, revision)
  const result = state?.data
  const labels: Record<string, string> = {
    up: tr('涨停', 'Limit-up'), down: tr('跌停', 'Limit-down'), failed: tr('炸板', 'Failed limits'),
    persistent: tr('连续集中', 'Concentrated across sessions'), today: tr('今日集中', 'Concentrated today'),
    scattered: tr('零散', 'Scattered'), single: tr('单只', 'Single'), unknown: tr('连续性未核实', 'Persistence unverified'),
    market_breadth_unverified: tr('全市场涨跌面尚无核准覆盖', 'Market breadth coverage unverified'),
    turnover_source_unverified: tr('成交额口径尚未核准', 'Turnover coverage unverified'),
    margin_source_unverified: tr('两融数据未覆盖', 'Margin coverage unavailable'),
    capital_flow_unverified: tr('行业资金数据未覆盖', 'Fund flow coverage unavailable'),
    indices_incomplete: tr('部分指数数据缺失', 'Some index data is missing'),
    limit_pool_incomplete: tr('涨跌停或炸板池未完整取得', 'Limit pools incomplete'),
  }
  const reload = () => setRevision((current) => current + 1)
  return <section className="deep-research">
    <h3>{tr('A 股每日复盘', 'A-share daily review')}</h3>
    <div className="research-center-controls">
      <label>{tr('交易日', 'Trading date')} <input type="date" value={day} onChange={(event) => setDay(event.currentTarget.value)} /></label>
      <button type="button" className="workspace-tool" onClick={reload}>{tr('刷新', 'Refresh')}</button>
    </div>
    <ResourceState result={state} retry={reload}>
      {result && <>
        <p>{result.session_date} · {result.state === 'closed' ? tr('收盘', 'Closed') : tr('暂定', 'Provisional')}
          {' · '}{reportTime(result.observed_at)}</p>
        <div className="research-center-scroll"><table><thead><tr>
          <th>{tr('指数', 'Index')}</th><th>{tr('收盘或最新', 'Close or latest')}</th><th>{tr('涨跌幅', 'Return')}</th>
          <th>MA20</th><th>MA60</th><th>MA250</th>
        </tr></thead><tbody>{result.indices.map((row) => <tr key={row.code}>
          <td>{INDEX_LABELS[row.code] ? tr(...INDEX_LABELS[row.code]) : row.code}</td>
          <td>{Number(row.close).toFixed(2)}</td><td>{Number(row.return_pct).toFixed(2)}%</td>
          {['20','60','250'].map((key) => <td key={key}>{row.above[key] == null ? '—' : row.above[key] ? tr('线上', 'Above') : tr('不高于', 'At or below')}</td>)}
        </tr>)}</tbody></table></div>
        <small>{tr('来源', 'Source')}: {result.index_source}</small>
        {result.breadth && <p>{tr('沪深 A 股行情样本', 'Observed Shanghai/Shenzhen A-share sample')} ({result.breadth.count}) ·{' '}
          {tr('上涨', 'Advancing')}: {result.breadth.up} · {tr('下跌', 'Declining')}: {result.breadth.down} ·{' '}
          {tr('平盘', 'Unchanged')}: {result.breadth.flat} · {result.breadth.source} · {reportTime(result.breadth.as_of)}</p>}
        {result.session_metrics?.map((item) => <section className="deep-research-proof" key={`${item.source}:${item.method_version}`}>
          <h4>{tr('已核准收盘数据', 'Approved closing data')}</h4>
          <small><a href={item.url} target="_blank" rel="noopener noreferrer">{item.source}</a> · {item.method_version} · {reportTime(item.as_of)}</small>
          {item.breadth && <p>{tr('沪深全 A 股（含未分类）', 'All Shanghai/Shenzhen A shares, including unclassified')} ({item.breadth.count}) ·{' '}
            {tr('涨／跌／平／未分类', 'Up / down / flat / unclassified')}: {item.breadth.up} / {item.breadth.down} / {item.breadth.flat} / {item.breadth.unknown}</p>}
          <p>{tr('成交额', 'Turnover')}: {item.turnover_cny == null ? '—' : `${format.format(Number(item.turnover_cny))} CNY`}
            {' · '}{tr('两融余额', 'Margin balance')}: {item.margin_balance_cny == null ? '—' : `${format.format(Number(item.margin_balance_cny))} CNY`}</p>
          {item.turnover_cny != null && <ul>{Object.entries(item.turnover_vs_prior).map(([window, value]) =>
            <li key={window}>{tr('相对前期成交额', 'Turnover versus prior average')} ({value.count}/{window}):{' '}
              {value.ratio == null ? '—' : `${format.format(Number(value.ratio))} ×`}</li>)}</ul>}
        </section>)}
        {([{ label: tr('行业资金净流', 'Industry net flows'), items: result.industry_flows },
          { label: tr('龙虎榜已披露条目', 'Disclosed Dragon and Tiger entries'), items: result.dragon_tiger }] as const)
          .map(({ label, items }) => !!items?.length && <details key={label}>
            <summary>{label} ({items.length})</summary>
            <ul>{items.map((row, i) => <li key={`${row.source}:${row.url}:${i}`}>
              <a href={row.url} target="_blank" rel="noopener noreferrer">{row.name}</a> · {row.source} · {reportTime(row.as_of)}
              {row.method_version && ` · ${row.method_version}`}{row.net_flow_cny != null && ` · ${format.format(Number(row.net_flow_cny))} CNY`}
            </li>)}</ul>
          </details>)}
        {result.previous_limit_up_followthrough && <p>{tr('上一交易日涨停股表现', 'Previous session limit-up follow-through')} ·{' '}
          {result.previous_limit_up_followthrough.date} · {tr('可比样本', 'Comparable')} {result.previous_limit_up_followthrough.count}/
          {result.previous_limit_up_followthrough.total} · {tr('平均', 'Mean')}{' '}
          {result.previous_limit_up_followthrough.mean_pct == null ? '—' : `${Number(result.previous_limit_up_followthrough.mean_pct).toFixed(2)}%`}</p>}
        <p>{Object.entries(result.limit_counts).map(([kind, count]) => `${labels[kind] ?? kind}: ${count ?? '—'}`).join(' · ')}
          {' · '}{result.limit_source}</p>
        {result.industry_groups.map((row) => <details key={row.industry}>
          <summary>{row.industry} · {labels[row.tier]} · {row.size} · {tr('前两交易日', 'Prior sessions')}:
            {' '}{row.prior.map((value) => value ?? '—').join(' / ')}</summary>
          <p>{Object.entries(row.ladder).map(([height, count]) => `${height} × ${count}`).join(' · ')}</p>
          <ul>{row.members.map((member) => <li key={member.code}><button type="button" className="workspace-tool"
            onClick={() => open({ market: 'CN', code: member.code })}>{member.code} · {member.name}</button>
            {' · '}{member.streak} {member.seal}</li>)}</ul>
        </details>)}
        <ul>{result.gaps.map((gap) => <li key={gap}>{labels[gap] ?? gap}</li>)}</ul>
      </>}
    </ResourceState>
  </section>
}
