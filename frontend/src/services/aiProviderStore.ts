import { useCallback, useEffect, useRef, useState } from 'react'
import { useCloudWorkspace } from '../contexts/CloudWorkspaceContext'
import { ApiError, requestJson, SESSION_CHANGE, WORKSPACE_HEADERS } from './api'
import { readAIStyle } from '../components/settings/terminalPreferences'
import { AI_REMOTE_CHANGE } from '../types/cloudWorkspace'
import { mobileLLM, mobileVault } from './mobileLLM'
import { platformBridge } from './platformAccount'
import { cache, cached } from './workspaceSync'

export type LLMProtocol = 'openai_compatible' | 'anthropic_messages' | 'gemini_native' | 'openai_responses'
export type Capability = 'tools' | 'reasoning' | 'vision'
export type Role = 'chart_agent' | 'multi_agent_debate' | 'autopilot_daemon' | 'company_research'
export type RouteMode = 'AUTO' | 'SERVER_PROXY' | 'CLIENT_DIRECT'
export type ModelItem = { id: string; displayName?: string; capabilities: Capability[] }
export type Health = { ok: boolean; latencyMs?: number; supportsToolCalling?: boolean; status?: number;
  errorMessage?: string; checkedAt?: number; model?: string; research?: {
    method: string; model: string; protocol: string; checks: { structured: boolean | null; correction: boolean | null }
    durationMs: number; checkedAt: number; expiresAt: number; profileRevision: number; issue?: string | null
  } }
export type SecretValues = { apiKeys: string[]; customHeaders: Record<string, string> }
export type ProfileDraft = { profileName: string; color: string; protocol: LLMProtocol; baseUrl: string;
  timeoutSeconds: number; routeMode: RouteMode; models: ModelItem[] }
export type LLMProviderProfile = ProfileDraft & { profileId: string; revision: number; apiKeyMask: string; keyCount: number;
  isLocalOnly: boolean; isActivePrimary: boolean; isFallbackSecondary: boolean; healthStatus?: Health }
export type Choice = { profileId: string; model: string }
export type AIPreferences = {
  routingMode: 'SINGLE' | 'ROLE_BASED'; primary: Choice | null; fallback: Choice | null; roles: Partial<Record<Role, Choice>>
  debateDepth: 'SINGLE' | 'STANDARD_3' | 'DEEP_4'; reportStructure: 'CONCISE' | 'STANDARD' | 'INSTITUTIONAL'
  autoApplyDrawings: boolean; injectPersonalPlaybook: boolean; revision: number
  analysisConfigured: boolean
}
type State = { cloudAvailable: boolean; profiles: LLMProviderProfile[]; preferences: AIPreferences }
export type PrivateProfile = LLMProviderProfile & SecretValues
type Vault = { profiles: PrivateProfile[]; preferences: AIPreferences }

const API = '/api/v1/ai/providers'
const CHANGE = 'trade-ai-profiles-changed'
const defaults: AIPreferences = { routingMode: 'SINGLE', primary: null, fallback: null, roles: {}, debateDepth: 'SINGLE',
  reportStructure: 'STANDARD', autoApplyDrawings: true, injectPersonalPlaybook: true, analysisConfigured: false, revision: 0 }
const emptyVault = (): Vault => ({ profiles: [], preferences: { ...defaults } })
const emptyCloud: State = { cloudAvailable: false, profiles: [], preferences: defaults }
const sessionCredentials = new Map<string, SecretValues>()
const localMode = (owner: string) => localStorage.getItem(`trade:ai-vault-mode:${owner}`) === 'local'
const eventChannel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('trade:ai-settings')

export function routedChoice(preferences: AIPreferences, role?: Role) {
  return preferences.routingMode === 'ROLE_BASED' && role ? preferences.roles[role] ?? preferences.primary : preferences.primary
}

