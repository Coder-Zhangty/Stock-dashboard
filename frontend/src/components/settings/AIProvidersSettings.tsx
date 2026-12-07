import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Activity, Bot, Check, ClipboardPaste, Copy, Eye, EyeOff, Plus, Radio, Server, Trash2, X } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { toErrorMessage } from '../../services/api'
import { supportsPasskeys } from '../../services/auth'
import { isDeviceDirect, useAIProviderStore, type AIPreferences, type Capability, type Choice, type Health,
  type LLMProtocol, type LLMProviderProfile, type ModelItem, type ProfileDraft, type Role, type SecretValues } from '../../services/aiProviderStore'
import { directModels, llmEndpoint, probeDirect } from '../../services/llmDirect'
import './ai-providers.css'

const protocolNames: Record<LLMProtocol, string> = {
  openai_compatible: 'OpenAI Compatible', anthropic_messages: 'Anthropic Messages',
  gemini_native: 'Gemini Native', openai_responses: 'OpenAI Responses',
}
const presets: [string, LLMProtocol, string][] = [
  ['OpenAI', 'openai_compatible', 'https://api.openai.com/v1'],
  ['Anthropic Claude', 'anthropic_messages', 'https://api.anthropic.com/v1'],
  ['Google Gemini', 'gemini_native', 'https://generativelanguage.googleapis.com/v1beta'],
  ['DeepSeek', 'openai_compatible', 'https://api.deepseek.com/v1'],
  ['阿里云百炼 / Bailian', 'openai_compatible', 'https://dashscope.aliyuncs.com/compatible-mode/v1'],
  ['OpenRouter', 'openai_compatible', 'https://openrouter.ai/api/v1'],
  ['自定义 / Custom', 'openai_compatible', 'https://'],
  ['Ollama', 'openai_compatible', 'http://127.0.0.1:11434/v1'],
]
const abilities = [['tools', '画布操控', 'Canvas tools'], ['reasoning', '深度推理', 'Reasoning'], ['vision', '识图', 'Vision']] as const
const roles: [Role, string, string][] = [['chart_agent', '图表对话与画布操控', 'Chart agent and canvas'],
  ['multi_agent_debate', '多智能体辩论与 F10 排雷', 'Debate and F10 review'], ['autopilot_daemon', '盘中异动自动归因', 'Autopilot attribution'],
  ['company_research', '个股深度研究解读', 'Company research interpretation']]
const blank: ProfileDraft = { profileName: '', color: '#2962FF', protocol: 'openai_compatible', baseUrl: '',
  timeoutSeconds: 30, routeMode: 'AUTO', models: [] }
type Translate = (zh: string, en: string) => string
type Store = ReturnType<typeof useAIProviderStore>

function diagnostic(health: Health, tr: Translate) {
  const known: Record<number, [string, string]> = {
    401: ['API 密钥无效或已过期，请检查密钥。', 'Invalid or expired API key.'],
    402: ['中转站余额不足。', 'The provider account has insufficient balance.'],
    403: ['供应商拒绝访问此模型。', 'The provider refused access to this model.'],
    404: ['未找到模型或端点，请核对地址和模型列表。', 'Model or endpoint not found. Check the URL and model list.'],
    429: ['供应商限流，已尝试配置的密钥。', 'Rate limited after trying the configured key pool.'],
    502: ['供应商不可用或响应格式不兼容。', 'The provider is unavailable or returned an incompatible response.'],
    504: ['连接超时或未收到首字。', 'Timed out before receiving a first token.'],
  }
  return `${health.status ? `(${health.status}) ` : ''}${tr(...(known[health.status ?? 0] ?? [health.errorMessage ?? '连接失败', health.errorMessage ?? 'Connection failed']))}`
}

function Switch({ checked, onChange, children }: { checked: boolean; onChange: (value: boolean) => void; children: ReactNode }) {
  return <label className="ai-setting-row"><span>{children}</span><input className="settings-switch" type="checkbox" role="switch"
    checked={checked} onChange={(event) => onChange(event.target.checked)} /></label>
}

function Select({ title, value, options, onChange }: {
  title: string; value: string; options: [string, string][]; onChange: (value: string) => void
}) {
  return <label className="ai-setting-row"><span>{title}</span>
    <select value={value} onChange={(event) => onChange(event.target.value)}>
      {options.map(([id, name]) => <option value={id} key={id}>{name}</option>)}
    </select></label>
}

