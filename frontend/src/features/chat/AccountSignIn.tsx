import { useEffect, useState, type FormEvent } from 'react'
import { Eye, EyeOff, KeyRound } from 'lucide-react'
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
  const [showPassword, setShowPassword] = useState(false)
  const [methodsError, setMethodsError] = useState(false)
  const [refreshMethods, setRefreshMethods] = useState(0)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState(() => new URLSearchParams(location.search).get('auth_error') ?? '')
  const codeMode = mode === 'email' || mode === 'sms'

  useEffect(() => {
    let active = true
    void signInMethods().then((next) => { if (active) setMethods(next) })
      .catch(() => { if (active) setMethodsError(true) })
    return () => { active = false }
  }, [refreshMethods])

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try { await task() } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      if ((mode === 'email' || mode === 'sms') && sent !== target) {
        await sendSignInCode(mode, target)
        setCode('')
        setSent(target)
        setNotice(t('cloud.codeSent'))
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
    setNotice('')
    setSent('')
    setCode('')
    setPassword('')
    setShowPassword(false)
  }

  return <div className="chat-panel account-sign-in">
    <form onSubmit={submit} className="account-sign-in-form">
      <h3>{t(mode === 'register' ? 'account.create' : 'cloud.signIn')}</h3>
      <p>{t('cloud.signInHint')}</p>
      {mode !== 'register' && (methods?.email_code || methods?.sms_code) && <div className="account-sign-in-actions" role="group" aria-label={t('account.security')}>
        <button type="button" disabled={busy} aria-pressed={mode === 'password'} onClick={() => choose('password')}>{t('cloud.passwordMode')}</button>
        {methods.email_code && <button type="button" disabled={busy} aria-pressed={mode === 'email'} onClick={() => choose('email')}>{t('cloud.emailCode')}</button>}
        {methods.sms_code && <button type="button" disabled={busy} aria-pressed={mode === 'sms'} onClick={() => choose('sms')}>{t('cloud.smsCode')}</button>}
      </div>}
      {error && <p className="studio-error" role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {mode === 'register' && <label>{t('cloud.name')}<input required value={name} maxLength={80} autoComplete="name" onChange={(event) => setName(event.target.value)} /></label>}
      <label>{t(mode === 'sms' ? 'cloud.phone' : 'cloud.email')}<input required type={mode === 'sms' ? 'tel' : 'email'}
        autoComplete={mode === 'sms' ? 'tel' : 'email'} value={target} onChange={(event) => setTarget(event.target.value)} /></label>
      {!codeMode && <div className="account-password"><label>{t('cloud.password')}<input required type={showPassword ? 'text' : 'password'} minLength={mode === 'register' ? 8 : 1}
        autoComplete={mode === 'register' ? 'new-password' : 'current-password'} value={password}
        onChange={(event) => setPassword(event.target.value)} /></label>
        <button type="button" aria-label={t(showPassword ? 'account.hidePassword' : 'account.showPassword')}
          onClick={() => setShowPassword(!showPassword)}>{showPassword ? <EyeOff size={16} /> : <Eye size={16} />}</button>
      </div>}
      {codeMode && sent === target && !!target && <label>{t('cloud.code')}<input required inputMode="numeric" maxLength={6}
        pattern="[0-9]{6}" value={code} autoComplete="one-time-code" onChange={(event) => setCode(event.target.value)} /></label>}
      <button className="account-sign-in-primary" type="submit" disabled={busy}>
        {t(busy ? 'studio.running' : mode === 'register' ? 'cloud.register' : codeMode && sent !== target ? 'cloud.sendCode' : 'cloud.signIn')}
      </button>
      {codeMode && sent === target && !!target && <button type="button" disabled={busy} onClick={() => {
        void run(async () => { await sendSignInCode(mode, target); setCode(''); setNotice(t('cloud.codeSent')) })
      }}>{t('cloud.sendCode')}</button>}
      {mode !== 'register' && (methods?.passkey && supportsPasskeys() || !!methods?.oauth.length) && <div className="account-sign-in-actions account-alternative">
        {methods?.passkey && supportsPasskeys() && <button type="button" disabled={busy} onClick={() => void run(async () => {
          const session = await usePasskey('login')
          if (session && onSession) onSession(session)
          else if (session) window.location.reload()
        })}><KeyRound size={15} />{t('cloud.passkey')}</button>}
        {methods.oauth.map((provider) => <button type="button" disabled={busy} key={provider}
          onClick={() => void run(() => startOAuth(provider))}>{t(`cloud.oauth.${provider}`)}</button>)}
      </div>}
      {mode !== 'register' && methodsError && <button type="button" onClick={() => {
        setMethodsError(false)
        setRefreshMethods((value) => value + 1)
      }}>{t('account.retryMethods')}</button>}
      <button type="button" className="account-switch-mode" disabled={busy}
        onClick={() => choose(mode === 'register' ? 'password' : 'register')}>{t(mode === 'register' ? 'account.backToSignIn' : 'account.create')}</button>
    </form>
  </div>
}