export function isDeviceDirect(profile: Pick<ProfileDraft, 'routeMode' | 'baseUrl'>) {
  if (profile.routeMode !== 'AUTO') return profile.routeMode === 'CLIENT_DIRECT'
  try {
    const hostname = new URL(profile.baseUrl.trim().replace(/#$/, '')).hostname
    return ['localhost', '127.0.0.1', '[::1]'].includes(hostname)
  } catch { return false }
}

function changed(owner: string) {
  invalidate(owner)
  window.dispatchEvent(new CustomEvent(CHANGE, { detail: owner }))
  eventChannel?.postMessage(owner)
}

export function providerRequest<T>(path = '', method = 'GET', value?: object, owner?: string) {
  return requestJson<T>(`${API}${path}`, { method, headers: { ...WORKSPACE_HEADERS, ...(owner ? { 'X-Workspace-User': owner } : {}) }, cache: 'no-store',
    body: value === undefined ? undefined : JSON.stringify(value) })
}

async function db() {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('trade-ai-vault', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('vault')
    request.onerror = () => reject(request.error)
    request.onsuccess = () => resolve(request.result)
  })
}

async function stored<T>(id: string, value?: T) {
  const connection = await db()
  try {
    return await new Promise<T | undefined>((resolve, reject) => {
      const transaction = connection.transaction('vault', value === undefined ? 'readonly' : 'readwrite')
      const store = transaction.objectStore('vault')
      const request = value === undefined ? store.get(id) : store.put(value, id)
      transaction.oncomplete = () => resolve(value === undefined ? request.result as T : value)
      transaction.onerror = () => reject(transaction.error)
      transaction.onabort = () => reject(transaction.error)
    })
  } finally {
    connection.close()
  }
}

export async function readVault(owner: string): Promise<Vault> {
  const platform = platformBridge()
  const mobile = mobileLLM()
  if (platform) {
    const key = `llm-${owner}`
    const content = await platform.secureStorage.get(key)
    if (content) return JSON.parse(content) as Vault
    if (mobile) {
      const legacy = await mobileVault(mobile, owner)
      if (legacy) return JSON.parse(legacy) as Vault
    }
    return emptyVault()
  }
  if (mobile) {
    const content = await mobileVault(mobile, owner)
    return content ? JSON.parse(content) as Vault : emptyVault()
  }
  if (window.electronAPI?.llmVault) {
    const content = await window.electronAPI.llmVault(owner)
    return content ? JSON.parse(content) as Vault : emptyVault()
  }
  const entry = await stored<{ key: CryptoKey; nonce: Uint8Array<ArrayBuffer>; bytes: ArrayBuffer }>(owner)
  if (!entry) return emptyVault()
  const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: entry.nonce, additionalData: new TextEncoder().encode(owner) }, entry.key, entry.bytes)
  return JSON.parse(new TextDecoder().decode(plain)) as Vault
}

async function saveVault(owner: string, vault: Vault) {
  const content = JSON.stringify(vault)
  const platform = platformBridge()
  if (platform) {
    await platform.secureStorage.set(`llm-${owner}`, content)
    changed(owner)
    return
  }
  const mobile = mobileLLM()
  if (mobile) {
    await mobileVault(mobile, owner, content)
  } else if (window.electronAPI?.llmVault) {
    await window.electronAPI.llmVault(owner, content)
  } else {
    const old = await stored<{ key: CryptoKey }>(owner)
    const key = old?.key ?? await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
    const nonce = crypto.getRandomValues(new Uint8Array(12))
    const bytes = await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce, additionalData: new TextEncoder().encode(owner) },
      key, new TextEncoder().encode(content))
    await stored(owner, { key, nonce, bytes })
  }
  changed(owner)
}

const localWrites = new Map<string, Promise<unknown>>()
function writeLocal<T>(owner: string, write: () => Promise<T>): Promise<T> {
  if (navigator.locks) return navigator.locks.request(`trade-ai-vault:${owner}`, write)
  const previous = localWrites.get(owner)
  const next = previous ? previous.catch(() => undefined).then(write) : write()
  localWrites.set(owner, next)
  return next.finally(() => { if (localWrites.get(owner) === next) localWrites.delete(owner) })
}

function cleanRoutes(prefs: AIPreferences, profiles: PrivateProfile[]): AIPreferences {
  const valid = (choice: Choice | null) => !!choice && profiles.some((row) => row.profileId === choice.profileId &&
    row.models.some((model) => model.id === choice.model))
  return { ...prefs, primary: valid(prefs.primary) ? prefs.primary : null, fallback: valid(prefs.fallback) ? prefs.fallback : null,
    roles: Object.fromEntries(Object.entries(prefs.roles).filter(([, item]) => valid(item))) }
}

