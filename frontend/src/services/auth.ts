import type { AuthSession, WorkspaceTier } from '../types/auth'
import { refreshSession, requestJson, WORKSPACE_HEADERS } from './api'

interface SessionUserDto {
  id: string
  name: string
  email: string
  role: string
  tier: WorkspaceTier
}

interface AuthResponseDto {
  user: SessionUserDto
}

interface AuthStatusDto {
  authenticated: boolean
  user: SessionUserDto | null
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

export const readStoredToken = () => null

export const readStoredSession = (): AuthSession | null => null

export const login = async (input: { email: string; password: string }) => {
  const response = await requestJson<AuthResponseDto>('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: input.email, password: input.password }),
  })
  return toSession(response.user)
}

export const register = async (input: {
  name: string
  email: string
  password: string
}) => {
  const response = await requestJson<AuthResponseDto>('/api/auth/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name: input.name,
      email: input.email,
      password: input.password,
    }),
  })
  return toSession(response.user)
}

export const fetchSession = async () => {
  let response = await requestJson<AuthStatusDto>('/api/auth/session', { cache: 'no-store' })
  if (!response.authenticated && await refreshSession()) {
    response = await requestJson<AuthStatusDto>('/api/auth/session', { cache: 'no-store' })
  }
  return {
    authenticated: response.authenticated,
    user: response.user ? toSession(response.user) : null,
    security: { provider: 'none', siteKey: null, mockTokenHint: null },
  }
}

export const logout = async () => {
  await requestJson('/api/auth/logout', { method: 'POST', headers: WORKSPACE_HEADERS })
}

export type SignInProvider = 'github' | 'google' | 'wechat' | 'apple'
export type CodeChannel = 'email' | 'sms'
export type SignInMethods = { email_code: boolean; sms_code: boolean; oauth: SignInProvider[]; passkey?: boolean }

export const signInMethods = () => requestJson<SignInMethods>('/api/auth/methods')

export const sendSignInCode = (channel: CodeChannel, target: string) => requestJson('/api/auth/code/send', {
  method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ channel, target }),
})

export async function confirmSignInCode(channel: CodeChannel, target: string, code: string, link = false) {
  if (link) await refreshSession()
  const result = await requestJson<AuthResponseDto>('/api/auth/code/verify', {
    method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ channel, target, code, link }),
  })
  return toSession(result.user)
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
export const fetchDevices = () => requestJson<AuthDevice[]>('/api/auth/devices', { cache: 'no-store' })
export const revokeDevice = (id: string) => requestJson(`/api/auth/devices/${id}`, { method: 'DELETE', headers: WORKSPACE_HEADERS })
export const authorizeDevice = (user_code: string) => requestJson('/api/auth/device-authorize',
  { method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ user_code }) })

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
  return result ? toSession(result.user) : undefined
}
