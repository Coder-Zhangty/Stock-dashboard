import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { usePrivateResource as useResource, type Target } from './contracts'
import { useResearchText } from './shared'

const PATH = '/api/v1/portfolios'
const DISPLAY_LIMIT = 50
const ACTIONS = ['deposit', 'opening', 'buy', 'sell', 'withdraw', 'dividend', 'split', 'fee'] as const
type Action = typeof ACTIONS[number]
type Portfolio = { portfolio_id: string; name: string; revision: number; cost_method: string }
type Position = Target & { currency: string; quantity: string; basis: string }
type Entry = { entry_id: string; trade_date: string; action: Action; currency: string; instrument?: Target; quantity?: string;
  amount?: string; price?: string; ratio?: string; fee?: string; external_id?: string | null }
type Correction = { correction_id: string; created_at: string; revision: number; reason: string; before: Entry; replacement: Entry | null }
type Ledger = { portfolio: Portfolio; cash: Record<string, string>; realized: Record<string, string>; positions: Position[];
  items: Entry[]; total: number }
type Preview = { plan_id: string; items: { row: number; entry: Entry | null; error: string | null }[]; replay_error: string | null }
type Analytics = { revision: number; as_of: string; gaps: string[]; currencies: { currency: string; total_value: string | null;
  risk: { observations?: number; annualized_volatility?: number; var95_daily?: number | null; es95_daily?: number | null;
    concentration_hhi?: number; reason?: string; start?: string; end?: string; correlation?: (number | null)[][];
    risk_contribution?: number[] | null }; performance: { twr?: string; xirr?: number | null; reason?: string;
    drawdown_unadjusted_for_cash_flow?: string }
  scenario?: { reason?: string; start?: string; end?: string; benchmark?: string; benchmark_return?: string; portfolio_return?: string;
    max_drawdown?: string; covered_weight?: string; missing?: string[] } | null
  positions: (Position & { market_value: string | null; last_price: string | null; unrealized?: string | null; date?: string; source?: string })[] }[] }

