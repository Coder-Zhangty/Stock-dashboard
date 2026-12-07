import { useEffect, useRef, useState } from 'react'
import { ApiError, fetchWithSession, getApiBaseUrl, requestJson, WORKSPACE_HEADERS } from '../../services/api'
import { RESEARCH_API, usePrivateResource as useResource, type Target } from './contracts'
import { useResearchText } from './shared'

const RUNS = `${RESEARCH_API}/runs`
const ACTIVE = new Set(['queued', 'running', 'cancel_requested'])
type Gap = { code: string; metric_id?: string | null }
type Stage = { stage: string; status: string; references: string[]; gaps: Gap[] }
type Run = { run_id: string; status: string; as_of: string; created_at?: string; report_available: boolean; stages: Stage[]
  last_seq?: number; archive_removed_reason?: string | null }
type Audit = { evidence_sha256: string; report_sha256: string; owner_audit_head: { sequence: number; sha256: string } | null }
type Report = { name: string; as_of: string; method: string; sections: Stage[]; analysis?: { method: string; model: string; protocol: string;
  unavailable_roles?: string[]
  claims: { role?: string; kind: 'interpretation' | 'uncertainty' | 'counterevidence'; text: string; references: string[] }[] } | null;
  highlights?: Record<string, (Finding & { reference: string })[]> }
type Finding = {
  metric_id: string; value: string; unit: string; currency?: string | null; period_end?: string | null
  valuation_date?: string | null
}
type Proof = Finding & {
  source_id?: string; source_ref?: string; available_at?: string; observed_at?: string; formula?: string; input_ids?: string[]
  record_url?: string; record_sha256?: string; period_start?: string
}
type Diff = { state: string; before: Finding | null; after: Finding | null }

function proofValue(row: Finding) {
  return [row.value, row.currency || (row.unit === 'percent' ? '%' : row.unit)].filter(Boolean).join(' ')
}

function downloadJson(name: string, data: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000)
}

