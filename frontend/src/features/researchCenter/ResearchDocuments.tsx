import { useEffect, useRef, useState } from 'react'
import { fetchWithSession, getApiBaseUrl, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { usePrivateResource as useResource } from './contracts'
import { useResearchText } from './shared'

const LIBRARY = '/api/library'
type Excerpt = { locator_id: string; body: string; label: string; version: string; extraction?: string; confidence?: number | null
  start_offset?: number | null; end_offset?: number | null }
type Index = { status: string; extraction?: string; version?: string; index_state?: string; index_mode?: string
  embedding_present?: boolean; embedding_ready?: boolean }
type ModelRoute = { profileId: string; revision: number; model: string; protocol: string }
type Answer = { text: string; citations: string[] }
type SearchMethod = 'keyword' | 'hybrid'
type Hit = { locator_id: string; preview: string; label: string; extraction?: string; confidence?: number | null
  matches?: ('keyword' | 'semantic')[] }

export default function ResearchDocuments({ allowModel, allowOcr, allowEmbeddings }: {
  allowModel?: boolean; allowOcr?: boolean; allowEmbeddings?: boolean
}) {
  const { tr } = useResearchText()
  const [item, setItem] = useState('')
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState<{ query: string; method: SearchMethod }>()
  const [method, setMethod] = useState<SearchMethod>('keyword')
  const [contents, setContents] = useState<{ items?: Hit[]; error?: boolean }>()
  const [locator, setLocator] = useState('')
  const [revision, setRevision] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState<Excerpt[]>([])
  const [question, setQuestion] = useState('')
  const [confirmExternal, setConfirmExternal] = useState(false)
  const [answer, setAnswer] = useState<Answer>()
  const controller = useRef<AbortController | null>(null)
  const attempt = useRef('')
  const base = item ? `${LIBRARY}/${item}` : ''
  const files = useResource<{ items: { id: string; name: string }[] }>(LIBRARY, revision)
  const index = useResource<Index>(base ? `${base}/research-index` : null, revision)
  const detail = useResource<Excerpt>(base && locator ? `${base}/locators/${locator}` : null, revision)
  const route = useResource<ModelRoute>(allowModel && selected.length ? `${LIBRARY}/research-model` : null, revision)
  const processing = index?.data?.index_state === 'queued' || index?.data?.index_state === 'processing'
  const activeFile = files?.data?.items.find((row) => row.id === item)
  useEffect(() => () => controller.current?.abort(), [])
  useEffect(() => {
    setContents(undefined)
    if (!base || !search) return
    const request = new AbortController()
    void requestJson<{ items: Hit[] }>(`${base}/research-search`, {
      method: 'POST', headers: WORKSPACE_HEADERS, cache: 'no-store', signal: request.signal, body: JSON.stringify(search),
    }).then((data) => { if (!request.signal.aborted) setContents(data) }).catch(() => {
      if (!request.signal.aborted) setContents({ error: true })
    })
    return () => request.abort()
  }, [base, search])
  useEffect(() => {
    if (!processing) return
    const timer = window.setInterval(() => {
      if (!document.hidden) setRevision((previous) => previous + 1)
    }, 1_600)
    return () => window.clearInterval(timer)
  }, [processing])

  function select(id: string) {
    setItem(id); setQuery(''); setSearch(undefined); setContents(undefined); setMethod('keyword'); setLocator('')
    clearExcerpts()
  }
  function resetQuestion() {
    setAnswer(undefined)
    setConfirmExternal(false)
    attempt.current = ''
  }
  function clearExcerpts() {
    setSelected([])
    setQuestion('')
    resetQuestion()
  }
  async function action(method: 'POST' | 'DELETE' | 'answer' | 'ocr' | 'embedding' | 'removeEmbedding', file?: File) {
    if (controller.current) return
    const request = new AbortController()
    controller.current = request
    setBusy(true)
    setError('')
    try {
      if (file) {
        const form = new FormData()
        form.append('file', file)
        const result = await fetchWithSession(getApiBaseUrl(), `${LIBRARY}/upload`, { method: 'POST', body: form, signal: request.signal })
        if (!result.ok) throw new Error()
        const data: { id: string } = await result.json()
        if (!request.signal.aborted) select(data.id)
      } else if (method === 'answer') {
        if (!base || !route?.data || !selected.length || !confirmExternal) return
        attempt.current ||= crypto.randomUUID()
        const response = await requestJson<{ answer: Answer }>(`${base}/research-answer`, {
          method: 'POST', headers: WORKSPACE_HEADERS, signal: request.signal, cache: 'no-store',
          body: JSON.stringify({ question, confirm_external: true, route: route.data, version: selected[0].version,
            locators: selected.map((row) => row.locator_id), attempt_id: attempt.current }),
        })
        if (!request.signal.aborted) { setAnswer(response.answer); setConfirmExternal(false) }
        return
      } else {
        const embedding = method === 'embedding' || method === 'removeEmbedding'
        const path = embedding ? `${base}/research-embedding` : method === 'ocr' ? `${base}/research-ocr` : `${base}/research-index`
        await requestJson(path, { method: method === 'DELETE' || method === 'removeEmbedding' ? 'DELETE' : 'POST',
          headers: WORKSPACE_HEADERS, signal: request.signal,
          body: method === 'embedding' ? JSON.stringify({ version: index?.data?.version, confirm_local: true }) : undefined })
        if (!request.signal.aborted) {
          setSearch(undefined); setContents(undefined); setLocator(''); clearExcerpts()
          if (method === 'removeEmbedding') setMethod('keyword')
        }
      }
      if (!request.signal.aborted) setRevision((previous) => previous + 1)
    } catch {
      if (!request.signal.aborted) setError(method === 'answer' ?
        tr('无法取得通过引用校验的回答。请检查资料版本、模型线路和用量。', 'No citation-validated answer. Check the document version, model route and usage.') :
        method === 'embedding' || method === 'removeEmbedding' ? tr('向量索引操作未完成。', 'Could not update the vector index.') :
          tr('文档操作未完成，请检查格式和文件大小。', 'Document operation failed. Check format and size.'))
    } finally {
      controller.current = null
      if (!request.signal.aborted) setBusy(false)
    }
  }

  const states: Record<string, string> = { needs_ocr: tr('扫描件需要文字识别', 'This scan requires OCR'), partial: tr('部分已索引', 'Partially indexed'),
    ready: tr('已索引', 'Indexed'), not_indexed: tr('未索引', 'Not indexed'), unsupported: tr('格式暂不支持', 'Unsupported') }
  const searchable = index?.data?.status === 'ready' || index?.data?.status === 'partial'
  const processingText = index?.data?.index_mode === 'ocr' ? tr('正在本地识别扫描件…', 'Recognizing the scan locally…') :
    index?.data?.index_mode === 'embedding' ? tr('正在建立本地向量索引…', 'Building the local vector index…') :
      tr('正在提取文档…', 'Extracting the document…')
  const ocrCaption = (confidence?: number | null) => confidence == null ? 'OCR' :
    tr(`OCR · 识别置信度 ${confidence}/100`, `OCR · recognition confidence ${confidence}/100`)
  return <section className="deep-research">
    <h3>{tr('个人研报与页段定位', 'Personal research documents')}</h3>
    <p>{tr('索引仅在当前账号内检索。向量在服务端本地生成；云端问答需要另行确认。', 'Indexes are private to your account. Vectors are generated on the server; cloud Q&A requires separate confirmation.')}</p>
    <div className="research-center-controls">
      <label>{tr('添加文档', 'Add document')} <input type="file" accept=".pdf,.docx,.txt,.md,.csv" disabled={busy} onChange={(event) => {
        const file = event.currentTarget.files?.[0]
        if (file) void action('POST', file)
        event.currentTarget.value = ''
      }} /></label>
      <label>{tr('文档', 'Document')} <select value={item} disabled={busy} onChange={(event) => select(event.currentTarget.value)}>
        <option value="">—</option>{files?.data?.items.map((row) => <option value={row.id} key={row.id}>{row.name}</option>)}</select></label>
      {base && <><button type="button" className="workspace-tool" disabled={busy || processing} onClick={() => void action('POST')}>{tr('建立索引', 'Index document')}</button>
        {allowOcr && activeFile?.name.toLowerCase().endsWith('.pdf') && index?.data?.extraction !== 'ocr' &&
          <button type="button" className="workspace-tool" disabled={busy || processing}
            onClick={() => void action('ocr')}>{tr('本地识别扫描页', 'Run local OCR')}</button>}
        {allowEmbeddings && searchable && !index?.data?.embedding_ready &&
          <button type="button" className="workspace-tool" disabled={busy || processing}
            onClick={() => void action('embedding')}>{tr('允许为此版本建立本地向量索引', 'Build a local vector index for this version')}</button>}
        {(index?.data?.embedding_present || index?.data?.index_mode === 'embedding') &&
          <button type="button" className="workspace-tool" disabled={busy} onClick={() => void action('removeEmbedding')}>
            {tr('撤回向量索引', 'Remove vector index')}</button>}
        {(index?.data?.version || index?.data?.index_state) && <button type="button" className="workspace-tool" disabled={busy}
          onClick={() => void action('DELETE')}>{tr('移除索引', 'Remove index')}</button>}</>}
    </div>
    {(error || files?.error || index?.error || contents?.error || detail?.error) &&
      <p role="alert">{error || tr('文档内容暂不可用。', 'The document is unavailable.')}</p>}
    {index?.data && <p role="status">{processing ? processingText : index.data.index_state === 'failed' ?
      tr('索引任务失败，请重试。', 'The index job failed. Try again.') : states[index.data.status] ?? index.data.status}</p>}
    {searchable && <form className="research-center-controls" onSubmit={(event) => {
      event.preventDefault()
      if (!query.trim()) return
      setSearch({ query: query.trim(), method: allowEmbeddings && index?.data?.embedding_ready ? method : 'keyword' }); setLocator('')
    }}>
      <input type="search" required maxLength={160} value={query} aria-label={tr('检索词', 'Search terms')} onChange={(event) => setQuery(event.currentTarget.value)} />
      {allowEmbeddings && index?.data?.embedding_ready && <label>{tr('检索方式', 'Search method')}
        <select value={method} onChange={(event) => setMethod(event.currentTarget.value as SearchMethod)}>
          <option value="keyword">{tr('关键词', 'Keyword')}</option><option value="hybrid">{tr('关键词与语义', 'Keyword and semantic')}</option>
        </select>
      </label>}
      <button type="submit" className="workspace-tool">{tr('搜索页段', 'Search excerpts')}</button>
    </form>}
    {search && !contents && <p role="status">{tr('正在检索…', 'Searching…')}</p>}
    {contents?.items && (!contents.items.length ? <p>{tr('未找到所在页段。', 'No matching excerpts.')}</p> :
      <ul className="research-center-list">{contents.items.map((hit) => <li key={hit.locator_id}><button type="button"
        className="workspace-tool" onClick={() => setLocator(hit.locator_id)}>{hit.label}</button>
        {hit.extraction === 'ocr' && <small> · {ocrCaption(hit.confidence)}</small>}
        {hit.matches?.includes('semantic') && <small> · {tr('语义命中', 'Semantic match')}</small>}<p>{hit.preview}</p></li>)}</ul>)}
    {detail?.data && <section className="deep-research-proof"><h4>{detail.data.label}</h4><small>{detail.data.version.slice(0, 12)}
      {detail.data.extraction === 'ocr' && ` · ${ocrCaption(detail.data.confidence)}`}
      {detail.data.start_offset != null && ` · ${detail.data.start_offset}–${detail.data.end_offset}`}</small>
      <pre style={{ whiteSpace: 'pre-wrap' }}>{detail.data.body}</pre>
      {allowModel && <button type="button" className="workspace-tool" disabled={busy || selected.length >= 3 ||
        selected.some((row) => row.locator_id === detail.data?.locator_id)} onClick={() => {
        if (!detail.data) return
        setSelected((rows) => [...rows, detail.data!])
        resetQuestion()
      }}>{tr('选入模型待发送片段', 'Select excerpt for the model')}</button>}
    </section>}
    {allowModel && searchable && !!selected.length && <form className="deep-research-proof" onSubmit={(event) => {
      event.preventDefault(); void action('answer')
    }}>
      <h4>{tr('引用所选片段问答', 'Ask using the selected excerpts')}</h4>
      <ul>{selected.map((row) => <li key={row.locator_id}>
        <details><summary>{row.label}</summary><pre style={{ whiteSpace: 'pre-wrap' }}>{row.body}</pre></details>
        <button type="button" className="workspace-tool" disabled={busy} onClick={() => {
          setSelected((rows) => rows.filter((entry) => entry.locator_id !== row.locator_id)); resetQuestion()
        }}>{tr('去除片段', 'Remove excerpt')}</button>
      </li>)}</ul>
      {route?.error && <p>{tr('当前账号未配置可用的云端研究模型。', 'There is no configured cloud research model for this account.')}</p>}
      <label>{tr('问题', 'Question')} <textarea minLength={3} required maxLength={600} value={question} disabled={busy}
        onChange={(event) => { setQuestion(event.currentTarget.value); resetQuestion() }} /></label>
      {route?.data && <label><input type="checkbox" checked={confirmExternal} disabled={busy} onChange={(event) => setConfirmExternal(event.currentTarget.checked)} />
        {tr('确认发送问题及上面所选片段到', 'Send the question and selected excerpts to')} {route.data.model} ({route.data.protocol})</label>}
      <button type="submit" className="workspace-tool" disabled={busy || !route?.data || !confirmExternal}>
        {tr('发送并生成带引用的回答', 'Send and generate cited answer')}</button>
      {answer && <section aria-live="polite">
        <p style={{ whiteSpace: 'pre-wrap' }}>{answer.text}</p>
        {answer.citations.map((id) => <button type="button" key={id} className="workspace-tool"
          onClick={() => setLocator(id)}>{selected.find((row) => row.locator_id === id)?.label}</button>)}
      </section>}
    </form>}
  </section>
}
