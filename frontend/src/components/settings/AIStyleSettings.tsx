import { useEffect, useState } from 'react'
import { Bot, KeyRound } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../services/api'
import { readAIStyle, saveAIStyle } from './terminalPreferences'

type ModelSettings = { configured: { provider: string; model: string } | null; models: Record<string, string[]> }
const modelPath = '/api/canvas-agent/model-settings'
const providerNames: Record<string, string> = { deepseek: 'DeepSeek', openai: 'OpenAI' }

export default function AIStyleSettings({ owner }: { owner: string }) {
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const [style, setStyle] = useState(() => readAIStyle(owner))
  const [error, setError] = useState(false)
  const [apiError, setApiError] = useState('')
  const [api, setApi] = useState<ModelSettings>()
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [key, setKey] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    const abort = new AbortController()
    void requestJson<ModelSettings>(modelPath, { headers: WORKSPACE_HEADERS, signal: abort.signal, cache: 'no-store' })
      .then((value) => {
        if (abort.signal.aborted) return
        const initialProvider = value.configured?.provider ?? Object.keys(value.models)[0] ?? ''
        setApi(value); setProvider(initialProvider); setModel(value.configured?.model ?? value.models[initialProvider]?.[0] ?? '')
      }).catch((cause) => { if (!abort.signal.aborted) setApiError(toErrorMessage(cause)) })
    return () => abort.abort()
  }, [])
  function update(next: typeof style) {
    try { saveAIStyle(owner, next); setStyle(next); setError(false) } catch { setError(true) }
  }
  async function updateModel(clear: boolean) {
    setSaving(true); setApiError('')
    try {
      const body = clear ? { provider: null, model: null, api_key: null } : { provider, model, api_key: key.trim() }
      setApi(await requestJson(modelPath, { method: 'PUT', headers: WORKSPACE_HEADERS, body: JSON.stringify(body) }))
      setKey('')
    } catch (cause) { setApiError(toErrorMessage(cause)) } finally { setSaving(false) }
  }
  return <>
  <section className="settings-section">
    <h3><KeyRound size={17} />{zh ? '大模型 API 配置' : 'Model API configuration'}</h3>
    <p>{api?.configured ? `${providerNames[api.configured.provider] ?? api.configured.provider} · ${api.configured.model}`
      : api ? (zh ? '图表 AI 使用平台模型' : 'Chart AI uses the platform model') : '—'}</p>
    <p>{zh ? '自带 API 密钥加密保存。配置后，图表 AI 的分析请求会发送给所选供应商。'
      : 'Your API key is stored encrypted. When configured, Chart AI sends analysis requests to the selected provider.'}</p>
    {apiError && <p className="settings-error" role="alert">{apiError}</p>}
    {api && <form className="account-inline-form" onSubmit={(event) => { event.preventDefault(); void updateModel(false) }}>
      <label>{zh ? '供应商' : 'Provider'}<select value={provider} disabled={saving} onChange={(event) => {
        setProvider(event.target.value); setModel(api.models[event.target.value]?.[0] ?? ''); setKey('')
      }}>{Object.keys(api.models).map((id) => <option key={id} value={id}>{providerNames[id] ?? id}</option>)}</select></label>
      <label>{zh ? '模型' : 'Model'}<select value={model} disabled={saving} onChange={(event) => setModel(event.target.value)}>
        {api.models[provider]?.map((id) => <option key={id}>{id}</option>)}</select></label>
      <label>{zh ? '大模型 API 密钥' : 'Model API key'}
        <input required autoComplete="off" type="password" minLength={8} maxLength={256} value={key} disabled={saving}
          onChange={(event) => setKey(event.target.value)} /></label>
      <button className="settings-primary" disabled={saving}>{zh ? '保存 API 配置' : 'Save API configuration'}</button>
      {api.configured && <button type="button" className="workspace-tool" disabled={saving}
        onClick={() => void updateModel(true)}>{zh ? '恢复平台模型' : 'Restore platform model'}</button>}
    </form>}
  </section>
  <section className="settings-section settings-display">
    <h3><Bot size={17} />{zh ? '图表 AI 分析偏好' : 'Chart AI analysis preferences'}</h3>
    <label>{zh ? '多智能体辩论深度' : 'Multi-agent debate depth'}
      <select value={style.debate_depth} onChange={(event) => {
        const depth = Number(event.target.value)
        if (depth === 0 || depth === 1 || depth === 2) update({ ...style, debate_depth: depth })
      }}><option value="0">{zh ? '关闭 · 单视角' : 'Off · Single perspective'}</option>
        <option value="1">{zh ? '标准 · 多空对照' : 'Standard · Bull/bear cases'}</option>
        <option value="2">{zh ? '深入 · 双方交叉审阅' : 'Deep · Cross-examination'}</option></select>
    </label>
    <label>{zh ? '分析报告结构' : 'Report structure'}<select value={style.report_style} onChange={(event) => {
      const value = event.target.value
      if (value === 'standard' || value === 'brief' || value === 'structured') update({ ...style, report_style: value })
    }}>
      <option value="standard">{zh ? '标准分析' : 'Standard'}</option>
      <option value="brief">{zh ? '执行摘要' : 'Executive summary'}</option>
      <option value="structured">{zh ? '结构化报告' : 'Structured report'}</option>
    </select></label>
    <label>{zh ? '自动上屏画线' : 'Automatically apply chart drawings'}<input type="checkbox" role="switch" className="settings-switch"
      checked={style.auto_draw} onChange={(event) => update({ ...style, auto_draw: event.target.checked })} /></label>
    <p>{zh ? '关闭后，包含画线的 AI 操作会保留为待应用。辩论仅在可用模型上运行。偏好保存在本机。'
      : 'With auto-drawing off, responses containing drawing actions wait for approval. Debate requires an available model. Preferences are saved on this device.'}</p>
    {error && <p role="alert" className="settings-error">{zh ? '无法写入本机存储' : 'This device could not save the preference'}</p>}
  </section>
  </>
}
