import { useEffect, useRef } from 'react'
import { Bot, Monitor, Palette, SlidersHorizontal, UserRound, X } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import type { AuthSession } from '../../types/auth'
import type { DesktopPreferences } from '../../features/desktop/tabs'
import AccountSignIn from '../../features/chat/AccountSignIn'
import DesktopSettings from '../../features/desktop/DesktopSettings'
import AccountSettings from './AccountSettings'
import AIModelTab from './AIModelTab'
import PreferencesTab from './PreferencesTab'
import GeneralTab from './GeneralTab'

export type SettingsPage = 'appearance' | 'account' | 'window' | 'ai-model' | 'preferences'

const PAGES = [
  { id: 'appearance', label: 'settings.appearance', icon: Palette },
  { id: 'account', label: 'settings.account', icon: UserRound },
  { id: 'window', label: 'settings.window', icon: Monitor },
  { id: 'ai-model', label: 'settings.tab.aiModel', icon: Bot },
  { id: 'preferences', label: 'settings.aiPreferences', icon: SlidersHorizontal },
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
  const { t } = useI18n()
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
  return <dialog className="app-settings-dialog" data-account-entry={page === 'account' && !session || undefined}
    aria-labelledby="app-settings-title" ref={dialog}
    onCancel={(event) => { event.preventDefault(); close() }} onClick={(event) => {
      if (event.target !== event.currentTarget) return
      const bounds = event.currentTarget.getBoundingClientRect()
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close()
    }}>
    <header className="app-settings-header">
      <h2 id="app-settings-title">{title}</h2>
      <button type="button" autoFocus className="workspace-tool" aria-label={t('workspace.close')} onClick={close}><X size={19} /></button>
    </header>
    <div className="app-settings-main">
      <nav aria-label={t('settings.title')}>
        {PAGES.filter(({ id }) => id !== 'window' || desktop).map(({ id, label, icon: Icon }) =>
          <button type="button" key={id} aria-current={page === id ? 'page' : undefined} onClick={() => setPage(id)}>
            <Icon size={16} aria-hidden="true" />{t(label)}
          </button>)}
      </nav>
      <div className="app-settings-content" key={page}>
        {page === 'appearance' && <GeneralTab />}
        {page === 'account' && (authLoading ? <p role="status">{t('chat.loading')}</p>
          : session ? <AccountSettings key={session.userId} session={session} logout={logout} />
          : <AccountSignIn onSession={acceptSession} />)}
        {page === 'window' && desktop && <DesktopSettings preferences={desktop.preferences} change={desktop.changePreferences} />}
        {(page === 'ai-model' || page === 'preferences') && (session ? page === 'ai-model' ? <AIModelTab /> : <PreferencesTab /> :
          <section className="settings-section">
            <p>{t('account.aiHint')}</p>
            <button className="workspace-tool" type="button" onClick={() => setPage('account')}>{t('cloud.signIn')}</button>
          </section>)}
      </div>
    </div>
  </dialog>
}
