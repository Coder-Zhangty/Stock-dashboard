/// <reference lib="webworker" />
const worker = self as unknown as DedicatedWorkerGlobalScope

worker.onmessage = async (event: MessageEvent<{ url: string; method: string; headers: HeadersInit; body?: string; timeout: number }>) => {
  try {
    const response = await fetch(event.data.url, { method: event.data.method, headers: event.data.headers, body: event.data.body,
      signal: AbortSignal.timeout(event.data.timeout), redirect: 'error', credentials: 'omit', cache: 'no-store' })
    const type = response.headers.get('content-type') ?? ''
    worker.postMessage({ status: response.status, type })
    if (response.ok && response.body) {
      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let size = 0
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        size += value.byteLength
        if (size > 2_000_000) throw new Error('Provider response is too large')
        worker.postMessage({ chunk: decoder.decode(value, { stream: true }) })
      }
      worker.postMessage({ chunk: decoder.decode() })
    }
    worker.postMessage({ done: true })
  } catch (cause) {
    worker.postMessage({ error: cause instanceof Error && cause.name === 'TimeoutError' ? 'timeout' : 'network' })
  }
}
