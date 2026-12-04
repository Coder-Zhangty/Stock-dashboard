const { createHash, randomBytes } = require('node:crypto')
const { existsSync, readFileSync, renameSync, unlinkSync, writeFileSync } = require('node:fs')
const { createServer } = require('node:http')
const os = require('node:os')
const path = require('node:path')

class DesktopAccount {
  constructor(origin, network, storage, directory, openBrowser) {
    this.origin = origin
    this.network = network
    this.storage = storage
    this.file = path.join(directory, 'account.dpapi')
    this.openBrowser = openBrowser
  }

  async post(route, payload) {
    const response = await this.network.fetch(`${this.origin}/api/auth/${route}`, {
      method: 'POST', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(12_000),
      headers: { 'Content-Type': 'application/json', 'X-Workspace-Request': '1' }, body: JSON.stringify(payload),
    })
    return { status: response.status, value: response.ok ? await response.json() : null }
  }

  read() {
    if (!this.storage.isEncryptionAvailable()) throw new Error('Windows account encryption is unavailable.')
    return existsSync(this.file) ? JSON.parse(this.storage.decryptString(readFileSync(this.file))) : {}
  }

  save(value) {
    const temp = `${this.file}.tmp`
    writeFileSync(temp, this.storage.encryptString(JSON.stringify(value)))
    renameSync(temp, this.file)
  }

  accept(installation, pair) {
    if (!pair || !/^[a-f0-9]{64}$/.test(pair.refresh_token) || !pair.access_token) {
      throw new Error('The server returned an invalid account session.')
    }
    this.save({ installation, refresh: pair.refresh_token })
    this.access = pair.access_token
    this.expires = Date.now() + pair.expires_in * 1_000
  }

  refresh(force) {
    if (this.refreshing) return this.refreshing
    if (this.signingIn || this.signingOut) return Promise.resolve(false)
    if (!force && this.access && this.expires > Date.now() + 30_000) return Promise.resolve(true)
    this.refreshing = this.rotate().finally(() => { this.refreshing = undefined })
    return this.refreshing
  }

  async rotate() {
    const { installation, refresh } = this.read()
    if (!refresh) return false
    const { status, value } = await this.post('refresh', { refresh_token: refresh })
    if (status === 401) {
      this.access = undefined
      this.save({ installation })
      return false
    }
    if (status !== 200) throw new Error('The server could not renew the desktop session.')
    this.accept(installation, value.tokens)
    return true
  }

  async logout() {
    if (this.signingIn || this.signingOut) throw new Error('Another sign-in action is in progress.')
    this.signingOut = true
    try {
      await this.refreshing
      const { installation, refresh } = this.read()
      if (!refresh) return false
      const result = await this.post('logout', { refresh_token: refresh })
      if (result.status !== 200) throw new Error('The server could not sign out this device.')
      this.access = undefined
      try { unlinkSync(this.file) } catch (error) { if (error.code !== 'ENOENT') throw error }
      this.save({ installation })
      return true
    } finally {
      this.signingOut = false
    }
  }

  async signIn() {
    if (this.signingIn || this.signingOut) throw new Error('Another sign-in action is in progress.')
    this.signingIn = true
    let listener
    let timeout
    try {
      await this.refreshing
      const { installation = randomBytes(24).toString('base64url') } = this.read()
      const verifier = randomBytes(32).toString('base64url')
      const state = randomBytes(32).toString('base64url')
      let finish
      const callback = new Promise((resolve) => { finish = resolve })
      listener = createServer((request, response) => {
        const host = `127.0.0.1:${listener.address().port}`
        const url = new URL(`http://${host}${request.url?.startsWith('/') ? request.url : '/'}`)
        const code = url.searchParams.get('code') ?? ''
        const allowed = request.method === 'GET' && request.headers.host === host && url.host === host &&
          url.pathname === '/callback' && url.searchParams.get('state') === state && /^[\w-]{43}$/.test(code)
        response.writeHead(allowed ? 200 : 400, {
          'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'Content-Type': 'text/plain; charset=utf-8',
          Connection: 'close',
        })
        response.end(allowed ? '已收到授权，请返回 Trade Dashboard。' : '无效的授权回调。')
        if (allowed) finish(code)
      })
      await new Promise((resolve, reject) => listener.once('error', reject).listen(0, '127.0.0.1', resolve))
      const port = listener.address().port
      const { status, value } = await this.post('desktop/start', {
        challenge: createHash('sha256').update(verifier).digest('base64url'), state, port,
        device: { platform: 'DESKTOP', installation_id: installation, device_name: os.hostname().slice(0, 80) || 'Windows' },
      })
      if (status !== 200 || !value?.url) throw new Error('Unable to start browser sign-in.')
      const url = new URL(value.url)
      if (url.origin !== this.origin || url.pathname !== '/' || !/^[\w-]{43}$/.test(url.searchParams.get('desktop_auth') ?? '')) {
        throw new Error('The server returned an invalid sign-in address.')
      }
      await this.openBrowser(url.href)
      timeout = setTimeout(() => finish(null), 300_000)
      const code = await callback
      if (!code) throw new Error('Browser sign-in expired. Try again.')
      const token = await this.post('desktop/token', { code, verifier, port })
      if (token.status !== 200) throw new Error('The server rejected the desktop authorization.')
      this.accept(installation, token.value.tokens)
      return true
    } finally {
      clearTimeout(timeout)
      listener?.close()
      this.signingIn = false
    }
  }
}

module.exports = { DesktopAccount }
