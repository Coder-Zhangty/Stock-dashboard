import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Bot, Plus, X, ChevronDown, ChevronUp, MessageSquare, Trash2 } from 'lucide-react'

import { useChatContext } from '../../contexts/ChatContext'
import { ChatWindow } from '../../components/chat/ChatWindow'
import { Composer } from '../../components/chat/Composer'
import { EmptyState } from '../../components/chat/EmptyState'
import ContextIndicator from '../../components/chat/ContextIndicator'
import { useI18n } from '../../i18n/I18nProvider'
import type { ChatAttachment, ChatMessage } from '../../types/chat'
import type { AuthSession } from '../../types/auth'
import { useCanvasAgentContext } from '../dashboard/useCanvasAgent'
import CanvasAgentPanel from './CanvasAgentPanel'
import { useAutopilotContext } from '../dashboard/useAutopilot'
import AutopilotPanel from '../chart-autopilot/AutopilotPanel'

const LoginForm = lazy(() => import('./AccountSignIn'))
const GroundedResearchPanel = lazy(() => import('../knowledge/GroundedResearchPanel'))

export default function FloatingChatOverlay({ open, setOpen, onSession, authLoading, showTrigger = true, docked = false }: {
  open: boolean
  setOpen: (open: boolean) => void
  onSession: (session: AuthSession) => void
  authLoading: boolean
  showTrigger?: boolean
  docked?: boolean
}) {
  const { isLoggedIn } = useChatContext()
  const { t } = useI18n()
  const close = () => setOpen(false)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && open && !e.defaultPrevented && !document.querySelector('dialog[open]')) setOpen(false)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, setOpen])

  return (
    <>
      {showTrigger && <FAB onClick={() => setOpen(true)} />}
      {open && (isLoggedIn ? <OverlayPanel onClose={close} docked={docked} /> : (
        <div role={docked ? undefined : 'dialog'} aria-label={docked ? undefined : '登录 AI 交易助手'}
          className={docked ? 'workspace-chat-login' : 'fixed bottom-24 right-4 z-40 max-h-[min(72vh,550px)] overflow-auto w-[min(24rem,calc(100vw-2rem))] rounded-lg border border-border-color bg-bg-card shadow-xl'}>
          {docked ? (
            <header className="workspace-sidebar-heading">
              <h2>{t('workspace.ai')}</h2>
              <button type="button" className="workspace-tool" onClick={close} aria-label={t('workspace.closePanel')}><X size={16} /></button>
            </header>
          ) : (
            <button onClick={close} aria-label={t('workspace.close')} className="absolute right-2 top-2 z-10 p-1 text-text-secondary hover:text-text-primary">
              <X size={16} />
            </button>
          )}
          {authLoading ? <p className="workspace-panel-message" role="status">{t('dashboard.market.loading')}</p> :
            <Suspense fallback={null}><LoginForm onSession={onSession} /></Suspense>}
        </div>
      ))}
    </>
  )
}

function FAB({ onClick }: { onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      className="fixed bottom-4 right-4 z-30 grid h-11 w-11 place-items-center rounded-xl border border-border-color bg-[var(--ui-accent-bg)] text-[var(--workspace-accent)] shadow-lg shadow-black/30 transition-colors hover:bg-[var(--workspace-selection)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-blue"
      title="AI助手"
    >
      <Bot size={21} />
    </button>
  )
}

