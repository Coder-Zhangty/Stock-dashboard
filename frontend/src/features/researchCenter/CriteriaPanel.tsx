import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, usePrivateResource as useResource, type Filing, type Target } from './contracts'
import { CoverageLine, useResearchText } from './shared'

const PATH = `${RESEARCH_API}/criteria`
const INBOX = `${RESEARCH_API}/inbox`
const ZONES = ['Asia/Shanghai', 'Asia/Hong_Kong', 'America/New_York', 'UTC'] as const
type Outcome = 'pending' | 'met' | 'broken' | 'dropped'
type Criterion = { criterion_id: string; market: string; code: string; title: string; statement: string; due_on: string;
  timezone: string; kind: string; status: Outcome; revision: number; notify_push?: boolean; quiet_start?: string; quiet_end?: string }
type Notice = { criterion_id: string; revision: number; read_at: string | null; due_on: string; market: string; code: string; push_state?: string }
type Log = { revision: number; change_type: string; at: string; note?: string; status?: Outcome; before?: string; after?: string }

export default function CriteriaPanel({ target, pushAvailable, initialCriterion }: {
  target?: Target; pushAvailable?: boolean; initialCriterion?: string
}) {
  const { tr, reportTime } = useResearchText()
  const [revision, setRevision] = useState(0)
  const [market, setMarket] = useState(target?.market ?? 'CN')
  const [code, setCode] = useState(target?.code ?? '')
  const [kind, setKind] = useState('decision_point')
  const [title, setTitle] = useState('')
  const [statement, setStatement] = useState('')
  const [date, setDate] = useState('')
  const [zone, setZone] = useState<string>(ZONES[0])
  const [push, setPush] = useState(false)
  const [selected, setSelected] = useState(initialCriterion ?? '')
  const [note, setNote] = useState('')
  const [newDue, setNewDue] = useState('')
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const rows = useResource<{ items: Criterion[] }>(PATH, revision)
  const inbox = useResource<{ items: Notice[] }>(INBOX, revision)
  const currentRow = useResource<Criterion>(selected ? `${PATH}/${selected}` : null, revision)
  const current = currentRow?.data
  const history = useResource<{ items: Log[] }>(selected ? `${PATH}/${selected}/reviews` : null, revision)
  const facts = useResource<{ items: Filing[]; coverage?: Parameters<typeof CoverageLine>[0]['data']; cursor?: string }>(
    selected ? `${PATH}/${selected}/facts` : null)
  useEffect(() => () => request.current?.abort(), [])

  async function action(url: string, values?: object, method = 'POST') {
    if (request.current) return null
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      const result = await requestJson<Criterion>(url, { method, headers: WORKSPACE_HEADERS, cache: 'no-store',
        signal: controller.signal, body: values && JSON.stringify(values) })
      if (controller.signal.aborted) return null
      setRevision((previous) => previous + 1)
      return result
    } catch (cause) {
      if (controller.signal.aborted) return null
      if (cause instanceof ApiError && cause.status === 409) {
        setRevision((previous) => previous + 1)
        setError(tr('记录已在其他设备更新，请核对最新版本。', 'The entry changed on another device. Review the latest version.'))
      } else setError(tr('无法保存复核记录，请检查输入后重试。', 'Could not save this criterion. Check input and try again.'))
      return null
    } finally {
      request.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function create(event: FormEvent) {
    event.preventDefault()
    const times = new FormData(event.currentTarget as HTMLFormElement)
    const row = await action(PATH, { instrument: { market, code }, kind, title, statement, due_on: date, timezone: zone,
      ...(pushAvailable ? { notify_push: push } : {}),
      ...(pushAvailable && push ? { quiet_start: times.get('quiet_start'), quiet_end: times.get('quiet_end') } : {}) })
    if (row) { choose(row.criterion_id); setTitle(''); setStatement('') }
  }

  function choose(id: string) {
    setSelected(id)
    setNote('')
    setNewDue('')
  }

  function outcome(type: string, status: Outcome) {
    if (status === 'pending') return tr('待复核', 'Pending')
    if (status === 'dropped') return tr('停止跟踪', 'Stop tracking')
    if (type === 'falsifier') return status === 'broken' ? tr('证伪已触发', 'Falsifier triggered') : tr('到期未触发', 'Not triggered')
    return status === 'met' ? tr('已兑现', 'Met') : tr('未兑现', 'Not met')
  }
  const pushState: Record<string, string> = {
    waiting: tr('等待推送', 'Push queued'), sending: tr('推送中', 'Sending'), delivered: tr('已推送', 'Push delivered'),
    undelivered: tr('未能推送', 'Undelivered'), cancelled: tr('推送停止', 'Push cancelled'),
  }
  const quietFields = (start = '22:00', end = '08:00') => <>
    <label>{tr('静默开始', 'Quiet from')} <input type="time" name="quiet_start" required defaultValue={start} /></label>
    <label>{tr('静默结束', 'Quiet until')} <input type="time" name="quiet_end" required defaultValue={end} /></label>
    <small>{tr('使用判据时区；起止相同表示不静默。', 'Uses the checkpoint time zone. Matching times disable quiet hours.')}</small>
  </>

  return <section className="deep-research">
    <h3>{tr('研究复核与收件箱', 'Research checkpoints and inbox')}</h3>
    <details>
      <summary>{tr('添加研究判据或待办', 'Add a checkpoint or task')}</summary>
      <form onSubmit={(event) => void create(event)} className="deep-research">
        <div className="research-center-controls">
          <select aria-label={tr('市场', 'Market')} value={market} onChange={(event) => setMarket(event.currentTarget.value as Target['market'])}>
            {['CN', 'HK', 'US'].map((item) => <option key={item}>{item}</option>)}</select>
          <input required maxLength={20} aria-label={tr('代码', 'Symbol')} value={code} onChange={(event) => setCode(event.currentTarget.value)} />
          <select aria-label={tr('类型', 'Type')} value={kind} onChange={(event) => setKind(event.currentTarget.value)}>
            <option value="decision_point">{tr('验证点', 'Decision point')}</option><option value="falsifier">{tr('证伪条件', 'Falsifier')}</option>
            <option value="task">{tr('待办', 'Task')}</option></select>
        </div>
        <label>{tr('标题', 'Title')} <input required maxLength={120} value={title} onChange={(event) => setTitle(event.currentTarget.value)} /></label>
        <label>{tr('要核对的事实', 'What to verify')} <textarea required maxLength={1500} value={statement}
          onChange={(event) => setStatement(event.currentTarget.value)} /></label>
        <div className="research-center-controls">
          <label>{tr('复核日期', 'Due date')} <input type="date" required value={date} onChange={(event) => setDate(event.currentTarget.value)} /></label>
          <select aria-label={tr('时区', 'Time zone')} value={zone} onChange={(event) => setZone(event.currentTarget.value)}>
            {ZONES.map((item) => <option key={item}>{item}</option>)}</select>
          {pushAvailable && <label><input type="checkbox" checked={push} onChange={(event) => setPush(event.currentTarget.checked)} />
             {tr('推送到已登记设备', 'Push to registered devices')}</label>}
          {pushAvailable && push && quietFields()}
          <button className="workspace-tool" disabled={busy} type="submit">{tr('保存判据', 'Save checkpoint')}</button>
        </div>
      </form>
    </details>
    {(error || rows?.error || inbox?.error || currentRow?.error) && <p role="alert">{error || tr('无法读取复核记录。', 'Could not read checkpoints.')}</p>}
    {!!inbox?.data?.items.length && <ul>{inbox.data.items.map((notice) => <li key={`${notice.criterion_id}:${notice.revision}`}>
      <button type="button" className="workspace-tool" disabled={busy} onClick={() => {
        choose(notice.criterion_id)
        if (!notice.read_at) void action(`${INBOX}/${notice.criterion_id}/read?revision=${notice.revision}`)
      }}>{notice.read_at ? tr('已读', 'Read') : tr('待复核', 'Due')} · {notice.market}:{notice.code} · {notice.due_on}</button>
      {notice.push_state && <small> · {pushState[notice.push_state] ?? notice.push_state}</small>}
    </li>)}</ul>}
    <ul className="research-center-list">{rows?.data?.items.map((row) => <li key={row.criterion_id}>
      <button type="button" className="workspace-tool" aria-pressed={row.criterion_id === selected} onClick={() => choose(row.criterion_id)}>
        {row.market}:{row.code} · {row.title} · {row.due_on} · {outcome(row.kind, row.status)}
      </button>
    </li>)}</ul>
    {current && <div className="deep-research-proof">
      <p>{current.statement}</p>
      <h4>{tr('关联公告', 'Related disclosures')}</h4>
      <CoverageLine data={facts?.data?.coverage} />
      {facts?.error && <p>{tr('公告暂不可用。', 'Disclosures unavailable.')}</p>}
      {facts?.data && <small>{tr('仅列出来源可提供的近期公告。', 'Limited to recent disclosures available from the source.')}</small>}
      <ul>{facts?.data?.items.map((item) => <li key={item.id}>{item.published_date} · <a href={item.url} target="_blank"
        rel="noopener noreferrer">{item.title}</a></li>)}</ul>
      <label>{tr('判断依据', 'Review note')} <textarea value={note} maxLength={1500} onChange={(event) => setNote(event.currentTarget.value)} /></label>
      <div className="research-center-controls">
        {(['met', 'broken', 'dropped', 'pending'] as const).filter((value) => value !== current.status).map((value) =>
          <button type="button" className="workspace-tool" key={value} disabled={busy} onClick={() => void action(`${PATH}/${selected}/reviews`,
            { revision: current.revision, outcome: value, note })}>{outcome(current.kind, value)}</button>)}
        {current.status === 'pending' && <label>{tr('改期', 'Reschedule')} <input type="date" value={newDue}
          onChange={(event) => setNewDue(event.currentTarget.value)} />
          <button type="button" className="workspace-tool" disabled={busy || !newDue} onClick={() => void action(`${PATH}/${selected}`,
             { revision: current.revision, due_on: newDue, timezone: current.timezone }, 'PATCH')}>{tr('保存改期', 'Save date')}</button></label>}
        {current.status === 'pending' && (pushAvailable || current.notify_push) && <button type="button" className="workspace-tool" disabled={busy}
          onClick={() => void action(`${PATH}/${selected}`, { revision: current.revision, due_on: current.due_on,
            timezone: current.timezone, notify_push: !current.notify_push }, 'PATCH')}>
          {current.notify_push ? tr('关闭此判据的推送', 'Disable push for this checkpoint') : tr('开启此判据的推送', 'Enable push for this checkpoint')}
        </button>}
      </div>
      {current.status === 'pending' && current.notify_push && pushAvailable &&
        <form key={`${current.criterion_id}:${current.revision}`} className="research-center-controls" onSubmit={(event) => {
          event.preventDefault()
          const times = new FormData(event.currentTarget)
          void action(`${PATH}/${selected}`, { revision: current.revision, due_on: current.due_on, timezone: current.timezone,
            quiet_start: times.get('quiet_start'), quiet_end: times.get('quiet_end') }, 'PATCH')
        }}>
          {quietFields(current.quiet_start, current.quiet_end)}
          <button type="submit" className="workspace-tool" disabled={busy}>{tr('保存静默时段', 'Save quiet hours')}</button>
        </form>}
      <ul>{history?.data?.items.map((item) => <li key={item.revision}>{reportTime(item.at)} · {item.status ? outcome(current.kind, item.status) :
        `${item.before} → ${item.after}`} {item.note}</li>)}</ul>
    </div>}
  </section>
}
