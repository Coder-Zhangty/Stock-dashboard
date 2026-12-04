import { useEffect, useId, useState } from 'react'
import { Monitor } from 'lucide-react'
import { AccountCard, AccountHeading } from '../../components/auth/AccountCard'
import { useI18n } from '../../i18n/I18nProvider'
import { approveDesktop } from '../../services/auth'
import { ApiError, toErrorMessage } from '../../services/api'
import type { AuthSession } from '../../types/auth'
import AccountSignIn from '../chat/AccountSignIn'
import { DESKTOP_APPROVAL_KEY } from './desktopApprovalId'

export default function DesktopApproval({ id, session, loading, acceptSession }: {
  id: string; session: AuthSession | null; loading: boolean; acceptSession: (user: AuthSession) => void
}) {
  const { t } = useI18n()
  const title = useId()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    try { sessionStorage.setItem(DESKTOP_APPROVAL_KEY, id) } catch { /* Same-page authorization still works. */ }
    const url = new URL(location.href)
    url.searchParams.delete('desktop_auth')
    history.replaceState(null, '', url)
  }, [id])

  async function approve() {
    setBusy(true)
    setError('')
    try {
      const { callback } = await approveDesktop(id)
      const target = new URL(callback)
      if (target.protocol !== 'http:' || target.hostname !== '127.0.0.1' ||
          target.pathname !== '/callback' || target.username || target.password || !target.port) {
        throw new Error(t('account.browserSignInFailed'))
      }
      try { sessionStorage.removeItem(DESKTOP_APPROVAL_KEY) } catch { /* No authorization request was persisted. */ }
      window.location.replace(target.href)
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status === 410 ? t('account.approvalExpired') : toErrorMessage(cause))
      setBusy(false)
    }
  }

  return <main className="account-approval">
    {!loading && !session ? <AccountSignIn onSession={acceptSession} desktopApproval /> :
      <AccountCard label={title} footer={t('account.devicePrivacy')}>
        <AccountHeading id={title} page title={t('cloud.approveDevice')} description={t('account.approveDesktopHint')} />
        {loading ? <p className="account-note" role="status">{t('chat.loading')}</p> : session && <div className="account-form" aria-busy={busy}>
          <div className="account-device"><Monitor size={23} aria-hidden="true" /><div><strong>{session.name}</strong>
            <span className="account-note">{session.email || 'Windows'}</span></div></div>
          {error && <p className="account-message" role="alert">{error}</p>}
          <button className="account-primary" type="button" disabled={busy} onClick={() => void approve()}>
            {t(busy ? 'studio.running' : 'cloud.approveDevice')}
          </button>
        </div>}
      </AccountCard>}
    <button className="account-link" type="button" disabled={busy} onClick={() => {
      try { sessionStorage.removeItem(DESKTOP_APPROVAL_KEY) } catch { /* No authorization request was persisted. */ }
      location.replace('/')
    }}>{t('account.cancelApproval')}</button>
  </main>
}