function OverlayPanel({ onClose, docked }: { onClose: () => void; docked: boolean }) {
  const ctx = useChatContext()
  const { t } = useI18n()
  const { isSending, permissions, libraryItems } = ctx
  const canvas = useCanvasAgentContext()
  const autopilot = useAutopilotContext()
  const canvasAvailable = docked && !!canvas
  const [mode, setMode] = useState<'canvas' | 'chat' | 'research' | 'autopilot'>(() => canvasAvailable
    ? new URLSearchParams(location.search).has('autopilot') ? 'autopilot' : 'canvas' : 'chat')
  const inCanvas = canvasAvailable && mode === 'canvas'
  const inResearch = canvasAvailable && mode === 'research'
  const inAutopilot = canvasAvailable && autopilot?.enabled && mode === 'autopilot'
  const inChat = !inCanvas && !inResearch && !inAutopilot

  const conversation = ctx.currentConversation
  const messages = conversation?.messages.filter((m) => m.role !== 'system') ?? []
  const hasMessages = messages.length > 0

  const [showConversations, setShowConversations] = useState(false)
  const [draft, setDraft] = useState(ctx.draft)
  const [editingMessage, setEditingMessage] = useState<ChatMessage | null>(ctx.editingMessage)

  // Resizable panel
  const [panelWidth, setPanelWidth] = useState(440)
  const [panelHeight, setPanelHeight] = useState(window.innerHeight * 0.65)
  const resizingRef = useRef<'left' | 'top' | 'top-left' | 'top-right' | null>(null)
  const panelRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (docked) return
    const onMouseMove = (e: MouseEvent) => {
      if (!resizingRef.current || !panelRef.current) return
      const rect = panelRef.current.getBoundingClientRect()

      switch (resizingRef.current) {
        case 'left':
          setPanelWidth(Math.min(800, Math.max(360, rect.right - e.clientX)))
          break
        case 'top':
          setPanelHeight(Math.min(window.innerHeight * 0.9, Math.max(320, rect.bottom - e.clientY)))
          break
        case 'top-left':
          setPanelWidth(Math.min(800, Math.max(360, rect.right - e.clientX)))
          setPanelHeight(Math.min(window.innerHeight * 0.9, Math.max(320, rect.bottom - e.clientY)))
          break
        case 'top-right':
          setPanelHeight(Math.min(window.innerHeight * 0.9, Math.max(320, rect.bottom - e.clientY)))
          break
      }
    }
    const onMouseUp = () => {
      if (resizingRef.current) {
        document.body.style.cursor = ''
        document.body.style.userSelect = ''
      }
      resizingRef.current = null
    }
    document.addEventListener('mousemove', onMouseMove)
    document.addEventListener('mouseup', onMouseUp)
    return () => {
      onMouseUp()
      document.removeEventListener('mousemove', onMouseMove)
      document.removeEventListener('mouseup', onMouseUp)
    }
  }, [docked])

  const beginResize = (handle: 'left' | 'top' | 'top-left' | 'top-right') => (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    resizingRef.current = handle
    const cursors = { left: 'ew-resize', top: 'ns-resize', 'top-left': 'nwse-resize', 'top-right': 'ns-resize' }
    document.body.style.cursor = cursors[handle]
    document.body.style.userSelect = 'none'
  }

  useEffect(() => { ctx.setDraft(draft) }, [draft, ctx.setDraft])
  useEffect(() => { ctx.setEditingMessage(editingMessage) }, [editingMessage, ctx.setEditingMessage])

  const handleSend = useCallback(
    async (payload: { content: string; attachments: ChatAttachment[]; mode?: string | null }) => {
      const trimmed = payload.content.trim()
      if (!trimmed || ctx.isSending) return

      if (editingMessage) {
        await ctx.editMessage({ messageId: editingMessage.id, content: trimmed })
        setEditingMessage(null)
      } else {
        await ctx.sendMessage({
          content: trimmed,
          model: ctx.activeModel,
          mode: payload.mode ?? undefined,
          attachments: payload.attachments,
        })
      }
      setDraft('')
    },
    [ctx.isSending, ctx.editMessage, ctx.sendMessage, ctx.activeModel, editingMessage],
  )

  const handleEditMessage = useCallback((message: ChatMessage) => {
    setDraft(message.content)
    setEditingMessage(message)
  }, [])

  const handleCancelEdit = useCallback(() => {
    setEditingMessage(null)
    setDraft('')
  }, [])

  const handleNewChat = useCallback(() => {
    ctx.createConversation()
    setShowConversations(false)
  }, [ctx.createConversation])

  const handleSelectConversation = useCallback((id: string) => {
    ctx.selectConversation(id)
    setShowConversations(false)
  }, [ctx.selectConversation])

  const composer = (
    <Composer
      centered={!docked && !hasMessages}
      showCapabilities={!hasMessages}
      disabled={isSending}
      canStop={isSending}
      permissions={permissions}
      libraryItems={libraryItems}
      value={draft}
      onValueChange={setDraft}
      editingLabel={editingMessage?.content ?? null}
      onCancelEdit={handleCancelEdit}
      onStop={ctx.stopStreaming}
      onUploadFiles={ctx.handleUploadFiles}
      onSend={handleSend}
    />
  )

  return (
    <>
      {!docked && <>
      <div className="fixed inset-0 z-40 bg-black/30 backdrop-blur-sm" onClick={onClose} />

      {/* Resize handles — desktop only */}
      {/* Left edge */}
      <div
        className="fixed z-40 hidden md:flex items-center group"
        style={{ right: panelWidth - 4, bottom: 20, width: 14, height: panelHeight - 36, cursor: 'ew-resize' }}
        onMouseDown={beginResize('left')}
      >
        <div className="w-full h-12 rounded-full bg-white/0 group-hover:bg-white/10 transition-colors flex items-center justify-center mx-auto">
          <div className="w-1 h-8 rounded-full bg-white/0 group-hover:bg-white/20 transition-colors" />
        </div>
      </div>

      {/* Top edge */}
      <div
        className="fixed z-40 hidden md:flex justify-center group"
        style={{ right: 20, bottom: panelHeight - 4, width: panelWidth - 36, height: 14, cursor: 'ns-resize' }}
        onMouseDown={beginResize('top')}
      >
        <div className="h-full w-12 rounded-full bg-white/0 group-hover:bg-white/10 transition-colors flex items-center justify-center">
          <div className="h-1 w-8 rounded-full bg-white/0 group-hover:bg-white/20 transition-colors" />
        </div>
      </div>

      {/* Top-left corner */}
      <div
        className="fixed z-40 hidden md:flex items-center justify-center group"
        style={{ right: panelWidth - 10, bottom: panelHeight - 10, width: 22, height: 22, cursor: 'nwse-resize' }}
        onMouseDown={beginResize('top-left')}
      >
        <svg width="12" height="12" viewBox="0 0 12 12" className="opacity-0 group-hover:opacity-40 transition-opacity">
          <path d="M1 11L11 1M7 11L11 7M10 11L11 10" stroke="white" strokeWidth="1.5" strokeLinecap="round" fill="none" />
        </svg>
      </div>

      {/* Top-right corner (vertical only, right edge is at screen edge) */}
      <div
        className="fixed z-40 hidden md:flex items-center justify-center group"
        style={{ right: -4, bottom: panelHeight - 10, width: 22, height: 22, cursor: 'ns-resize' }}
        onMouseDown={beginResize('top-right')}
      >
        <div className="h-3 w-1 rounded-full bg-white/0 group-hover:bg-white/20 transition-colors" />
      </div>
      </>}

      <div
        ref={panelRef}
        className={docked ? 'chat-panel workspace-chat-content' : 'chat-panel fixed bottom-0 right-0 z-40 w-full h-[100dvh] md:rounded-t-2xl shadow-2xl border border-[rgb(var(--border))] flex flex-col animate-slide-up overflow-hidden'}
        style={docked ? undefined : {
          width: `min(${panelWidth}px, 100vw)`,
          height: `min(${panelHeight}px, 100dvh)`,
        }}
      >
        {/* Header */}
        <div className="shrink-0 flex items-center gap-2 px-4 py-2.5 border-b border-[rgb(var(--border))]">
          <div className="flex items-center gap-2 min-w-0 flex-1">
            {inChat && <button
              type="button"
              onClick={() => setShowConversations(!showConversations)}
              aria-label={t('workspace.aiHistory')}
              aria-expanded={showConversations}
              className="p-1 rounded hover:bg-[var(--ui-hover)] text-[rgb(var(--subtle))]"
            >
              {showConversations ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
            </button>}
            <span className="text-xs font-medium text-[rgb(var(--text))] truncate">
              {inCanvas ? t('agent.title') : inResearch ? t('knowledge.report') : inAutopilot ? 'Autopilot' : conversation?.title ?? t('workspace.ai')}
            </span>
            {inChat && <ContextIndicator context={ctx.marketContext} />}
          </div>
          {inChat && <button type="button" onClick={handleNewChat} className="p-1 rounded hover:bg-[var(--ui-hover)] text-[rgb(var(--subtle))]" aria-label={t('chat.newChat')} title={t('chat.newChat')}>
            <Plus size={14} />
          </button>}
          <button onClick={onClose} aria-label={t('workspace.closePanel')} className="p-1 rounded hover:bg-[var(--ui-hover)] text-[rgb(var(--subtle))]">
            <X size={14} />
          </button>
        </div>
        {canvasAvailable && <div className="canvas-agent-tabs" role="group" aria-label={t('agent.mode')}>
          <button type="button" aria-pressed={inCanvas} onClick={() => setMode('canvas')}>{t('agent.title')}</button>
          <button type="button" aria-pressed={inChat} onClick={() => setMode('chat')}>{t('agent.chat')}</button>
          <button type="button" aria-pressed={inResearch} onClick={() => setMode('research')}>{t('knowledge.report')}</button>
          {autopilot?.enabled && <button type="button" aria-pressed={inAutopilot} onClick={() => setMode('autopilot')}>Autopilot</button>}
        </div>}
        {inAutopilot ? <AutopilotPanel model={ctx.activeModel} /> : inCanvas ? <CanvasAgentPanel /> : inResearch && canvas ? <Suspense fallback={<p role="status">{t('workspace.loadingChart')}</p>}>
          <GroundedResearchPanel current={canvas.factInput} model={ctx.activeModel} />
        </Suspense> : <>

        {/* Conversation list */}
        {showConversations && (
          <div className="shrink-0 max-h-[40%] overflow-y-auto border-b border-[rgb(var(--border))]">
            {ctx.conversations.map((conv) => (
              <div
                key={conv.id}
                className={`flex items-center gap-2 px-4 hover:bg-[var(--ui-hover)] text-xs ${
                  conv.id === conversation?.id ? 'bg-[rgb(var(--surface))] text-[rgb(var(--text))]' : 'text-[rgb(var(--muted))]'
                }`}
              >
                <button type="button" onClick={() => handleSelectConversation(conv.id)} aria-current={conv.id === conversation?.id || undefined}
                  className="flex min-w-0 flex-1 items-center gap-2 py-2 text-left">
                  <MessageSquare size={12} className="shrink-0" aria-hidden="true" />
                  <span className="truncate">{conv.title}</span>
                </button>
                <button
                  type="button"
                  onClick={() => ctx.deleteConversation(conv.id)}
                  aria-label={`${t('workspace.aiDeleteChat')}: ${conv.title}`}
                  className="p-0.5 rounded hover:bg-red-500/10 text-[rgb(var(--muted))] hover:text-[var(--ui-error)]"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            ))}
          </div>
        )}

        {/* Messages area */}
        {hasMessages && conversation ? (
          <div className="flex-1 min-h-0 relative">
            <div className="absolute inset-0">
              <ChatWindow conversation={conversation} isSending={isSending} onEditMessage={handleEditMessage} />
            </div>
          </div>
        ) : docked ? (
          <div className="workspace-chat-empty-scroll">
            <EmptyState docked symbolLabel={ctx.marketContext.type === 'stock' ? ctx.marketContext.label : undefined}
              onPromptClick={setDraft} />
          </div>
        ) : (
          <div className="flex-1 min-h-0 flex flex-col items-center justify-center px-4 py-6 overflow-y-auto">
            <div className="w-full max-w-[520px]">
              <EmptyState onPromptClick={(text) => setDraft(text)} />
              <div className="mt-6">{composer}</div>
            </div>
          </div>
        )}
        {(docked || hasMessages) && <div className={docked ? 'workspace-chat-composer' : 'shrink-0'}>{composer}</div>}
        </>}
      </div>
    </>
  )
}
