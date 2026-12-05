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
  const [appLink, setAppLink] = useState<{ scheme: string; universal?: string }>()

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
      const { callback, universal_callback } = await approveDesktop(id)
      const target = new URL(callback)
      const loopback = target.protocol === 'http:' && target.hostname === '127.0.0.1' && !!target.port
      const native = target.protocol === 'finapp:' && target.hostname === 'auth' && !target.port
      if (!(loopback || native) || target.pathname !== '/callback' || target.username || target.password) {
        throw new Error(t('account.browserSignInFailed'))
      }
      try { sessionStorage.removeItem(DESKTOP_APPROVAL_KEY) } catch { /* No authorization request was persisted. */ }
      if (native) {
        const universal = universal_callback ? new URL(universal_callback) : undefined
        setAppLink({ scheme: target.href, universal: universal?.origin === location.origin &&
          universal.pathname === '/app/auth/callback' && universal.search === target.search ? universal.href : undefined })
        window.location.assign(target.href)
      } else window.location.replace(target.href)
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
          {appLink ? <>
            <a className="account-primary" href={appLink.scheme}>{t('account.returnToApp')}</a>
            {appLink.universal && <a className="account-link" href={appLink.universal}>{t('account.browserSignInHint')}</a>}
          </> : <button className="account-primary" type="button" disabled={busy} onClick={() => void approve()}>
            {t(busy ? 'studio.running' : 'cloud.approveDevice')}
          </button>}
        </div>}
      </AccountCard>}
    <button className="account-link" type="button" disabled={busy} onClick={() => {
      try { sessionStorage.removeItem(DESKTOP_APPROVAL_KEY) } catch { /* No authorization request was persisted. */ }
      location.replace('/')
    }}>{t('account.cancelApproval')}</button>
  </main>
}
