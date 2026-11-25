import { ApiError, getApiBaseUrl } from './api'

export async function streamJsonLines<T>(path: string, init: RequestInit, receive: (event: T) => void) {
  const reply = await fetch(`${getApiBaseUrl()}${path}`, { ...init, credentials: 'include' })
  if (!reply.ok || !reply.body) {
    const detail = await reply.json().catch(() => null)
    throw new ApiError(typeof detail?.detail === 'string' ? detail.detail : `HTTP ${reply.status}`, reply.status)
  }
  const stream = reply.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  try {
    for (;;) {
      const chunk = await stream.read()
      if (chunk.done) break
      pending += chunk.value
      if (pending.length > 1_000_000) throw new Error('Oversized update')
      let next = pending.indexOf('\n')
      while (next >= 0) {
        const line = pending.slice(0, next).trim()
        if (line) receive(JSON.parse(line) as T)
        pending = pending.slice(next + 1)
        next = pending.indexOf('\n')
      }
    }
    if (pending.trim()) receive(JSON.parse(pending) as T)
  } finally {
    await stream.cancel().catch(() => {})
    stream.releaseLock()
  }
}
