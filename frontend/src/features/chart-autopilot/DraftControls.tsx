import { useEffect, useRef } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { useAutopilotContext } from '../dashboard/useAutopilot'
import type { WorkspaceSymbol } from '../dashboard/workspacePreferences'

export function DraftControls({ symbol }: { symbol: WorkspaceSymbol }) {
  const agent = useAutopilotContext()
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const drafts = agent?.matching(symbol)
  if (!agent || !drafts?.length) return null
  return <div className="absolute bottom-9 left-3 right-16 z-10 pointer-events-none space-y-1">
    {drafts.map((draft) => {
      const sizing = agent.dragSizing(draft)
      const ratio = sizing?.ratio ?? draft.risk_reward_ratio
      const pending = draft.status === 'STAGED_PENDING'
      return <div key={draft.draft_id} className="pointer-events-auto w-fit max-w-full rounded border border-border-color bg-bg-card p-2 text-xs shadow">
      <strong>{pending ? (zh ? '待确认草稿' : 'Staged draft') : (zh ? '模拟规则待触发' : 'Paper rule armed')}
        {' · '}{draft.side} {sizing?.quantity ?? draft.recommended_qty} · {draft.broker}</strong>
      <div>{zh ? '最大亏损' : 'Max loss'} {Number(sizing?.maxLoss ?? draft.max_loss_amount).toFixed(2)} {draft.currency} · R/R {ratio == null ? '—' : Number(ratio).toFixed(2)}</div>
      {!!draft.risk_warnings.length && <p role="status">{draft.risk_warnings.join(' · ')}</p>}
      <div className="flex flex-wrap gap-1">
        {pending && <button className="workspace-tool" type="button" disabled={agent.busy || !!sizing || !draft.risk_check_passed}
          onClick={() => void agent.preview(draft)}>{zh ? '确认发单' : 'Review and send'}</button>
        }
        {pending && agent.canArm && draft.broker === 'PAPER' && <button className="workspace-tool" type="button"
          disabled={agent.busy || !!sizing || !draft.risk_check_passed} onClick={() => void agent.previewRule(draft)}>
          {zh ? '回测并托管规则' : 'Backtest and host rule'}
        </button>}
        <button className="workspace-tool" type="button" disabled={agent.busy} onClick={() => void agent.reject(draft)}>
          {pending ? (zh ? '拒绝' : 'Reject') : (zh ? '撤下规则' : 'Disarm')}
        </button>
      </div>
      {agent.error && <p role="alert">{agent.error}</p>}
    </div>})}
  </div>
}

export function DraftConfirmation() {
  const agent = useAutopilotContext()
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const dialog = useRef<HTMLDialogElement>(null)
  const proof = agent?.proof
  useEffect(() => {
    const element = dialog.current
    if (!proof || !element) return
    element.showModal()
    return () => element.close()
  }, [proof])
  if (!agent || !proof) return null
  const { draft } = proof
  return <dialog ref={dialog} className="app-settings-dialog p-4" aria-labelledby="autopilot-confirm-title"
    onCancel={(event) => { event.preventDefault(); agent.closeProof() }}>
    <h2 id="autopilot-confirm-title">{zh ? '确认提交订单' : 'Confirm order submission'}</h2>
    <p>{draft.broker} · {draft.symbol} · {draft.side} {draft.recommended_qty} @ {draft.entry_price}</p>
    <p>SL {draft.stop_loss_price} · TP {draft.take_profit_price}</p>
    {agent.error && <p role="alert">{agent.error}</p>}
    <div className="flex gap-2">
      <button className="workspace-tool" type="button" autoFocus onClick={agent.closeProof}>{zh ? '取消' : 'Cancel'}</button>
      <button className="workspace-tool" type="button" disabled={agent.busy} onClick={() => void agent.confirm()}>
        {zh ? '确认提交' : 'Submit order'}
      </button>
    </div>
  </dialog>
}

export function RuleConfirmation() {
  const agent = useAutopilotContext()
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const dialog = useRef<HTMLDialogElement>(null)
  const rule = agent?.rule
  useEffect(() => {
    const node = dialog.current
    if (!rule || !node) return
    node.showModal()
    return () => node.close()
  }, [rule])
  if (!agent || !rule) return null
  return <dialog ref={dialog} className="app-settings-dialog p-4" aria-label={zh ? 'L3 模拟规则回测' : 'L3 paper-rule backtest'}
    onCancel={(event) => { event.preventDefault(); agent.closeRule() }}>
    <h2>{zh ? 'L3 模拟规则回测' : 'L3 paper-rule backtest'} · {rule.draft.symbol}</h2>
    <p>{zh ? '5 分钟收盘穿越入场位时检查风控并提交限价单；成交后按初始止损距离单向跟踪。'
      : 'A confirmed 5-minute close crossing entry triggers a risk check and limit order. After a fill, the initial stop distance trails in one direction.'}</p>
    <p>{zh ? '历史 K 线 / 触发 / 完成' : 'Historical bars / triggers / completed'}:
      {' '}{rule.backtest.confirmed_bars} / {rule.backtest.triggers} / {rule.backtest.completed_positions}</p>
    <p>{zh ? '每单位模拟净损益' : 'Simulated net P&L per unit'}: {rule.backtest.net_result_per_unit} {rule.draft.currency}</p>
    {!rule.token && <p role="status">{zh ? '历史样本不足以核验规则。' : 'Insufficient historical evidence to verify the rule.'}</p>}
    {agent.error && <p role="alert">{agent.error}</p>}
    <div className="flex gap-2">
      <button className="workspace-tool" type="button" autoFocus onClick={agent.closeRule}>{zh ? '关闭' : 'Close'}</button>
      <button className="workspace-tool" type="button" disabled={agent.busy || !rule.token} onClick={() => void agent.armRule()}>
        {zh ? '授权并启用模拟规则' : 'Authorize paper rule'}
      </button>
    </div>
  </dialog>
}
