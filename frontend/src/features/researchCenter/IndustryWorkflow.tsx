import { useEffect, useRef, useState, type FormEvent } from 'react'
import { requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, usePrivateResource, useResource } from './contracts'
import { ResourceState, useResearchText } from './shared'

const PATH = `${RESEARCH_API}/industry-workflow`
type Template = { id: string; zh: string; en: string; prompt_zh: string; prompt_en: string }
type Context = { as_of: string; template_version: string; steps: Template[];
  news: { title: string; source: string; url: string; published_at: string }[] }
type Note = { note_id: string; created_at: string; headline: string; note: string }

export default function IndustryWorkflow({ privateNotes, initialTopic, initialNote }: {
  privateNotes: boolean; initialTopic?: string; initialNote?: string
}) {
  const { tr, reportTime } = useResearchText()
  const [topic, setTopic] = useState(initialTopic ?? 'semiconductors')
  const [noteFilter, setNoteFilter] = useState(initialNote)
  const [headline, setHeadline] = useState('')
  const [text, setText] = useState('')
  const [revision, setRevision] = useState(0)
  const [noteRevision, setNoteRevision] = useState(0)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const busy = useRef<AbortController | null>(null)
  const catalog = useResource<{ items: { id: string; zh: string; en: string }[] }>(PATH, revision)
  const result = useResource<Context>(`${PATH}/${topic}`, revision)
  const notes = usePrivateResource<{ items: Note[] }>(privateNotes ?
    `${PATH}/${topic}/notes${noteFilter ? `?note_id=${encodeURIComponent(noteFilter)}` : ''}` : null, noteRevision)
  const active = catalog?.data?.items.find((item) => item.id === topic)
  useEffect(() => () => busy.current?.abort(), [])
  function prompt(item: Template) {
    const industry = active ? tr(active.zh, active.en) : topic
    return tr(`主题：${industry}\n阶段：${item.zh}\n${item.prompt_zh}\n注明每条证据的来源、报告期与可用时间；区分事实和推断。`,
      `Topic: ${industry}\nStage: ${item.en}\n${item.prompt_en}\nCite the source, period and availability of each fact. Separate evidence from inference.`)
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (busy.current) return
    const controller = new AbortController()
    busy.current = controller
    setNotice(''); setError('')
    try {
      await requestJson(`${PATH}/${topic}/notes`, { method: 'POST', headers: WORKSPACE_HEADERS,
        signal: controller.signal, body: JSON.stringify({ headline, note: text }) })
      if (controller.signal.aborted) return
      setText(''); setHeadline(''); setNoteFilter(undefined); setNoteRevision((old) => old + 1)
      setNotice(tr('笔记已归档。', 'Note saved.'))
    } catch {
      if (!controller.signal.aborted) setError(tr('笔记未能保存。', 'Could not save note.'))
    } finally { busy.current = null }
  }
  return <section className="deep-research">
    <h3>{tr('产业研究步骤与资讯线索', 'Industry playbook and news leads')}</h3>
    <label>{tr('产业主题', 'Topic')} <select value={topic} onChange={(event) => {
      busy.current?.abort()
      setTopic(event.currentTarget.value); setNoteFilter(undefined); setText(''); setHeadline(''); setNotice(''); setError('')
    }}>{catalog?.data?.items.map((item) => <option value={item.id} key={item.id}>{tr(item.zh, item.en)}</option>)}</select></label>
    <ResourceState result={result} retry={() => setRevision((previous) => previous + 1)}>
      {result?.data && <>
        <small>{result.data.template_version} · {reportTime(result.data.as_of)}</small>
        <ol className="deep-research-stage-list">{result.data.steps.map((item) => <li key={item.id}>
          <strong>{tr(item.zh, item.en)}</strong> · {tr(item.prompt_zh, item.prompt_en)}
          <div className="research-center-controls">
            <button type="button" className="workspace-tool" onClick={() => void navigator.clipboard.writeText(prompt(item))
              .then(() => setNotice(tr('研究提示已复制。', 'Prompt copied.')), () => setError(tr('无法复制，请手动选中文字。', 'Clipboard unavailable.')))}>
              {tr('复制研究提示', 'Copy prompt')}</button>
            {privateNotes && <button type="button" className="workspace-tool" onClick={() => { setHeadline(tr(item.zh, item.en)); setText(prompt(item)) }}>
              {tr('作为笔记草稿', 'Use as note draft')}</button>}
          </div>
        </li>)}</ol>
        <h4>{tr('近三日授权资讯标题', 'Approved news headlines from the last three days')}</h4>
        <p>{tr('按关键词筛选的线索，未验证与该产业存在因果关系。', 'Keyword-matched leads, with no verified causal relation to the industry.')}</p>
        {result.data.news.length ? <ul>{result.data.news.map((row) => <li key={row.url}>
          <a href={row.url} target="_blank" rel="noopener noreferrer">{row.title}</a> · {row.source} · {reportTime(row.published_at)}</li>)}</ul> :
          <p>{tr('在已授权的标题中没有匹配项。', 'No matches among the approved headlines.')}</p>}
      </>}
    </ResourceState>
    {privateNotes && <>
      <h4>{tr('私人研究笔记', 'Private research notes')}</h4>
      {noteFilter && <button type="button" className="workspace-tool"
        onClick={() => setNoteFilter(undefined)}>{tr('查看该主题的笔记列表', 'Show notes for this topic')}</button>}
      <form className="deep-research" onSubmit={(event) => void save(event)}>
        <input aria-label={tr('标题', 'Title')} required maxLength={120} value={headline} onChange={(event) => setHeadline(event.currentTarget.value)} />
        <textarea aria-label={tr('正文', 'Note')} required maxLength={8000} value={text} onChange={(event) => setText(event.currentTarget.value)} />
        <button type="submit" className="workspace-tool">{tr('保存研究笔记', 'Save research note')}</button>
      </form>
      <ul className="research-center-list">{notes?.data?.items.map((note) => <li key={note.note_id}>
        <details open={noteFilter === note.note_id}><summary>{note.headline} · {reportTime(note.created_at)}</summary>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{note.note}</pre></details>
      </li>)}</ul>
    </>}
    {(error || notes?.error) && <p role="alert">{error || tr('笔记暂不可读。', 'Could not load notes.')}</p>}
    {notice && <p role="status">{notice}</p>}
  </section>
}
