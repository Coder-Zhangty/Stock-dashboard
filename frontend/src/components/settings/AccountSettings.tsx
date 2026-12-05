import { useEffect, useRef, useState } from 'react'
import { Cloud, Fingerprint, KeyRound, Laptop, Monitor, RefreshCw, ShieldCheck, Smartphone } from 'lucide-react'
import { useCloudWorkspace } from '../../contexts/CloudWorkspaceContext'
import { useI18n } from '../../i18n/I18nProvider'
import { toErrorMessage } from '../../services/api'
import {
  authorizeDevice, changePassword, configureAuthenticator, confirmSignInCode, fetchDevices, revokeDevice, securitySettings,
  sendSignInCode, setupAuthenticator, signInMethods, startOAuth, supportsPasskeys, usePasskey,
  type AuthDevice, type CodeChannel, type SecuritySettings, type SignInMethods,
} from '../../services/auth'
import type { AuthSession } from '../../types/auth'
import { HumanVerificationField, type HumanVerificationFieldHandle } from '../auth/HumanVerificationField'
import { platformBridge } from '../../services/platformAccount'

export default function AccountSettings({ session, logout }: { session: AuthSession; logout: () => Promise<void> }) {
  const { t, locale } = useI18n()
  const zh = locale.startsWith('zh')
  const cloud = useCloudWorkspace()
  const [overview, setOverview] = useState<SecuritySettings>()
  const [securityForm, setSecurityForm] = useState<'password' | 'totp'>()
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [totpCode, setTotpCode] = useState('')
  const [setup, setSetup] = useState<{ secret: string; uri: string }>()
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
  const biometrics = platformBridge()?.biometrics
  const [biometricEnabled, setBiometricEnabled] = useState<boolean>()
  const desktopSignIn = !!(window.electronAPI?.account && methods?.desktop_pkce)
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })

  useEffect(() => {
    let active = true
    void fetchDevices().then((rows) => { if (active) setDevices(rows) })
      .catch((cause) => { if (active) { setDevices([]); setError(toErrorMessage(cause)) } })
    void signInMethods().then((result) => { if (active) setMethods(result) })
      .catch((cause) => { if (active) setError(toErrorMessage(cause)) })
    void securitySettings().then((result) => { if (active) setOverview(result) })
      .catch((cause) => { if (active) setError(toErrorMessage(cause)) })
    return () => { active = false }
  }, [session.userId, revision])

  useEffect(() => {
    let active = true
    void biometrics?.status().then((value) => { if (active) setBiometricEnabled(value.enabled) }).catch(() => {})
    return () => { active = false }
  }, [biometrics])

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
    if (device.platform === 'IOS' || /\b(iPhone|iPad)\b/i.test(device.user_agent ?? '')) return zh ? 'iOS 移动端' : 'iOS mobile'
    if (device.platform === 'ANDROID' || /Android/i.test(device.user_agent ?? '')) return zh ? 'Android 移动端' : 'Android mobile'
    const browser = /Edg\//.test(device.user_agent ?? '') ? 'Edge' : device.user_agent?.match(/\b(Chrome|Firefox|Safari)\//)?.[1]
    return browser ? `${browser} · Web` : t('account.webDevice')
  }
  function showSecurityForm(next?: typeof securityForm) {
    setSecurityForm(next); setCurrentPassword(''); setNewPassword(''); setTotpCode(''); setSetup(undefined)
  }
  const securityUpdated = () => { refresh((value) => value + 1); showSecurityForm() }
  const pendingSync = cloud.sync.assetsDirty || !!cloud.delta?.store.outbox.length
  const syncIssue = cloud.sync.error || cloud.sync.assetError || cloud.delta?.error
  const contact = session.email.endsWith('.invalid') ? null : session.email.replace(/^(.).*(@.+)$/, '$1•••$2')
  const otpInput = (required = true) => <label>{zh ? '验证器验证码' : 'Authenticator code'}
    <input required={required} value={totpCode} onChange={(event) => setTotpCode(event.target.value)} inputMode="numeric"
      autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} /></label>

  return <div className="account-settings">
    <section className="settings-section account-profile">
      <div className="account-avatar" aria-hidden="true">{session.name.trim().slice(0, 1).toLocaleUpperCase(locale)}</div>
      <div><h3>{session.name}</h3>
        {(contact || overview?.phone_hint) && <p>{[contact, overview?.phone_hint].filter(Boolean).join(' · ')}</p>}
        <span className="settings-badge">{session.tier ?? 'FREE'}{zh && session.tier === 'PRO' ? ' 专业版' : ''}</span>
      </div>
      <button className="workspace-tool" type="button" disabled={busy} onClick={() => void run(logout)}>{t('cloud.signOut')}</button>
      <div className="settings-quotas">
        {([['alerts', '云端活跃警报', 'Active cloud alerts'], ['analysis', '今日 AI 深度分析', 'Daily deep analysis'],
          ['layouts', '已保存工作区布局', 'Saved workspaces']] as const).map(([id, cn, en]) => {
          const usage = overview?.usage[id]
          return <label key={id}><span>{zh ? cn : en}<strong>{usage ? usage.join(' / ') : '—'}</strong></span>
            <progress max={usage?.[1] ?? 1} value={usage?.[0] ?? 0} /></label>
        })}
      </div>
    </section>
    {error && <p className="settings-error" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}

    <div className="settings-grid">
      {biometrics && <section className="settings-section">
        <h3><Fingerprint size={17} />{zh ? '生物识别快捷解锁' : 'Biometric unlock'}</h3>
        <p>{zh ? '重新启动应用时，使用本机指纹或面容恢复已登录会话。' : 'Use the device fingerprint or face scan to restore your session after restart.'}</p>
        <button type="button" className="workspace-tool" disabled={busy || biometricEnabled === undefined}
          onClick={() => void run(async () => {
            const next = !biometricEnabled
            await biometrics.authenticate(next)
            setBiometricEnabled(next)
          })}>{biometricEnabled ? (zh ? '关闭' : 'Turn off') : (zh ? '开启' : 'Turn on')}</button>
      </section>}
      <section className="settings-section">
        <h3><KeyRound size={17} />{zh ? '登录密码' : 'Sign-in password'}</h3>
        <p>{overview?.password_changed_at ? `${zh ? '上次修改' : 'Last changed'} · ${date.format(new Date(overview.password_changed_at))}`
          : overview?.has_password === false ? (zh ? '当前账号使用无密码登录' : 'This account uses passwordless sign-in')
          : (zh ? '暂无密码修改记录' : 'No password change on record')}</p>
        <button className="workspace-tool" disabled={busy || !overview?.has_password} type="button"
          onClick={() => showSecurityForm('password')}>{zh ? '修改密码' : 'Change password'}</button>
      </section>
      <section className="settings-section">
        <h3><ShieldCheck size={17} />{zh ? '双重身份验证（TOTP）' : 'Two-factor verification (TOTP)'}</h3>
        <p className={overview?.totp_enabled ? 'settings-success' : 'settings-warning'}>{overview ? overview.totp_enabled
          ? (zh ? '已开启' : 'Enabled') : (zh ? '未开启 · 建议绑定验证器' : 'Off · Add an authenticator') : '—'}</p>
        <button className="workspace-tool" disabled={busy || !overview} type="button"
          onClick={() => showSecurityForm('totp')}>{zh ? '配置验证器' : 'Configure authenticator'}</button>
      </section>
      <section className="settings-section">
        <h3><Fingerprint size={17} />Passkey / Windows Hello</h3>
        <p>{overview ? `${overview.passkey_count} ${zh ? '个已绑定通行密钥' : 'registered passkeys'}` : '—'}</p>
        {desktopSignIn ? <button className="workspace-tool" type="button"
          onClick={() => window.electronAPI?.openExternal(`${location.origin}/?account=1`)}>{zh ? '在系统浏览器绑定 Windows Hello' : 'Enroll Windows Hello in the system browser'}</button>
          : <button className="workspace-tool" type="button" disabled={busy || !methods?.passkey || !supportsPasskeys()}
            onClick={() => void run(async () => {
              await usePasskey('register'); setNotice(t('cloud.identityLinked')); refresh((value) => value + 1)
            })}>{t('cloud.addPasskey')}</button>}
      </section>
      <section className="settings-section">
        <h3><Cloud size={17} />{zh ? '云端增量同步' : 'Cloud delta sync'}</h3>
        <p className={cloud.sync.connected && !pendingSync && !syncIssue ? 'settings-success' : undefined}>
          {syncIssue ? (zh ? '同步有待处理的问题' : 'Sync needs attention') : pendingSync
            ? (zh ? '等待同步本地变更' : 'Local changes pending') : cloud.sync.connected
              ? (zh ? '多端实时同步已连接' : 'Live sync connected') : (zh ? '等待连接' : 'Awaiting connection')}
          {cloud.state?.sync_region && ` · ${cloud.state.sync_region}`}
          {cloud.sync.connected && cloud.sync.latency !== undefined && ` · ${cloud.sync.latency} ms HTTP`}
        </p>
        <button className="workspace-tool" disabled={busy} type="button" onClick={() => void run(async () => {
          await cloud.syncNow(); refresh((value) => value + 1)
          setNotice(zh ? '已请求云端同步并刷新账户状态。' : 'Cloud sync requested and account state refreshed.')
        })}>{zh ? '立即强制同步' : 'Sync now'}</button>
      </section>
    </div>
    {securityForm && overview && <section className="settings-section">
      <h3>{securityForm === 'password' ? (zh ? '修改密码' : 'Change password') : (zh ? '配置验证器' : 'Configure authenticator')}</h3>
      <form className="account-inline-form" onSubmit={(event) => {
        event.preventDefault()
        void run(async () => {
          if (securityForm === 'password') {
            await changePassword(currentPassword, newPassword, totpCode); securityUpdated()
            setNotice(zh ? '密码已更新，其他设备已下线。' : 'Password updated and other devices signed out.')
          } else if (overview.totp_enabled || setup) {
            await configureAuthenticator(totpCode, !overview.totp_enabled); securityUpdated()
            setNotice(zh ? '验证器设置已更新，其他设备已下线。' : 'Authenticator updated and other devices signed out.')
          } else {
            setSetup(await setupAuthenticator(currentPassword || undefined)); setCurrentPassword('')
          }
        })
      }}>
        {(securityForm === 'password' || !setup && !overview.totp_enabled && overview.has_password) &&
          <label>{zh ? '当前密码' : 'Current password'}<input required type="password" autoComplete="current-password"
            maxLength={256} value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} /></label>}
        {securityForm === 'password' && <label>{zh ? '新密码' : 'New password'}
          <input required type="password" minLength={methods?.turnstile_site_key ? 15 : 8} maxLength={256}
            autoComplete="new-password" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} /></label>}
        {securityForm === 'totp' && setup && <div className="settings-secret">
          <p>{zh ? '在验证器中手动添加基于时间的密钥，再输入 6 位验证码。' : 'Add this time-based key in your authenticator, then enter its 6-digit code.'}</p>
          <code>{setup.secret}</code>{' · '}<a href={setup.uri}>{zh ? '打开验证器' : 'Open authenticator'}</a>
        </div>}
        {(overview.totp_enabled || !!setup) && otpInput()}
        <button className="settings-primary" disabled={busy || (securityForm === 'totp' && !overview.totp_enabled && !setup &&
          !overview.has_password && (!overview.passkey_count || !supportsPasskeys()))}>
          {securityForm === 'password' ? (zh ? '保存密码' : 'Save password') : overview.totp_enabled
            ? (zh ? '关闭双重验证' : 'Disable two-factor verification') : setup
              ? (zh ? '验证并开启' : 'Verify and enable') : (zh ? '验证身份并生成密钥' : 'Verify identity and generate key')}
        </button>
        <button className="workspace-tool" type="button" disabled={busy} onClick={() => showSecurityForm()}>{t('workspace.close')}</button>
      </form>
    </section>}

    <details className="settings-section">
      <summary>{zh ? '其他登录方式与设备授权' : 'Other sign-in methods and device approval'}</summary>
      <h3><ShieldCheck size={17} />{t('account.security')}</h3>
      <p>{t('account.securityHint')}</p>
      <div className="studio-actions account-action-row">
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
            refresh((value) => value + 1)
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
    </details>

    <section className="settings-section">
      <header className="account-devices-heading"><h3><Laptop size={17} />{t('cloud.devices')}</h3>
        <button className="workspace-tool" type="button" disabled={busy} onClick={() => {
          setError('')
          setDevices(undefined)
          refresh((value) => value + 1)
        }} aria-label={t('account.refreshDevices')} title={t('account.refreshDevices')}><RefreshCw size={15} /></button>
      </header>
      {!devices ? <p role="status">{t('chat.loading')}</p> : !devices.length ? <p>{t('account.noDevices')}</p> : <>
        <div className="settings-table-wrap"><table className="settings-table"><thead><tr>
          <th>{zh ? '设备' : 'Device'}</th><th>{zh ? 'IP 归属地' : 'IP location'}</th>
          <th>{zh ? '最近活跃' : 'Last active'}</th><th>{zh ? '操作' : 'Action'}</th>
        </tr></thead><tbody>{devices.map((device) => {
          const Icon = device.platform === 'DESKTOP' || /Electron\//.test(device.user_agent ?? '') ? Monitor
            : ['IOS', 'ANDROID'].includes(device.platform) || /Mobile/i.test(device.user_agent ?? '') ? Smartphone : Laptop
          return <tr key={device.id}>
          <td><span className="settings-device"><Icon size={17} /><strong>{deviceTitle(device)}</strong></span>
            {device.current && <small className="account-current-device">{t('cloud.currentDevice')}</small>}
          </td>
          <td>{device.ip_region ?? (zh ? '未识别' : 'Unknown')}<small>{device.ip_address}</small></td>
          <td>{date.format(new Date(device.last_seen_at ?? device.created_at))}</td>
          <td>{!device.current && (revoke === device.id ? <>
            <button className="workspace-tool" type="button" disabled={busy} onClick={() => void run(async () => {
              await revokeDevice(device.id)
              setDevices((rows) => rows?.filter((row) => row.id !== device.id))
              setRevoke(undefined)
              setNotice(t('account.deviceRevoked'))
            })}>{t('account.confirmRevoke')}</button>
            <button className="workspace-tool" type="button" disabled={busy} onClick={() => setRevoke(undefined)}>{t('workspace.close')}</button>
          </> : <button className="workspace-tool" type="button" disabled={busy} onClick={() => setRevoke(device.id)}>{zh ? '强制下线' : 'Force sign-out'}</button>)}</td>
        </tr>})}</tbody></table></div>
      </>}
    </section>
  </div>
}
