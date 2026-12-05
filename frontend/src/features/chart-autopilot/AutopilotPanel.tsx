import { useState } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { useAutopilotContext } from '../dashboard/useAutopilot'
import type { Broker } from '../../types/trading'
import AutopilotDesk, { AnalogsReadout, PlaybookReadout } from './AutopilotDesk'

const accounts: Broker[] = ['PAPER', 'IBKR', 'FUTU', 'CCXT', 'TIGER', 'QMT', 'PTRADE']
const reasons: Record<string, string> = {
  TOOL_UNAVAILABLE: '工具或数据源暂不可用', NO_VERIFIED_CANDIDATES: '无已核验的合格标的', NO_SAVED_WORKSPACE: '云布局尚未保存',
  WORKSPACE_CHANGED: '工作区已更新', MARKET_DATA_UNAVAILABLE: '缺少最新确认行情', VOLUME_RATIO_BELOW_THRESHOLD: '量比低于阈值',
  NO_CONFIRMED_BREAKOUT: '收盘未确认突破', FINANCIAL_RED_FLAG: '财务规则命中红旗', UNVERIFIED_F10: 'F10 排雷数据不全',
  CALL_WALL_UNAVAILABLE: '缺少有效看涨期权墙', CALL_WALL_TOO_CLOSE: '看涨期权墙距离不足',
  NOT_VALIDATED_OUTSIDE_SHORTLIST: '超出本次深入核验范围', INSTITUTIONAL_DISABLED: '机构投研数据未启用',
  NO_AUTHORIZED_GRAPH_MATCHES: '授权产业链数据无匹配', NO_ELIGIBLE_UNIVERSE: '标的池为空', VOLUME_RATIO: '最低量比',
  CALL_WALL_DISTANCE: '期权墙距离',
}

export default function AutopilotPanel({ model }: { model?: string | null }) {
  const agent = useAutopilotContext()
  const { locale } = useI18n()
  const zh = locale.startsWith('zh')
  const [prompt, setPrompt] = useState('')
  const [account, setAccount] = useState<Broker>('PAPER')
  const [desk, setDesk] = useState(() => new URLSearchParams(location.search).has('autopilot'))
  if (!agent?.enabled) return null
  const { receipt, history, busy, error } = agent
  const latest = history[0]
  const reasonText = (reason: string) => zh ? reasons[reason] ?? reason : reason.toLowerCase().replaceAll('_', ' ')
  return <section className="canvas-agent-panel min-h-0 overflow-y-auto p-3 space-y-3" aria-label="Autopilot">
    <div className="flex gap-2">
      <button type="button" className="workspace-tool" aria-pressed={!desk} onClick={() => setDesk(false)}>{zh ? '跨模块规划' : 'Research planner'}</button>
      <button type="button" className="workspace-tool" aria-pressed={desk} onClick={() => setDesk(true)}>{zh ? '巡检与复盘' : 'Monitoring and review'}</button>
    </div>
    {desk ? <AutopilotDesk /> : <>
    <form className="space-y-2" onSubmit={(event) => {
      event.preventDefault()
      void agent.plan(prompt.trim(), account, model)
    }}>
      <label className="block" htmlFor="autopilot-prompt">{zh ? '跨模块投研指令' : 'Cross-module research request'}</label>
      <textarea id="autopilot-prompt" className="w-full rounded border border-border-color bg-bg-card p-2"
        rows={3} maxLength={1500} value={prompt} onChange={(event) => setPrompt(event.target.value)}
        placeholder={zh ? '筛选自选股放量突破，取前两名分屏、画线并挂突破警报' : 'Find volume breakouts in my watchlist, split the chart and add alerts'} />
      <label className="studio-field">{zh ? '账户' : 'Account'}<select value={account} disabled={busy}
        onChange={(event) => setAccount(event.target.value as Broker)}>
        {accounts.map((value) => <option key={value}>{value}</option>)}
      </select></label>
      <button className="workspace-tool" disabled={busy || prompt.trim().length < 2}>{zh ? '生成执行计划' : 'Build plan'}</button>
    </form>
    {busy && <p role="status">{zh ? '处理中…' : 'Working…'}</p>}
    {error && <p role="alert">{error}</p>}
    {receipt && <article className="space-y-2 rounded border border-border-color p-2">
      <h3>{zh ? '执行回执' : 'Execution receipt'} · {receipt.autonomy_level_applied}</h3>
      <p>{receipt.intent_summary}</p>
      <ol className="space-y-1">
        {receipt.execution_steps_trace.map((step) => <li key={step.step}>
          {step.step}. {step.tool} · {step.status} · {step.result_count}
          {step.reason && <div>{reasonText(step.reason)}</div>}
          {!!step.coverage.unavailable && <div>{zh ? '缺数' : 'Missing data'} · {step.coverage.unavailable}</div>}
          {Object.entries(step.coverage.excluded ?? {}).filter(([, count]) => count > 0).map(([reason, count]) =>
            <div key={reason}>{reasonText(reason)} · {count}</div>)}
        </li>)}
      </ol>
      {receipt.candidates.map((row) => <p key={`${row.market}:${row.symbol}`}>
        {row.symbol} · {zh ? '量比' : 'Volume ratio'} {row.volume_ratio.toFixed(2)}
        {row.call_wall_space_pct != null && ` · Call Wall ${(row.call_wall_space_pct * 100).toFixed(1)}%`}
      </p>)}
      {receipt.playbook_alignment_note && <p>{receipt.playbook_alignment_note}</p>}
      {receipt.playbook_matches?.map((row) => <div key={`${row.market}:${row.symbol}`}><strong>{row.symbol}</strong>
        <PlaybookReadout matches={row.matches} /></div>)}
      {receipt.historical_analogs?.map((row) => <div key={`${row.market}:${row.symbol}`}><strong>{row.symbol}</strong>
        <AnalogsReadout data={row.analogs} /></div>)}
      {!receipt.candidates.length && <p>{zh ? '未找到符合条件且数据已核验的标的。' : 'No candidate met the verified criteria.'}</p>}
      {!!receipt.suggested_relaxations.length && <p>{zh ? '可放宽：' : 'Consider relaxing: '}{receipt.suggested_relaxations.map(reasonText).join('、')}</p>}
      {receipt.workspace_reconstruction && <p>{zh ? '布局' : 'Layout'} · {receipt.workspace_reconstruction.layout_grid}</p>}
      {receipt.staged_draft_orders.map((draft) => <p key={draft.draft_id}>{draft.symbol} · {draft.status} · {draft.recommended_qty}</p>)}
      {!receipt.applied && (receipt.workspace_reconstruction || !!receipt.draft_specs.length) &&
        <button className="workspace-tool" type="button" disabled={busy} onClick={() => void agent.apply(receipt.plan_id)}>
          {zh ? '应用到工作区' : 'Apply to workspace'}
        </button>}
    </article>}
    </>}
    {latest && <button className="workspace-tool" type="button" disabled={busy} onClick={() => void agent.undo(latest.plan_id)}>
      {zh ? '一键恢复原工作区' : 'Restore previous workspace'}
    </button>}
  </section>
}
