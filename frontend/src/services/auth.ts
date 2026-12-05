import type { AuthSession, WorkspaceTier } from '../types/auth'
import { acceptAccessToken, fetchWithSession, getApiBaseUrl, refreshSession, requestJson, WORKSPACE_HEADERS } from './api'
import { nativeAccount } from './platformAccount'

interface SessionUserDto {
  id: string
  name: string
  email: string
  role: string
  tier: WorkspaceTier
}

interface AuthResponseDto {
  user: SessionUserDto | null
  access_token?: string
  totp_required?: boolean
}

interface AuthStatusDto {
  authenticated: boolean
  user: SessionUserDto | null
  can_refresh?: boolean
}

const toSession = (user: SessionUserDto): AuthSession => {
  const role = user.role === 'admin' ? 'admin' : 'user'
  return {
    userId: String(user.id),
    name: user.name,
    email: user.email,
    role,
    status: 'active',
    createdAt: '',
    accountType: role,
    passwordResetRequired: false,
    emailVerifiedAt: null,
    mfaEnabled: false,
    tier: user.tier,
  }
}

export class AuthenticatorRequired extends Error {}

function completeSignIn(response: AuthResponseDto) {
  if (response.totp_required) throw new AuthenticatorRequired()
  if (!response.user) throw new Error('The account could not be loaded.')
  acceptAccessToken(response.access_token)
  return toSession(response.user)
}

export const readStoredToken = () => null

export const readStoredSession = (): AuthSession | null => null

type RequestProof = { id: string; key: string; expires_in: number; server_time: number }
let proof: (RequestProof & { expiresAt: number; clockOffset: number }) | undefined
let proofFlight: Promise<RequestProof | null> | undefined
const encoder = new TextEncoder()
const hex = (bytes: ArrayBuffer | Uint8Array) => [...new Uint8Array(bytes)].map((value) => value.toString(16).padStart(2, '0')).join('')

async function protectedPost<T>(path: string, payload: object) {
  if (!proof || proof.expiresAt <= Date.now()) {
    proofFlight ??= requestJson<RequestProof | null>('/api/auth/request-proof', { method: 'POST', headers: WORKSPACE_HEADERS })
      .finally(() => { proofFlight = undefined })
    const next = await proofFlight
    const now = Date.now()
    proof = next ? { ...next, expiresAt: now + (next.expires_in - 30) * 1000, clockOffset: next.server_time * 1000 - now } : undefined
  }
  const body = JSON.stringify(payload)
  const headers = new Headers(WORKSPACE_HEADERS)
  if (proof) {
    const timestamp = String(Math.floor((Date.now() + proof.clockOffset) / 1000))
    const nonce = hex(crypto.getRandomValues(new Uint8Array(16)))
    const key = Uint8Array.from(proof.key.match(/../g) ?? [], (byte) => parseInt(byte, 16))
    const signingKey = await crypto.subtle.importKey('raw', key, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
    const digest = hex(await crypto.subtle.digest('SHA-256', encoder.encode(body)))
    const message = ['POST', path, timestamp, nonce, digest].join('\n')
    headers.set('X-Auth-Proof', proof.id)
    headers.set('X-Timestamp', timestamp)
    headers.set('X-Nonce', nonce)
    headers.set('X-Signature', hex(await crypto.subtle.sign('HMAC', signingKey, encoder.encode(message))))
  }
  return requestJson<T>(path, { method: 'POST', headers, body })
}

export const login = async (input: { email: string; password: string }) => {
  const response = await protectedPost<AuthResponseDto>('/api/auth/login', input)
  return completeSignIn(response)
}

export const register = async (input: {
  name: string
  email: string
  password: string
  captcha_token?: string
  code?: string
}) => {
  const response = await protectedPost<AuthResponseDto>('/api/auth/register', input)
  return completeSignIn(response)
}

export async function passwordAppearedInBreach(password: string) {
  const digest = hex(await crypto.subtle.digest('SHA-1', encoder.encode(password))).toUpperCase()
  const result = await fetchWithSession(getApiBaseUrl(), `/api/auth/password-range/${digest.slice(0, 5)}`, {
    method: 'POST', headers: WORKSPACE_HEADERS, cache: 'no-store',
  })
  // The final registration request independently enforces this check.
  return result.ok && (await result.text()).split(/\r?\n/).some((line) => {
    const [suffix, count] = line.split(':')
    return suffix === digest.slice(5) && Number(count) > 0
  })
}

export const fetchSession = async () => {
  const desktop = await window.electronAPI?.account?.('restore')
  if (desktop?.error) throw new Error(desktop.error)
  let response = await requestJson<AuthStatusDto>('/api/auth/session', { cache: 'no-store' })
  if (!response.authenticated && response.can_refresh !== false && await refreshSession()) {
    response = await requestJson<AuthStatusDto>('/api/auth/session', { cache: 'no-store' })
  }
  return {
    authenticated: response.authenticated,
    user: response.user ? toSession(response.user) : null,
    security: { provider: 'none', siteKey: null, mockTokenHint: null },
  }
}

export const logout = async () => {
  const native = nativeAccount()
  if (native) { await native.signOut(); return }
  const result = await window.electronAPI?.account?.('logout')
  if (result?.error) throw new Error(result.error)
  if (result?.ok) return
  await requestJson('/api/auth/logout', { method: 'POST', headers: WORKSPACE_HEADERS })
  acceptAccessToken()
}

export type SignInProvider = 'github' | 'google' | 'wechat' | 'apple'
export type CodeChannel = 'email' | 'sms'
export type SignInMethods = { email_code: boolean; sms_code: boolean; oauth: SignInProvider[]; passkey?: boolean;
  turnstile_site_key?: string; desktop_pkce?: boolean }

export const signInMethods = () => requestJson<SignInMethods>('/api/auth/methods')

export const sendSignInCode = (channel: CodeChannel, target: string, captcha_token = '', purpose = 'login') =>
  protectedPost('/api/auth/code/send', { channel, target, purpose, captcha_token })

export async function confirmSignInCode(channel: CodeChannel, target: string, code: string, link = false) {
  if (link) await refreshSession()
  const result = await requestJson<AuthResponseDto>('/api/auth/code/verify', {
    method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ channel, target, code, link }),
  })
  if (!link) return completeSignIn(result)
  if (!result.user) throw new Error('The account could not be loaded.')
  return toSession(result.user)
}

