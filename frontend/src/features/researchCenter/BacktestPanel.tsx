import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, usePrivateResource as useResource, type Target } from './contracts'
import { TrendPlot, useResearchText } from './shared'

const PATH = `${RESEARCH_API}/backtests`
const ACTIVE = new Set(['queued', 'running', 'cancel_requested'])
type Run = { run_id: string; as_of: string; status: string; archive_removed_reason?: string | null }
type Spec = { instrument: Target; start: string; end: string; strategy: string; capital: string; fee_bps: string;
  slippage_bps: string; fast: number; slow: number }
type Plan = { spec: Spec; digest: string; rules_version: string; benchmark: string; assumptions: string[] }
type DraftRoute = { profileId: string; revision: number; protocol: string; model: string }
type Draft = { state: 'review'; plan: Plan } | { state: 'unsupported' | 'needs_input'; issues: string[] }
type Study = { as_of: string; plan: Plan; result: {
  total_return: string; benchmark_return: string; max_drawdown: string; zero_cost_total_return: string; net_cost_drag: string
  monthly: Record<string, string>; annual: Record<string, string>; open_position: boolean
  fills: { date: string; signal_date: string; side: string; price: string; fee: string; quantity: string }[]
  points: { date: string; equity: string; benchmark_equity: string; drawdown?: string }[]
  robustness?: {
    segments: { start: string; end: string; return: string }[]
    neighborhood: { fast: number; slow: number; return: string | null }[]
    bootstrap: { lower: number; upper: number; seed: number; block_days: number; trials: number }
  }
} }

