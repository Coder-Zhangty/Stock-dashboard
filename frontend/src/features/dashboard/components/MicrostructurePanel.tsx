import { useEffect, useRef, useState } from 'react'
import { ChartNoAxesCombined, Sparkles } from 'lucide-react'
import { useChatContext } from '../../../contexts/ChatContext'
import { useI18n } from '../../../i18n/I18nProvider'
import { requestJson, toErrorMessage } from '../../../services/api'
import { streamJsonLines } from '../../../services/jsonLines'
import type { IndicatorPayload } from '../../../types/indicator'
import type { AgentRole, AgentUpdate, PatternMatching } from '../../../types/microstructure'
import type { Adjustment } from '../../../types/research'
import type { Broker } from '../../../types/trading'
import type { Timeframe } from '../chartPeriods'
import { STUDIO_HEADERS } from '../useIndicatorStudio'
import { MICRO, type useMicrostructure } from '../useMicrostructure'
import type { WorkspaceSymbol } from '../workspacePreferences'

const ROLES: AgentRole[] = ['technical_agent', 'fundamental_macro_agent', 'red_team_risk_agent']

export default function MicrostructurePanel({ tool, symbol, timeframe, adjustment, indicators, broker, onProjection, onSymbol, beginRange }: {
  tool: ReturnType<typeof useMicrostructure>; symbol: WorkspaceSymbol; timeframe: Timeframe; adjustment?: Adjustment
  indicators: IndicatorPayload[]; broker: Broker; onProjection: (result: PatternMatching) => void; onSymbol: (symbol: WorkspaceSymbol) => void
  beginRange: () => void
}) {
  const { t, locale } = useI18n()
  const { isLoggedIn, activeModel, permissions } = useChatContext()
  const [lookback, setLookback] = useState('30')
  const [matches, setMatches] = useState('20')
  const [analogBusy, setAnalogBusy] = useState(false)
  const [reviewBusy, setReviewBusy] = useState(false)
  const [analogError, setAnalogError] = useState('')
  const [reviewError, setReviewError] = useState('')
  const [replies, setReplies] = useState<Partial<Record<AgentRole, AgentUpdate>>>({})
  const analogRequest = useRef<AbortController | null>(null)
  const reviewRequest = useRef<AbortController | null>(null)
  const fmt = new Intl.NumberFormat(locale, { maximumFractionDigits: 4 })
  const vol = new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 2 })
  const pct = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 })
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' })
  const { code, market } = symbol
  const supportedOptions = !symbol.expression && (market === 'US' || market === 'CRYPTO' && /^(BTC|ETH)-USD$/.test(code))

  useEffect(() => () => { analogRequest.current?.abort(); reviewRequest.current?.abort() }, [])

  async function analog() {
    if (analogBusy) return
    const controller = new AbortController()
    analogRequest.current = controller
    setAnalogBusy(true)
    setAnalogError('')
    try {
      const result = await requestJson<PatternMatching>(`${MICRO}/analogs`, {
        method: 'POST', headers: STUDIO_HEADERS, body: JSON.stringify({
          market, symbol: code, timeframe, adjustment, lookback_bars: Number(lookback), top_k: Number(matches),
        }), signal: controller.signal,
      })
      if (!controller.signal.aborted) { tool.setProjection(result); onProjection(result) }
    } catch (cause) {
      if (!controller.signal.aborted) setAnalogError(toErrorMessage(cause))
    } finally {
      if (!controller.signal.aborted) setAnalogBusy(false)
    }
  }

  async function review() {
    if (reviewBusy) return
    const controller = new AbortController()
    reviewRequest.current = controller
    setReviewBusy(true)
    setReviewError('')
    setReplies({})
    const active = Object.fromEntries(indicators.flatMap((item) => item.plots.map((plot) => [
      `${item.instance_id ?? item.indicator_id}.${plot.id}`, plot.data.at(-2),
    ])).filter(([, value]) => typeof value === 'number' || typeof value === 'boolean').slice(0, 35))
    const profile = tool.profile ? { poc: tool.profile.poc_price, vah: tool.profile.vah_price, val: tool.profile.val_price } : {}
    const w = tool.optionWall
    const options = w ? Object.fromEntries(Object.entries({ call_wall: w.call_wall, put_wall: w.put_wall,
      zero_gamma: w.zero_gamma, max_pain: w.max_pain }).filter(([, value]) => value != null)) : {}
    try {
      await streamJsonLines<AgentUpdate>(`${MICRO}/review`, { method: 'POST', headers: STUDIO_HEADERS, signal: controller.signal,
        body: JSON.stringify({ symbol: code, market, timeframe, adjustment, model: activeModel, locale, indicators: active, profile, options, broker }),
      }, (update) => setReplies((old) => ({ ...old, [update.role]: update })))
    } catch (cause) {
      if (!controller.signal.aborted) setReviewError(toErrorMessage(cause))
    } finally {
      if (!controller.signal.aborted) setReviewBusy(false)
    }
  }

  return <div className="workspace-studio advanced-panel">
    <section className="studio-section">
      <h3>{t('micro.profile')}</h3>
      <div className="studio-actions">
        {(['off', 'visible', 'fixed'] as const).map((mode) => <button key={mode} className="workspace-tool"
          aria-pressed={tool.profileMode === mode} type="button" onClick={() => mode === 'fixed' ? beginRange() : (
            tool.cancelRange(), tool.setProfileMode(mode)
          )}>{t(`micro.profile.${mode}`)}</button>)}
      </div>
      <label className="studio-field">{t('micro.bins')}<select value={tool.count} onChange={(event) => tool.setCount(Number(event.target.value))}>
        {[18, 28, 42, 64, 100, 150, 200, 300].map((value) => <option key={value}>{value}</option>)}
      </select></label>
      {tool.selecting && <p role="status">{t(tool.anchor ? 'micro.second' : 'micro.first')}</p>}
      {tool.profile && <>
        <p>{t(`micro.${tool.profile.method}`)} · VA {pct.format(tool.profile.value_area)}
          {' · '}{t('micro.totalVolume')} {vol.format(tool.profile.total_volume)}</p>
        <dl className="micro-metrics">
          <div><dt>POC</dt><dd>{fmt.format(tool.profile.poc_price)}</dd></div>
          <div><dt>VAH</dt><dd>{fmt.format(tool.profile.vah_price)}</dd></div>
          <div><dt>VAL</dt><dd>{fmt.format(tool.profile.val_price)}</dd></div>
        </dl>
        <details>
          <summary>{t('micro.nodes')}</summary>
          {tool.profile.bins.filter((bin) => bin.node_type === 'HVN' || bin.node_type === 'LVN').map((bin) => <p key={bin.price_low}>
            {bin.node_type} · {fmt.format(bin.price_low)}–{fmt.format(bin.price_high)} · {vol.format(bin.buy_vol + bin.sell_vol)}</p>)}
        </details>
      </>}
    </section>
    <section className="studio-section">
      <h3>{t('micro.flow')}</h3>
      <label className="studio-refine"><input type="checkbox" disabled={!!symbol.expression} checked={tool.showCvd}
        onChange={(event) => tool.setCvd(event.target.checked)} />{t('micro.cvd')}</label>
      {(['CRYPTO', 'US'].includes(market)) && <label className="studio-field">{t('micro.flowSource')}<select value={tool.flowMode}
        onChange={(event) => tool.setFlowMode(event.target.value as typeof tool.flowMode)}>
        <option value="minutes">{t(code.endsWith('-USDT') ? 'micro.minute_taker' : 'micro.minute_estimate')}</option>
        <option value="ticks">{t('micro.aggressor')}</option>
      </select></label>}
      {tool.flowError && <p role="alert" className="studio-error">{tool.flowError}</p>}
      {tool.showCvd && tool.flow && <p>{tool.flow.source} · {t(`micro.${tool.flow.method}`)} · {tool.flow.bars.length}
        {tool.flow.partial && ` · ${t('micro.partial')}`}</p>}
      {tool.showCvd && tool.flow?.bars.length === 0 && <p role="status">{t('micro.noFlow')}</p>}
      {tool.showCvd && tool.flow?.bars.at(-1) && <dl className="micro-metrics">
        <div><dt>CVD</dt><dd>{vol.format(tool.flow.bars.at(-1)!.cvd)}</dd></div>
        <div><dt>Δ</dt><dd>{vol.format(tool.flow.bars.at(-1)!.delta)}</dd></div>
      </dl>}
    </section>
    <section className="studio-section">
      <h3>{t('micro.options')}</h3>
      <label className="studio-refine"><input type="checkbox" disabled={!supportedOptions} checked={tool.showOptions}
        onChange={(event) => tool.setShowOptions(event.target.checked)} />{t('micro.options')}</label>
      {!supportedOptions && <p>{t('micro.optionsCoverage')}</p>}
      {tool.showOptions && <p>{t('micro.gammaModel')}</p>}
      {tool.optionsError && <p role="alert" className="studio-error">{tool.optionsError}</p>}
      {tool.options && tool.optionWall && tool.showOptions && <>
        <p>{tool.options.source} · {date.format(tool.options.observed_at)}</p>
        <label className="studio-field">{t('micro.expiry')}<select value={tool.optionWall.expiration} onChange={(event) => tool.setExpiry(event.target.value)}>
          {tool.options.expirations.map((item) => <option key={item.expiration} value={item.expiration}>{date.format(new Date(item.expiration))}</option>)}
        </select></label>
        <dl className="micro-metrics">
          {(['call_wall', 'put_wall', 'zero_gamma', 'max_pain', 'net_gex'] as const).map((key) => <div key={key}>
            <dt>{t(`micro.${key}`)}</dt><dd>{tool.optionWall![key] == null ? '—' : vol.format(tool.optionWall![key]!)}</dd>
          </div>)}
        </dl>
        <details><summary>{t('micro.strikes')}</summary><div className="studio-fills micro-strikes">
          <table><thead><tr><th>Strike</th><th>Call OI</th><th>Put OI</th><th>Net GEX</th></tr></thead>
            <tbody>{tool.optionWall.strikes.map((strike) => <tr key={strike.strike}>
              <td>{fmt.format(strike.strike)}</td><td>{vol.format(strike.call_oi)}</td><td>{vol.format(strike.put_oi)}</td>
              <td>{vol.format(strike.call_gex + strike.put_gex)}</td>
            </tr>)}</tbody>
          </table>
        </div></details>
      </>}
    </section>
    <form className="studio-section" onSubmit={(event) => { event.preventDefault(); void analog() }}>
      <h3>{t('micro.analogs')}</h3>
      <div className="studio-settings">
        <label className="studio-field">{t('micro.lookback')}<input type="number" min={12} max={80} required value={lookback} onChange={(event) => setLookback(event.target.value)} /></label>
        <label className="studio-field">Top K<input type="number" min={3} max={30} required value={matches} onChange={(event) => setMatches(event.target.value)} /></label>
      </div>
      <button className="workspace-tool studio-primary" type="submit" disabled={analogBusy || !!symbol.expression}>
        <ChartNoAxesCombined size={14} />{t(analogBusy ? 'studio.running' : 'micro.search')}</button>
      {analogError && <p role="alert" className="studio-error">{analogError}</p>}
      {tool.projection && <>
        <p>{t('micro.sample')}: {tool.projection.top_matches_count} · {t('micro.universe')}: {tool.projection.universe_size}</p>
        <label className="studio-refine"><input type="checkbox" checked={tool.showCone} onChange={(event) => {
          tool.setShowCone(event.target.checked)
          if (event.target.checked) onProjection(tool.projection!)
        }} />{t('micro.cone')}</label>
        <dl className="micro-metrics">
          {tool.projection.horizons.map((item) => <div key={item.forward_bars}><dt>+{item.forward_bars}</dt>
            <dd>{pct.format(item.win_rate_forward)} ↑ / {pct.format(item.median_return)}</dd></div>)}
        </dl>
        <details><summary>{t('micro.matches')}</summary>
          {tool.projection.matches.map((match) => <button type="button" className="workspace-tool micro-match"
            key={`${match.market}:${match.symbol}:${match.start}`} onClick={() => onSymbol({ market: match.market, code: match.symbol })}>
            {match.symbol} · {new Date(match.start).toISOString().slice(0, 10)} · {pct.format(match.similarity)}
          </button>)}
        </details>
      </>}
    </form>
    <section className="studio-section">
      <h3>{t('micro.review')}</h3>
      <button className="workspace-tool studio-primary" type="button" disabled={reviewBusy || !isLoggedIn || !permissions.allowAgentMode || !!symbol.expression}
        onClick={() => void review()}><Sparkles size={14} />{t(reviewBusy ? 'studio.running' : 'micro.review')}</button>
      {!isLoggedIn && <p>{t('micro.login')}</p>}
      {broker !== 'PAPER' && <p>{t('micro.portfolioContext')}</p>}
      {reviewError && <p role="alert" className="studio-error">{reviewError}</p>}
      {ROLES.map((role) => {
        const item = replies[role]
        return <article className="alert-card" key={role}>
          <strong>{t(`micro.${role}`)}</strong>
          {item?.error && <p className="studio-error">{item.error}</p>}
          {item?.review && <>
            <p>{t(`micro.bias.${item.review.bias}`)}{item.review.score != null && ` · ${item.review.score} / 100`}</p>
            <p>{item.review.summary}</p>
            {item.review.invalidation_price != null && <p>{t('micro.invalidation')} · {fmt.format(item.review.invalidation_price)}</p>}
            {item.review.key_risks.map((risk, index) => <p key={index}>• {risk}</p>)}
          </>}
        </article>
      })}
    </section>
  </div>
}