export default function HoldingsPanel({ open }: { open: (target: Target) => void }) {
  const { tr, reportTime } = useResearchText()
  const [selected, setSelected] = useState('')
  const [name, setName] = useState('')
  const [method, setMethod] = useState('fifo')
  const [revision, setRevision] = useState(0)
  const [offset, setOffset] = useState(0)
  const [action, setAction] = useState<Action>('deposit')
  const [date, setDate] = useState('')
  const [currency, setCurrency] = useState('CNY')
  const [code, setCode] = useState('')
  const [quantity, setQuantity] = useState('')
  const [price, setPrice] = useState('')
  const [fee, setFee] = useState('')
  const [amount, setAmount] = useState('')
  const [ratio, setRatio] = useState('')
  const [importText, setImportText] = useState('')
  const [plan, setPlan] = useState<Preview>()
  const [rows, setRows] = useState<number[]>([])
  const [edit, setEdit] = useState<Entry>()
  const [reversal, setReversal] = useState(false)
  const [reason, setReason] = useState('')
  const [showCorrections, setShowCorrections] = useState(false)
  const [report, setReport] = useState<Analytics>()
  const [scenarioFrom, setScenarioFrom] = useState('')
  const [scenarioTo, setScenarioTo] = useState('')
  const [privateScreen, setPrivateScreen] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const entryId = useRef('')
  const entryForm = useRef<HTMLDetailsElement>(null)
  const portfolio = selected ? `${PATH}/${selected}` : ''
  const listing = useResource<{ items: Portfolio[] }>(PATH, revision)
  const ledger = useResource<Ledger>(portfolio ? `${portfolio}/ledger?limit=${DISPLAY_LIMIT}&offset=${offset}` : null, revision)
  const corrections = useResource<{ items: Correction[] }>(portfolio && showCorrections ? `${portfolio}/corrections` : null, revision)
  const key = ledger?.data?.portfolio.revision
  const stock = ['opening','buy','sell','split','dividend'].includes(action)
  const trade = ['opening','buy','sell'].includes(action)
  const market = ({ CNY: 'CN', HKD: 'HK', USD: 'US' } as Record<string, Target['market']>)[currency]
  useEffect(() => () => controller.current?.abort(), [])
  useEffect(() => {
    if (!edit || !entryForm.current) return
    entryForm.current.open = true
    entryForm.current.scrollIntoView({ block: 'nearest' })
    entryForm.current.querySelector<HTMLInputElement>('input[name="correction-reason"]')?.focus()
  }, [edit])

  const labels: Record<Action, string> = {
    opening: tr('期初持仓', 'Opening position'), buy: tr('买入', 'Buy'), sell: tr('卖出', 'Sell'), deposit: tr('入金', 'Deposit'),
    withdraw: tr('出金', 'Withdrawal'), dividend: tr('分红', 'Dividend'), split: tr('拆分比例', 'Split'), fee: tr('费用', 'Fee'),
  }

  const reload = () => setRevision((previous) => previous + 1)
  async function request<T>(path: string, body?: object) {
    if (controller.current) return null
    const operation = new AbortController()
    controller.current = operation
    setBusy(true)
    setError('')
    try {
      return await requestJson<T>(path, { method: body ? 'POST' : 'GET', headers: WORKSPACE_HEADERS, cache: 'no-store',
        body: body && JSON.stringify(body), signal: operation.signal })
    } catch (cause) {
      if (!operation.signal.aborted) {
        if (cause instanceof ApiError && cause.status === 409) {
          setError(tr('账本版本已变，请刷新并重新核对。', 'Ledger changed; refresh and review it.'))
          reload()
        } else setError(tr('无法完成请求，请核对账本数据或来源覆盖。', 'Could not complete. Check ledger inputs or data coverage.'))
      }
      return null
    } finally {
      controller.current = null
      if (!operation.signal.aborted) setBusy(false)
    }
  }
  function select(id: string) {
    setSelected(id); setOffset(0); setPlan(undefined); setReport(undefined); entryId.current = ''
    setEdit(undefined); setReversal(false); setReason(''); setShowCorrections(false)
  }
  async function create(event: FormEvent) {
    event.preventDefault()
    const row = await request<Portfolio>(PATH, { name, cost_method: method })
    if (row) { select(row.portfolio_id); setName(''); reload() }
  }
  async function add(event: FormEvent) {
    event.preventDefault()
    if (key === undefined) return
    entryId.current ||= crypto.randomUUID()
    const entry = { trade_date: date, action, currency, ...(stock ? { instrument: { market, code } } : {}),
      ...(trade ? { quantity, price } : action === 'split' ? { ratio } : { amount }),
      ...(['buy', 'sell'].includes(action) && fee ? { fee } : {}), ...(edit?.external_id ? { external_id: edit.external_id } : {}) }
    const row = edit ? await request<{ revision: number }>(`${portfolio}/ledger/${edit.entry_id}/corrections`,
      { revision: key, correction_id: entryId.current, reason, replacement: reversal ? null : entry }) :
      await request<{ revision: number }>(`${portfolio}/ledger`, { revision: key, entry_id: entryId.current, entry })
    if (row) {
      entryId.current = ''; setQuantity(''); setAmount(''); setFee(''); setPlan(undefined); setReport(undefined)
      setEdit(undefined); setReversal(false); setReason(''); reload()
    }
  }
  function editEntry(row: Entry) {
    setEdit(row); setReason(''); setReversal(false); entryId.current = ''
    setAction(row.action); setDate(row.trade_date); setCurrency(row.currency); setCode(row.instrument?.code ?? '')
    setQuantity(row.quantity ?? ''); setPrice(row.price ?? ''); setAmount(row.amount ?? ''); setRatio(row.ratio ?? ''); setFee(row.fee ?? '')
  }
  async function preview() {
    const data = await request<Preview>(`${portfolio}/imports/preview`, { csv_text: importText })
    if (data) { setPlan(data); setRows(data.items.filter((row) => !row.error).map((row) => row.row)) }
  }
  async function commit() {
    if (!plan) return
    const saved = await request(`${portfolio}/imports/commit`, { plan_id: plan.plan_id, rows })
    if (saved) { setPlan(undefined); setImportText(''); setReport(undefined); reload() }
  }
  const ratioText = (value: number | string | null | undefined) => value == null ? '—' : `${(Number(value) * 100).toFixed(2)}%`
  const amountText = (value: string | null | undefined) => value == null ? '—' : privateScreen ? '••••' : value
  return <section className="deep-research">
    <h3>{tr('组合流水与持仓', 'Portfolio ledger')}</h3>
    <label><input type="checkbox" checked={privateScreen} onChange={(event) => setPrivateScreen(event.currentTarget.checked)} />
      {tr('遮住金额与股数', 'Hide amounts and quantities')}</label>
    <form className="research-center-controls" onSubmit={(event) => void create(event)}>
      <label>{tr('新组合', 'New portfolio')} <input required maxLength={80} value={name} onChange={(event) => setName(event.currentTarget.value)} /></label>
      <select aria-label={tr('成本法', 'Cost method')} value={method} onChange={(event) => setMethod(event.currentTarget.value)}>
        <option value="fifo">FIFO</option><option value="average">{tr('移动加权', 'Moving average')}</option></select>
      <button type="submit" className="workspace-tool" disabled={busy}>{tr('创建', 'Create')}</button>
    </form>
    <label>{tr('查看组合', 'View portfolio')} <select value={selected} disabled={busy} onChange={(event) => select(event.currentTarget.value)}>
      <option value="">—</option>{listing?.data?.items.map((row) => <option key={row.portfolio_id} value={row.portfolio_id}>{row.name}</option>)}
    </select></label>
    {(error || listing?.error || ledger?.error) && <p role="alert">{error || tr('组合暂时不可用。', 'Portfolio data unavailable.')}</p>}
    {ledger?.data && <>
      <ul className="research-center-list">{Object.entries(ledger.data.cash).map(([key, value]) =>
        <li key={key}>{key} · {tr('现金', 'Cash')}: {amountText(value)} · {tr('已实现及分红', 'Realized and dividends')}: {amountText(ledger.data?.realized[key])}</li>)}</ul>
      <ul className="research-center-list">{ledger.data.positions.map((row) => <li key={`${row.market}:${row.code}`}>
        <button type="button" className="workspace-tool" onClick={() => open(row)}>{row.market}:{row.code}</button>
        {' · '}{amountText(row.quantity)} · {tr('成本', 'Basis')} {amountText(row.basis)} {row.currency}</li>)}</ul>
      <details ref={entryForm}><summary>{edit ? tr('更正或冲销流水', 'Correct or reverse entry') : tr('记录一笔', 'Add an entry')}</summary>
        <form className="research-center-controls" onSubmit={(event) => void add(event)} onChange={() => { entryId.current = '' }}>
          {edit && <>
            <label>{tr('更正原因', 'Correction reason')} <input name="correction-reason" required maxLength={240}
              value={reason} onChange={(event) => setReason(event.currentTarget.value)} /></label>
            <label><input type="checkbox" checked={reversal} onChange={(event) => setReversal(event.currentTarget.checked)} />
              {tr('冲销这笔流水', 'Reverse this entry')}</label>
            <button type="button" className="workspace-tool" disabled={busy} onClick={() => {
              setEdit(undefined); setReversal(false); setReason(''); entryId.current = ''
              setQuantity(''); setAmount(''); setFee('')
            }}>{tr('取消更正', 'Cancel correction')}</button>
          </>}
          {!reversal && <>
          <select value={action} aria-label={tr('动作', 'Action')} onChange={(event) => setAction(event.currentTarget.value as Action)}>
            {ACTIONS.map((item) => <option key={item} value={item}>{labels[item]}</option>)}</select>
          <input type="date" required value={date} aria-label={tr('交易日', 'Trade date')} onChange={(event) => setDate(event.currentTarget.value)} />
          <select value={currency} aria-label={tr('币种', 'Currency')} onChange={(event) => setCurrency(event.currentTarget.value)}>
            {['CNY','HKD','USD'].map((item) => <option key={item}>{item}</option>)}</select>
          {stock && <input required maxLength={20} aria-label={tr('代码', 'Symbol')} value={code} onChange={(event) => setCode(event.currentTarget.value)} />}
          {trade ? <><input type="number" required min="0.00000001" step="any" aria-label={tr('股数', 'Quantity')} value={quantity}
            onChange={(event) => setQuantity(event.currentTarget.value)} />
          <input type="number" required min="0.00000001" step="any" aria-label={tr('价格', 'Price')} value={price}
            onChange={(event) => setPrice(event.currentTarget.value)} /></> : action === 'split' ?
            <input type="number" required min="0.00000001" step="any" aria-label={tr('拆分比例', 'Split ratio')} value={ratio}
              onChange={(event) => setRatio(event.currentTarget.value)} /> :
             <input type="number" required min="0.00000001" step="any" aria-label={tr('金额', 'Amount')} value={amount}
               onChange={(event) => setAmount(event.currentTarget.value)} />}
          {['buy', 'sell'].includes(action) && <input type="number" min="0" step="any" aria-label={tr('手续费', 'Fee')} value={fee}
            onChange={(event) => setFee(event.currentTarget.value)} />}
          </>}
          <button className="workspace-tool" type="submit" disabled={busy}>{edit ? tr('确认更正', 'Confirm correction') : tr('保存流水', 'Save entry')}</button>
        </form>
      </details>
      <details><summary>{tr('CSV 导入与确认', 'Preview and commit CSV')}</summary>
        <p>trade_date,action,currency,market,code,quantity,price,amount,ratio,fee,external_id</p>
        <input type="file" accept=".csv,text/csv" disabled={busy} aria-label={tr('选择 CSV', 'Choose CSV')} onChange={(event) => {
          const file = event.currentTarget.files?.[0]
          if (!file || file.size > 180_000) return
          void file.arrayBuffer().then((bytes) => {
            let text
            try { text = new TextDecoder('utf-8', { fatal: true }).decode(bytes) } catch { text = new TextDecoder('gbk').decode(bytes) }
            setImportText(text); setPlan(undefined)
          })
        }} />
        <textarea aria-label={tr('流水 CSV', 'Ledger CSV')} value={importText} maxLength={180_000}
          onChange={(event) => { setImportText(event.currentTarget.value); setPlan(undefined) }} />
        <button type="button" className="workspace-tool" disabled={busy || !importText.trim()} onClick={() => void preview()}>
          {tr('预览导入', 'Preview import')}</button>
        {plan && <>
          {plan.replay_error && <p>{tr('预估无法重放全部流水，请核对或取消部分行。', 'Full selection could not be replayed; review the selected rows.')} {plan.replay_error}</p>}
          <ul>{plan.items.map((item) => <li key={item.row}><label><input type="checkbox" disabled={!!item.error || busy}
            checked={rows.includes(item.row)} onChange={(event) => setRows(event.currentTarget.checked ? [...rows, item.row] : rows.filter((row) => row !== item.row))} />
            {item.row} · {item.entry?.trade_date} · {item.entry?.currency} · {item.entry?.action ?? '—'} {item.error}</label></li>)}</ul>
          <button type="button" className="workspace-tool" disabled={busy || !rows.length} onClick={() => void commit()}>
            {tr('确认写入所选流水', 'Commit selected entries')} ({rows.length})</button>
        </>}
      </details>
      <details><summary>{tr('流水', 'Ledger')} ({ledger.data.total})</summary>
        <ul>{ledger.data.items.map((row) => <li key={row.entry_id}>{row.trade_date} · {labels[row.action]} · {row.instrument?.code ?? '—'}
          {' · '}{amountText(row.quantity ?? row.amount ?? row.ratio)} {row.currency}{' '}
          <button type="button" className="workspace-tool" disabled={busy} onClick={() => editEntry(row)}>{tr('更正', 'Correct')}</button></li>)}</ul>
        {offset > 0 && <button className="workspace-tool" type="button" onClick={() => setOffset(Math.max(0, offset-DISPLAY_LIMIT))}>
          {tr('上一页', 'Previous')}</button>}
        {offset + DISPLAY_LIMIT < ledger.data.total && <button className="workspace-tool" type="button" onClick={() => setOffset(offset + DISPLAY_LIMIT)}>
          {tr('下一页', 'Next')}</button>}
      </details>
      <details key={selected} onToggle={(event) => setShowCorrections(event.currentTarget.open)}><summary>{tr('更正履历', 'Correction history')}</summary>
        {corrections?.error && <p role="alert">{tr('暂时无法读取更正。', 'Could not read corrections.')}</p>}
        <ul>{corrections?.data?.items.map((row) => <li key={row.correction_id}>
          {reportTime(row.created_at)} · R{row.revision} · {row.before.trade_date} {labels[row.before.action]}
          {' → '}{row.replacement ? `${row.replacement.trade_date} ${labels[row.replacement.action]}` : tr('已冲销', 'Reversed')}
          {' · '}{row.reason}</li>)}</ul>
      </details>
      <div className="research-center-controls">
        <label>{tr('情景起始（可选）', 'Scenario start (optional)')} <input type="date" value={scenarioFrom}
          onChange={(event) => setScenarioFrom(event.currentTarget.value)} /></label>
        <label>{tr('情景结束（可选）', 'Scenario end (optional)')} <input type="date" value={scenarioTo}
          onChange={(event) => setScenarioTo(event.currentTarget.value)} /></label>
        <button className="workspace-tool" type="button" disabled={busy || (!!scenarioFrom !== !!scenarioTo)} onClick={() => {
          const suffix = scenarioFrom && scenarioTo ? `?${new URLSearchParams({ scenario_from: scenarioFrom, scenario_to: scenarioTo })}` : ''
          void request<Analytics>(`${portfolio}/analytics${suffix}`).then((data) => { if (data) setReport(data) })
        }}>{tr('计算收益和风险', 'Calculate performance and risk')}</button>
      </div>
      {report && report.revision === key && <div>
        <small>{reportTime(report.as_of)}</small>
        {report.gaps.map((gap) => <p key={gap}>{gap}</p>)}
        {report.currencies.map((row) => <section key={row.currency}>
          <h4>{row.currency} · {tr('总值', 'Value')} {amountText(row.total_value)}</h4>
          <p>TWR {ratioText(row.performance.twr)} · XIRR {ratioText(row.performance.xirr)} ·
            {tr('年化波动', 'Annual volatility')} {ratioText(row.risk.annualized_volatility)} · VaR {ratioText(row.risk.var95_daily)}
            {' · ES '}{ratioText(row.risk.es95_daily)}</p>
          {(row.risk.reason || row.performance.reason) && <small>{tr('市场数据覆盖不足或口径不适用。', 'Price coverage or measurement basis is insufficient.')}</small>}
          <ul>{row.positions.map((pos) => <li key={pos.code}>{pos.code} · {amountText(pos.market_value)} · {pos.date} · {pos.source}
             {' · '}{tr('未实现损益', 'Unrealized P/L')}: {amountText(pos.unrealized)}</li>)}</ul>
          {row.risk.correlation && <details>
            <summary>{tr('相关性与风险贡献', 'Correlation and risk contribution')} · {row.risk.observations} · {row.risk.start} → {row.risk.end}</summary>
            <p>HHI: {row.risk.concentration_hhi?.toFixed(3)} · {tr('未扣除现金流的回撤', 'Drawdown without cash-flow adjustment')}:{' '}
              {ratioText(row.performance.drawdown_unadjusted_for_cash_flow)}</p>
            <div className="research-center-scroll"><table><thead><tr><th>{tr('标的', 'Symbol')}</th>
              {row.positions.map((pos) => <th key={pos.code}>{pos.code}</th>)}<th>{tr('贡献', 'Contribution')}</th></tr></thead>
              <tbody>{row.risk.correlation.map((values, index) => <tr key={row.positions[index]?.code ?? index}><th>{row.positions[index]?.code}</th>
                {values.map((value, column) => <td key={column}>{value == null ? '—' : value.toFixed(2)}</td>)}
                <td>{ratioText(row.risk.risk_contribution?.[index])}</td>
              </tr>)}</tbody></table></div>
          </details>}
          {row.scenario && <p>{tr('按当前持仓权重回看', 'Replay at current weights')} · {row.scenario.start ?? '—'} → {row.scenario.end ?? '—'}
            {' · '}{ratioText(row.scenario.portfolio_return)} · {row.scenario.benchmark ?? '—'} {ratioText(row.scenario.benchmark_return)}
            {' · '}{tr('覆盖权重', 'Covered weight')} {ratioText(row.scenario.covered_weight)}
            {row.scenario.reason && <> · {tr('缺少可比较的完整数据。', 'Complete comparable data is insufficient.')}</>}</p>}
        </section>)}
      </div>}
    </>}
  </section>
}
