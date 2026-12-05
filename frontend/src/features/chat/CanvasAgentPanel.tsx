import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowUp, Bot, RotateCcw, RotateCw, Square } from 'lucide-react'
import { AssistantMarkdown } from '../../components/chat/MessageBubble'
import { useChatContext } from '../../contexts/ChatContext'
import { useI18n } from '../../i18n/I18nProvider'
import { routedChoice, useAIProviderStore } from '../../services/aiProviderStore'
import type { CanvasAction } from '../../types/canvasAgent'
import type { PlotValue } from '../../types/indicator'
import { useCanvasAgentContext } from '../dashboard/useCanvasAgent'

function reading(value: PlotValue, no: string, yes: string) {
  if (value === null) return '—'
  if (typeof value === 'boolean') return value ? yes : no
  if (typeof value === 'number') return String(value)
  return 'upper' in value ? `${value.lower} – ${value.upper}` : `${value.first} → ${value.second}`
}

export default function CanvasAgentPanel() {
  const agent = useCanvasAgentContext()
  const { modelGroups, activeModel, userId } = useChatContext()
  const { state: { preferences, profiles } } = useAIProviderStore(userId ?? '')
  const route = routedChoice(preferences, 'chart_agent')
  const routedProfile = profiles.find((profile) => profile.profileId === route?.profileId)
  const { locale, t } = useI18n()
  const [model, setModel] = useState<string>()
  const [expandedEvidence, setExpandedEvidence] = useState<string>()
  const list = useRef<HTMLDivElement>(null)
  const previousCount = useRef(0)
  const selected = route?.model ?? (model === '' ? undefined : model ?? activeModel)
  const models = modelGroups.map(({ providerLabel, providerId, models: items }) => ({
    providerLabel, providerId, items: items.filter((item) => !item.type || item.type === 'chat' || item.type === 'vision'),
  })).filter(({ items }) => items.length > 0)

  useEffect(() => {
    if (!list.current || !agent) return
    if (previousCount.current !== agent.entries.length || list.current.scrollHeight - list.current.clientHeight - list.current.scrollTop < 160) {
      list.current.scrollTop = list.current.scrollHeight
    }
    previousCount.current = agent.entries.length
  }, [agent?.entries])
  if (!agent) return null
  const waiting = agent.entries.find(({ reply, error }) => !reply && !error)

  const stamp = (value?: number) => value === undefined ? '—' : new Intl.DateTimeFormat(locale, {
    timeZone: 'UTC', dateStyle: 'medium', timeStyle: 'short',
  }).format(value) + ' UTC'
  const actionLabel = (action: CanvasAction) => {
    if (action.action_type === 'SWITCH_VIEW') return `${action.view.market}:${action.view.symbol} · ${action.view.timeframe}`
    if (action.action_type === 'DRAW_SHAPE') return action.drawing.label || t(`agent.shape.${action.drawing.tool_type}`)
    if (action.action_type === 'REMOVE_INDICATOR') return action.title
    const params = Object.entries(action.params).map(([key, value]) => `${key}=${value}`).join(', ')
    const colors = Object.values(action.colors).join(', ')
    return `${action.title}${params ? ` (${params})` : ''}${colors ? ` · ${colors}` : ''}`
  }
  const submit = (prompt: string, diagnose = false) => void agent.send(prompt, selected, diagnose)

  return <section className="canvas-agent" aria-label={t('agent.title')}>
    <div className="canvas-agent-toolbar">
      {route ? <small className="canvas-agent-target">{routedProfile?.profileName} · {route.model}</small> :
      <label><span>{t('agent.model')}</span><select aria-label={t('agent.model')}
        value={models.some(({ items }) => items.some((item) => item.id === selected)) ? selected : ''}
        onChange={(event) => setModel(event.target.value)}>
        <option value="">{t('agent.defaultModel')}</option>
        {models.map(({ providerId, providerLabel, items }) => <optgroup key={providerId} label={providerLabel}>
          {items.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
        </optgroup>)}
      </select></label>}
      <button type="button" className="workspace-tool" disabled={agent.busy} onClick={() => submit(t('agent.diagnosePrompt'), true)}>
        <Activity size={15} />{t('agent.diagnose')}
      </button>
    </div>
    <div className="canvas-agent-history" ref={list} role="log" aria-label={t('agent.history')}>
      {!agent.entries.length && <div className="canvas-agent-intro">
        <Bot size={25} /><strong>{t('agent.title')}</strong><p>{t('agent.intro')}</p>
        {[t('agent.exampleEMA'), t('agent.exampleLevels'), t('agent.exampleScript')].map((prompt) =>
          <button key={prompt} type="button" className="workspace-tool" onClick={() => agent.setDraft(prompt)}>{prompt}</button>)}
      </div>}
      {agent.entries.filter(({ reply, error }) => reply || error).map(({ id, slot, prompt, context, reply, transaction, error }) => <article className="canvas-agent-turn" key={slot}>
        <p className="canvas-agent-question">{prompt}</p>
        <small className="canvas-agent-target">#{context.pane + 1} · {context.market}:{context.symbol} · {context.timeframe}</small>
        {reply ? <div className="canvas-agent-answer">
          {reply.route_notice && <small className="canvas-agent-target">{t('agent.routeFallback')}: {reply.route_notice}</small>}
          <AssistantMarkdown content={reply.analysis_markdown} />
          <details className="canvas-agent-evidence" open={expandedEvidence === id}
            onToggle={(event) => {
              const open = event.currentTarget.open
              setExpandedEvidence((active) => open ? id : active === id ? undefined : active)
            }}>
            <summary>{t('agent.cutoff')}: {stamp(reply.evidence.data_cutoff)} · {t(reply.evidence.latest_is_confirmed ? 'agent.confirmed' : 'agent.openBar')}</summary>
            {expandedEvidence === id && <>
            <p>{t('agent.lastConfirmed')}: {stamp(reply.evidence.last_confirmed_close)} · {context.source} · {context.adjustment}</p>
            {reply.offline && <p>{t('agent.offline')}</p>}
            {reply.evidence.gaps.length > 0 && <ul>{reply.evidence.gaps.map((gap) => <li key={gap}>{t(`agent.gap.${gap}`)}</li>)}</ul>}
            {context.indicators.length > 0 && <ul>
              {context.indicators.map((item) => <li key={item.instance_id}>
                <code>{item.indicator_id}</code> · {t(`agent.readings.${item.status}`)}
                {item.timestamps.length > 0 && <details>
                  <summary>{t('agent.latestReading')} · {stamp(item.timestamps.at(-1))}</summary>
                  <dl>{item.plots.map((plot) => <div key={plot.id}>
                    <dt>{plot.title}</dt><dd>{reading(plot.data.at(-1) ?? null, t('agent.noSignal'), t('agent.hasSignal'))}</dd>
                  </div>)}</dl>
                </details>}
              </li>)}
            </ul>}
            </>}
          </details>
          {transaction && <footer className="canvas-agent-receipt">
            <strong>{t(`agent.transaction.${transaction.state}`)}</strong>
            <ul>{reply.canvas_actions.map((action, index) => <li key={index}>
              <span>{t(`agent.action.${action.action_type}`)}</span>{actionLabel(action)}
            </li>)}</ul>
            <button type="button" className="workspace-tool" disabled={agent.busy}
              onClick={() => void agent.revise(id, transaction.state !== 'applied')}>
              {transaction.state === 'applied' ? <RotateCcw size={15} /> : <RotateCw size={15} />}
              {t(transaction.state === 'applied' ? 'agent.undo' : transaction.state === 'undone' ? 'agent.redo' : 'agent.apply')}
            </button>
          </footer>}
        </div> : null}
        {error && <p role="alert" className="canvas-agent-error">{error}</p>}
      </article>)}
      <article className="canvas-agent-turn" hidden={!waiting}>
        <p className="canvas-agent-question">{waiting?.prompt}</p>
        <small className="canvas-agent-target">{waiting && `#${waiting.context.pane + 1} · ${waiting.context.market}:${waiting.context.symbol} · ${waiting.context.timeframe}`}</small>
        <p className="canvas-agent-wait" role="status">{waiting && t('agent.working')}</p>
      </article>
    </div>
    <form className="canvas-agent-composer" onSubmit={(event) => { event.preventDefault(); submit(agent.draft) }}>
      {agent.error && <p role="alert" className="canvas-agent-error">{agent.error}</p>}
      <textarea aria-label={t('agent.prompt')} placeholder={t('agent.placeholder')} rows={2} value={agent.draft} maxLength={1800}
        onChange={(event) => agent.setDraft(event.target.value)} onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault()
            submit(agent.draft)
          }
        }} />
      <div>
        <small>{t('agent.composerHint')}</small>
        {agent.canCancel && <button type="button" className="workspace-tool" onClick={agent.cancel} aria-label={t('agent.cancel')}><Square size={14} /></button>}
        <button type="submit" className="workspace-tool" disabled={agent.busy || !agent.draft.trim()} aria-label={t('agent.send')}><ArrowUp size={17} /></button>
      </div>
    </form>
  </section>
}
