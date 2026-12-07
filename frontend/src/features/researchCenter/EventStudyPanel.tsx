import { useEffect, useRef, useState } from 'react'
import { ApiError, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, usePrivateResource, type EventRow, type Target } from './contracts'
import { useResearchText } from './shared'

const PATH = `${RESEARCH_API}/event-studies`
const ACTIVE = new Set(['queued', 'running', 'cancel_requested'])
type Run = { run_id: string; status: string; created_at: string; archive_removed_reason?: string | null }
type EventType = 'earnings' | 'repurchase' | 'unlock'
type Report = {
  as_of: string; benchmark: string; stock_adjustment: string; benchmark_adjustment: string; minimum_sample: number
  event_type?: EventType
  filing_coverage: { state: string; reason?: string }
  windows: { start: number; end: number; count: number; mean: string | null; median: string | null; positive_pct: string | null }[]
  items: { event_id: string; title: string; session: string; published_date: string; source: string; url?: string;
    precision: string; overlap: boolean;
    windows: { value: string | null; reason: string | null }[] }[]
}

export default function EventStudyPanel({ symbol, open, unlockAvailable, initialRun, readOnly }: {
  symbol: Target; open: (target: Target, event: EventRow) => void; unlockAvailable?: boolean; initialRun?: string; readOnly?: boolean
}) {
  const { tr, locale, reportTime } = useResearchText()
  const [start, setStart] = useState('')
  const [eventType, setEventType] = useState<EventType>('earnings')
  const [selected, setSelected] = useState(initialRun ?? '')
  const [revision, setRevision] = useState(0)
  const [run, setRun] = useState<Run>()
  const [report, setReport] = useState<Report | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submission = useRef<AbortController | null>(null)
  const key = useRef<string | null>(null)
  const history = usePrivateResource<{ items: Run[] }>(`${RESEARCH_API}/runs?${new URLSearchParams({ ...symbol, kind: 'event_study' })}`, revision)
  useEffect(() => () => submission.current?.abort(), [])
  useEffect(() => {
    if (!selected) return
    const controller = new AbortController()
    let reading = false
    async function poll() {
      if (reading || document.visibilityState === 'hidden') return
      reading = true
      try {
        const response = await requestJson<{ run: Run; result: Report | null }>(`${PATH}/${selected}`, {
          cache: 'no-store', signal: controller.signal,
        })
        if (controller.signal.aborted) return
        setRun(response.run)
        setReport(response.result)
        setError(response.run.status === 'failed' ? 'failed' : '')
        if (!ACTIVE.has(response.run.status)) {
          window.clearInterval(interval)
          setRevision((previous) => previous + 1)
        }
      } catch (cause) {
        if (controller.signal.aborted) return
        setError('read')
        if (cause instanceof ApiError && [401, 403, 404, 410].includes(cause.status)) {
          window.clearInterval(interval)
          setRun(undefined)
        }
      } finally {
        reading = false
      }
    }
    const interval = window.setInterval(() => void poll(), 2_000)
    void poll()
    return () => { controller.abort(); window.clearInterval(interval) }
  }, [selected])

  async function submit(cancel = false) {
    if (submission.current) return
    const controller = new AbortController()
    submission.current = controller
    if (!cancel) key.current ??= crypto.randomUUID()
    setBusy(true)
    setError('')
    try {
      const result = await requestJson<Run>(cancel ? `${RESEARCH_API}/runs/${selected}/cancel` : PATH, {
        method: 'POST', signal: controller.signal, cache: 'no-store',
        headers: { ...WORKSPACE_HEADERS, ...(!cancel && key.current ? { 'Idempotency-Key': key.current } : {}) },
        body: cancel ? undefined : JSON.stringify({ instrument: symbol, event_type: eventType, ...(start ? { start } : {}) }),
      })
      if (!controller.signal.aborted) {
        setRun(result)
        if (!cancel) { setReport(null); setSelected(result.run_id); key.current = null }
      }
    } catch (cause) {
      if (!controller.signal.aborted) {
        if (cause instanceof ApiError && [403, 409, 422, 429].includes(cause.status)) key.current = null
        setError(tr('无法开始回看。请核对日期、研究配额和数据覆盖。', 'Could not start. Check date range, quota and coverage.'))
      }
    } finally {
      submission.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  function pct(value: string | null) {
    return value == null ? '—' : `${new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(Number(value))}%`
  }
  const pending = !!run && ACTIVE.has(run.status)
  const labels = { earnings: tr('财报与业绩快报', 'Financial reports and earnings releases'),
    repurchase: tr('股份回购实施', 'Share repurchase implementation'), unlock: tr('已生效的限售股解禁', 'Effective share unlocks') }
  return <section className="deep-research">
    <h3>{tr('同类事件回看', 'Disclosure event study')}</h3>
    <p>{tr('按实际交易会话计算披露前后相对指数的收益；默认观察最近一年。', 'Compare returns around disclosures against a market index. Defaults to the last year.')}</p>
    <div className="research-center-controls">
      {!readOnly && <>{symbol.market === 'CN' && <label>{tr('事件类型', 'Event type')} <select value={eventType} disabled={busy || pending}
         onChange={(event) => { setEventType(event.currentTarget.value as EventType); key.current = null }}>
        <option value="earnings">{labels.earnings}</option>
        <option value="repurchase">{labels.repurchase}</option>
        {unlockAvailable && <option value="unlock">{labels.unlock}</option>}
      </select></label>}
      <label>{tr('起始日期', 'Start date')} <input type="date" value={start} disabled={busy || pending}
        onChange={(event) => { setStart(event.currentTarget.value); key.current = null }} /></label>
      <button type="button" className="workspace-tool" disabled={busy || pending}
         onClick={() => void submit()}>{tr('开始事件回看', 'Run event study')}</button></>}
      <label>{tr('历史回看', 'Study history')} <select value={selected} disabled={busy} onChange={(event) => {
        setSelected(event.currentTarget.value); setRun(undefined); setReport(null); setError('')
      }}><option value="">—</option>
        {selected && !history?.data?.items.some((item) => item.run_id === selected) && <option value={selected}>{tr('当前研究', 'Current study')}</option>}
        {history?.data?.items.map((item) => <option key={item.run_id} value={item.run_id}>{reportTime(item.created_at)}</option>)}
      </select></label>
      {pending && <button type="button" className="workspace-tool" disabled={busy || run?.status === 'cancel_requested'}
        onClick={() => void submit(true)}>{tr('取消', 'Cancel')}</button>}
    </div>
    {pending && <p role="status">{tr('正在收集披露和交易数据…', 'Collecting filings and trading data…')}</p>}
    {run?.status === 'cancelled' && <p role="status">{tr('已取消。', 'Cancelled.')}</p>}
    {run?.archive_removed_reason && <p role="status">{tr('归档因到期、授权变更或校验失败不可读取。', 'The archive is unavailable after expiry, permission changes, or a verification failure.')}</p>}
    {error && <p role="alert">{error === 'failed' ? tr('行情或公告不可用，研究未完成。', 'Quote or filing data unavailable.') :
      error === 'read' ? tr('暂时无法读取任务。', 'Could not read task.') : error}</p>}
    {report && <>
      <p>{labels[report.event_type ?? 'earnings']}
        {' · '}{tr('基准', 'Benchmark')}: {report.benchmark} · {tr('个股／基准复权', 'Stock/index adjustment')}: {report.stock_adjustment} / {report.benchmark_adjustment}
        {' · '}{tr('每个窗口至少需要', 'Minimum observations per window')}: {report.minimum_sample}</p>
      {report.filing_coverage.state !== 'ready' && <p role="status">{tr('公告覆盖不完整。', 'Filing coverage is incomplete.')}</p>}
      <div className="research-center-scroll"><table><thead><tr><th>{tr('窗口', 'Window')}</th>
        <th>{tr('有效样本', 'Valid samples')}</th><th>{tr('平均超额', 'Mean excess')}</th><th>{tr('中位数', 'Median')}</th>
        <th>{tr('正超额占比', 'Positive share')}</th></tr></thead><tbody>
        {report.windows.map((window) => <tr key={`${window.start}:${window.end}`}>
          <td>{window.start}…{window.end}</td><td>{window.count}</td><td>{pct(window.mean)}</td><td>{pct(window.median)}</td>
          <td>{pct(window.positive_pct)}</td>
        </tr>)}</tbody></table></div>
      <div className="research-center-scroll"><table><thead><tr><th>{report.event_type === 'unlock' ?
        tr('生效日与交易日', 'Effective date and trading session') : tr('披露与反应会话', 'Disclosure and reaction session')}</th>
        {report.windows.map((window) => <th key={`${window.start}:${window.end}`}>{window.start}…{window.end}</th>)}</tr></thead><tbody>
        {report.items.map((event) => <tr key={event.event_id}><td>
          <button type="button" className="workspace-tool" onClick={() => open(symbol, { event_id: event.event_id, title: event.title,
             kind: report.event_type === 'earnings' || !report.event_type ? 'earnings' : 'announcement',
             region: symbol.market, instrument: symbol, source: event.source, status: 'released',
            display_date: event.published_date, chart_date: event.session })}>{event.published_date} → {event.session}</button>
          <small>{event.title}{event.overlap ? tr(' · 窗口重叠', ' · Overlapping window') : ''}</small>
          {event.url && <a href={event.url} target="_blank" rel="noopener noreferrer">{tr('原公告', 'Original filing')}</a>}
        </td>{event.windows.map((window, index) => <td key={index} title={window.reason ??
          tr('个股收益减指数收益', 'Stock return minus index return')}>{pct(window.value)}</td>)}</tr>)}
      </tbody></table></div>
      {!report.items.length && <p>{tr('在已覆盖的区间未取得符合条件的披露。', 'No qualifying filings in the available coverage.')}</p>}
    </>}
  </section>
}
