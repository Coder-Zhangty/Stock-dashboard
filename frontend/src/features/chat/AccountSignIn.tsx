import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { ArrowUpRight, CircleAlert, CircleCheck, Eye, EyeOff, Hash, KeyRound, LockKeyhole, Mail, Monitor, Phone, UserRound } from 'lucide-react'
import { AccountCard, AccountHeading } from '../../components/auth/AccountCard'
import { HumanVerificationField, type HumanVerificationFieldHandle } from '../../components/auth/HumanVerificationField'
import { useI18n } from '../../i18n/I18nProvider'
import { nativeAccount, platformBridge } from '../../services/platformAccount'
import { ApiError, toErrorMessage } from '../../services/api'
import { AuthenticatorRequired, confirmSignInCode, fetchSession, finishAuthenticatorLogin, login, passwordAppearedInBreach, register, sendSignInCode, signInMethods, startOAuth,
  supportsPasskeys, usePasskey, type CodeChannel, type SignInMethods } from '../../services/auth'
import type { AuthSession } from '../../types/auth'

export default function AccountSignIn({ onSession, desktopApproval = false }: {
  onSession?: (session: AuthSession) => void
  desktopApproval?: boolean
}) {
  const { t, locale } = useI18n()
  const zh = locale.startsWith('zh')
  const [totpPending, setTotpPending] = useState(() => new URLSearchParams(location.search).has('totp'))
  const [totp, setTotp] = useState('')
  const heading = useId()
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
  const [captcha, setCaptcha] = useState('')
  const challenge = useRef<HumanVerificationFieldHandle>(null)
  const codeInput = useRef<HTMLInputElement>(null)
  const entry = useRef<HTMLDivElement>(null)
  const [error, setError] = useState(() => new URLSearchParams(location.search).get('auth_error') ?? '')
  const registering = mode === 'register'
  const codeMode = mode === 'email' || mode === 'sms'
  const siteKey = methods?.turnstile_site_key
  const secureRegister = registering && !!siteKey
  const usesCode = secureRegister || codeMode
  const codeSent = usesCode && !!sent && sent === target.trim()
  const requiresChallenge = !!siteKey && (secureRegister || codeMode && !codeSent)
  const challengeAction = secureRegister && codeSent ? 'register' : 'send-code'
  const minPasswordLength = secureRegister ? 15 : registering ? 8 : 1
  const desktop = window.electronAPI?.account
  const native = nativeAccount()
  const biometrics = platformBridge()?.biometrics
  const [deviceLocked, setDeviceLocked] = useState(false)
  const canUsePasskey = methods?.passkey && supportsPasskeys()

  useEffect(() => {
    let active = true
    void signInMethods().then((next) => { if (active) setMethods(next) })
      .catch(() => { if (active) setMethodsError(true) })
    return () => { active = false }
  }, [refreshMethods])

  useEffect(() => {
    if (codeSent && !busy) codeInput.current?.focus()
  }, [codeSent, busy])

  useEffect(() => {
    const failed = (event: Event) => setError((event as CustomEvent<string>).detail)
    window.addEventListener('trade:native-auth-error', failed)
    return () => window.removeEventListener('trade:native-auth-error', failed)
  }, [])

  useEffect(() => {
    let active = true
    void biometrics?.status().then((value) => { if (active) setDeviceLocked(value.locked) }).catch(() => {})
    return () => { active = false }
  }, [biometrics])

  useEffect(() => {
    entry.current?.querySelector('.account-heading')?.scrollIntoView?.({ block: 'nearest' })
  }, [mode])

  function complete(session: AuthSession) {
    if (onSession) onSession(session)
    else window.location.reload()
  }

  async function run(task: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await task()
    } catch (cause) {
      const message = toErrorMessage(cause)
      if (cause instanceof AuthenticatorRequired) { setTotpPending(true); setPassword(''); setCode('') }
      else if (message === 'Invalid email or password.') setError(t('account.invalidCredentials'))
      else if (message === 'Invalid or expired verification code.') setError(t('account.invalidCode'))
      else if (message === 'Email already registered.') setError(t('account.emailRegistered'))
      else if (cause instanceof ApiError && cause.status === 429) setError(t('account.tooManyRequests'))
      else setError(message)
    } finally {
      setBusy(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const address = target.trim()
    void run(async () => {
      try {
        if (usesCode && !codeSent) {
          await sendSignInCode(mode === 'sms' ? 'sms' : 'email', address, captcha, secureRegister ? 'register' : 'login')
          setCode('')
          setSent(address)
          return
        }
        if (secureRegister && await passwordAppearedInBreach(password)) throw new Error(t('account.breachedPassword'))
        const session = registering ? await register({ name, email: address, password, captcha_token: captcha, code })
          : codeMode ? await confirmSignInCode(mode, address, code) : await login({ email: address, password })
        complete(session)
      } finally {
        setCaptcha('')
        challenge.current?.reset()
      }
    })
  }

  function resetCode() {
    setSent('')
    setCode('')
    setCaptcha('')
    challenge.current?.reset()
  }

  function clearAuthenticatorUrl() {
    const url = new URL(location.href)
    if (!url.searchParams.has('totp')) return
    url.searchParams.delete('totp')
    history.replaceState(history.state, '', url)
  }

  function choose(next: typeof mode) {
    if (mode === 'sms' || next === 'sms') setTarget('')
    setMode(next)
    setError('')
    setPassword('')
    setShowPassword(false)
    resetCode()
  }

  const retryMethods = <button type="button" className="account-secondary" onClick={() => {
    setMethodsError(false)
    setRefreshMethods((value) => value + 1)
  }}>{t('account.retryMethods')}</button>
  const errorMessage = error && <p className="account-message" role="alert"><CircleAlert size={15} aria-hidden="true" />{error}</p>
  const browserSignIn = !!native || !!desktop && methods?.desktop_pkce
  const TargetIcon = mode === 'sms' ? Phone : Mail

  return <div className="account-entry" ref={entry}>
    <AccountCard label={heading} footer={t('account.devicePrivacy')}>
      <AccountHeading id={heading} page={desktopApproval} title={t(registering ? 'account.create' : 'cloud.signIn')}
        description={t(browserSignIn ? 'account.browserSignInHint' : desktopApproval ? 'account.signInToApprove'
          : registering ? 'account.registerHint' : 'cloud.signInHint')} />
      {totpPending ? <form className="account-form" onSubmit={(event) => {
        event.preventDefault()
        void run(async () => {
          const session = await finishAuthenticatorLogin(totp)
          clearAuthenticatorUrl()
          complete(session)
        })
      }}>
        <label className="account-label">{zh ? '验证器动态验证码' : 'Authenticator code'}
          <span className="account-field"><Hash size={16} aria-hidden="true" /><input autoFocus required readOnly={busy} inputMode="numeric"
            autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} value={totp} onChange={(event) => setTotp(event.target.value)} /></span>
        </label>
        {errorMessage}
        <button className="account-primary" disabled={busy}>{zh ? '验证并登录' : 'Verify and sign in'}</button>
        <button type="button" className="account-link" disabled={busy} onClick={() => {
          clearAuthenticatorUrl(); setTotpPending(false); setTotp(''); setError(''); resetCode()
        }}>{t('account.backToSignIn')}</button>
      </form> : desktop && !methods ? <div className="account-form">
        {methodsError ? retryMethods : <p className="account-note" role="status">{t('chat.loading')}</p>}
      </div> : browserSignIn ? <div className="account-form" aria-busy={busy}>
        <div className="account-device"><Monitor size={23} aria-hidden="true" /><div><strong>{platformBridge()?.platform === 'IOS' ? 'iOS'
          : platformBridge()?.platform === 'ANDROID' ? 'Android' : 'Windows'}</strong>
          <span className="account-note">{t('account.returnToApp')}</span></div></div>
        {errorMessage}
        {deviceLocked && <button type="button" className="account-secondary" disabled={busy} onClick={() => void run(async () => {
          await biometrics?.authenticate()
          window.dispatchEvent(new Event('trade-dashboard:session-change'))
          setDeviceLocked(false)
        })}>{zh ? '使用生物识别解锁' : 'Unlock with biometrics'}</button>}
        <button type="button" className="account-primary" disabled={busy} onClick={() => void run(async () => {
          if (native) { await native.start(); return }
          const result = await desktop?.('sign-in')
          if (!result?.ok) throw new Error(result?.error || t('account.browserSignInFailed'))
          const { user } = await fetchSession()
          if (!user) throw new Error(t('account.browserSignInFailed'))
          complete(user)
        })}>{t(busy ? 'account.waitingForBrowser' : 'account.browserSignIn')}<ArrowUpRight size={17} aria-hidden="true" /></button>
      </div> : <form onSubmit={submit} className="account-form" aria-busy={busy}>
        {!registering && (methods?.email_code || methods?.sms_code) && <div className="account-methods" role="group" aria-label={t('account.security')}>
          <button type="button" disabled={busy} aria-pressed={mode === 'password'} onClick={() => choose('password')}>{t('cloud.passwordMode')}</button>
          {methods.email_code && <button type="button" disabled={busy} aria-pressed={mode === 'email'} onClick={() => choose('email')}>{t('cloud.emailCode')}</button>}
          {methods.sms_code && <button type="button" disabled={busy} aria-pressed={mode === 'sms'} onClick={() => choose('sms')}>{t('cloud.smsCode')}</button>}
        </div>}
        {registering && <label className="account-label">{t('cloud.name')}
          <span className="account-field"><UserRound size={16} aria-hidden="true" />
            <input required readOnly={busy} value={name} maxLength={80} autoComplete="name" onChange={(event) => setName(event.target.value)} />
          </span>
        </label>}
        <label className="account-label">{t(mode === 'sms' ? 'cloud.phone' : 'cloud.email')}
          <span className="account-field"><TargetIcon size={16} aria-hidden="true" />
            <input required readOnly={busy} type={mode === 'sms' ? 'tel' : 'email'} autoComplete={mode === 'sms' ? 'tel' : registering ? 'email' : 'username'}
              autoCapitalize="none" spellCheck={false} value={target} onChange={(event) => {
                setTarget(event.target.value)
                if (sent && sent !== event.target.value.trim()) resetCode()
              }} />
          </span>
        </label>
        {!codeMode && <div className="account-label">
          <label htmlFor={`${heading}-password`}>{t('cloud.password')}</label>
          <span className="account-field"><LockKeyhole size={16} aria-hidden="true" />
            <input id={`${heading}-password`} required readOnly={busy} type={showPassword ? 'text' : 'password'} minLength={minPasswordLength}
              aria-describedby={registering ? `${heading}-password-hint` : undefined}
              autoComplete={registering ? 'new-password' : 'current-password'} value={password} onChange={(event) => setPassword(event.target.value)} />
            <button type="button" aria-label={t(showPassword ? 'account.hidePassword' : 'account.showPassword')}
              onClick={() => setShowPassword(!showPassword)}>{showPassword ? <EyeOff size={17} /> : <Eye size={17} />}</button>
          </span>
          {registering && <small id={`${heading}-password-hint`} className="account-note">{t('account.passwordMinimum').replace('{length}', String(minPasswordLength))}</small>}
        </div>}
        {codeSent && <>
          <p className="account-message" role="status"><CircleCheck size={15} aria-hidden="true" />{t('cloud.codeSent')}</p>
          <label className="account-label">{t('cloud.code')}
            <span className="account-field"><Hash size={16} aria-hidden="true" />
              <input ref={codeInput} required readOnly={busy} inputMode="numeric" maxLength={6} pattern="[0-9]{6}" value={code}
                autoComplete="one-time-code" onChange={(event) => setCode(event.target.value.replace(/\D/g, ''))} />
            </span>
          </label>
        </>}
        {requiresChallenge && <div className="account-challenge">
          <HumanVerificationField key={challengeAction} ref={challenge} config={{ provider: 'turnstile', siteKey, mockTokenHint: null }}
            value={captcha} onChange={setCaptcha} label={t('account.humanVerification')} action={challengeAction} />
        </div>}
        {errorMessage}
        {methodsError && retryMethods}
        <button className="account-primary" type="submit" disabled={busy || requiresChallenge && !captcha || registering && !methods}>
          {t(busy ? 'studio.running' : usesCode && !codeSent ? 'cloud.sendCode' : registering ? 'cloud.register' : 'cloud.signIn')}
        </button>
        {codeSent && <button type="button" className="account-link" disabled={busy} onClick={resetCode}>{t('account.resendCode')}</button>}
        {!registering && (canUsePasskey || !!methods?.oauth.length) && <div className="account-alternatives">
          {canUsePasskey && <button type="button" className="account-secondary" disabled={busy} onClick={() => void run(async () => {
            const session = await usePasskey('login')
            if (session) complete(session)
          })}><KeyRound size={16} aria-hidden="true" />{t('cloud.passkey')}</button>}
          {methods?.oauth.map((provider) => <button type="button" className="account-secondary" disabled={busy} key={provider}
            onClick={() => void run(() => startOAuth(provider))}>{t(`cloud.oauth.${provider}`)}</button>)}
        </div>}
        <button type="button" className="account-link" disabled={busy} onClick={() => choose(registering ? 'password' : 'register')}>
          {t(registering ? 'account.backToSignIn' : 'account.create')}
        </button>
      </form>}
    </AccountCard>
  </div>
}
