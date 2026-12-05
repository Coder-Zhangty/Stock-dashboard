type Request = { id: string; url: string; method: 'GET' | 'POST'; headers: Record<string, string>; body?: string; timeout: number }
type Reply = { id: string; status?: number; type?: string; chunk?: string; bytes?: string; vault?: string | null; done?: boolean; error?: string }
type Transport = { postMessage: (message: string) => void; onmessage?: (event: MessageEvent<string>) => void }
type Host = Window & {
  TradeLLM?: Transport
  webkit?: { messageHandlers?: { tradeLLM?: Transport } }
  __tradeNativeLLM?: (message: string) => void
}

export function mobileLLM() {
  const host = window as Host
  const transport = host.TradeLLM ?? host.webkit?.messageHandlers?.tradeLLM
  if (!transport) return
  return transport
}

function call<T>(transport: Transport, id: string, operation: string, input: object, receive: (reply: Reply) => T | undefined) {
  const host = window as Host
  if (!host.__tradeNativeLLM) {
    host.__tradeNativeLLM = (message) => {
      const reply = JSON.parse(message) as Reply
      if (typeof reply.id === 'string') window.dispatchEvent(new CustomEvent(`trade-native-llm:${reply.id}`, { detail: reply }))
    }
    if (host.TradeLLM) host.TradeLLM.onmessage = ({ data }) => host.__tradeNativeLLM?.(data)
  }
  return new Promise<T>((resolve, reject) => {
    const eventName = `trade-native-llm:${id}`
    const stop = () => window.removeEventListener(eventName, listener)
    const listener = (event: Event) => {
      try {
        const reply = (event as CustomEvent<Reply>).detail
        if (reply.error) throw new Error(reply.error)
        const result = receive(reply)
        if (result !== undefined) { stop(); resolve(result) }
      } catch (error) { stop(); reject(error) }
    }
    window.addEventListener(eventName, listener)
    try { transport.postMessage(JSON.stringify({ ...input, id, operation })) }
    catch (error) { stop(); reject(error) }
  })
}

export function mobileVault(transport: Transport, owner: string, payload?: string) {
  return call(transport, crypto.randomUUID(), 'vault', { owner, payload }, (reply) => reply.done ? reply.vault ?? null : undefined)
}

export function mobileRequest(transport: Transport, request: Request, onChunk: (reply: Reply) => void) {
  const decoder = new TextDecoder()
  return call(transport, request.id, 'request', request, (reply) => {
    const chunk = reply.bytes ? decoder.decode(Uint8Array.from(atob(reply.bytes), (c) => c.charCodeAt(0)), { stream: true }) : ''
    const text = reply.done ? chunk + decoder.decode() : chunk
    if (text) onChunk({ ...reply, chunk: text, done: false })
    return reply.done ? { status: reply.status ?? 502, type: reply.type ?? '' } : undefined
  })
}

export function mobileCancel(transport: Transport, id: string) {
  transport.postMessage(JSON.stringify({ operation: 'cancel', id }))
}