export default function BacktestPanel({ symbol, initialRun, readOnly, allowDraft }: {
  symbol: Target; initialRun?: string; readOnly?: boolean; allowDraft?: boolean
}) {
  const { tr, reportTime } = useResearchText()
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [strategy, setStrategy] = useState('ma_cross')
  const [capital, setCapital] = useState('100000')
  const [fast, setFast] = useState('20')
  const [slow, setSlow] = useState('60')
  const [fee, setFee] = useState('2.5')
  const [slippage, setSlippage] = useState('5')
  const [plan, setPlan] = useState<Plan>()
  const [draftOpen, setDraftOpen] = useState(false)
  const [instructions, setInstructions] = useState('')
  const [consent, setConsent] = useState(false)
  const [draftIssue, setDraftIssue] = useState<{ state: string; issues: string[] }>()
  const route = useResource<DraftRoute>(draftOpen && allowDraft && !readOnly ? `${PATH}/draft-route` : null)
  const [active, setActive] = useState(initialRun ?? '')
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<Study | null>()
  const [status, setStatus] = useState('')
  const [archiveRemoved, setArchiveRemoved] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const writes = useRef<AbortController | null>(null)
  const key = useRef('')
  const history = useResource<{ items: Run[] }>(`${RESEARCH_API}/runs?${new URLSearchParams({ ...symbol, kind: 'backtest' })}`, revision)
  useEffect(() => () => writes.current?.abort(), [])
  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    let reading = false
    async function poll() {
      if (reading || document.visibilityState === 'hidden') return
      reading = true
      try {
        const data = await requestJson<{ run: Run; result: Study | null }>(`${PATH}/runs/${active}`, { signal: controller.signal, cache: 'no-store' })
        if (controller.signal.aborted) return
        setStatus(data.run.status)
        setResult(data.result)
        setArchiveRemoved(!!data.run.archive_removed_reason)
        if (!ACTIVE.has(data.run.status)) {
          window.clearInterval(timer)
          setRevision((previous) => previous + 1)
        }
      } catch (cause) {
        if (!controller.signal.aborted) {
          setError('read')
          if (cause instanceof ApiError && [401, 403, 404, 410].includes(cause.status)) window.clearInterval(timer)
        }
      } finally { reading = false }
    }
    const timer = window.setInterval(() => void poll(), 1800)
    void poll()
    return () => { window.clearInterval(timer); controller.abort() }
  }, [active])

  async function write<T>(path: string, body?: object) {
    if (writes.current) return null
    const request = new AbortController()
    writes.current = request
    setBusy(true)
    setError('')
    try {
      return await requestJson<T>(path, { method: 'POST', headers: { ...WORKSPACE_HEADERS, ...(key.current ? { 'Idempotency-Key': key.current } : {}) },
        signal: request.signal, cache: 'no-store', body: body && JSON.stringify(body) })
    } catch {
      if (!request.signal.aborted) setError('write')
      return null
    } finally {
      if (!request.signal.aborted) setBusy(false)
      writes.current = null
    }
  }
  async function prepare(event: FormEvent) {
    event.preventDefault()
    const data = await write<Plan>(`${PATH}/plan`, { instrument: symbol, start, end, capital, strategy,
      fast: Number(fast), slow: Number(slow), fee_bps: fee, slippage_bps: slippage })
    if (data) { setPlan(data); setDraftIssue(undefined); key.current = '' }
  }
  async function draft(event: FormEvent) {
    event.preventDefault()
    if (!consent || !route?.data || writes.current) return
    setPlan(undefined)
    setDraftIssue(undefined)
    key.current = ''
    setConsent(false)
    const result = await write<Draft>(`${PATH}/draft`, { instrument: symbol, instructions, route: route.data, confirm_external: true })
    if (result?.state === 'review') setPlan(result.plan)
    else if (result) setDraftIssue(result)
  }
  async function run() {
    if (!plan) return
    key.current ||= crypto.randomUUID()
    const row = await write<Run>(`${PATH}/runs`, { spec: plan.spec, plan_digest: plan.digest })
    if (row) { key.current = ''; setActive(row.run_id); setResult(null); setStatus(row.status); setArchiveRemoved(false); setPlan(undefined) }
  }
  const pct = (value: number | string | null) => value == null ? '—' : `${(Number(value) * 100).toFixed(2)}%`
  const pending = ACTIVE.has(status)
  const strategies: Record<string, string> = {
    buy_hold: tr('买入持有', 'Buy and hold'), ma_cross: tr('双均线', 'MA crossover'), rsi_reversion: 'RSI', rsrs: 'RSRS',
  }
  const issues: Record<string, string> = {
    start: tr('明确的起始日期', 'An exact start date'), end: tr('明确的结束日期', 'An exact end date'), strategy: tr('策略', 'Strategy'),
    instrument_or_pool: tr('其他标的或股票池', 'Another instrument or universe'), short_or_leverage: tr('做空或杠杆', 'Shorting or leverage'),
    non_daily: tr('非日线行情', 'Non-daily bars'), market_rules: tr('额外市场规则', 'Additional execution rules'),
    strategy_or_parameters: tr('策略或参数', 'Strategy or parameters'), benchmark: tr('替代基准', 'Alternative benchmark'),
    price_basis: tr('不同复权方式', 'Different price adjustment'), other: tr('其余条件', 'Other requirements'),
  }
  return <section className="deep-research">
    <h3>{tr('规则化策略回测', 'Rule-based backtest')}</h3>
    <p>{tr('美股日线、做多、确认信号后的下一开盘撮合。结果为历史模拟。', 'US daily, long-only; confirmed signals execute at the following open. Historical simulation.')}</p>
    {!readOnly && allowDraft && <details onToggle={(event) => setDraftOpen(event.currentTarget.open)}>
      <summary>{tr('用自然语言起草计划', 'Draft a plan using natural language')}</summary>
      {draftOpen && <form className="deep-research" onSubmit={(event) => void draft(event)}>
        <label>{tr('回测要求（请写明日期和策略）', 'Simulation requirements (include dates and strategy)')}
          <textarea required minLength={10} maxLength={1200} value={instructions} disabled={busy}
            onChange={(event) => { setInstructions(event.currentTarget.value); setConsent(false); setPlan(undefined); setDraftIssue(undefined) }} />
        </label>
        {route?.data ? <label><input type="checkbox" checked={consent} disabled={busy || pending}
          onChange={(event) => setConsent(event.currentTarget.checked)} />
          {tr('同意将上方文字及标的发送到', 'Send the text above and the symbol to')} {route.data.model} ({route.data.protocol})</label> :
          <p role="status">{route?.error ? tr('当前没有已配置的云端研究线路。', 'No cloud research route is configured.') :
            tr('正在核对云端研究线路…', 'Checking the cloud research route…')}</p>}
        <div><button type="submit" className="workspace-tool" disabled={!consent || !route?.data || busy || pending}>
          {tr('确认发送，生成草稿', 'Confirm send and draft')}</button></div>
        {draftIssue && <p role="status">{draftIssue.state === 'needs_input' ? tr('请补充', 'Please specify') :
          tr('当前规则不支持', 'Current rules do not support')}: {draftIssue.issues.map((key) => issues[key] ?? key).join(' · ')}</p>}
      </form>}
    </details>}
    {!readOnly && <form className="research-center-controls" onSubmit={(event) => void prepare(event)} onChange={() => { setPlan(undefined); key.current = '' }}>
      <label>{tr('起始', 'Start')} <input required type="date" value={start} onChange={(event) => setStart(event.currentTarget.value)} /></label>
      <label>{tr('结束', 'End')} <input required type="date" value={end} onChange={(event) => setEnd(event.currentTarget.value)} /></label>
      <label>{tr('策略', 'Strategy')} <select value={strategy} onChange={(event) => setStrategy(event.currentTarget.value)}>
        <option value="buy_hold">{tr('买入持有', 'Buy and hold')}</option><option value="ma_cross">{tr('双均线', 'MA crossover')}</option>
        <option value="rsi_reversion">RSI</option><option value="rsrs">RSRS</option></select></label>
      {strategy === 'ma_cross' && <><label>{tr('快线', 'Fast')} <input type="number" required min={2} max={80} value={fast}
        onChange={(event) => setFast(event.currentTarget.value)} /></label><label>{tr('慢线', 'Slow')} <input type="number" required min={3} max={240}
        value={slow} onChange={(event) => setSlow(event.currentTarget.value)} /></label></>}
      <label>{tr('本金 USD', 'Capital USD')} <input type="number" min="0.01" step="0.01" required value={capital}
        onChange={(event) => setCapital(event.currentTarget.value)} /></label>
      <label>{tr('费率（基点）', 'Fee (bps)')} <input type="number" min={0} max={500} step="any" required value={fee}
        onChange={(event) => setFee(event.currentTarget.value)} /></label>
      <label>{tr('滑点（基点）', 'Slippage (bps)')} <input type="number" min={0} max={500} step="any" required value={slippage}
        onChange={(event) => setSlippage(event.currentTarget.value)} /></label>
      <button type="submit" className="workspace-tool" disabled={busy || pending}>{tr('验证并预览计划', 'Validate and preview plan')}</button>
    </form>}
    {plan && <div><p>{plan.rules_version} · {tr('基准', 'Benchmark')}: {plan.benchmark}</p>
      <p>{plan.spec.instrument.market}:{plan.spec.instrument.code} · {plan.spec.start} → {plan.spec.end} · {strategies[plan.spec.strategy]}
        {plan.spec.strategy === 'ma_cross' && ` (${plan.spec.fast}/${plan.spec.slow})`} · {tr('本金', 'Capital')} {plan.spec.capital} USD ·{' '}
        {tr('费率', 'Fees')} {plan.spec.fee_bps} bp · {tr('滑点', 'Slippage')} {plan.spec.slippage_bps} bp</p>
      <p>{tr('使用前复权价格模拟，期末未平仓按最后收盘价估值。', 'Uses normalized forward-adjusted prices; remaining positions are marked at the last close.')}</p>
      <button type="button" className="workspace-tool" disabled={busy || pending} onClick={() => void run()}>{tr('确认执行回测', 'Confirm and run')}</button></div>}
    <label>{tr('历史回测', 'Run history')} <select value={active} disabled={busy || pending} onChange={(event) => {
      setActive(event.currentTarget.value); setResult(null); setStatus(''); setError(''); setArchiveRemoved(false)
    }}><option value="">—</option>
      {active && !history?.data?.items.some((item) => item.run_id === active) && <option value={active}>{tr('当前运行', 'Current run')}</option>}
      {history?.data?.items.map((item) => <option key={item.run_id} value={item.run_id}>{reportTime(item.as_of)} · {item.status}</option>)}
    </select></label>
    {pending && <div role="status">{tr('回测进行中…', 'Backtest running…')} <button className="workspace-tool" type="button" disabled={busy || status === 'cancel_requested'}
      onClick={() => void write<Run>(`${RESEARCH_API}/runs/${active}/cancel`).then((value) => { if (value) setStatus(value.status) })}>
      {tr('取消', 'Cancel')}</button></div>}
    {(error || status === 'failed') && <p role="alert">{error === 'read' ? tr('无法读取任务。', 'Could not read run.') :
      tr('无法完成回测，请核对区间、策略预热和行情覆盖。', 'Backtest did not complete. Check range, warmup and quote coverage.')}</p>}
    {archiveRemoved && <p role="status">{tr('归档因到期、授权变更或校验失败不可读取。', 'The archive is unavailable after expiry, permission changes, or a verification failure.')}</p>}
    {result && <>
      <p>{tr('策略收益', 'Strategy return')} {pct(result.result.total_return)} · {tr('基准', 'Benchmark')} {pct(result.result.benchmark_return)} ·
        {tr('最大回撤', 'Maximum drawdown')} {pct(result.result.max_drawdown)}</p>
      <p>{tr('零成本收益', 'Zero-cost return')} {pct(result.result.zero_cost_total_return)} · {tr('成本差', 'Cost drag')} {pct(result.result.net_cost_drag)}</p>
      <TrendPlot options={{ title: tr('策略与基准净值', 'Strategy and benchmark equity'), leftUnit: 'USD' }} lines={[
        { label: tr('策略净值', 'Strategy equity'), unit: 'USD', tone: 'revenue',
          values: new Map(result.result.points.map((point) => [point.date, Number(point.equity)])) },
        { label: result.plan.benchmark, unit: 'USD', tone: 'valuation',
          values: new Map(result.result.points.map((point) => [point.date, Number(point.benchmark_equity)])) },
      ]} />
      {result.result.points.some((point) => point.drawdown != null) && <TrendPlot
        options={{ title: tr('回撤', 'Drawdown'), leftUnit: '%' }}
        lines={[{ label: tr('回撤', 'Drawdown'), unit: '%', tone: 'valuation',
          values: new Map(result.result.points.flatMap((point) => point.drawdown == null ? [] : [[point.date, 100 * Number(point.drawdown)]])) }]} />}
      <details><summary>{tr('逐日净值', 'Daily equity table')}</summary>
        <div className="research-center-table-wrap"><table className="research-center-table">
          <thead><tr><th>{tr('交易日', 'Session')}</th><th>{tr('策略', 'Strategy')}</th><th>{result.plan.benchmark}</th>
            <th>{tr('回撤', 'Drawdown')}</th></tr></thead>
          <tbody>{result.result.points.map((point) => <tr key={point.date}><td>{point.date}</td>
            <td>{Number(point.equity).toFixed(2)}</td><td>{Number(point.benchmark_equity).toFixed(2)}</td>
            <td>{pct(point.drawdown ?? null)}</td></tr>)}</tbody>
        </table></div></details>
      <details><summary>{tr('每月与年度收益', 'Monthly and annual returns')}</summary>
        {[result.result.annual, result.result.monthly].map((table, index) => <ul key={index}>
          {Object.entries(table).map(([date, value]) => <li key={date}>{date} · {pct(value)}</li>)}</ul>)}</details>
      <details><summary>{tr('成交记录', 'Fills')} ({result.result.fills.length})</summary>
        <ul>{result.result.fills.map((fill, index) => <li key={index}>{fill.signal_date} → {fill.date} · {fill.side} · {fill.price} × {fill.quantity}
          {' · '}{tr('手续费', 'Fee')} {fill.fee}</li>)}</ul></details>
      {result.result.robustness && <details><summary>{tr('分段与稳健性', 'Subperiods and robustness')}</summary>
        <ul>{result.result.robustness.segments.map((segment) => <li key={segment.start}>
          {segment.start} → {segment.end} · {pct(segment.return)}</li>)}</ul>
        <p>{tr('历史日收益分块重采样的 95% 区间', '95% historical daily return block-bootstrap interval')}:{' '}
          {pct(result.result.robustness.bootstrap.lower)} ～ {pct(result.result.robustness.bootstrap.upper)} ·{' '}
          {tr('分块天数', 'Block days')} {result.result.robustness.bootstrap.block_days} ·{' '}
          {tr('样本数', 'Replicates')} {result.result.robustness.bootstrap.trials} ·{' '}
          {tr('随机种子', 'Seed')} {result.result.robustness.bootstrap.seed}</p>
        {!!result.result.robustness.neighborhood.length && <ul>{result.result.robustness.neighborhood.map((item) =>
          <li key={`${item.fast}:${item.slow}`}>MA {item.fast} / {item.slow} · {pct(item.return)}</li>)}</ul>}
      </details>}
      {result.result.open_position && <p>{tr('期末仍持仓，结果按最后收盘价估值。', 'Position remains open and is marked at the last close.')}</p>}
    </>}
  </section>
}
