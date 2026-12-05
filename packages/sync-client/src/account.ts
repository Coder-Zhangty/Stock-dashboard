import type { PlatformBridge, Subscription } from '../../platform-bridge/src'

type TokenPair = { access_token: string; refresh_token: string; expires_in: number }
type Grant = { verifier: string; state: string; expires: number }
const encode = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const random = () => encode(crypto.getRandomValues(new Uint8Array(32)))
const credential = /^[A-Za-z0-9_-]{43}$/
const refreshKey = 'session-refresh'

export class NativeAccount {
  private pending?: Grant
  private access?: { token: string; validUntil: number }
  private rotating?: Promise<string | null>
  private generation = 0
  private unlisten?: Subscription

  constructor(private bridge: PlatformBridge, private origin: string, private changed: (revoked?: boolean) => void) {}

  get token() { return this.access && Date.now() < this.access.validUntil ? this.access.token : null }

  async listen(openChart: (url: URL) => void, failed: (error: unknown) => void) {
    this.unlisten?.()
    this.unlisten = await this.bridge.deepLink.listen((url) => {
      void this.receive(url, openChart).catch(failed)
    })
  }

  private async request(path: string, data: object) {
    const url = `${this.origin}/api/auth/${path}`
    const options: RequestInit = {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Workspace-Request': '1', 'X-Trade-Client': 'native' },
      body: JSON.stringify(data), credentials: 'omit', cache: 'no-store', redirect: 'error',
    }
    return this.bridge.gatewayFetch ? this.bridge.gatewayFetch(url, options) : fetch(url, options)
  }

  async start() {
    const verifier = random()
    const challenge = encode(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))))
    const grant: Grant = { verifier, state: random(), expires: Date.now() + 300_000 }
    let installation = await this.bridge.secureStorage.get('installation')
    if (!installation) {
      installation = random()
      await this.bridge.secureStorage.set('installation', installation)
    }
    const result = await this.request('client/start', {
      challenge, state: grant.state,
      device: { platform: this.bridge.platform, installation_id: installation,
        device_name: { DESKTOP: 'Windows', IOS: 'iOS', ANDROID: 'Android' }[this.bridge.platform] },
    })
    if (!result.ok) throw new Error('Cannot start browser sign-in.')
    const target = new URL((await result.json()).url)
    if (target.origin !== this.origin || target.pathname !== '/' || !credential.test(target.searchParams.get('desktop_auth') ?? '')) {
      throw new Error('Unexpected authorization endpoint.')
    }
    this.pending = grant
    await this.bridge.deepLink.openBrowser(target.href)
  }

  private async receive(raw: string, openChart: (url: URL) => void) {
    const url = new URL(raw)
    if (url.username || url.password || url.hash || url.port) return
    const local = url.protocol === 'finapp:' || url.protocol === 'app:'
    const universal = url.origin === this.origin
    if (local && url.hostname === 'chart' && ['', '/'].includes(url.pathname) || universal && url.pathname === '/app/chart') {
      openChart(url)
      return
    }
    if (!(url.protocol === 'finapp:' && url.hostname === 'auth' && url.pathname === '/callback'
       || universal && url.pathname === '/app/auth/callback')) return
    const grant = this.pending
    const code = url.searchParams.get('code') ?? ''
    const state = url.searchParams.get('state') ?? ''
    if (!grant || grant.expires < Date.now() || grant.state !== state || !credential.test(code)) return
    this.pending = undefined
    const generation = ++this.generation
    const response = await this.request('client/token', { code, verifier: grant.verifier, state })
    if (!response.ok) throw new Error('Browser authorization expired. Start again.')
    await this.store((await response.json()).tokens, generation)
    this.changed()
  }

  private locked<T>(task: () => Promise<T>) {
    return navigator.locks ? navigator.locks.request('trade-native-token-family', task) : task()
  }

  private async store(pair: TokenPair, generation: number) {
    if (!pair?.access_token || !pair.refresh_token || !Number.isFinite(pair.expires_in)) throw new Error('Missing session credentials.')
    if (generation !== this.generation) return
    await this.bridge.secureStorage.set(refreshKey, pair.refresh_token)
    if (generation === this.generation) this.access = { token: pair.access_token, validUntil: Date.now() + Math.max(1, pair.expires_in - 30) * 1000 }
  }

  renew(force = false) {
    if (!force && this.token) return Promise.resolve(this.token)
    if (this.rotating) return this.rotating
    const generation = this.generation
    const operation = this.locked(async () => {
      if (generation !== this.generation) return null
      const secret = await this.bridge.secureStorage.get(refreshKey)
      if (!secret) return null
      const response = await this.request('refresh', { refresh_token: secret })
      if (response.status === 401) {
        this.access = undefined
        await this.bridge.secureStorage.set(refreshKey, null)
        return null
      }
      if (!response.ok) throw new Error('Cannot renew the native session.')
      await this.store((await response.json()).tokens, generation)
      return this.token
    })
    this.rotating = operation.finally(() => { this.rotating = undefined })
    return this.rotating
  }

  async signOut(remote = true) {
    this.generation++
    this.access = undefined
    this.pending = undefined
    try {
      await this.locked(async () => {
        try {
          const secret = remote ? await this.bridge.secureStorage.get(refreshKey) : null
          if (secret) await this.request('logout', { refresh_token: secret })
        } finally { await this.bridge.secureStorage.set(refreshKey, null) }
      })
    } finally {
      this.changed(true)
    }
  }

  invalidate() {
    this.generation++
    this.access = undefined
    this.pending = undefined
    this.changed()
  }
}