export const finishAuthenticatorLogin = async (code: string) =>
  completeSignIn(await authWrite<AuthResponseDto>('totp/login', 'POST', { code }))

function authWrite<T>(path: string, method: string, data: object) {
  return requestJson<T>(`/api/auth/${path}`, { method, headers: WORKSPACE_HEADERS, body: JSON.stringify(data) })
}

export type SecuritySettings = { has_password: boolean; password_changed_at: string | null; phone_hint: string | null;
  totp_enabled: boolean; passkey_count: number; usage: Record<'alerts' | 'analysis' | 'layouts', [number, number]> }
export const securitySettings = () => requestJson<SecuritySettings>('/api/auth/security-settings', { cache: 'no-store' })
export const changePassword = (current_password: string, new_password: string, totp: string) =>
  authWrite<void>('password', 'PUT', { current_password, new_password, totp })
export const configureAuthenticator = (code: string, enable: boolean) =>
  authWrite<void>(enable ? 'totp' : 'totp/disable', enable ? 'PUT' : 'POST', { code })
export async function setupAuthenticator(password?: string) {
  if (password) return authWrite<{ secret: string; uri: string }>('totp/setup', 'POST', { password })
  const result = await authWrite<{ challenge: string; options: PublicKeyCredentialRequestOptionsJSON }>('totp/options', 'POST', {})
  const credential = await navigator.credentials.get({ publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(result.options) })
  if (!(credential instanceof PublicKeyCredential)) throw new Error('Passkey verification was cancelled.')
  return authWrite<{ secret: string; uri: string }>('totp/setup', 'POST', { challenge: result.challenge, credential: credential.toJSON() })
}

export async function startOAuth(provider: SignInProvider, link = false) {
  if (link) await refreshSession()
  const result = await requestJson<{ url: string }>(`/api/auth/oauth/${provider}?link=${link}`, {
    method: 'POST', headers: WORKSPACE_HEADERS,
  })
  window.location.assign(result.url)
}

export type AuthDevice = { id: string; user_agent: string | null; created_at: string; expires_at: string; last_seen_at: string | null; current: boolean
  platform: 'WEB' | 'DESKTOP' | 'IOS' | 'ANDROID'; device_name: string | null; ip_address: string | null; ip_region: string | null }
export async function fetchDevices() {
  const devices = new Map<string, AuthDevice>()
  for (let offset = 0; ; offset += 50) {
    const page = await requestJson<AuthDevice[]>(`/api/auth/devices?offset=${offset}`, { cache: 'no-store' })
    for (const row of page) devices.set(row.id, row)
    if (page.length < 50) return [...devices.values()]
  }
}
export const revokeDevice = (id: string) => requestJson(`/api/auth/devices/${id}`, { method: 'DELETE', headers: WORKSPACE_HEADERS })
export const authorizeDevice = (user_code: string) => requestJson('/api/auth/device-authorize',
  { method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ user_code }) })

export const approveDesktop = (request_id: string) => requestJson<{ callback: string; universal_callback?: string }>('/api/auth/desktop/approve',
  { method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ request_id }) })

export function supportsPasskeys() {
  return typeof PublicKeyCredential !== 'undefined' && typeof PublicKeyCredential.parseCreationOptionsFromJSON === 'function' &&
    typeof PublicKeyCredential.parseRequestOptionsFromJSON === 'function'
}

export async function usePasskey(mode: 'register' | 'login') {
  const path = `/api/auth/passkeys/${mode}`
  const options = await requestJson<PublicKeyCredentialCreationOptionsJSON & PublicKeyCredentialRequestOptionsJSON>(
    `${path}/options`, { method: 'POST', headers: WORKSPACE_HEADERS })
  const credential = mode === 'register'
    ? await navigator.credentials.create({ publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options) })
    : await navigator.credentials.get({ publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options) })
  if (!(credential instanceof PublicKeyCredential)) throw new Error('Passkey request was cancelled.')
  const result = await requestJson<AuthResponseDto | undefined>(path, {
    method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ credential: credential.toJSON() }),
  })
  return result ? completeSignIn(result) : undefined
}
