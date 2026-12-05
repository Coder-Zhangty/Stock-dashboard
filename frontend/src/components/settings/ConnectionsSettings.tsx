import { useEffect, useState } from 'react'
import { Database, Plug, Webhook } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../services/api'
import type { AccountSnapshot, Broker } from '../../types/trading'

type Connections = { finnhub_configured: boolean; webhook_host: string | null }
type Quote = { source: string; symbol: string; price: number; timestamp: number }
const path = '/api/trading'

export default function ConnectionsSettings() {
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const [connections, setConnections] = useState<Connections>()
  const [accounts, setAccounts] = useState<Partial<Record<Broker, boolean | null>>>({})
  const [token, setToken] = useState('')
  const [webhook, setWebhook] = useState('')
  const [symbol, setSymbol] = useState('AAPL')
  const [quote, setQuote] = useState<Quote>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const abort = new AbortController()
    const options = { signal: abort.signal, cache: 'no-store' as const }
    const failed = (cause: unknown) => { if (!abort.signal.aborted) setError(toErrorMessage(cause)) }
    void requestJson<Connections>(`${path}/connections`, options).then(setConnections).catch(failed)
    void requestJson<Broker[]>(`${path}/brokers`, options).then((brokers) => {
      if (abort.signal.aborted) return
      setAccounts(Object.fromEntries(brokers.map((broker) => [broker, null])))
      for (const broker of brokers) void requestJson<AccountSnapshot>(`${path}/account?broker=${broker}`, options)
        .then(() => { if (!abort.signal.aborted) setAccounts((old) => ({ ...old, [broker]: true })) })
        .catch(() => { if (!abort.signal.aborted) setAccounts((old) => ({ ...old, [broker]: false })) })
    }).catch(failed)
    return () => abort.abort()
  }, [revision])

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true); setError('')
    try { await task() } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
  }

  function save(values: { finnhub_token?: string | null; webhook_url?: string | null }) {
    void run(async () => {
      setConnections(await requestJson<Connections>(`${path}/connections`, {
        method: 'PUT', headers: WORKSPACE_HEADERS, body: JSON.stringify(values),
      }))
      if ('finnhub_token' in values) { setToken(''); setQuote(undefined) }
      if ('webhook_url' in values) setWebhook('')
    })
  }

  return <div className="settings-stack">
    {error && <p role="alert" className="settings-error">{error}</p>}
    <section className="settings-section">
      <header className="account-devices-heading"><h3><Plug size={17} />{zh ? '券商网关连接' : 'Broker gateways'}</h3>
        <button className="workspace-tool" type="button" onClick={() => setRevision((value) => value + 1)}>{zh ? '重新检测' : 'Check again'}</button>
      </header>
      <div className="settings-grid">{Object.entries(accounts).map(([broker, connected]) => <p className="settings-connection" key={broker}>
        <strong>{broker} · {broker === 'PAPER' ? (zh ? '模拟盘' : 'Paper') : (zh ? '实盘' : 'Live')}</strong>
        <span className={connected ? 'settings-success' : connected === false ? 'settings-warning' : ''}>
          {connected === null ? (zh ? '检测中…' : 'Checking…') : connected ? (zh ? '账户可读取' : 'Account reachable')
            : (zh ? '连接不可用' : 'Unavailable')}</span></p>)}</div>
      <p>{zh ? '实盘只列出已授权的券商。账户可读取不代表已授权自动执行。' : 'Only authorized live brokers are listed. A reachable account does not imply automated execution.'}</p>
    </section>
    <div className="settings-grid">
      <section className="settings-section">
        <h3><Database size={17} />{zh ? 'BYOK 行情 · Finnhub' : 'BYOK market data · Finnhub'}</h3>
        <p>{connections?.finnhub_configured ? (zh ? '令牌已加密保存' : 'Token stored encrypted') : (zh ? '尚未配置' : 'Unconfigured')}</p>
        <form className="settings-stack" onSubmit={(event) => { event.preventDefault(); save({ finnhub_token: token.trim() }) }}>
          <label className="studio-field">{zh ? '行情接口令牌' : 'Market data token'}<input type="password" autoComplete="off" value={token}
            minLength={8} maxLength={256} required onChange={(event) => setToken(event.target.value)} /></label>
          <div className="studio-actions"><button className="workspace-tool" disabled={busy}>{zh ? '保存令牌' : 'Save token'}</button>
            {connections?.finnhub_configured && <button className="workspace-tool" type="button" disabled={busy}
              onClick={() => save({ finnhub_token: null })}>{zh ? '移除' : 'Remove'}</button>}</div>
        </form>
        {connections?.finnhub_configured && <form className="account-inline-form" onSubmit={(event) => {
          event.preventDefault()
          void run(async () => {
            setQuote(undefined)
            setQuote(await requestJson<Quote>(`${path}/connections/finnhub/quote?symbol=${encodeURIComponent(symbol)}`))
          })
        }}>
          <label>{zh ? '美股代码' : 'US ticker'}<input required value={symbol} pattern="[A-Z][A-Z0-9.\\-]{0,11}"
            onChange={(event) => setSymbol(event.target.value.toUpperCase())} /></label>
          <button className="workspace-tool" disabled={busy}>{zh ? '验证报价' : 'Check quote'}</button>
        </form>}
        {quote && <p role="status">{quote.source} · {quote.symbol} · {quote.price} · {new Date(quote.timestamp * 1000).toLocaleString(locale)}</p>}
      </section>
      <section className="settings-section">
        <h3><Webhook size={17} />{zh ? '默认 Webhook 回调' : 'Default webhook callback'}</h3>
        <p>{connections?.webhook_host ?? (zh ? '尚未配置' : 'Unconfigured')}</p>
        <p>{zh ? '地址加密保存。在新建云端警报时可选择此地址。' : 'Stored encrypted. Select it when creating a cloud alert.'}</p>
        <form className="settings-stack" onSubmit={(event) => { event.preventDefault(); save({ webhook_url: webhook.trim() }) }}>
          <label className="studio-field">{zh ? '公开 HTTPS 地址' : 'Public HTTPS URL'}<input type="password" autoComplete="off"
            placeholder="https://" maxLength={1800} required value={webhook} onChange={(event) => setWebhook(event.target.value)} /></label>
          <div className="studio-actions"><button className="workspace-tool" disabled={busy}>{zh ? '保存回调地址' : 'Save callback'}</button>
            {connections?.webhook_host && <button className="workspace-tool" type="button" disabled={busy}
              onClick={() => save({ webhook_url: null })}>{zh ? '移除' : 'Remove'}</button>}</div>
        </form>
      </section>
    </div>
  </div>
}