function publicProfile(profile: PrivateProfile, prefs: AIPreferences) {
  const { apiKeys, customHeaders: _headers, ...metadata } = profile
  return { ...metadata, keyCount: apiKeys.length, apiKeyMask: apiKeys.length ? `••••••••${apiKeys[0].length >= 8 ? apiKeys[0].slice(-4) : ''}` : '',
    isActivePrimary: prefs.primary?.profileId === profile.profileId, isFallbackSecondary: prefs.fallback?.profileId === profile.profileId }
}

let cloudCache: { owner: string; expires: number; state: State } | undefined
const invalidate = (owner: string) => {
  if (owner === cloudCache?.owner) cloudCache = undefined
}

if (typeof window !== 'undefined') {
  window.addEventListener(AI_REMOTE_CHANGE, (event) => invalidate((event as CustomEvent<string>).detail))
  window.addEventListener(SESSION_CHANGE, () => { cloudCache = undefined; sessionCredentials.clear() })
  eventChannel?.addEventListener('message', (event: MessageEvent<string>) => invalidate(event.data))
}

export function cachedCredentials(owner: string, profile: LLMProviderProfile) {
  return sessionCredentials.get(`${owner}:${profile.profileId}:${profile.revision}`)
}

function remember(owner: string, profile: LLMProviderProfile, values: SecretValues) {
  for (const key of sessionCredentials.keys()) {
    if (key.startsWith(`${owner}:${profile.profileId}:`)) sessionCredentials.delete(key)
  }
  sessionCredentials.set(`${owner}:${profile.profileId}:${profile.revision}`, values)
}

function legacyPreferences(owner: string, pref: AIPreferences): AIPreferences {
  const style = readAIStyle(owner)
  return { ...pref, debateDepth: (['SINGLE', 'STANDARD_3', 'DEEP_4'] as const)[style.debate_depth] ?? 'SINGLE',
    reportStructure: { brief: 'CONCISE', standard: 'STANDARD', structured: 'INSTITUTIONAL' }[style.report_style] as AIPreferences['reportStructure'],
    autoApplyDrawings: style.auto_draw }
}

