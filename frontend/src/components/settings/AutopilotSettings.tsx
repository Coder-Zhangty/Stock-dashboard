import { useEffect, useId, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { createPortal } from 'react-dom'
import { Activity, CalendarClock, ChartNoAxesCombined, ClipboardCheck, Minus, Plus, ShieldCheck, TriangleAlert } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { requestJson, toErrorMessage } from '../../services/api'
import { supportsPasskeys } from '../../services/auth'
import { autopilot, type Capabilities, type Policy, type PolicyState } from '../../services/autopilot'
import type { AccountSnapshot, Broker } from '../../types/trading'

const levels = [
  ['L1', '仅情报巡检', 'Research only', '零资金权限', 'No trading permissions', '7×24 扫描异动、生成简报；不改图、不生成订单。', 'Scan and brief around the clock. No chart edits or orders.'],
  ['L2', '工作区与预埋单', 'Workspace & drafts', '推荐默认 · 需人工确认', 'Recommended · Manual confirmation', '可重构布局和画线、生成可拖动的草稿单；发单须人工确认。', 'Arrange charts and create editable drafts. Orders require confirmation.'],
  ['L3', '确定性规则全自动', 'Deterministic automation', '高阶 · 受熔断网关保护', 'Advanced · Gateway protection', '由编译后的规则状态机执行，启用须签署风险提示并验证身份。', 'Compiled rules execute with gateway controls. Requires signed consent and verification.'],
] as const
const workflows = [
  ['PRE_MARKET', CalendarClock, '盘前自动作战简报', 'Pre-market brief', '开盘前 30 分钟聚合宏观、财报与自选机会。', 'Macro, earnings and watchlist opportunities 30 minutes before open.'],
  ['INTRADAY_ANOMALY', Activity, '盘中异动与数据发布归因', 'Intraday and release alerts', '分析放量、板块联动、CPI 和财报发布。', 'Explain volume spikes, peer moves, CPI and earnings releases.'],
  ['THESIS_GUARDIAN', ShieldCheck, '持仓核心逻辑护航', 'Position thesis guardian', '监测 POC 破位与资金流背离。', 'Monitor POC breaks and flow divergence.'],
  ['WEEKLY_BIAS', ClipboardCheck, '每周交易行为偏误审计', 'Weekly behavioral audit', '周末复盘胜率、追高倾向与情绪偏误。', 'Review win rates, chasing and emotional biases each weekend.'],
] as const

function policiesDiffer(a: Policy, b: Policy) {
  const fields = ['max_risk_per_trade_pct', 'daily_max_drawdown_pct', 'max_correlation_threshold', 'cooldown_after_loss_minutes'] as const
  return Number(a.autonomy_level !== b.autonomy_level) +
    fields.filter((field) => Number(a[field]) !== Number(b[field])).length +
    workflows.filter(([id]) => a.enabled_daemons.includes(id) !== b.enabled_daemons.includes(id)).length
}

function NumericCard({ label, unit, value, min, max, step, presets, update, hint, warning, zh }: {
  label: string; unit: string; value: string; min: number; max: number; step: number
  presets: number[]; update: (value: string) => void; hint: string; warning?: boolean; zh: boolean
}) {
  function nudge(delta: number) {
    update(String(Number(Math.min(max, Math.max(min, Number(value) + delta * step)).toFixed(2))))
  }
  return <section className="settings-section risk-parameter">
    <label className="risk-param-label"><strong>{label}</strong>
      <span className="risk-number"><input type="number" required {...{ min, max, value }} step={unit === '%' ? 'any' : step} onChange={(event) => update(event.target.value)} />
        <span>{unit}</span></span>
    </label>
    <div className="risk-presets">
      <button type="button" aria-label={`${label} ${zh ? '减少' : 'decrease'}`} onClick={() => nudge(-1)}><Minus size={13} /></button>
      <button type="button" aria-label={`${label} ${zh ? '增加' : 'increase'}`} onClick={() => nudge(1)}><Plus size={13} /></button>
      {presets.map((preset) => <button type="button" key={preset} aria-pressed={value !== '' && Number(value) === preset}
        onClick={() => update(String(preset))}>{unit === '%' ? `${preset.toFixed(1)}%` : preset === 0 ? (zh ? '关闭 0m' : 'Off 0m') : `${preset}m`}</button>)}
    </div>
    <p className={warning ? 'settings-warning' : undefined}>{hint}</p>
  </section>
}

export default function AutopilotSettings({ setUnsaved, footer }: {
  setUnsaved: Dispatch<SetStateAction<boolean>>
  footer: HTMLDivElement | null
}) {
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const formId = useId()
  const [account, setAccount] = useState<Broker | 'GLOBAL'>('GLOBAL')
  const [brokers, setBrokers] = useState<Broker[]>(['PAPER'])
  const [balanceState, setBalanceState] = useState<{ scope: string; data: AccountSnapshot }>()
  const [currency, setCurrency] = useState('')
  const [capabilities, setCapabilities] = useState<Capabilities>()
  const [current, setCurrent] = useState<PolicyState>()
  const [draft, setDraft] = useState<Policy>()
  const [riskInput, setRiskInput] = useState<string>()
  const [drawdownInput, setDrawdownInput] = useState<string>()
  const [cooldownInput, setCooldownInput] = useState<string>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [password, setPassword] = useState('')
  const [accepted, setAccepted] = useState(false)
  const [saved, setSaved] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const confirmation = useRef<HTMLDialogElement>(null)
  const count = draft && current ? policiesDiffer(draft, current.configured) : 0
  const invalid = [riskInput, drawdownInput, cooldownInput].includes('')
  const l3 = draft?.autonomy_level === 'L3'
  const highRisk = !!(current && draft && Number(draft.max_risk_per_trade_pct) > .03 &&
    Number(draft.max_risk_per_trade_pct) > Number(current.configured.max_risk_per_trade_pct))

  useEffect(() => {
    const abort = new AbortController()
    void autopilot<Capabilities>('capabilities', 'GET', undefined, abort.signal).then(setCapabilities)
      .catch((cause: unknown) => { if (!abort.signal.aborted) setError(toErrorMessage(cause)) })
    void requestJson<Broker[]>('/api/trading/brokers', { signal: abort.signal }).then(setBrokers).catch(() => {})
    return () => abort.abort()
  }, [])
  const balanceScope = account === 'GLOBAL' ? 'PAPER' : account
  useEffect(() => {
    const abort = new AbortController()
    void requestJson<AccountSnapshot>(`/api/trading/account?broker=${balanceScope}`, { signal: abort.signal })
      .then((data) => setBalanceState({ scope: balanceScope, data })).catch(() => {})
    return () => abort.abort()
  }, [balanceScope])
  useEffect(() => {
    if (!capabilities?.enabled) return
    const abort = new AbortController()
    void autopilot<PolicyState>(`policies/${account}`, 'GET', undefined, abort.signal).then((value) => {
      if (!abort.signal.aborted) { setCurrent(value); setDraft(value.configured) }
    }).catch((cause: unknown) => { if (!abort.signal.aborted) setError(toErrorMessage(cause)) })
    return () => abort.abort()
  }, [account, capabilities?.enabled])
  useEffect(() => {
    setUnsaved(!!count || invalid || busy)
    return () => setUnsaved(false)
  }, [count, invalid, busy, setUnsaved])
  useEffect(() => {
    if (confirming) confirmation.current?.showModal()
  }, [confirming])

  function resetInputs() { setRiskInput(undefined); setDrawdownInput(undefined); setCooldownInput(undefined) }
  function closeConfirmation() { setConfirming(false); setAccepted(false); setPassword('') }

  async function save() {
    if (!draft || !current || !capabilities || busy || invalid) return
    setBusy(true)
    setError('')
    setSaved(false)
    const policy = { ...draft, version: current.version }
    const path = `policies/${account}`
    try {
      let result: PolicyState
      if (l3) {
        const intent = { policy, disclosure: capabilities.risk_disclosure, accepted }
        const start = await autopilot<{ challenge: string; binding: string; options: PublicKeyCredentialRequestOptionsJSON }>(
          `${path}/step-up`, 'POST', { ...intent, password })
        const credential = await navigator.credentials.get({ publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(start.options) })
        if (!(credential instanceof PublicKeyCredential)) throw new Error(zh ? '验证已取消' : 'Verification cancelled')
        result = await autopilot(`${path}/step-up/verify`, 'POST', {
          ...intent, challenge: start.challenge, binding: start.binding, credential: credential.toJSON(),
        })
      } else if (highRisk) result = await autopilot(`${path}/confirm-risk`, 'POST', { policy, accepted })
      else result = await autopilot(path, 'PUT', policy)
      setCurrent(result)
      setDraft(result.configured)
      resetInputs()
      setSaved(true)
    } catch (cause) { setError(toErrorMessage(cause)) }
    finally { setBusy(false); closeConfirmation() }
  }

  const balances = balanceState?.scope === balanceScope ? balanceState.data.balances.filter((row) => row.equity > 0) : []
  const balance = balances.find((row) => row.currency === currency) ?? balances.find((row) => row.currency === 'USD') ?? balances[0]
  function money(amount: number, code: string) {
    return code.length === 3 ? new Intl.NumberFormat(locale, { style: 'currency', currency: code }).format(amount)
      : `${new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(amount)} ${code}`
  }
  const unavailable = zh ? '当前账户净值不可用，暂无法换算金额。' : 'Account equity is unavailable for this estimate.'
  const inherited = current && account !== 'GLOBAL' && policiesDiffer(current.configured, current.effective) > 0

  return <div className="settings-stack risk-settings">
    <section className="settings-section risk-toolbar">
      <div><h3><ShieldCheck size={18} />{zh ? '账户范围' : 'Account scope'}</h3>
        <p>{zh ? '全局规则是安全底线；账户规则可进一步收紧。' : 'Global policy sets the ceiling; accounts can apply stricter limits.'}</p></div>
      {capabilities?.enabled && <div className="risk-presets" aria-label={zh ? '账户范围' : 'Account scope'}>
        {(['GLOBAL', ...brokers] as const).map((scope) => <button key={scope} type="button" disabled={busy} aria-pressed={scope === account}
          onClick={() => {
            if (scope === account || ((count || invalid) && !window.confirm(zh ? '还原未保存的修改并切换账户？' : 'Discard unsaved changes and switch accounts?'))) return
            resetInputs(); setCurrent(undefined); setDraft(undefined); setError(''); setSaved(false); setAccount(scope)
          }}>{scope === 'GLOBAL' ? (zh ? '全局默认规则' : 'Global defaults')
            : scope === 'PAPER' ? (zh ? '模拟盘账户' : 'Paper account') : `${scope} ${zh ? '实盘' : 'live'}`}
          {balance && (scope === account || (scope === 'PAPER' && account === 'GLOBAL')) && scope !== 'GLOBAL' &&
            <span className="settings-badge">{money(balance.equity, balance.currency)}</span>}</button>)}
      </div>}
    </section>
    {error && <p role="alert" className="settings-error">{error}</p>}
    {saved && !count && !invalid && <p role="status" className="settings-success">{zh ? '已保存并生效' : 'Saved and effective'}</p>}
    {!draft && !error && capabilities?.enabled !== false && <p role="status">{zh ? '加载中…' : 'Loading…'}</p>}
    {capabilities?.enabled === false && <p>{zh ? '此环境未启用 Autopilot。' : 'Autopilot is disabled in this environment.'}</p>}
    {draft && current && <form id={formId} className="settings-stack" onSubmit={(event) => {
      event.preventDefault()
      if (l3 || highRisk) setConfirming(true)
      else void save()
    }}>
      <fieldset className="settings-stack" disabled={busy}>
        <legend className="risk-heading">{zh ? '自主接管等级' : 'Autonomy level'}</legend>
        <div className="risk-levels">{levels.map(([level, cn, en, badgeCn, badgeEn, infoCn, infoEn]) =>
          <label className="settings-section risk-level" key={level} data-selected={draft.autonomy_level === level}>
            <input type="radio" name="autonomy" checked={draft.autonomy_level === level} onChange={() => setDraft({ ...draft, autonomy_level: level })} />
            <strong>{level} · {zh ? cn : en}</strong><span className={`settings-badge ${level === 'L3' ? 'settings-warning' : ''}`}>{zh ? badgeCn : badgeEn}</span>
            <p>{zh ? infoCn : infoEn}</p>
          </label>)}</div>
        <p className="settings-local-hint">{zh ? '当前生效等级' : 'Effective level'}: {current.effective.autonomy_level}
          {l3 && (zh ? ' · 当前仅支持模拟盘自动执行' : ' · Automatic execution currently supports paper only')}</p>
        {inherited && <p className="settings-local-hint">
          {zh ? '受全局规则约束，实际风控上限：' : 'Effective limits after applying the global policy: '}
          {zh ? '单笔' : 'Trade'} {(Number(current.effective.max_risk_per_trade_pct) * 100).toFixed(2)}% ·{' '}
          {zh ? '日内' : 'Daily'} {(Number(current.effective.daily_max_drawdown_pct) * 100).toFixed(2)}% ·{' '}
          {zh ? '相关性' : 'Correlation'} {Number(current.effective.max_correlation_threshold).toFixed(2)} ·{' '}
          {zh ? '冷静期' : 'Cooldown'} {current.effective.cooldown_after_loss_minutes}m</p>}
        <div className="risk-toolbar">
          <h3 className="risk-heading"><ChartNoAxesCombined size={17} />{zh ? '硬风控参数' : 'Hard risk limits'}</h3>
          {balance && <label className="settings-local-hint">{account === 'GLOBAL' ? (zh ? '换算参考：模拟盘' : 'Estimate: paper account') : (zh ? '换算币种' : 'Estimate currency')}{' '}
            {balances.length > 1 ? <select value={balance.currency} onChange={(event) => setCurrency(event.target.value)}>{balances.map((row) =>
              <option key={row.currency}>{row.currency}</option>)}</select> : balance.currency}
          </label>}
        </div>
        <div className="settings-grid">
          <NumericCard zh={zh} label={zh ? '单笔最大风险上限' : 'Maximum risk per trade'} unit="%" min={Math.min(.01, Number(current.configured.max_risk_per_trade_pct) * 100)} max={5} step={.01}
            value={riskInput ?? String(Number((Number(draft.max_risk_per_trade_pct) * 100).toFixed(8)))} presets={[.5, 1, 2]}
            update={(value) => { setRiskInput(value); if (value) setDraft({ ...draft, max_risk_per_trade_pct: String(Number(value) / 100) }) }}
            warning={Number(draft.max_risk_per_trade_pct) > .03}
            hint={balance && riskInput !== '' ? (zh ?
              `按当前净值 ${money(balance.equity, balance.currency)} 测算，单笔止损预算 ${money(balance.equity * Number(draft.max_risk_per_trade_pct), balance.currency)}`
              : `At ${money(balance.equity, balance.currency)} equity, stop-loss budget: ${money(balance.equity * Number(draft.max_risk_per_trade_pct), balance.currency)}`) : unavailable} />
          <NumericCard zh={zh} label={zh ? '日内最大回撤熔断' : 'Daily drawdown circuit breaker'} unit="%" min={Math.min(.01, Number(current.configured.daily_max_drawdown_pct) * 100)} max={5} step={.01}
            value={drawdownInput ?? String(Number((Number(draft.daily_max_drawdown_pct) * 100).toFixed(8)))} presets={[2, 3, 5]}
            update={(value) => { setDrawdownInput(value); if (value) setDraft({ ...draft, daily_max_drawdown_pct: String(Number(value) / 100) }) }}
            hint={balance && drawdownInput !== '' ? (zh ? `按当前净值估算，当日累计亏损达 ${money(balance.equity * Number(draft.daily_max_drawdown_pct), balance.currency)} 时撤单并锁定新开仓。`
              : `Estimated at current equity: cancel orders and lock openings after ${money(balance.equity * Number(draft.daily_max_drawdown_pct), balance.currency)} in daily losses.`) : unavailable} />
          <section className="settings-section risk-parameter">
            <label><strong>{zh ? '持仓相关性拦截上限' : 'Portfolio correlation limit'}</strong>
              <span className="risk-slider"><input type="range" min=".50" max=".95" step=".05" value={draft.max_correlation_threshold}
                onChange={(event) => setDraft({ ...draft, max_correlation_threshold: event.target.value })} />
                <output>{Number(draft.max_correlation_threshold).toFixed(2)}</output></span></label>
            <p>{zh ? '新标的与现有重仓相关性过高时拦截，控制同向风险暴露。' : 'Block new positions with excessive correlation to large holdings.'}</p>
            {Number(draft.max_correlation_threshold) < .5 && <p>{zh ? '保留原有阈值，移动滑块即可进入新范围。' : 'Legacy limit retained until you move the slider.'}</p>}
          </section>
          <NumericCard zh={zh} label={zh ? '亏损后冷静期锁定' : 'Post-loss opening lock'} unit={zh ? '分钟' : 'min'} min={0} max={1440} step={1}
            value={cooldownInput ?? String(draft.cooldown_after_loss_minutes)} presets={[0, 15, 30, 60]}
            update={(value) => { setCooldownInput(value); if (value) setDraft({ ...draft, cooldown_after_loss_minutes: Number(value) }) }}
            hint={zh ? '亏损后暂停新开仓，保留减仓权限。' : 'Pause new openings after losses. Reducing positions remains available.'} />
        </div>
        <h3 className="risk-heading">{zh ? '自主巡检工作流' : 'Monitoring workflows'}</h3>
        {!capabilities?.daemon_available && <p className="settings-local-hint">{zh ? '此环境未连接事件守护服务；可保存偏好，连接后运行。'
          : 'The event service is not configured. Preferences are saved and will apply when it is connected.'}</p>}
        <div className="settings-grid">{workflows.map(([id, Icon, cn, en, infoCn, infoEn]) => {
          const checked = draft.enabled_daemons.includes(id)
          return <label className="settings-section settings-switch-card" key={id}>
            <Icon size={17} /><span><strong>{zh ? cn : en}</strong><small>{zh ? infoCn : infoEn}</small></span>
            <input className="settings-switch" type="checkbox" role="switch" checked={checked}
              onChange={() => setDraft({ ...draft, enabled_daemons: checked ? draft.enabled_daemons.filter((value) => value !== id) : [...draft.enabled_daemons, id] })} />
          </label>
        })}</div>
      </fieldset>
      {footer && !!(count || invalid) && createPortal(<footer className="settings-save-bar">
        <span role="status">{zh ? `有 ${count || 1} 项未保存的风控策略修改` : `${count || 1} unsaved risk policy changes`}</span>
        <button className="workspace-tool" type="button" disabled={busy} onClick={() => {
          resetInputs(); setDraft(current.configured); setError(''); setSaved(false)
        }}>{zh ? '还原修改' : 'Revert changes'}</button>
        <button className="settings-primary" type="submit" form={formId} disabled={invalid || busy}>{zh ? '保存并立即生效' : 'Save and apply now'}</button>
      </footer>, footer)}
    </form>}
    {confirming && <dialog ref={confirmation} className="settings-confirm" aria-labelledby="risk-confirm-title"
      onCancel={(event) => { event.preventDefault(); event.stopPropagation(); if (!busy) closeConfirmation() }}>
      <form className="settings-stack" onSubmit={(event) => { event.preventDefault(); void save() }}>
        <h3 id="risk-confirm-title"><TriangleAlert size={19} />{zh ? '确认高风险策略变更' : 'Confirm high-risk policy changes'}</h3>
        {highRisk && <p>{zh ? `单笔风险将提高至 ${(Number(draft?.max_risk_per_trade_pct) * 100).toFixed(2)}%，超过 3%。跳空或流动性不足时，实际亏损可能超过止损预算。`
          : `Per-trade risk will exceed 3%. Gaps or low liquidity can cause losses beyond the stop-loss budget.`}</p>}
        {l3 && <><p>{capabilities?.risk_disclosure_text}</p>
          <label className="studio-field">{zh ? '当前密码' : 'Current password'}<input type="password" autoComplete="current-password" required
            value={password} onChange={(event) => setPassword(event.target.value)} /></label>
          {(!capabilities?.passkey_available || !supportsPasskeys()) && <p>{zh ? '此端无法使用通行密钥，请在已配置的浏览器中确认。' : 'Use a configured browser with passkey support to confirm.'}</p>}
        </>}
        <label><input type="checkbox" checked={accepted} onChange={(event) => setAccepted(event.target.checked)} />{' '}
          {zh ? '我已阅读并确认接受上述风险' : 'I have read and accept these risks'}</label>
        <div className="studio-actions"><button type="button" className="workspace-tool" disabled={busy} onClick={closeConfirmation}>{zh ? '取消' : 'Cancel'}</button>
          <button className="settings-primary" disabled={busy || !accepted || (l3 && (!password || !capabilities?.passkey_available || !supportsPasskeys()))}>
            {busy ? (zh ? '保存中…' : 'Saving…') : (zh ? '确认并生效' : 'Confirm and apply')}</button></div>
      </form>
    </dialog>}
  </div>
}