function Drawer({ profile, initial, fetchOnOpen, store, tr, close, test }: {
  profile?: LLMProviderProfile; initial?: ProfileDraft; store: Store; tr: Translate; close: () => void
  fetchOnOpen?: boolean
  test: (profile: LLMProviderProfile, model?: string, credentials?: SecretValues) => Promise<void>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const form = useRef<HTMLFormElement>(null)
  const [draft, setDraft] = useState<ProfileDraft>(() => profile ? {
    profileName: profile.profileName, baseUrl: profile.baseUrl, protocol: profile.protocol, color: profile.color,
    models: profile.models, timeoutSeconds: profile.timeoutSeconds, routeMode: profile.routeMode,
  } : { ...blank, ...initial })
  const [keys, setKeys] = useState('')
  const [headers, setHeaders] = useState('')
  const [keysChanged, markKeys] = useState(false)
  const [headersChanged, markHeaders] = useState(false)
  const [visible, setVisible] = useState(false)
  const [unlock, setUnlock] = useState(false)
  const [password, setPassword] = useState('')
  const [totp, setTotp] = useState('')
  const [model, setModel] = useState('')
  const [remote, setRemote] = useState<string[]>()
  const [filter, setFilter] = useState('')
  const [picked, setPicked] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const testAfter = useRef(false)
  const revealRequest = useRef(false)
  const deviceStorage = useRef(store.local)
  const direct = store.local || isDeviceDirect(draft)

  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    return () => node?.close()
  }, [])

  function update<K extends keyof ProfileDraft>(name: K, value: ProfileDraft[K]) {
    setDraft((previous) => ({ ...previous, [name]: value }))
  }

  function secrets(): Partial<SecretValues> {
    const outgoing: Partial<SecretValues> = {}
    if (keysChanged) {
      outgoing.apiKeys = [...new Set(keys.split(/\r?\n/).map((key) => key.trim()).filter(Boolean))]
      if (outgoing.apiKeys.length > 20 || outgoing.apiKeys.some((key) => !/^[!-~]{1,2048}$/.test(key)))
        throw new Error(tr('最多 20 行密钥，密钥中不能包含空格。', 'Use at most 20 keys, one per line, without whitespace.'))
    }
    if (headersChanged) {
      const parsed: unknown = headers.trim() ? JSON.parse(headers) : {}
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) || Object.keys(parsed).length > 24
        || Object.entries(parsed).some(([key, value]) => !/^[!#$%&'*+.^_`|~\w-]{1,128}$/.test(key) ||
          /^(?:authorization|x-api-key|x-goog-api-key|host|origin|connection|content-length|transfer-encoding|cookie|upgrade|expect|trailer|te|accept-encoding|content-type)$|^(?:proxy-|forwarded|x-forwarded-|sec-)/i.test(key) ||
          typeof value !== 'string' || !/^[\x20-\x7e]{0,2048}$/.test(value)))
        throw new Error(tr('额外请求头必须是字符串 JSON 对象，禁止覆盖鉴权和传输字段。', 'Extra headers must be a JSON object without reserved headers.'))
      const headerEntries = Object.entries(parsed).map(([key, value]) => [key.toLowerCase(), value])
      if (new Set(headerEntries.map(([key]) => key)).size !== headerEntries.length) {
        throw new Error(tr('请求头名称不能重复。', 'Header names must be unique.'))
      }
      outgoing.customHeaders = Object.fromEntries(headerEntries)
    }
    return outgoing
  }

  function addModels(ids: string[]) {
    const unique = ids.filter((id) => /^[^\s\x00-\x1f\x7f]{1,128}$/.test(id) && !draft.models.some((item) => item.id === id))
    update('models', [...draft.models, ...Array.from(new Set(unique), (id): ModelItem => ({ id, capabilities: [] }))].slice(0, 200))
    setModel('')
  }

  async function run(work: () => Promise<void>) {
    if (busy) return
    setBusy(true); setError('')
    try { await work() } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (revealRequest.current) {
      revealRequest.current = false
      await unlockSecrets()
      return
    }
    await run(async () => {
      if (deviceStorage.current !== store.local) throw new Error(tr('存储模式已改变，请重新打开编辑抽屉。', 'The storage mode changed. Reopen the editor.'))
      llmEndpoint(draft.baseUrl, draft.protocol)
      if (testAfter.current && !draft.models.length) throw new Error(tr('请先添加一个用于测速的模型。', 'Add a model to test first.'))
      const values = secrets()
      const saved = await store.save(draft, values, profile)
      if (testAfter.current && saved.models.length) {
        void test(saved, saved.models[0].id, direct ? store.credentials(saved) : undefined)
      }
      close()
    })
    testAfter.current = false
  }

  function unlockSecrets(passkey = false) {
    return run(async () => {
      if (!profile) return
      const value = await store.reveal(profile, password, totp, passkey)
      setKeys(value.apiKeys.join('\n')); setHeaders(JSON.stringify(value.customHeaders, null, 2))
      markKeys(true); markHeaders(true); setPassword(''); setTotp(''); setUnlock(false)
    })
  }

  let preview = ''
  try { preview = llmEndpoint(draft.baseUrl, draft.protocol, draft.models[0]?.id) } catch { /* Shown after a valid URL is entered. */ }
  function discover() {
    return run(async () => {
      const values = secrets()
      let result
      if (direct) {
        const saved = profile && (store.local ? await store.reveal(profile, '', '') : store.credentials(profile))
        const changedUrl = profile && profile.baseUrl !== draft.baseUrl.trim()
        if (changedUrl && saved && ((saved.apiKeys.length && values.apiKeys === undefined)
          || (Object.keys(saved.customHeaders).length && values.customHeaders === undefined))) {
          throw new Error(tr('更改端点前请重新确认密钥和请求头。', 'Confirm or replace saved secrets before changing the destination.'))
        }
        if (profile?.keyCount && !saved && values.apiKeys === undefined) {
          throw new Error(tr('请先解锁已存密钥。', 'Unlock the saved API keys first.'))
        }
        result = await directModels({ ...draft, apiKeys: values.apiKeys ?? saved?.apiKeys ?? [],
          customHeaders: values.customHeaders ?? saved?.customHeaders ?? {} })
      } else {
        result = (await store.request<{ models: string[] }>('/fetch-models', 'POST',
          { draft: { ...draft, ...values }, profileId: profile?.profileId })).models
      }
      setRemote(result); setFilter(''); setPicked([])
    })
  }
  const initialDiscovery = useRef(false)
  useEffect(() => {
    if (fetchOnOpen && !initialDiscovery.current) {
      initialDiscovery.current = true
      void discover()
    }
  })
  return <dialog ref={dialog} className="ai-provider-drawer" aria-label={tr('供应商方案编辑', 'Edit provider profile')}
    onCancel={(event) => { event.preventDefault(); event.stopPropagation(); if (!busy) close() }}
    onKeyDown={(event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault(); testAfter.current = true; form.current?.requestSubmit()
      }
    }}>
    <form ref={form} className="settings-stack" onSubmit={(event) => void submit(event)}>
      <header className="ai-card-title"><h3>{profile ? tr('编辑方案', 'Edit profile') : tr('新增供应商 / 中转站', 'Add provider or relay')}</h3>
        <button type="button" className="workspace-tool" aria-label={tr('关闭抽屉', 'Close drawer')} onClick={close}><X size={17} /></button>
      </header>
      {error && <p className="ai-diagnostic" role="alert">{error}</p>}
      <div className="ai-chips">{presets.map(([label, protocol, base]) =>
        <button type="button" className="workspace-tool" key={label} onClick={() =>
          setDraft({ ...draft, profileName: label, protocol, baseUrl: base, routeMode: label === 'Ollama' ? 'CLIENT_DIRECT' : 'AUTO' })}>
          <Server size={12} />{label}</button>)}</div>
      <div className="ai-name-row">
        <label className="studio-field">{tr('方案名称', 'Profile name')}<input required maxLength={64} value={draft.profileName}
          onChange={(event) => update('profileName', event.target.value)} /></label>
        <label className="studio-field">{tr('标签颜色', 'Label color')}<input type="color" value={draft.color}
          onChange={(event) => update('color', event.target.value)} /></label>
      </div>
      <fieldset><legend>{tr('接口协议', 'Protocol')}</legend><div className="ai-chips">
        {Object.entries(protocolNames).map(([protocol, name]) => <button type="button" className="workspace-tool" key={protocol}
          aria-pressed={draft.protocol === protocol} onClick={() => update('protocol', protocol as LLMProtocol)}>{name}</button>)}
      </div></fieldset>
      <label className="studio-field">Base URL<input required maxLength={1500} value={draft.baseUrl} spellCheck={false}
        placeholder="https://api.example.com/v1" onChange={(event) => update('baseUrl', event.target.value)} /></label>
      <div className="ai-endpoint">{preview ? <>POST <code>{preview}</code></> : tr('输入地址后预览完整请求端点；末尾 # 使用原路径。', 'Enter a URL to preview the endpoint. Append # to preserve the exact path.')}</div>
      <div className="ai-key-block">
        <label className="studio-field">{tr('API 密钥池 · 一行一把', 'API key pool · One key per line')}
          <textarea rows={3} value={keys} placeholder={profile?.apiKeyMask || tr('无密钥可留空', 'Leave empty for keyless endpoints')}
            className={!visible ? 'ai-masked' : undefined} autoComplete="off" spellCheck={false}
            onChange={(event) => { setKeys(event.target.value); markKeys(true) }} /></label>
        <div className="ai-chips">
          <button type="button" className="workspace-tool" onClick={() => setVisible(!visible)}>{visible ? <EyeOff size={14} /> : <Eye size={14} />}{tr('显隐', 'Show/hide')}</button>
          <button type="button" className="workspace-tool" onClick={() => void run(async () => {
            setKeys(await navigator.clipboard.readText()); markKeys(true)
          })}><ClipboardPaste size={14} />{tr('粘贴剪贴板', 'Paste clipboard')}</button>
          <button type="button" className="workspace-tool" onClick={() => { setKeys(''); markKeys(true) }}>{tr('清空密钥', 'Clear keys')}</button>
          {profile && <button type="button" className="workspace-tool" onClick={() => {
            if (store.local) void run(async () => {
              const value = await store.reveal(profile, '', '')
              setKeys(value.apiKeys.join('\n')); setHeaders(JSON.stringify(value.customHeaders, null, 2))
            })
            else setUnlock(!unlock)
          }}>{tr('解锁已存密钥', 'Unlock saved secrets')}</button>}
        </div>
      </div>
      {unlock && <div className="ai-secret-unlock">
        <label className="studio-field">{tr('验证当前密码', 'Verify current password')}
          <input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label>
        <label className="studio-field">{tr('已开启 2FA 时输入动态验证码', 'Authenticator code if enabled')}
          <input inputMode="numeric" maxLength={6} autoComplete="one-time-code" value={totp} onChange={(event) => setTotp(event.target.value)} /></label>
        <button type="button" className="workspace-tool" disabled={!password || busy}
          onClick={() => { revealRequest.current = true; form.current?.requestSubmit() }}>{tr('验证并解锁', 'Verify and unlock')}</button>
        {supportsPasskeys() && <button type="button" className="workspace-tool" disabled={busy}
          onClick={() => void unlockSecrets(true)}>{tr('使用通行密钥验证', 'Verify with passkey')}</button>}
      </div>}
      <section className="settings-stack">
        <h4>{tr('模型池与能力标签', 'Model pool and capabilities')}</h4>
        <div className="ai-chips">{draft.models.map((item) => <div className="ai-model-chip" key={item.id}>
          <strong>{item.id}</strong>
          {abilities.map(([tag, cn, en]) => <button type="button" className="workspace-tool" key={tag}
            aria-pressed={item.capabilities.includes(tag)} onClick={() => update('models', draft.models.map((row) => row.id !== item.id ? row :
              { ...row, capabilities: row.capabilities.includes(tag) ? row.capabilities.filter((value) => value !== tag) : [...row.capabilities, tag] }))}>
            {tr(cn, en)}</button>)}
          <button type="button" className="workspace-tool" aria-label={`${tr('移除模型', 'Remove model')} ${item.id}`}
            onClick={() => update('models', draft.models.filter((row) => row.id !== item.id))}><X size={12} /></button>
        </div>)}</div>
        <label className="studio-field">{tr('手动输入模型名，按回车添加', 'Enter a model ID and press Enter')}<input value={model}
          onChange={(event) => setModel(event.target.value)} onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.ctrlKey && !event.metaKey) { event.preventDefault(); addModels([model.trim()]) }
          }} /></label>
        <button type="button" className="workspace-tool" disabled={!preview || busy} onClick={() => void discover()}>
          {tr('拉取模型列表', 'Fetch model list')}</button>
        {remote && <div className="ai-model-picker">
          <input aria-label={tr('筛选模型', 'Filter models')} placeholder="Claude / GPT / Qwen…" value={filter} onChange={(event) => setFilter(event.target.value)} />
          <div>{remote.filter((id) => id.toLowerCase().includes(filter.toLowerCase())).map((id) => <label key={id}>
            <input type="checkbox" checked={picked.includes(id)} onChange={(event) =>
              setPicked(event.target.checked ? [...picked, id] : picked.filter((value) => value !== id))} />{id}</label>)}</div>
          {!remote.length && <p>{tr('接口未返回模型，可手动输入。', 'No models returned. You can enter an ID manually.')}</p>}
          <button type="button" className="workspace-tool" disabled={!picked.length}
            onClick={() => { addModels(picked); setRemote(undefined) }}>{tr('导入所选模型', 'Import selected models')}</button>
        </div>}
      </section>
      <details className="settings-section">
        <summary>{tr('高级配置', 'Advanced configuration')}</summary>
        <Select title={tr('网络路由', 'Network route')} value={store.local ? 'CLIENT_DIRECT' : draft.routeMode}
          options={store.local ? [['CLIENT_DIRECT', tr('端侧直连', 'Device direct')]] :
            [['AUTO', tr('自动 · 本地地址直连', 'Auto · Direct for loopback')], ['SERVER_PROXY', tr('经服务端代理', 'Server proxy')],
              ['CLIENT_DIRECT', tr('端侧直连', 'Device direct')]]}
          onChange={(value) => update('routeMode', value as ProfileDraft['routeMode'])} />
        <label className="studio-field">{tr('超时（秒）', 'Timeout (seconds)')}<input type="number" min={2} max={90} value={draft.timeoutSeconds}
          onChange={(event) => update('timeoutSeconds', event.target.valueAsNumber)} required /></label>
        <label className="studio-field">{tr('额外请求头（JSON）', 'Extra headers (JSON)')}<textarea rows={3} value={headers}
          spellCheck={false} className={!visible ? 'ai-masked' : undefined} onChange={(event) => { setHeaders(event.target.value); markHeaders(true) }} /></label>
      </details>
      <footer className="ai-editor-footer"><span>Ctrl+Enter · {tr('保存并测速', 'Save and test')}</span>
        <button type="submit" className="settings-primary" disabled={busy || !preview}>{tr('保存方案', 'Save profile')}</button></footer>
    </form>
  </dialog>
}