export default function DeepResearchPanel({ symbol, modelAvailable, debateAvailable, exportAvailable, initialRun, readOnly }: {
  symbol: Target; modelAvailable?: boolean; debateAvailable?: boolean; exportAvailable?: boolean
  initialRun?: string; readOnly?: boolean
}) {
  const { tr, locale, metric: researchMetric } = useResearchText()
  const valuationLabels: Record<string, string> = {
    pe_issuer_cap_ttm: tr('市值／发行人归母利润（TTM）', 'Market cap / attributable issuer earnings (TTM)'),
    verified_issuer_market_cap: tr('已核准发行人市值', 'Verified issuer market cap'),
    verified_issuer_profit_ttm: tr('已核准归母利润（TTM）', 'Verified attributable earnings (TTM)'),
    verified_fx_rate: tr('估值日汇率', 'Valuation-date FX rate'),
    verified_cap_in_profit_currency: tr('按利润币种换算的市值', 'Market cap in earnings currency'),
    pe_issuer_percentile_3y: tr('发行人市盈率三年分位', 'Three-year issuer P/E percentile'),
    verified_historical_issuer_pe: tr('历史月末发行人市盈率', 'Historical month-end issuer P/E'),
  }
  const metric = (id: string) => valuationLabels[id] ?? researchMetric(id)
  const [revision, setRevision] = useState(0)
  const [selected, setSelected] = useState(initialRun ?? '')
  const [reference, setReference] = useState('')
  const [baseline, setBaseline] = useState('')
  const [historyStatus, setHistoryStatus] = useState('')
  const [historyFrom, setHistoryFrom] = useState('')
  const [historyCursor, setHistoryCursor] = useState('')
  const [auditOpen, setAuditOpen] = useState(false)
  const [exportOpen, setExportOpen] = useState(false)
  const [analysisMode, setAnalysisMode] = useState<'none' | 'narrative' | 'debate'>('none')
  const [progress, setProgress] = useState<Run>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef<string | null>(null)
  const pendingRequest = useRef('')
  const mutation = useRef<AbortController | null>(null)
  const query = new URLSearchParams({ market: symbol.market, code: symbol.code })
  if (historyStatus) query.set('status', historyStatus)
  if (historyFrom) query.set('created_from', historyFrom)
  if (historyCursor) query.set('cursor', historyCursor)
  const history = useResource<{ items: Run[]; cursor?: string | null }>(`${RUNS}?${query}`, revision)
  const path = selected ? `${RUNS}/${selected}` : null
  const run = useResource<Run>(path, revision)
  const activeRun = progress?.run_id === selected && (progress.last_seq ?? 0) > (run?.data?.last_seq ?? -1) ? progress : run?.data
  const status = activeRun?.status
  const watching = !!status && ACTIVE.has(status)
  const report = useResource<Report>(activeRun?.report_available ? `${path}/report` : null, revision)
  const audit = useResource<Audit>(report?.data && auditOpen ? `${path}/audit` : null, revision)
  const proofPath = reference.startsWith('c:') ? 'calculations' : 'evidence'
  const proof = useResource<{ items: Proof[] }>(report?.data && reference ? `${path}/${proofPath}?proof=${encodeURIComponent(reference)}` : null)
  const diff = useResource<{ items: Diff[]; same_inputs: boolean; model?: string | null; base_model?: string | null }>(
    report?.data && baseline ? `${path}/compare?base_run_id=${encodeURIComponent(baseline)}` : null)
  const stageNames: Record<string, string> = {
    profile: tr('公司画像', 'Company profile'), financials: tr('财务', 'Financials'), estimates: tr('盈利预期', 'Estimates'),
    valuation: tr('估值', 'Valuation'), risk: tr('风险', 'Risk'), report: tr('报告', 'Report'),
  }
  const stateNames: Record<string, string> = {
    queued: tr('已排队', 'Queued'), running: tr('研究中', 'Running'), cancel_requested: tr('取消中', 'Cancelling'),
    complete: tr('已完成', 'Complete'), incomplete: tr('资料不完整', 'Incomplete'), failed: tr('未通过校验', 'Failed'),
    cancelled: tr('已取消', 'Cancelled'),
  }
  const gapNames: Record<string, string> = {
    no_approved_quote: tr('无获准的行情', 'No approved quote'),
    verified_period_missing: tr('缺少可核对的财报期', 'Verified reporting periods missing'),
    no_comparable_approved_consensus: tr('没有可比较的获准一致预期', 'No comparable approved consensus'),
    pe_inputs_unverified: tr('市盈率输入暂无法核实', 'PE inputs could not be verified'),
    pb_inputs_unverified: tr('市净率输入暂无法核实', 'PB inputs could not be verified'),
    issuer_valuation_source_conflict: tr('可比较来源有分歧，未采用该组数据计算倍数', 'Comparable sources disagree; no multiple was calculated from these inputs'),
    issuer_valuation_nonpositive_profit: tr('归母利润非正，不计算市盈率', 'No P/E for non-positive attributable earnings'),
    issuer_valuation_history_insufficient: tr('缺少同来源、同口径的月末数据，无法计算三年分位', 'Too few comparable month-end values from one source for a three-year percentile'),
    instrument_per_share_basis_unverified: tr('股类或存托凭证换算关系缺少可验证依据', 'The share-class or depositary-receipt conversion basis is unverified'),
    cash_profit_basis_unverified: tr('现金流与利润暂不可比较', 'Cash flow and profit are not comparable'),
    stale_quote: tr('行情已过期', 'Quote is stale'), stale_financials: tr('财务缓存已过期', 'Financial cache is stale'),
    debate_roles_unavailable: tr('部分角色未通过校验', 'Some debate roles did not pass validation'),
  }
  const roles: Record<string, string> = {
    supportive: tr('支持观点', 'Supporting view'), skeptical: tr('质疑观点', 'Skeptical view'), review: tr('独立复核', 'Review'),
  }
  const date = (value: string) => new Date(value).toLocaleString(locale)
  const reload = () => setRevision((current) => current + 1)

  useEffect(() => () => mutation.current?.abort(), [])
  useEffect(() => {
    if (!path || !watching) return
    const url = path
    const controller = new AbortController()
    let stream: AbortController | null = null
    let reading = false
    let lastSeq = 0
    let retryAt = 0
    let lastRefresh = 0
    let finished = false
    async function refresh() {
      if (finished || reading || controller.signal.aborted || document.hidden) return
      reading = true
      lastRefresh = Date.now()
      try {
        const next = await requestJson<Run>(url, { cache: 'no-store', signal: controller.signal })
        if (controller.signal.aborted) return
        lastSeq = Math.max(lastSeq, next.last_seq ?? 0)
        setProgress(next)
        if (!ACTIVE.has(next.status)) {
          finished = true
          stream?.abort()
          setRevision((current) => current + 1)
        }
      } catch (cause) {
        if (!controller.signal.aborted && cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
          finished = true
          stream?.abort()
          setProgress(undefined)
          setRevision((current) => current + 1)
        }
      } finally {
        reading = false
      }
    }
    async function follow() {
      if (finished || stream || controller.signal.aborted || document.hidden) return
      const connection = new AbortController()
      stream = connection
      try {
        const response = await fetchWithSession(getApiBaseUrl(), `${url}/events`, {
          headers: { Accept: 'text/event-stream', 'Last-Event-ID': String(lastSeq) },
          cache: 'no-store', signal: connection.signal,
        })
        if (response.status === 409) lastSeq = 0
        if (!response.ok || !response.body || !response.headers.get('content-type')?.includes('text/event-stream')) return
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
        try {
          let tail = ''
          while (!connection.signal.aborted) {
            const { value, done } = await reader.read()
            if (done) break
            const lines = (tail + value).split('\n')
            tail = lines.pop() ?? ''
            let highest = lastSeq
            for (const line of lines) {
              const match = /^id: (\d+)\r?$/.exec(line)
              if (match && Number.isSafeInteger(Number(match[1]))) highest = Math.max(highest, Number(match[1]))
            }
            if (highest > lastSeq) {
              lastSeq = highest
              await refresh()
            }
          }
        } finally {
          await reader.cancel().catch(() => {})
          reader.releaseLock()
        }
      } catch {
        // Bounded polling resumes if the stream or a proxy interrupts the connection.
      } finally {
        stream = null
        retryAt = Date.now() + 6_000
        await refresh()
      }
    }
    async function tick() {
      if (finished || controller.signal.aborted || document.hidden) return
      if (stream) {
        if (Date.now() - lastRefresh >= 4500) await refresh()
        return
      }
      await refresh()
      if (Date.now() >= retryAt) void follow()
    }
    function visibilityChanged() {
      if (document.hidden) stream?.abort()
      else { retryAt = 0; void tick() }
    }
    const timer = window.setInterval(() => void tick(), 1_500)
    document.addEventListener('visibilitychange', visibilityChanged)
    void tick()
    return () => {
      controller.abort()
      stream?.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', visibilityChanged)
    }
  }, [path, watching])

  function choose(id: string) {
    setSelected(id)
    setProgress(undefined)
    setReference('')
    setBaseline('')
    setAuditOpen(false)
    setExportOpen(false)
  }

  async function write(cancel: boolean, rerun = false) {
    if (mutation.current || (cancel && !path)) return
    const controller = new AbortController()
    mutation.current = controller
    setBusy(true)
    setError('')
    const body = cancel ? undefined : JSON.stringify({ instrument: { market: symbol.market, code: symbol.code },
      include_model_analysis: !!(modelAvailable && analysisMode === 'narrative'),
      ...(debateAvailable && analysisMode === 'debate' ? { include_debate: true } : {}),
      locale: locale.startsWith('zh') ? 'zh' : 'en',
      ...(rerun ? { baseline_run_id: selected } : {}) })
    if (body !== undefined && (!pending.current || pendingRequest.current !== body)) {
      pending.current = crypto.randomUUID()
      pendingRequest.current = body
    }
    try {
      const response = await requestJson<Run>(cancel ? `${path}/cancel` : RUNS, {
        method: 'POST', signal: controller.signal, cache: 'no-store',
        headers: { ...WORKSPACE_HEADERS, ...(!cancel ? { 'Idempotency-Key': pending.current ?? crypto.randomUUID() } : {}) },
        body,
      })
      if (controller.signal.aborted) return
      pending.current = null
      pendingRequest.current = ''
      choose(response.run_id)
      setProgress(response)
      reload()
    } catch (cause) {
      if (controller.signal.aborted) return
      if (cause instanceof ApiError && [403, 409, 422, 429].includes(cause.status)) {
        pending.current = null
        pendingRequest.current = ''
      }
      setError(cause instanceof ApiError && cause.status === 429 ?
        tr('已达到研究配额，请等待现有任务结束或配额重置。', 'Research quota reached. Wait for a run to finish or the quota to reset.') :
        tr('暂时无法提交，请重试。', 'Could not submit. Try again.'))
    } finally {
      mutation.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function download() {
    if (!path || mutation.current) return
    const controller = new AbortController()
    mutation.current = controller
    setBusy(true)
    setError('')
    try {
      const result = await requestJson(`${path}/share-card`, {
        method: 'POST', headers: WORKSPACE_HEADERS, cache: 'no-store', signal: controller.signal,
      })
      if (controller.signal.aborted) return
      downloadJson(`${symbol.market}-${symbol.code}-research.json`, result)
      setExportOpen(false)
      reload()
    } catch {
      if (!controller.signal.aborted) setError(tr('没有可导出的获准数据，或暂时无法生成文件。', 'No approved facts to export, or export is unavailable.'))
    } finally {
      mutation.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  const historyRows = history?.data?.items ?? []
  const reading = proof?.data?.items[0]
  const state = (key: string) => stateNames[key] ?? key
  const archiveRemoved = activeRun?.archive_removed_reason
  function stages(items: Stage[]) {
    return <ol className="deep-research-stage-list">
      {items.map((item) => <li key={item.stage}>
      <strong>{stageNames[item.stage] ?? item.stage}</strong> · {state(item.status)}
        {!!report?.data?.highlights?.[item.stage]?.length && <ul>
          {report.data.highlights[item.stage].map((reading) => <li key={reading.reference}>
            <button type="button" className="workspace-tool" onClick={() => setReference(reading.reference)}>
              {metric(reading.metric_id)}: {proofValue(reading)}</button> · {reading.valuation_date ?? reading.period_end ?? '—'}
          </li>)}
        </ul>}
        {!!item.gaps.length && <ul>{item.gaps.map((gap, index) => <li key={`${gap.code}:${gap.metric_id}:${index}`}>
          {gapNames[gap.code] ?? gap.code}{gap.metric_id ? ` · ${gap.metric_id}` : ''}
        </li>)}</ul>}
        {report?.data && !!item.references.length && <details>
          <summary>{tr('查看证据和计算', 'View evidence and calculations')} ({item.references.length})</summary>
          <div className="deep-research-references">
            {item.references.map((id) => <button className="workspace-tool" type="button" key={id} aria-pressed={reference === id}
              onClick={() => setReference(id)}>{id.slice(0, 10)}</button>)}
          </div>
        </details>}
      </li>)}
    </ol>
  }

  return <section className="deep-research">
    <h3>{tr('个股深度研究', 'Company deep research')}</h3>
    <p>{tr('生成按时点冻结的研究记录。数据和计算可回查，缺失项会标明。', 'Create a point-in-time research record with traceable evidence, calculations and gaps.')}</p>
    <div className="research-center-controls">
      {!readOnly && modelAvailable && <label>{tr('云端 AI 与证据外发', 'Cloud AI and evidence sharing')} <select value={analysisMode}
        disabled={busy} onChange={(event) => {
          const selected = event.currentTarget.value
          setAnalysisMode(selected === 'debate' ? 'debate' : selected === 'narrative' ? 'narrative' : 'none')
          pending.current = null
        }}>
        <option value="none">{tr('确定性报告，不发送', 'Deterministic report, no cloud AI')}</option>
        <option value="narrative">{tr('允许发送获准证据，生成解读', 'Send approved evidence for interpretation')}</option>
        {debateAvailable && <option value="debate">{tr('允许发送获准证据，多空与复核', 'Send approved evidence for opposing views and review')}</option>}
      </select></label>}
      {!readOnly && <button className="workspace-tool" type="button" disabled={busy || (!!status && ACTIVE.has(status))}
        onClick={() => void write(false)}>{tr('确认启动研究', 'Start research')}</button>}
      <button className="workspace-tool" type="button" onClick={reload}>{tr('刷新记录', 'Refresh records')}</button>
      <label>{tr('归档筛选', 'Archive status')} <select value={historyStatus} onChange={(event) => {
        setHistoryStatus(event.currentTarget.value); setHistoryCursor('')
      }}><option value="">{tr('全部状态', 'All statuses')}</option>{Object.entries(stateNames).map(([key, label]) =>
        <option key={key} value={key}>{label}</option>)}</select></label>
      <label>{tr('创建于此日或之后（UTC）', 'Created on or after (UTC)')} <input type="date" value={historyFrom}
        onChange={(event) => { setHistoryFrom(event.currentTarget.value); setHistoryCursor('') }} /></label>
      <label>{tr('历史记录', 'History')} <select value={selected} onChange={(event) => choose(event.currentTarget.value)}>
        <option value="">{tr('选择一次研究', 'Choose a run')}</option>
        {selected && !historyRows.some((item) => item.run_id === selected) &&
          <option value={selected}>{tr('当前研究', 'Current run')}</option>}
        {historyRows.map((item) => <option key={item.run_id} value={item.run_id}>{date(item.created_at ?? item.as_of)} · {state(item.status)}</option>)}
      </select></label>
      {historyCursor && <button type="button" className="workspace-tool" onClick={() => setHistoryCursor('')}>{tr('最新一页', 'First page')}</button>}
      {history?.data?.cursor && <button type="button" className="workspace-tool" onClick={() => setHistoryCursor(history.data?.cursor ?? '')}>
        {tr('更早记录', 'Older records')}</button>}
    </div>
    {(error || history?.error || run?.error || report?.error) && <p role="alert">
      {error || tr('暂时无法读取研究记录，请重试，或检查当前来源是否仍获授权。', 'Could not load research. Retry or check source authorization.')}
    </p>}
    {activeRun && <>
      <div role="status">{state(activeRun.status)} · {tr('研究截点', 'Cutoff')} {date(activeRun.as_of)}</div>
      {archiveRemoved && <p>{archiveRemoved === 'retention_expired' ? tr('归档已到期，报告与证据不可读取。', 'The archive expired; its report and evidence are unavailable.') :
        archiveRemoved === 'source_permission_changed' ? tr('来源授权已变更，归档内容不可读取。', 'The archived content is unavailable after a source permission change.') :
          tr('归档校验失败，内容不可读取。', 'The archive failed verification; its content is unavailable.')}</p>}
      {status && ACTIVE.has(status) && <button className="workspace-tool" type="button" disabled={busy || status === 'cancel_requested'}
        onClick={() => void write(true)}>{tr('请求取消', 'Request cancellation')}</button>}
      {stages(report?.data?.sections ?? activeRun.stages)}
    </>}
    {report?.data && <div className="research-center-controls">
      {!readOnly && <button type="button" className="workspace-tool" disabled={busy} onClick={() => void write(false, true)}>
        {tr('用同一证据重新研究', 'Rerun with the same evidence')}</button>}
      <button type="button" className="workspace-tool" aria-expanded={auditOpen} onClick={() => setAuditOpen((current) => !current)}>
        {tr('校验摘要', 'Verification digests')}</button>
      {exportAvailable && <button type="button" className="workspace-tool" aria-expanded={exportOpen}
        onClick={() => setExportOpen((current) => !current)}>{tr('生成分享卡', 'Create share card')}</button>}
      <label>{tr('对比前次研究', 'Compare with previous run')} <select value={baseline} onChange={(event) => setBaseline(event.currentTarget.value)}>
        <option value="">{tr('选择对比记录', 'Choose a baseline')}</option>
        {historyRows.filter((item) => item.report_available && item.run_id !== selected).map((item) =>
          <option key={item.run_id} value={item.run_id}>{date(item.created_at ?? item.as_of)}</option>)}
      </select></label>
    </div>}
    {auditOpen && audit?.data && <dl className="deep-research-proof" style={{ overflowWrap: 'anywhere' }}>
      <dt>{tr('证据快照 SHA-256', 'Evidence snapshot SHA-256')}</dt><dd>{audit.data.evidence_sha256}</dd>
      <dt>{tr('归档报告 SHA-256', 'Archived report SHA-256')}</dt><dd>{audit.data.report_sha256}</dd>
      {audit.data.owner_audit_head && <><dt>{tr('账号审计链头', 'Account audit head')} #{audit.data.owner_audit_head.sequence}</dt>
        <dd>{audit.data.owner_audit_head.sha256}</dd></>}
      <dd><button type="button" className="workspace-tool" onClick={() => downloadJson(`research-audit-${selected}.json`, audit.data)}>
        {tr('下载摘要用于独立核对', 'Download digests for independent verification')}</button></dd>
    </dl>}
    {auditOpen && audit?.error && <p role="alert">{tr('无法读取校验摘要。', 'Could not read verification digests.')}</p>}
    {report?.data && exportOpen && <section className="deep-research-proof">
      <p>{tr('下载 JSON：包含获准导出的来源事实、日期和证据缺口。', 'Download JSON with source facts approved for export, dates, and evidence gaps.')}</p>
      <button type="button" className="workspace-tool" disabled={busy} onClick={() => void download()}>
        {tr('确认下载分享卡', 'Confirm share card download')}</button>
    </section>}
    {report?.data?.analysis && <section className="deep-research-proof">
      <h4>{report.data.analysis.method === 'same-evidence-debate-v1' ? tr('同证据多空研究', 'Same-evidence debate') :
        tr('AI 解读', 'AI interpretation')} · {report.data.analysis.model}</h4>
      {!!report.data.analysis.unavailable_roles?.length && <p>{tr('未通过校验的角色', 'Unavailable roles')}:{
        report.data.analysis.unavailable_roles.map((role) => roles[role] ?? role).join(', ')}</p>}
      <ol>{report.data.analysis.claims.map((claim, index) => <li key={index}>
        {claim.role && roles[claim.role] && <strong>{roles[claim.role]} · </strong>}
        <strong>{claim.kind === 'uncertainty' ? tr('待核实', 'Uncertainty') : claim.kind === 'counterevidence' ?
          tr('反证', 'Counterevidence') : tr('推断', 'Interpretation')}</strong> · {claim.text}
        <div className="deep-research-references">{claim.references.map((id) => <button type="button"
          className="workspace-tool" key={id} onClick={() => setReference(id)}>{id.slice(0, 10)}</button>)}</div>
      </li>)}</ol>
    </section>}
    {proof?.error && <p role="alert">{tr('无法打开这条证据。', 'Could not retrieve this evidence.')}</p>}
    {reading && <section className="deep-research-proof" aria-live="polite">
      <h4>{metric(reading.metric_id)} · {proofValue(reading)}</h4>
      <p>{[reading.period_end, reading.valuation_date, reading.source_id, reading.source_ref, reading.formula].filter(Boolean).join(' · ')}</p>
      {reading.metric_id === 'pe_issuer_percentile_3y' && <p>
        {tr('历史样本（月末）', 'History (month-end)')}: {Math.max(0, (reading.input_ids?.length ?? 0) - 1)}
        {' · '}{reading.period_start} — {reading.period_end}</p>}
      {reading.record_url && <a href={reading.record_url} target="_blank" rel="noopener noreferrer">
        {tr('打开来源记录链接', 'Open the source record link')}</a>}
      {reading.record_sha256 && <p><small>{tr('标准化记录 SHA-256', 'Normalized record SHA-256')}: <code>{reading.record_sha256}</code></small></p>}
      {reading.available_at && <p>{tr('可用时间', 'Available')} {date(reading.available_at)}
        {reading.observed_at && <> · {tr('取得时间', 'Observed')} {date(reading.observed_at)}</>}</p>}
      {reading.input_ids?.map((id) => <button type="button" className="workspace-tool" key={id}
        onClick={() => setReference(id)}>{tr('计算输入', 'Calculation input')} {id.slice(0, 10)}</button>)}
    </section>}
    {diff?.error && <p role="alert">{tr('无法对比这两次研究。', 'Could not compare these runs.')}</p>}
    {diff?.data && <small>{diff.data.same_inputs ? tr('两次使用相同证据和计算。', 'Same evidence and calculations.') :
      tr('两次使用不同快照，模型结果不可直接排名。', 'Different snapshots; model results cannot be ranked directly.')}
      {' · '}{diff.data.base_model ?? '—'} → {diff.data.model ?? '—'}</small>}
    {diff?.data && (diff.data.items.length ? <ul className="deep-research-stage-list">
      {diff.data.items.map((item, index) => <li key={index}>
        <strong>{item.after?.metric_id ?? item.before?.metric_id}</strong> · {item.state} · {item.before ? proofValue(item.before) : '—'}
        {' → '}{item.after ? proofValue(item.after) : '—'} · {item.after?.period_end ?? item.before?.period_end ?? '—'}
      </li>)}
    </ul> : <p>{tr('没有可显示的证据差异。', 'No evidence differences to show.')}</p>)}
  </section>
}
