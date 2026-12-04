import { useState } from 'react'
import { INSTITUTIONAL_API, useResource, type Target } from './contracts'
import { ResourceState, useResearchText } from './shared'

type Market = Target['market'] | 'CRYPTO'
type Window = { count: number; polarity?: number; dispersion?: number; buzz_ratio?: number; buzz_z?: number; sentiment_z?: number }
type Snapshot = {
  scope: string; methodology: string
  market_fear_greed: { score?: number | null; regime: string; coverage: number; available_at?: string;
    percentile_3y?: number; percentile_10y?: number; warnings?: string[];
    factors: Record<string, { value: number; z: number; source: string; available_at: string }> }
  ticker_sentiment?: Record<string, Window> | null
  positioning_flow: { status: string; currency?: string; smart_money_net_flow?: string; retail_net_flow?: string;
    contrary_flow?: boolean; crowded_trade_warning?: boolean; source?: string; available_at?: string; percentiles?: Record<string, number> }
}

export default function Sentiment({ symbol, initialMarket, cryptoCode, mount }: {
  symbol?: Target; initialMarket?: Market; cryptoCode?: string; mount: (indicator: string) => void
}) {
  const { tr, reportTime } = useResearchText()
  const [market, setMarket] = useState<Market>(initialMarket ?? symbol?.market ?? 'US')
  const [revision, refresh] = useState(0)
  const code = market === 'CRYPTO' ? cryptoCode : symbol?.market === market ? symbol.code : undefined
  const query = code ? `?code=${encodeURIComponent(code)}` : ''
  const result = useResource<Snapshot>(`${INSTITUTIONAL_API}/sentiment/${market}${query}`, revision)
  const data = result?.data
  const reading = data?.market_fear_greed
  const number = (value?: number | null, digits = 2) => value == null ? '—' : value.toFixed(digits)
  const rank = (value?: number | null) => value == null ? '—' : `${number(value * 100, 1)}%`
  return <>
    <label>{tr('市场', 'Market')} <select value={market} onChange={(e) => setMarket(e.target.value as Market)}>
      {['US', 'CN', 'HK', 'CRYPTO'].map((item) => <option key={item}>{item}</option>)}
    </select></label>
    <ResourceState result={result} retry={() => refresh(revision + 1)}>
      <h3>{tr('恐贪温度计', 'Fear and greed')} · {data?.scope}</h3>
      {reading?.score == null ? <p>{tr('因子覆盖不足，暂不生成综合分。', 'Insufficient factor coverage for a composite.')}</p> :
        <><meter value={reading.score} min={0} max={100} low={25} high={75} optimum={50} /> {number(reading.score, 1)} / 100 · {reading.regime}</>}
      <p>{tr('因子覆盖', 'Factor coverage')}: {rank(reading?.coverage)} · 3Y {rank(reading?.percentile_3y)} · 10Y {rank(reading?.percentile_10y)}</p>
      {reading?.available_at && <small>{reportTime(reading.available_at)} · {data?.methodology}</small>}
      {!!reading?.warnings?.length && <p role="status">{reading.warnings.join(' · ')}</p>}
      <ul className="research-center-list">{Object.entries(reading?.factors ?? {}).map(([key, item]) => <li key={key}>
        {key} · {number(item.value, 4)} · z {number(item.z)} <small>{item.source} · {reportTime(item.available_at)}</small>
      </li>)}</ul>
      <h3>{tr('双语舆情与分歧', 'Bilingual news sentiment and dispersion')}</h3>
      {data?.ticker_sentiment ? <ul className="research-center-list">{Object.entries(data.ticker_sentiment).map(([hours, item]) => <li key={hours}>
        {hours}h · {tr('样本', 'Stories')}: {item.count} · {tr('极性', 'Polarity')}: {number(item.polarity)} · σ {number(item.dispersion)}
        <small>{tr('热度倍数', 'Buzz ratio')}: {number(item.buzz_ratio)} · z {number(item.buzz_z)} · {tr('情绪 z', 'Sentiment z')}: {number(item.sentiment_z)}</small>
      </li>)}</ul> : <p>{tr('暂无授权舆情样本。', 'No approved news sample.')}</p>}
      <h3>{tr('资金背离与拥挤', 'Positioning and crowded trades')}</h3>
      {data?.positioning_flow.status === 'ready' ? <p>
        {data.positioning_flow.source} · {data.positioning_flow.smart_money_net_flow ?? '—'} / {data.positioning_flow.retail_net_flow ?? '—'} {data.positioning_flow.currency}
        {data.positioning_flow.contrary_flow && ` · ${tr('资金方向相反', 'Opposing flows')}`}
        {data.positioning_flow.crowded_trade_warning && ` · ${tr('交易极度拥挤，警惕流动性踩踏', 'Extreme crowding; liquidity risk')}`}
      </p> : <p>{tr('暂无可用资金与拥挤度数据。', 'No verified positioning or crowding data.')}</p>}
      <div className="research-center-controls">
        {Object.entries({ sent_market_fear_greed: tr('恐贪副图', 'Fear/greed pane'), sent_regimes: tr('情绪背景带', 'Regime ribbon'),
          sent_social_buzz: tr('社交热度柱', 'Social buzz'), sent_ticker_polarity: tr('舆情曲线', 'Polarity curve'),
          sent_market_breadth: tr('市场宽度曲线', 'Market breadth'),
          sent_divergence: tr('背离连线', 'Divergence lines') }).map(([key, label]) =>
          <button className="workspace-tool" type="button" key={key} onClick={() => mount(key)}>{label}</button>)}
      </div>
    </ResourceState>
  </>
}
