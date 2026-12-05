import { useEffect, useRef, useState } from 'react'
import { Bot, Cable, Palette, ShieldCheck, UserRound, X } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import type { AuthSession } from '../../types/auth'
import type { DesktopPreferences } from '../../features/desktop/tabs'
import AccountSignIn from '../../features/chat/AccountSignIn'
import DesktopSettings from '../../features/desktop/DesktopSettings'
import AccountSettings from './AccountSettings'
import PreferencesTab from './PreferencesTab'
import GeneralTab from './GeneralTab'
import AutopilotSettings from './AutopilotSettings'
import AIProvidersSettings from './AIProvidersSettings'
import ConnectionsSettings from './ConnectionsSettings'

export type SettingsPage = 'account' | 'risk' | 'connections' | 'appearance' | 'ai'

const PAGES = [
  { id: 'account', label: 'settings.account', icon: UserRound },
  { id: 'risk', label: 'settings.risk', icon: ShieldCheck },
  { id: 'connections', label: 'settings.connections', icon: Cable },
  { id: 'appearance', label: 'settings.appearance', icon: Palette },
  { id: 'ai', label: 'settings.ai', icon: Bot },
] as const

export default function SettingsDrawer({ page, setPage, close, session, acceptSession, logout, authLoading, desktop }: {
  page: SettingsPage
  setPage: (page: SettingsPage) => void
  close: () => void
  session: AuthSession | null
  acceptSession: (session: AuthSession) => void
  logout: () => Promise<void>
  authLoading: boolean
  desktop?: { preferences: DesktopPreferences; changePreferences: (value: DesktopPreferences) => void }
}) {
  const { t, locale } = useI18n()
  const zh = locale.startsWith('zh')
  const [unsaved, setUnsaved] = useState(false)
  const [footer, setFooter] = useState<HTMLDivElement | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    return () => node?.close()
  }, [])
  useEffect(() => {
    dialog.current?.querySelector('nav button[aria-current="page"]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [page])

  const selected = PAGES.find(({ id }) => id === page)!
  const title = page === 'account' && !session && !authLoading ? t('account.entry') : t(selected.label)
  const canLeave = () => !unsaved || window.confirm(zh ? '风控策略有未保存的修改，确认放弃？' : 'Discard unsaved risk policy changes?')
  const requestClose = () => { if (canLeave()) close() }
  function navigate(next: SettingsPage) {
    if (next !== page && canLeave()) setPage(next)
  }
  return <dialog className="app-settings-dialog" data-account-entry={page === 'account' && !session || undefined}
    aria-labelledby="app-settings-title" ref={dialog}
    onCancel={(event) => { event.preventDefault(); requestClose() }} onClick={(event) => {
      if (event.target !== event.currentTarget) return
      const bounds = event.currentTarget.getBoundingClientRect()
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) requestClose()
    }}>
    <header className="app-settings-header">
      <div><small>{zh ? '设置中心' : 'SETTINGS CENTER'}</small><h2 id="app-settings-title">{title}</h2></div>
      <button type="button" autoFocus className="workspace-tool" aria-label={t('workspace.close')} onClick={requestClose}><X size={19} /></button>
    </header>
    <div className="app-settings-main">
      <nav aria-label={t('settings.title')}>
        {PAGES.map(({ id, label, icon: Icon }) =>
          <button type="button" key={id} aria-current={page === id ? 'page' : undefined} onClick={() => navigate(id)}>
            <Icon size={16} aria-hidden="true" />{t(label)}
          </button>)}
      </nav>
      <div className="app-settings-pane">
        <div className="app-settings-content" key={page}>
          {page === 'appearance' && <div className="settings-stack"><GeneralTab />
            {desktop && <DesktopSettings preferences={desktop.preferences} change={desktop.changePreferences} />}
          </div>}
          {page === 'account' && (authLoading ? <p role="status">{t('chat.loading')}</p>
            : session ? <AccountSettings key={session.userId} session={session} logout={logout} />
            : <AccountSignIn onSession={acceptSession} />)}
          {session && page === 'risk' && <AutopilotSettings key={session.userId} setUnsaved={setUnsaved} footer={footer} />}
          {session && page === 'connections' && <ConnectionsSettings key={session.userId} />}
          {session && page === 'ai' && <div className="settings-stack" key={session.userId}>
            <AIProvidersSettings owner={session.userId} />
            <details className="settings-section"><summary>{zh ? '对话与记忆偏好' : 'Chat and memory preferences'}</summary><PreferencesTab /></details>
          </div>}
          {!session && page !== 'appearance' && page !== 'account' && <section className="settings-section">
            <p>{authLoading ? t('chat.loading') : zh ? '登录后可管理此账户的设置。' : 'Sign in to manage settings for this account.'}</p>
            {!authLoading && <button className="workspace-tool" type="button" onClick={() => navigate('account')}>{t('cloud.signIn')}</button>}
          </section>}
        </div>
        <div className="app-settings-footer" ref={setFooter} />
      </div>
    </div>
  </dialog>
}
