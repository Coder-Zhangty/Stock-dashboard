import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, type ArchiveEntry } from './contracts'
import { useResearchText } from './shared'

const PATH = `${RESEARCH_API}/runs/archive`
const STATUSES = ['queued', 'running', 'cancel_requested', 'cancelled', 'complete', 'incomplete', 'failed', 'pending', 'met',
  'broken', 'dropped', 'saved'] as const

type ArchivePage = { items: ArchiveEntry[]; cursor: string | null }

export default function ResearchArchive({ open, visible }: { open: (record: ArchiveEntry) => void; visible: boolean }) {
  const { tr, reportTime } = useResearchText()
  const [filters, setFilters] = useState<object>({})
  const [cursor, setCursor] = useState('')
  const [revision, setRevision] = useState(0)
  const [page, setPage] = useState<ArchivePage>()
  const [issue, setIssue] = useState('')
  const write = useRef<AbortController | null>(null)
  const kinds = {
    company: tr('公司研究', 'Company research'), debate: tr('多空辩论', 'Debate'),
    event_study: tr('事件回看', 'Event study'), backtest: tr('策略回测', 'Backtest'),
    note: tr('产业笔记', 'Industry note'), criterion: tr('判据与复核履历', 'Checkpoint and review history'),
  }
  const statuses = {
    queued: tr('已排队', 'Queued'), running: tr('运行中', 'Running'), cancel_requested: tr('取消中', 'Cancelling'),
    cancelled: tr('已取消', 'Cancelled'), complete: tr('已完成', 'Complete'), incomplete: tr('资料不完整', 'Incomplete'),
    failed: tr('失败', 'Failed'), pending: tr('待复核', 'Pending review'), met: tr('已兑现', 'Met'),
    broken: tr('未兑现或触发证伪', 'Not met or falsified'), dropped: tr('停止跟踪', 'Dropped'), saved: tr('已保存', 'Saved'),
  }

  useEffect(() => () => write.current?.abort(), [])
  useEffect(() => {
    if (!visible) return
    const request = new AbortController()
    setPage(undefined)
    setIssue('')
    void requestJson<ArchivePage>(PATH, {
      method: 'POST', headers: WORKSPACE_HEADERS, cache: 'no-store', signal: request.signal,
      body: JSON.stringify({ ...filters, ...(cursor ? { cursor } : {}) }),
    }).then((data) => { if (!request.signal.aborted) setPage(data) }).catch((error: unknown) => {
      if (!request.signal.aborted) setIssue(error instanceof ApiError && error.status === 409 ? 'cursor' : 'read')
    })
    return () => request.abort()
  }, [filters, cursor, revision, visible])

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const { market, code, ...fields } = Object.fromEntries([...data].flatMap(([name, value]) =>
      typeof value === 'string' && value.trim() ? [[name, value.trim()]] : []))
    setFilters({ ...fields, ...(code ? { instrument: { market, code } } : {}) })
    setCursor('')
  }

  async function saveTags(event: FormEvent<HTMLFormElement>, row: ArchiveEntry) {
    event.preventDefault()
    if (write.current) return
    const tags = String(new FormData(event.currentTarget).get('tags') ?? '').split(',').map((tag) => tag.trim()).filter(Boolean)
    const request = new AbortController()
    write.current = request
    setIssue('')
    try {
      await requestJson(`${PATH}/tags`, { method: 'PUT', headers: WORKSPACE_HEADERS, signal: request.signal,
        body: JSON.stringify({ kind: row.kind, record_id: row.record_id, tags }) })
      if (!request.signal.aborted) setRevision((value) => value + 1)
    } catch {
      if (!request.signal.aborted) setIssue('tags')
    } finally { write.current = null }
  }

  return <section className="deep-research">
    <h3>{tr('研究档案', 'Research archive')}</h3>
    <form className="research-center-controls" onSubmit={search}>
      <label>{tr('市场', 'Market')} <select name="market"><option>CN</option><option>HK</option><option>US</option></select></label>
      <label>{tr('标的代码（可选）', 'Symbol (optional)')} <input name="code" maxLength={20} /></label>
      <label>{tr('类型', 'Type')} <select name="kind"><option value="">{tr('全部类型', 'All types')}</option>
        {Object.entries(kinds).map(([key, value]) => <option key={key} value={key}>{value}</option>)}</select></label>
      <label>{tr('状态', 'Status')} <select name="status"><option value="">{tr('全部状态', 'All statuses')}</option>
        {STATUSES.map((key) => <option key={key} value={key}>{statuses[key]}</option>)}</select></label>
      <label>{tr('创建起日（UTC）', 'Created on or after (UTC)')} <input name="start" type="date" /></label>
      <label>{tr('创建截止日（不含，UTC）', 'Created before (UTC)')} <input name="end" type="date" /></label>
      <label>{tr('标签', 'Tag')} <input name="tag" maxLength={32} /></label>
      <button className="workspace-tool" type="submit">{tr('搜索档案', 'Search archive')}</button>
    </form>
    {issue ? <p role="alert">{issue === 'tags' ?
      tr('标签保存失败。最多可保存 12 个标签，每个不超过 32 个字符。', 'Could not save tags. Use up to 12 tags of 32 characters each.') :
      tr('档案暂不可读，请核对筛选条件并重试。', 'Archive unavailable. Check the filters and try again.')}</p> :
      !page && <p role="status">{tr('正在加载档案…', 'Loading archive…')}</p>}
    {page && !page.items.length && <p>{tr('没有符合条件的记录。', 'No matching records.')}</p>}
    <ul className="research-center-list">{page?.items.map((row) => <li key={`${row.kind}:${row.record_id}`}>
      <button type="button" className="workspace-tool" onClick={() => open(row)}>
        {kinds[row.kind]} · {row.title ?? `${row.market}:${row.code}`} · {reportTime(row.created_at)}
      </button>
      <p>{statuses[row.status as keyof typeof statuses] ?? row.status}
        {row.archive_removed_reason && ` · ${tr('正文不可用', 'Content unavailable')}`}</p>
      <form className="research-center-controls" onSubmit={(event) => void saveTags(event, row)}>
        <label>{tr('标签（逗号分隔）', 'Tags (comma-separated)')}{' '}
          <input name="tags" key={row.tags.join(',')} defaultValue={row.tags.join(', ')} maxLength={396} /></label>
        <button className="workspace-tool" type="submit">{tr('保存标签', 'Save tags')}</button>
      </form>
    </li>)}</ul>
    <div className="research-center-controls">
      {cursor && <button type="button" className="workspace-tool" onClick={() => setCursor('')}>{tr('首页', 'First page')}</button>}
      {page?.cursor && <button type="button" className="workspace-tool" onClick={() => setCursor(page.cursor ?? '')}>
        {tr('下一页', 'Next page')}</button>}
    </div>
  </section>
}