export function useAIProviderStore(owner: string) {
  const { sync } = useCloudWorkspace()
  const [local, setLocal] = useState(() => localMode(owner))
  const [state, setState] = useState<State>()
  const [error, setError] = useState<unknown>()
  const reloadVersion = useRef(0)
  const reload = useCallback(async () => {
    const version = ++reloadVersion.current
    if (!owner) return
    const useLocal = localMode(owner)
    setLocal(useLocal)
    try {
      let next = useLocal ? await readVault(owner).then(({ profiles, preferences }) =>
        ({ cloudAvailable: false, profiles: profiles.map((profile) => publicProfile(profile, preferences)), preferences }))
        : await providerRequest<State>('', 'GET', undefined, owner).then((metadata) => {
          void cache(`ai-profiles:${owner}`, metadata).catch(() => {})
          return metadata
        }).catch(async (failure: unknown) => {
          if (failure instanceof ApiError && failure.status < 500) throw failure
          const saved = await cached<State>(`ai-profiles:${owner}`)
          if (!saved) throw failure
          return { ...saved, cloudAvailable: false }
        })
      if (!next.preferences.analysisConfigured) next = { ...next, preferences: legacyPreferences(owner, next.preferences) }
      if (version !== reloadVersion.current || useLocal !== localMode(owner)) return
      setState(next)
      if (!useLocal) cloudCache = { owner, expires: Date.now() + 3_000, state: next }
      setError(undefined)
    } catch (cause) { if (version === reloadVersion.current) setError(cause) }
  }, [owner])

  useEffect(() => {
    void reload()
    const ownChange = (id: string) => { if (id === owner) { invalidate(owner); void reload() } }
    const localListener = (event: Event) => ownChange((event as CustomEvent<string>).detail)
    const crossTab = (event: MessageEvent<string>) => ownChange(event.data)
    const reconnect = (event: Event) => {
      if ((event as CustomEvent<string>).detail === owner) void reload()
    }
    window.addEventListener(CHANGE, localListener)
    window.addEventListener(AI_REMOTE_CHANGE, reconnect)
    eventChannel?.addEventListener('message', crossTab)
    return () => {
      reloadVersion.current++
      window.removeEventListener(CHANGE, localListener)
      window.removeEventListener(AI_REMOTE_CHANGE, reconnect)
      eventChannel?.removeEventListener('message', crossTab)
    }
  }, [owner, reload])

  async function storeMode(next: boolean) {
    localStorage.setItem(`trade:ai-vault-mode:${owner}`, next ? 'local' : 'cloud')
    setState(undefined)
    changed(owner)
    await reload()
  }

  async function save(draft: ProfileDraft, secrets?: Partial<SecretValues>, original?: LLMProviderProfile) {
    if (local !== localMode(owner) || original && original.isLocalOnly !== local) throw new Error('The storage mode changed. Reopen the editor.')
    if (!local) {
      const previous = original ? cachedCredentials(owner, original) : undefined
      const profile = await providerRequest<LLMProviderProfile>(original ? `/${original.profileId}` : '', original ? 'PUT' : 'POST',
        { ...draft, ...secrets, revision: original?.revision }, owner)
      if (isDeviceDirect(profile) && (!original || previous ||
        secrets?.apiKeys !== undefined && secrets.customHeaders !== undefined)) {
        remember(owner, profile, { apiKeys: secrets?.apiKeys ?? previous?.apiKeys ?? [],
          customHeaders: secrets?.customHeaders ?? previous?.customHeaders ?? {} })
      }
      changed(owner)
      return profile
    }
    return writeLocal(owner, async () => {
      const vault = await readVault(owner)
      const old = vault.profiles.find((profile) => profile.profileId === original?.profileId)
      if (original && (!old || old.revision !== original.revision)) throw new Error('Local profile changed')
      if (!old && vault.profiles.length >= 40) throw new Error('Profile limit reached (40)')
      if (old && old.baseUrl !== draft.baseUrl &&
        ((old.apiKeys.length && secrets?.apiKeys === undefined) ||
         (Object.keys(old.customHeaders).length && secrets?.customHeaders === undefined))) {
        throw new Error('Confirm or replace saved secrets before changing the destination URL')
      }
      const profile: PrivateProfile = { ...draft, routeMode: 'CLIENT_DIRECT', profileId: original?.profileId ?? crypto.randomUUID(),
        revision: (old?.revision ?? 0) + 1, apiKeyMask: '', keyCount: 0, isActivePrimary: false, isFallbackSecondary: false,
        isLocalOnly: true, apiKeys: secrets?.apiKeys ?? old?.apiKeys ?? [], customHeaders: secrets?.customHeaders ?? old?.customHeaders ?? {} }
      const profiles = [profile, ...vault.profiles.filter((item) => item.profileId !== profile.profileId)]
      await saveVault(owner, { profiles, preferences: cleanRoutes(vault.preferences, profiles) })
      return publicProfile(profile, vault.preferences)
    })
  }

  async function remove(profile: LLMProviderProfile) {
    if (!local) {
      await providerRequest(`/${profile.profileId}?revision=${profile.revision}`, 'DELETE', undefined, owner); changed(owner); return
    }
    await writeLocal(owner, async () => {
      const vault = await readVault(owner)
      if (!vault.profiles.some((item) => item.profileId === profile.profileId && item.revision === profile.revision)) {
        throw new Error('Local profile changed')
      }
      const profiles = vault.profiles.filter((item) => item.profileId !== profile.profileId)
      await saveVault(owner, { profiles, preferences: cleanRoutes(vault.preferences, profiles) })
    })
  }

  async function preferences(value: AIPreferences) {
    if (!local) { await providerRequest('/preferences', 'PUT', value, owner); changed(owner); return }
    await writeLocal(owner, async () => {
      const vault = await readVault(owner)
      if (value.revision !== vault.preferences.revision) throw new Error('Local preferences changed')
      await saveVault(owner, { ...vault, preferences: cleanRoutes({ ...value, revision: value.revision + 1 }, vault.profiles) })
    })
  }

  async function reveal(profile: LLMProviderProfile, password: string, totp: string, usePasskey = false) {
    if (!local) {
      const path = `/${profile.profileId}/reveal`
      let proof: object = { password, totp }
      if (usePasskey) {
        const { challenge, options } = await providerRequest<{ challenge: string; options: PublicKeyCredentialRequestOptionsJSON }>(
          `${path}/options`, 'POST', {}, owner)
        const credential = await navigator.credentials.get({ publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options) })
        if (!(credential instanceof PublicKeyCredential)) throw new Error('Passkey verification was cancelled.')
        proof = { challenge, credential: credential.toJSON() }
      }
      const values = await providerRequest<SecretValues>(path, 'POST', proof, owner)
      if (isDeviceDirect(profile)) remember(owner, profile, values)
      return values
    }
    const vault = await readVault(owner)
    const entry = vault.profiles.find((item) => item.profileId === profile.profileId)
    if (!entry) throw new Error('Profile not found')
    return { apiKeys: entry.apiKeys, customHeaders: entry.customHeaders }
  }

  async function duplicate(profile: LLMProviderProfile) {
    if (!local) { await providerRequest(`/${profile.profileId}/copy`, 'POST', undefined, owner); changed(owner); return }
    const { profileName, color, protocol, baseUrl, timeoutSeconds, routeMode, models } = profile
    await save({ profileName: `${profileName.slice(0, 56)} (copy)`, color, protocol, baseUrl, timeoutSeconds, routeMode, models },
      await reveal(profile, '', ''))
  }

  async function setHealth(profile: LLMProviderProfile, health: Health) {
    if (!local) {
      const { ok, status, latencyMs, supportsToolCalling, model } = health
      await providerRequest(`/${profile.profileId}/device-health`, 'PUT',
        { ok, status, latencyMs, supportsToolCalling, model, revision: profile.revision }, owner)
      changed(owner)
      return
    }
    await writeLocal(owner, async () => {
      const vault = await readVault(owner)
      await saveVault(owner, { ...vault, profiles: vault.profiles.map((item) =>
        item.profileId === profile.profileId && item.revision === profile.revision ? { ...item, healthStatus: health } : item) })
    })
  }

  return { local, sync, state: state ?? emptyCloud, loading: !state && !error, error, reload, storeMode, save, remove, preferences, reveal,
    duplicate, setHealth, credentials: (profile: LLMProviderProfile) => cachedCredentials(owner, profile),
    request: <T,>(path: string, method: string, value: object) => providerRequest<T>(path, method, value, owner) }
}

