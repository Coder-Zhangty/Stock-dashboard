import { useEffect, useRef, useState } from 'react'
import { Laptop, RefreshCw, ShieldCheck } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { toErrorMessage } from '../../services/api'
import {
  authorizeDevice, confirmSignInCode, fetchDevices, revokeDevice, sendSignInCode, signInMethods, startOAuth, supportsPasskeys, usePasskey,
  type AuthDevice, type CodeChannel, type SignInMethods,
} from '../../services/auth'
import type { AuthSession } from '../../types/auth'
import { HumanVerificationField, type HumanVerificationFieldHandle } from '../auth/HumanVerificationField'

export default function AccountSettings({ session, logout }: { session: AuthSession; logout: () => Promise<void> }) {
  const { t, locale } = useI18n()
  const [devices, setDevices] = useState<AuthDevice[]>()
  const [methods, setMethods] = useState<SignInMethods>()
  const [revision, refresh] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [linkCode, setLinkCode] = useState<{ mode: CodeChannel; dest: string }>()
  const [codeSent, setCodeSent] = useState(false)
  const [verification, setVerification] = useState('')
  const [captcha, setCaptcha] = useState('')
  const challenge = useRef<HumanVerificationFieldHandle>(null)
  const [deviceCode, setDeviceCode] = useState('')
  const [revoke, setRevoke] = useState<string>()
  const desktopSignIn = !!(window.electronAPI?.account && methods?.desktop_pkce)
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })

  useEffect(() => {
    let active = true
    void fetchDevices().then((rows) => { if (active) setDevices(rows) })
      .catch((cause) => { if (active) { setDevices([]); setError(toErrorMessage(cause)) } })
    void signInMethods().then((result) => { if (active) setMethods(result) })
      .catch((cause) => { if (active) setError(toErrorMessage(cause)) })
    return () => { active = false }
  }, [session.userId, revision])

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try { await task() } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
  }

  function beginLink(mode: CodeChannel) {
    setLinkCode({ mode, dest: mode === 'email' ? session.email : '' })
    setCodeSent(false)
    setVerification('')
    setCaptcha('')
  }

  function deviceTitle(device: AuthDevice) {
    if (device.device_name) return device.device_name
    if (device.platform === 'DESKTOP' || device.current && window.electronAPI?.isElectron || /Electron\//i.test(device.user_agent ?? '')) {
      return t('account.desktopDevice')
    }
    return device.platform === 'WEB' ? t('account.webDevice') : device.platform === 'IOS' ? 'iOS' : 'Android'
  }

  return <div className="account-settings">
    <section className="settings-section account-profile">
      <div className="account-avatar" aria-hidden="true">{session.name.trim().slice(0, 1).toLocaleUpperCase(locale)}</div>
      <div><h3>{session.name}</h3>
        {!session.email.endsWith('.invalid') && <p>{session.email}</p>}
        <small>{t('cloud.userId')}: {session.userId}</small>
      </div>
      <button className="workspace-tool" type="button" disabled={busy} onClick={() => void run(logout)}>{t('cloud.signOut')}</button>
    </section>
    {error && <p className="settings-error" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}

    <section className="settings-section">
      <h3><ShieldCheck size={17} />{t('account.security')}</h3>
      <p>{t('account.securityHint')}</p>
      <div className="studio-actions account-action-row">
        {desktopSignIn && <button className="workspace-tool" type="button"
          onClick={() => window.electronAPI?.openExternal(`${location.origin}/?account=1`)}>{t('account.manageInBrowser')}</button>}
        {!desktopSignIn && methods?.passkey && supportsPasskeys() && <button className="workspace-tool" type="button" disabled={busy}
          onClick={() => void run(async () => { await usePasskey('register'); setNotice(t('cloud.identityLinked')) })}>{t('cloud.addPasskey')}</button>}
        {!desktopSignIn && methods?.oauth.map((provider) => <button key={provider} className="workspace-tool" type="button" disabled={busy}
          onClick={() => void run(() => startOAuth(provider, true))}>{t('cloud.link')} {t(`cloud.oauth.${provider}`)}</button>)}
        {!desktopSignIn && methods?.email_code && !session.email.endsWith('.invalid') && <button className="workspace-tool" type="button" disabled={busy}
          onClick={() => beginLink('email')}>{t('cloud.link')} {t('cloud.email')}</button>}
        {!desktopSignIn && methods?.sms_code && <button className="workspace-tool" type="button" disabled={busy}
          onClick={() => beginLink('sms')}>{t('cloud.link')} {t('cloud.phone')}</button>}
      </div>
      {linkCode && <form className="account-inline-form" onSubmit={(event) => {
        event.preventDefault()
        void run(async () => {
          if (!codeSent) {
            try {
              await sendSignInCode(linkCode.mode, linkCode.dest, captcha)
            } finally {
              challenge.current?.reset()
            }
            setCodeSent(true)
            setNotice(t('cloud.codeSent'))
          } else {
            await confirmSignInCode(linkCode.mode, linkCode.dest, verification, true)
            setLinkCode(undefined)
            setNotice(t('cloud.identityLinked'))
          }
        })
      }}>
        <label>{t(linkCode.mode === 'email' ? 'cloud.email' : 'cloud.phone')}
          <input required value={linkCode.dest} readOnly={linkCode.mode === 'email'} type={linkCode.mode === 'email' ? 'email' : 'tel'}
            onChange={(event) => { setLinkCode({ ...linkCode, dest: event.target.value }); setCodeSent(false); setVerification('') }} /></label>
        {codeSent && <label>{t('cloud.code')}<input required value={verification} pattern="[0-9]{6}" maxLength={6}
          inputMode="numeric" autoComplete="one-time-code" onChange={(event) => setVerification(event.target.value)} /></label>}
        {!codeSent && methods?.turnstile_site_key && <HumanVerificationField ref={challenge} config={{
          provider: 'turnstile', siteKey: methods.turnstile_site_key, mockTokenHint: null,
        }} action="send-code" value={captcha} onChange={setCaptcha} label={t('account.humanVerification')} />}
        <button className="workspace-tool" disabled={busy || !codeSent && !!methods?.turnstile_site_key && !captcha}
          type="submit">{t(codeSent ? 'cloud.link' : 'cloud.sendCode')}</button>
        <button className="workspace-tool" disabled={busy} type="button" onClick={() => setLinkCode(undefined)}>{t('workspace.close')}</button>
      </form>}
      <form className="account-inline-form" onSubmit={(event) => {
        event.preventDefault()
        void run(async () => { await authorizeDevice(deviceCode); setDeviceCode(''); setNotice(t('cloud.deviceAuthorized')) })
      }}>
        <label>{t('cloud.deviceCode')}<input required maxLength={8} pattern="[A-Z0-9]{8}" value={deviceCode}
          onChange={(event) => setDeviceCode(event.target.value.trim().toUpperCase())} /></label>
        <button type="submit" className="workspace-tool" disabled={busy}>{t('cloud.approveDevice')}</button>
      </form>
    </section>

    <section className="settings-section">
      <header className="account-devices-heading"><h3><Laptop size={17} />{t('cloud.devices')}</h3>
        <button className="workspace-tool" type="button" disabled={busy} onClick={() => {
          setError('')
          setDevices(undefined)
          refresh((value) => value + 1)
        }} aria-label={t('account.refreshDevices')} title={t('account.refreshDevices')}><RefreshCw size={15} /></button>
      </header>
      {!devices ? <p role="status">{t('chat.loading')}</p> : !devices.length ? <p>{t('account.noDevices')}</p> : <>
        <ul className="account-device-list">{devices.map((device) => <li key={device.id}>
          <span><strong>{deviceTitle(device)}</strong>
            {device.current && <small className="account-current-device">{t('cloud.currentDevice')}</small>}
            <small>{[date.format(new Date(device.last_seen_at ?? device.created_at)), device.ip_address, device.ip_region].filter(Boolean).join(' · ')}</small>
          </span>
          {!device.current && (revoke === device.id ? <>
            <button className="workspace-tool" type="button" disabled={busy} onClick={() => void run(async () => {
              await revokeDevice(device.id)
              setDevices((rows) => rows?.filter((row) => row.id !== device.id))
              setRevoke(undefined)
              setNotice(t('account.deviceRevoked'))
            })}>{t('account.confirmRevoke')}</button>
            <button className="workspace-tool" type="button" disabled={busy} onClick={() => setRevoke(undefined)}>{t('workspace.close')}</button>
          </> : <button className="workspace-tool" type="button" disabled={busy} onClick={() => setRevoke(device.id)}>{t('cloud.revoke')}</button>)}
        </li>)}</ul>
      </>}
    </section>
  </div>
}
