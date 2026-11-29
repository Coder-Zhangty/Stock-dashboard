import { useEffect, useState, type FormEvent } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { toErrorMessage } from '../../services/api'
import { confirmSignInCode, login, register, sendSignInCode, signInMethods, startOAuth, supportsPasskeys, usePasskey, type CodeChannel, type SignInMethods } from '../../services/auth'
import type { AuthSession } from '../../types/auth'

export default function AccountSignIn({ onSession }: { onSession?: (session: AuthSession) => void }) {
  const { t } = useI18n()
  const [mode, setMode] = useState<'password' | 'register' | CodeChannel>('password')
  const [target, setTarget] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [code, setCode] = useState('')
  const [sent, setSent] = useState('')
  const [methods, setMethods] = useState<SignInMethods>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(() => new URLSearchParams(location.search).get('auth_error') ?? '')
  const codeMode = mode === 'email' || mode === 'sms'

  useEffect(() => { void signInMethods().then(setMethods).catch(() => {}) }, [])

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try { await task() } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      if ((mode === 'email' || mode === 'sms') && sent !== target) {
        await sendSignInCode(mode, target)
        setCode('')
        setSent(target)
        return
      }
      const session = mode === 'register' ? await register({ name, email: target, password })
        : mode === 'email' || mode === 'sms' ? await confirmSignInCode(mode, target, code)
          : await login({ email: target, password })
      if (onSession) onSession(session)
      else window.location.reload()
    })
  }

  function choose(next: typeof mode) {
    if (mode === 'sms' || next === 'sms') setTarget('')
    setMode(next)
    setError('')
    setSent('')
    setCode('')
  }

  return <div className="chat-panel account-sign-in">
    <form onSubmit={submit} className="account-sign-in-form">
      <h3>{t('cloud.signIn')}</h3>
      <p>{t('cloud.signInHint')}</p>
      <div className="account-sign-in-actions">
        <button type="button" aria-pressed={mode === 'password'} onClick={() => choose('password')}>{t('cloud.passwordMode')}</button>
        {methods?.email_code && <button type="button" aria-pressed={mode === 'email'} onClick={() => choose('email')}>{t('cloud.emailCode')}</button>}
        {methods?.sms_code && <button type="button" aria-pressed={mode === 'sms'} onClick={() => choose('sms')}>{t('cloud.smsCode')}</button>}
        <button type="button" aria-pressed={mode === 'register'} onClick={() => choose('register')}>{t('cloud.register')}</button>
      </div>
      {methods?.passkey && supportsPasskeys() && <button type="button" disabled={busy} onClick={() => void run(async () => {
        const session = await usePasskey('login')
        if (session && onSession) onSession(session)
        else if (session) window.location.reload()
      })}>{t('cloud.passkey')}</button>}
      {error && <p className="studio-error" role="alert">{error}</p>}
      {mode === 'register' && <label>{t('cloud.name')}<input required value={name} maxLength={80} autoComplete="name" onChange={(event) => setName(event.target.value)} /></label>}
      <label>{t(mode === 'sms' ? 'cloud.phone' : 'cloud.email')}<input required type={mode === 'sms' ? 'tel' : 'email'}
        autoComplete={mode === 'sms' ? 'tel' : 'email'} value={target} onChange={(event) => setTarget(event.target.value)} /></label>
      {!codeMode && <label>{t('cloud.password')}<input required type="password" minLength={mode === 'register' ? 8 : 1}
        autoComplete={mode === 'register' ? 'new-password' : 'current-password'} value={password}
        onChange={(event) => setPassword(event.target.value)} /></label>}
      {codeMode && sent === target && !!target && <label>{t('cloud.code')}<input required inputMode="numeric" maxLength={6}
        pattern="[0-9]{6}" value={code} autoComplete="one-time-code" onChange={(event) => setCode(event.target.value)} /></label>}
      <button className="account-sign-in-primary" type="submit" disabled={busy}>
        {t(busy ? 'studio.running' : mode === 'register' ? 'cloud.register' : codeMode && sent !== target ? 'cloud.sendCode' : 'cloud.signIn')}
      </button>
      {codeMode && sent === target && !!target && <button type="button" disabled={busy} onClick={() => {
        void run(async () => { await sendSignInCode(mode, target); setCode('') })
      }}>{t('cloud.sendCode')}</button>}
      {!!methods?.oauth.length && <div className="account-sign-in-actions">
        {methods.oauth.map((provider) => <button type="button" disabled={busy} key={provider}
          onClick={() => void run(() => startOAuth(provider))}>{t(`cloud.oauth.${provider}`)}</button>)}
      </div>}
    </form>
  </div>
}