function exportProfiles(profiles: LLMProviderProfile[]) {
  const payload = profiles.map(({ profileName, color, protocol, baseUrl, routeMode, timeoutSeconds, models }) =>
    ({ profileName, color, protocol, baseUrl, routeMode, timeoutSeconds, models }))
  const url = URL.createObjectURL(new Blob([JSON.stringify({ version: 1, profiles: payload }, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url; link.download = 'trade-ai-profiles.json'; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 3000)
}

export default function AIProvidersSettings({ owner }: { owner: string }) {
  const { locale } = useI18n()
  const tr: Translate = (zh, en) => locale.startsWith('zh') ? zh : en
  const store = useAIProviderStore(owner)
  const { profiles, preferences: prefs } = store.state
  const [editor, setEditor] = useState<{ profile?: LLMProviderProfile; draft?: ProfileDraft; fetchOnOpen?: boolean }>()
  const [error, setError] = useState('')
  const [running, setRunning] = useState('')
  const [revealDelete, setRevealDelete] = useState('')
  const [swiped, setSwiped] = useState('')
  const swipe = useRef<{ x: number; y: number } | undefined>(undefined)
  const upload = useRef<HTMLInputElement>(null)
  const [imported, setImported] = useState<ProfileDraft[]>([])
  const cloudOff = !store.local && !store.state.cloudAvailable
  const choices = profiles.flatMap((profile) => profile.models.map((model) => ({
    value: JSON.stringify({ profileId: profile.profileId, model: model.id }),
    label: `${profile.profileName} · ${model.displayName || model.id}`,
  })))

  async function run(label: string, operation: () => Promise<unknown>) {
    setError(''); setRunning(label)
    try { await operation(); await store.reload() } catch (cause) { setError(toErrorMessage(cause)) } finally { setRunning('') }
  }

  async function test(profile: LLMProviderProfile, chosen?: string, credentials?: SecretValues) {
    await run(profile.profileId, async () => {
      const model = chosen ?? ([prefs.primary, prefs.fallback].find((pick) => pick?.profileId === profile.profileId)?.model || profile.models[0]?.id)
      if (!model) throw new Error(tr('请先添加模型。', 'Add a model first.'))
      if (store.local || isDeviceDirect(profile)) {
        const secret = credentials ?? (store.local ? await store.reveal(profile, '', '') : store.credentials(profile))
        if (!secret) { setEditor({ profile }); throw new Error(tr('在编辑抽屉中解锁后按 Ctrl+Enter 测速。', 'Unlock in the editor, then press Ctrl+Enter to test.')) }
        const status = await probeDirect({ ...profile, ...secret }, model)
        await store.setHealth(profile, status)
      } else {
        await store.request<Health>('/test', 'POST', { profileId: profile.profileId, model })
      }
    })
  }

  function apply(values: Partial<AIPreferences>) {
    return run('preferences', () => store.preferences({ ...prefs, ...values, analysisConfigured: true }))
  }

  function activate(profile: LLMProviderProfile, primary: boolean) {
    const model = profile.models[0]?.id
    if (!model) { setEditor({ profile }); return }
    const newRoute = { profileId: profile.profileId, model }
    void apply(primary ? { primary: newRoute, ...(prefs.fallback?.profileId === profile.profileId ? { fallback: null } : {}) } :
      { fallback: profile.isFallbackSecondary ? null : newRoute })
  }

  function choice(label: string, current: Choice | null | undefined, onChange: (value: Choice | null) => void, options = choices) {
    return <Select title={label} value={current ? JSON.stringify(current) : ''}
      options={[['', tr('使用默认 / 未指定', 'Default / unassigned')], ...options.map(({ value, label }): [string, string] => [value, label])]}
      onChange={(value) => onChange(value ? JSON.parse(value) as Choice : null)} />
  }

  function closeEditor() {
    if (editor?.draft && imported.length) {
      setEditor({ draft: imported[0] }); setImported(imported.slice(1))
    } else setEditor(undefined)
  }

  return <div className="settings-stack ai-provider-settings">
    <section className="settings-section">
      <header className="ai-card-title"><h3><Server size={18} />{tr('大模型供应商配置', 'Model provider profiles')}</h3>
        <span className="settings-badge">{store.local ? tr('本机保险库', 'Device vault') : store.sync.connected ? tr('云端加密 · 已连接', 'Encrypted cloud · Connected')
          : tr('云端加密', 'Encrypted cloud')}</span></header>
      <p>{tr('官方直连、API 中转站与本地模型。密钥仅在解锁后可查看。', 'Official endpoints, custom relays and local models. Saved credentials are masked.')}</p>
      <Select title={tr('存储安全模式', 'Storage mode')} value={store.local ? 'local' : 'cloud'}
        options={[['cloud', tr('云端加密同步', 'Encrypted cloud sync')], ['local', tr('仅本机保险库', 'Local-only vault')]]}
        onChange={(value) => void run('switch', () => store.storeMode(value === 'local'))} />
      {store.loading ? <p role="status">{tr('读取方案…', 'Loading profiles…')}</p> : cloudOff && <p>
        {tr('云端配置库不可用，可切换本机保险库。', 'Cloud storage is unavailable. The device vault is available.')}</p>}
      {(error || store.error != null) && <p className="ai-diagnostic" role="alert">{error || toErrorMessage(store.error)}</p>}
      <div className="ai-provider-grid">{profiles.map((profile) => {
        const status = profile.healthStatus
        const research = status?.research
        const cloudResearch = !store.local && !isDeviceDirect(profile) && !!profile.models.length
        return <article key={profile.profileId} className="ai-provider-card" data-primary={profile.isActivePrimary} data-swiped={swiped === profile.profileId}
          onTouchStart={(event) => { swipe.current = { x: event.touches[0].clientX, y: event.touches[0].clientY } }}
          onTouchEnd={(event) => {
            const end = event.changedTouches[0], start = swipe.current
            if (start && Math.abs(end.clientY - start.y) < 45) {
              if (end.clientX < start.x - 55) setSwiped(profile.profileId)
              if (end.clientX > start.x + 55) setSwiped('')
            }
            swipe.current = undefined
          }}>
          <header className="ai-card-title"><strong><i style={{ background: profile.color }} />{profile.profileName}</strong>
            {profile.isActivePrimary && <span className="settings-badge">{tr('当前主力', 'Primary')}</span>}
            {profile.isFallbackSecondary && <span className="settings-badge">{tr('备用', 'Fallback')}</span>}</header>
          <p className="ai-profile-url" title={profile.baseUrl}>{protocolNames[profile.protocol]} · {profile.baseUrl}</p>
          <p>{profile.apiKeyMask || tr('无密钥', 'No key')} · {profile.keyCount} Key · {profile.models.length} {tr('模型', 'models')}</p>
          <p className="ai-provider-status" data-ok={status?.ok}><i />
            {typeof status?.ok === 'boolean' ? status.ok ? `${tr('已连通', 'Connected')} ${status.latencyMs ?? '—'} ms · ${status.supportsToolCalling ?
              tr('支持画布操控', 'Canvas tools supported') : tr('仅支持文本研报', 'Text only')}` : tr('连接失败', 'Connection failed') :
              tr('尚未测速', 'Not tested')}</p>
          {status?.ok === false && <p className="ai-diagnostic">{diagnostic(status, tr)}</p>}
          {cloudResearch && <details>
            <summary>{tr('研究能力实测', 'Research capability check')}</summary>
            <p>{tr('发送两轮内置合成样例，检查结构化引用和纠错；不会发送研究或账号资料。', 'Send a built-in synthetic example to check structured citations and correction.')}</p>
            <form className="ai-chips" onSubmit={(event) => {
              event.preventDefault()
              const model = String(new FormData(event.currentTarget).get('model') ?? '')
              void run(`research:${profile.profileId}`, () => store.request('/test-research', 'POST', { profileId: profile.profileId, model }))
            }}>
              <select name="model" aria-label={tr('用于实测的模型', 'Model to test')} disabled={!!running}>
                {profile.models.map((model) => <option key={model.id} value={model.id}>{model.displayName || model.id}</option>)}
              </select>
              <button type="submit" className="workspace-tool" disabled={!!running}>
                {running === `research:${profile.profileId}` ? tr('测试中…', 'Testing…') : tr('确认测试', 'Run check')}</button>
            </form>
            {research ? <>
              <p>{research.model} · {research.protocol} · {new Date(research.checkedAt).toLocaleString(locale)} · {research.durationMs} ms
                {(research.profileRevision !== profile.revision || Date.now() >= research.expiresAt) &&
                  <> · {tr('记录已过期', 'Expired check')}</>}</p>
              <ul>{([
                [tr('结构化引用', 'Structured citation'), research.checks.structured],
                [tr('多轮纠错', 'Multi-turn correction'), research.checks.correction],
                [tr('函数调用（常规测试）', 'Function calling (connection test)'), status?.model === research.model ? status.supportsToolCalling : undefined],
              ] as const).map(([name, ok]) => <li key={name}>{name}: {ok == null ? tr('未测', 'Not checked') :
                ok ? tr('通过', 'Passed') : tr('未通过', 'Failed')}</li>)}</ul>
              {research.issue && <small>{research.issue === 'timeout' ? tr('连接超时', 'Timed out') : tr('供应商请求失败', 'Provider request failed')}</small>}
            </> : <p>{tr('尚无研究实测记录。', 'No research check recorded.')}</p>}
          </details>}
          <div className="ai-chips">
            {!profile.isActivePrimary && <button className="workspace-tool" disabled={!!running} onClick={() => activate(profile, true)}>
              <Radio size={13} />{tr('设为当前主力', 'Make primary')}</button>}
            <button className="workspace-tool" data-swipe-action disabled={!!running} onClick={() => void test(profile)}>
              <Activity size={13} />{running === profile.profileId ? tr('测试中…', 'Testing…') : tr('测速', 'Test')}</button>
            <button className="workspace-tool" onClick={() => setEditor({ profile })}>{tr('编辑', 'Edit')}</button>
            {!profile.isActivePrimary && <button className="workspace-tool" data-swipe-action disabled={!!running} onClick={() => activate(profile, false)}>
              {profile.isFallbackSecondary ? tr('取消备用', 'Clear fallback') : tr('设为备用', 'Make fallback')}</button>}
            <button className="workspace-tool" disabled={!!running} onClick={() => void run('copy', () => store.duplicate(profile))}>
              <Copy size={13} />{tr('复制', 'Copy')}</button>
            <button className="workspace-tool" data-swipe-action disabled={!!running} onClick={() => {
              if (revealDelete !== profile.profileId) setRevealDelete(profile.profileId)
              else { setRevealDelete(''); void run('delete', () => store.remove(profile)) }
            }}><Trash2 size={13} />{revealDelete === profile.profileId ? tr('确认删除', 'Confirm delete') : tr('删除', 'Delete')}</button>
            <button className="workspace-tool ai-more-actions" aria-expanded={swiped === profile.profileId}
              onClick={() => setSwiped(swiped === profile.profileId ? '' : profile.profileId)}>{tr('快捷操作', 'Quick actions')}</button>
          </div>
        </article>
      })}</div>
      {!profiles.length && !store.loading && !cloudOff && <p>{tr('暂无方案，新增供应商即可开始。', 'Add a provider profile to get started.')}</p>}
      <div className="ai-provider-footer">
        <button type="button" className="settings-primary ai-desktop-add" disabled={cloudOff} onClick={() => setEditor({})}><Plus size={15} />{tr('新增供应商 / 中转站', 'Add provider or relay')}</button>
        <button type="button" className="workspace-tool" disabled={!profiles.length} onClick={() => exportProfiles(profiles)}>{tr('导出配置（无密钥）', 'Export without secrets')}</button>
        <button type="button" className="workspace-tool" disabled={cloudOff} onClick={() => upload.current?.click()}>{tr('导入配置', 'Import profiles')}</button>
        <input type="file" accept=".json,application/json" hidden ref={upload} onChange={(event) => {
          const file = event.target.files?.[0]; event.target.value = ''
          if (!file) return
          void run('import', async () => {
            if (file.size > 300_000) throw new Error(tr('配置文件太大。', 'Profile file is too large.'))
            const value = JSON.parse(await file.text()) as { version: number; profiles: ProfileDraft[] }
            if (value.version !== 1 || !Array.isArray(value.profiles) || !value.profiles.length || value.profiles.length > 40)
              throw new Error(tr('不支持的配置格式。', 'Unsupported profile file format.'))
            const drafts = value.profiles.map((item) => {
              if (!item || !Object.hasOwn(protocolNames, item.protocol) || typeof item.profileName !== 'string' ||
                typeof item.baseUrl !== 'string' || !Array.isArray(item.models) || item.models.length > 200) throw new Error(tr('配置文件包含无效方案。', 'Profile file contains an invalid entry.'))
              llmEndpoint(item.baseUrl, item.protocol)
              const models = item.models.filter((model) => model && typeof model.id === 'string').map((model) =>
                ({ id: model.id, displayName: typeof model.displayName === 'string' ? model.displayName.slice(0, 128) : undefined,
                  capabilities: Array.isArray(model.capabilities) ? model.capabilities.filter((tag): tag is Capability =>
                  abilities.some(([name]) => name === tag)) : [] }))
              return { ...blank, profileName: item.profileName, baseUrl: item.baseUrl, protocol: item.protocol, models,
                color: /^#[\da-f]{6}$/i.test(item.color) ? item.color : blank.color,
                routeMode: ['AUTO', 'SERVER_PROXY', 'CLIENT_DIRECT'].includes(item.routeMode) ? item.routeMode : 'AUTO' as const,
                timeoutSeconds: Number.isInteger(item.timeoutSeconds) ? Math.min(90, Math.max(2, item.timeoutSeconds)) : 30 }
            })
            setEditor({ draft: drafts[0] }); setImported(drafts.slice(1))
          })
        }} />
      </div>
    </section>
    <section className="settings-section">
      <h3><Radio size={17} />{tr('默认模型与场景路由', 'Default model and routing')}</h3>
      <fieldset disabled={cloudOff || !!running} className="settings-stack">
        <div className="ai-chips">
          <button type="button" className="workspace-tool" aria-pressed={prefs.routingMode === 'SINGLE'}
            onClick={() => void apply({ routingMode: 'SINGLE' })}>{tr('极简单模型', 'Single model')}</button>
          <button type="button" className="workspace-tool" aria-pressed={prefs.routingMode === 'ROLE_BASED'}
            onClick={() => void apply({ routingMode: 'ROLE_BASED' })}>{tr('场景分派', 'Route by task')}</button>
        </div>
        {choice(tr('全局主力模型', 'Primary model'), prefs.primary, (primary) => void apply({ primary,
          ...(primary && primary.profileId === prefs.fallback?.profileId ? { fallback: null } : {}) }))}
        <button type="button" className="workspace-tool" disabled={!prefs.primary} onClick={() => {
          const profile = profiles.find((item) => item.profileId === prefs.primary?.profileId)
          if (profile) setEditor({ profile, fetchOnOpen: true })
        }}>{tr('从接口拉取最新模型', 'Fetch current model list')}</button>
        <details open={prefs.routingMode === 'ROLE_BASED'}>
          <summary>{tr('按任务分派模型与备用链', 'Task routes and fallback')}</summary>
          {roles.map(([role, cn, en]) => <div key={role}>{choice(tr(cn, en), prefs.roles[role], (value) => {
            const next = { ...prefs.roles }
            if (value) next[role] = value; else delete next[role]
            void apply({ roles: next })
          })}</div>)}
          {choice(tr('备用模型 · 连续两次失败切换', 'Fallback after two retryable failures'), prefs.fallback,
            (fallback) => void apply({ fallback }), choices.filter(({ value }) =>
              (JSON.parse(value) as Choice).profileId !== prefs.primary?.profileId))}
          <p>{tr('后台巡检只能使用服务端可访问的云端方案。', 'Background attribution requires a server-reachable cloud profile.')}</p>
        </details>
      </fieldset>
    </section>
    <section className="settings-section">
      <h3><Bot size={17} />{tr('图表 AI 分析与记忆偏好', 'Chart analysis and memory preferences')}</h3>
      <fieldset disabled={cloudOff || !!running}>
        <Select title={tr('多智能体辩论深度', 'Debate depth')} value={prefs.debateDepth}
          options={[['SINGLE', tr('关闭 · 单视角', 'Off · Single')], ['STANDARD_3', tr('标准三视角', 'Standard · Three perspectives')],
            ['DEEP_4', tr('深度四视角（含情绪）', 'Deep · Four perspectives')]]}
          onChange={(value) => void apply({ debateDepth: value as AIPreferences['debateDepth'] })} />
        <Select title={tr('报告结构', 'Report structure')} value={prefs.reportStructure}
          options={[['CONCISE', tr('精简信号版', 'Concise signals')], ['STANDARD', tr('标准投研版', 'Standard research')],
            ['INSTITUTIONAL', tr('机构深度版', 'Institutional depth')]]}
          onChange={(value) => void apply({ reportStructure: value as AIPreferences['reportStructure'] })} />
        <Switch checked={prefs.autoApplyDrawings} onChange={(autoApplyDrawings) => void apply({ autoApplyDrawings })}>
          {tr('自动上屏画线 · 关闭后保留待应用', 'Auto-apply canvas drawings · Off keeps drafts')}</Switch>
        <Switch checked={prefs.injectPersonalPlaybook} onChange={(injectPersonalPlaybook) => void apply({ injectPersonalPlaybook })}>
          {tr('注入私有 Playbook 记忆', 'Use private Playbook matches')}</Switch>
      </fieldset>
      {running === 'preferences' && <p role="status"><Check size={14} />{tr('保存设置…', 'Saving preferences…')}</p>}
    </section>
    <div className="ai-mobile-add"><button type="button" className="settings-primary" disabled={cloudOff} onClick={() => setEditor({})}>
      <Plus size={15} />{tr('新增供应商 / 中转站', 'Add provider or relay')}</button></div>
    {editor && <Drawer key={editor.profile?.profileId ?? editor.draft?.profileName ?? 'new'} profile={editor.profile}
      initial={editor.draft} fetchOnOpen={editor.fetchOnOpen} store={store} tr={tr} close={closeEditor} test={test} />}
  </div>
}