export async function deviceRoute(owner: string, role?: Role, signal?: AbortSignal, backupOnly = false) {
  signal?.throwIfAborted()
  const local = localMode(owner)
  const vault = local ? await readVault(owner) : null
  const cloud = vault ? null : cloudCache?.owner === owner && cloudCache.expires > Date.now()
    ? cloudCache.state : await providerRequest<State>('', 'GET', undefined, owner).then((state) => {
      cloudCache = { owner, expires: Date.now() + 3_000, state }
      return state
    }).catch((error: unknown) => {
      if (error instanceof ApiError && [404, 503].includes(error.status)) return emptyCloud
      throw error
    })
  const state = vault ?? cloud ?? emptyCloud
  const pref = state.preferences.analysisConfigured ? state.preferences : legacyPreferences(owner, state.preferences)
  const primary = routedChoice(pref, role)
  const choice = backupOnly ? (pref.fallback?.profileId !== primary?.profileId ? pref.fallback : null) : primary
  const profile = state.profiles.find((item) => item.profileId === choice?.profileId)
  if (!profile || !choice || (!local && !isDeviceDirect(profile))) {
    if (local && !choice) throw new Error('Select a primary model in the device vault.')
    return { profile: null, prefs: pref, local }
  }
  const secret = vault?.profiles.find((item) => item.profileId === profile.profileId) ??
    cachedCredentials(owner, profile)
  if (!secret) throw new Error('Unlock the device-direct profile in AI settings before using it.')
  const secondary = !backupOnly && state.profiles.find((item) => item.profileId === pref.fallback?.profileId && item.profileId !== profile.profileId)
  const fallbackSecret = secondary && isDeviceDirect(secondary) && (vault?.profiles.find((item) => item.profileId === secondary.profileId) ??
    cachedCredentials(owner, secondary))
  return { profile: { ...profile, apiKeys: secret.apiKeys, customHeaders: secret.customHeaders, model: choice.model },
    fallback: secondary && fallbackSecret && pref.fallback ? { ...secondary, apiKeys: fallbackSecret.apiKeys,
      customHeaders: fallbackSecret.customHeaders, model: pref.fallback.model } : undefined,
    proxyFallback: !!secondary && !isDeviceDirect(secondary), prefs: pref, local }
}
