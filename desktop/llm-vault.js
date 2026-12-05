const fs = require('node:fs/promises')
const path = require('node:path')
const { randomUUID } = require('node:crypto')

function installLLMHandlers(ipc, trustedWindow, storage, userData) {
  const directory = path.join(userData, 'llm-vault')
  const requests = new Map()
  ipc.handle('desktop:llm-vault', async (event, owner, payload) => {
    if (!trustedWindow(event) || typeof owner !== 'string' || !/^(?:[a-f0-9]{32}|aurora-admin)$/.test(owner) ||
        !storage.isEncryptionAvailable() || (process.platform === 'linux' && storage.getSelectedStorageBackend?.() === 'basic_text')) {
      throw new Error('Operating-system credential storage is unavailable')
    }
    const destination = path.join(directory, `${owner}.sealed`)
    if (payload === undefined) {
      try { return storage.decryptString(await fs.readFile(destination)) }
      catch (error) { if (error.code === 'ENOENT') return null; throw error }
    }
    if (typeof payload !== 'string' || Buffer.byteLength(payload) > 2_000_000) throw new Error('Invalid vault update')
    await fs.mkdir(directory, { recursive: true, mode: 0o700 })
    const pending = `${destination}.${randomUUID()}.tmp`
    try {
      await fs.writeFile(pending, storage.encryptString(payload), { flag: 'wx', mode: 0o600 })
      await fs.rename(pending, destination)
    } finally { await fs.unlink(pending).catch(() => {}) }
    return null
  })

  ipc.handle('desktop:llm-request', async (event, request) => {
    if (!trustedWindow(event) || !request || !/^[a-f0-9-]{36}$/.test(request.id) ||
        !['GET', 'POST'].includes(request.method) || typeof request.url !== 'string' || request.url.length > 2000 ||
        (request.body !== undefined && (typeof request.body !== 'string' || Buffer.byteLength(request.body) > 2_000_000))) {
      throw new Error('Invalid device-direct request')
    }
    const url = new URL(request.url)
    const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
    if (url.username || url.password || url.hash || (url.protocol !== 'https:' && !(loopback && url.protocol === 'http:')) ||
        ['file', 'ftp'].includes(url.protocol) || url.port && Number(url.port) < 1024 && !['80', '443'].includes(url.port)) {
      throw new Error('Use HTTPS or a local loopback HTTP endpoint')
    }
    const key = `${event.sender.id}:${request.id}`
    if (requests.has(key) || requests.size >= 20) throw new Error('Too many device-direct requests')
    const controller = new AbortController()
    requests.set(key, controller)
    const headers = new Headers()
    try {
      for (const [name, value] of Object.entries(request.headers || {})) {
        if (['host', 'cookie', 'connection', 'content-length', 'transfer-encoding'].includes(name.toLowerCase()) ||
            name.toLowerCase().startsWith('proxy-')) throw new Error('Reserved device-direct header')
        headers.set(name, value)
      }
      const response = await fetch(url, { method: request.method, body: request.body, headers, redirect: 'error',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(Math.max(2000, Math.min(90_000, request.timeout || 30_000)))]) })
      const type = response.headers.get('content-type') || ''
      if (response.ok && response.body) {
        let size = 0
        const decoder = new TextDecoder()
        for await (const chunk of response.body) {
          size += chunk.byteLength
          if (size > 2_000_000) throw new Error('Provider response is too large')
          if (event.sender.isDestroyed()) { controller.abort(); break }
          event.sender.send('desktop:llm-event', { id: request.id, status: response.status, type, chunk: decoder.decode(chunk, { stream: true }) })
        }
        const end = decoder.decode()
        if (end && !event.sender.isDestroyed()) event.sender.send('desktop:llm-event', { id: request.id, status: response.status, type, chunk: end })
      } else if (response.body) await response.body.cancel()
      return { status: response.status, type }
    } finally { requests.delete(key) }
  })
  ipc.on('desktop:llm-cancel', (event, id) => {
    if (trustedWindow(event)) requests.get(`${event.sender.id}:${id}`)?.abort()
  })
}

module.exports = { installLLMHandlers }
