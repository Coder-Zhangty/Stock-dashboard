type Data = string | ArrayBuffer | Uint8Array
type Frame = { type: string; id?: number; code?: number; target?: string; token?: string; data?: Data }
type Codec = { encode(value: unknown): Uint8Array<ArrayBufferLike>; decode(value: ArrayBuffer): unknown }

export class LogicalSocket extends EventTarget {
  readyState: number = WebSocket.CONNECTING
  binaryType: BinaryType = 'arraybuffer'
  onopen: ((event: Event) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null

  constructor(private output: (type: string, data?: Data) => void) { super() }

  send(data: Data) {
    if (this.readyState !== WebSocket.OPEN) throw new DOMException('Stream is not open', 'InvalidStateError')
    this.output('DATA', data)
  }

  close(code = 1000) {
    if (this.readyState === WebSocket.CLOSED) return
    this.output('UNSUBSCRIBE')
    this.receive('CLOSE', undefined, code)
  }

  receive(type: string, data?: Data, code = 1000) {
    if (this.readyState === WebSocket.CLOSED) return
    if (type === 'OPEN') {
      this.readyState = WebSocket.OPEN
      const event = new Event('open')
      this.dispatchEvent(event); this.onopen?.(event)
    } else if (type === 'DATA') {
      const value = data instanceof Uint8Array ? Uint8Array.from(data).buffer : data
      const event = new MessageEvent('message', { data: value })
      this.dispatchEvent(event); this.onmessage?.(event)
    } else if (type === 'CLOSE') {
      this.readyState = WebSocket.CLOSED
      const event = new CloseEvent('close', { code })
      this.dispatchEvent(event); this.onclose?.(event)
    }
  }
}

export function multiplex(url: URL, codec: Codec, token: () => string | null, revoked: () => void,
  connect: (url: URL) => WebSocket = (address) => new WebSocket(address)) {
  const streams = new Map<number, { target: string; socket: LogicalSocket }>()
  let physical: WebSocket | undefined
  let ready = false
  let serial = 0
  let retry = 1_000
  let after = 0
  let wait: ReturnType<typeof setTimeout> | undefined
  let heartbeat: ReturnType<typeof setInterval> | undefined
  let pong = 0
  let credential: string | null = null
  const write = (message: Frame) => {
    if (physical?.readyState === WebSocket.OPEN) physical.send(Uint8Array.from(codec.encode(message)).buffer)
  }

  function start() {
    if (physical || wait || !streams.size) return
    const pause = after - Date.now()
    if (pause > 0) {
      wait = setTimeout(() => { wait = undefined; start() }, pause)
      return
    }
    const socket = connect(url)
    physical = socket
    socket.binaryType = 'arraybuffer'
    socket.onopen = () => {
      credential = token()
      write({ type: 'HELLO', token: credential ?? '' })
    }
    socket.onmessage = ({ data }) => {
      try {
        const event = codec.decode(data) as Frame
        if (event.type === 'READY') {
          if (ready) throw new Error('Unexpected gateway handshake')
          ready = true
          retry = 1_000
          pong = Date.now()
          heartbeat = setInterval(() => {
            if (Date.now() - pong > 45_000) socket.close(4010)
            else write({ type: 'PING' })
          }, 25_000)
          for (const [id, { target }] of streams) write({ type: 'SUBSCRIBE', id, target })
        } else if (event.type === 'PONG') {
          pong = Date.now()
        } else if (event.type === 'FORCE_LOGOUT') {
          revoked()
        } else if (event.id !== undefined) {
          const subscriber = streams.get(event.id)
          if (event.type === 'CLOSE') streams.delete(event.id)
          subscriber?.socket.receive(event.type, event.data, event.code)
        }
      } catch {
        socket.close(4002)
      }
    }
    socket.onclose = ({ code }) => {
      if (physical !== socket) return
      clearInterval(heartbeat)
      ready = false
      physical = undefined
      const normal = code === 4001
      after = Date.now() + (normal ? 0 : retry)
      if (!normal) retry = Math.min(retry * 2, 15_000)
      const disconnected = [...streams.values()]
      streams.clear()
      for (const { socket: logical } of disconnected) logical.receive('CLOSE', undefined, normal ? 1012 : code)
      start()
    }
  }

  return {
    open(target: URL) {
      const id = ++serial
      const address = target.pathname + target.search
      const socket = new LogicalSocket((type, data) => {
        // The physical connection already authenticated with this token.
        if (type === 'DATA' && data instanceof Uint8Array) return
        write({ type, id, ...(data !== undefined ? { data } : {}) })
        if (type === 'UNSUBSCRIBE') streams.delete(id)
      })
      streams.set(id, { socket, target: address })
      if (ready) write({ type: 'SUBSCRIBE', id, target: address })
      else start()
      return socket
    },
    updateIdentity(force = false) {
      if (physical?.readyState === WebSocket.OPEN && (force || credential !== token())) physical.close(4001)
    },
  }
}

type WorkerCommand = { type: string; id: number; target?: string; data?: Data; code?: number }

export function linkWorker(port: MessagePort, open: (target: URL) => LogicalSocket) {
  const streams = new Map<number, LogicalSocket>()
  port.onmessage = ({ data }: MessageEvent<WorkerCommand>) => {
    if (data.type === 'SUBSCRIBE' && data.target) {
      const stream = open(new URL(data.target))
      streams.set(data.id, stream)
      stream.onopen = () => port.postMessage({ id: data.id, type: 'OPEN' })
      stream.onmessage = ({ data: frame }) => port.postMessage({ id: data.id, type: 'DATA', data: frame },
        frame instanceof ArrayBuffer ? [frame] : [])
      stream.onclose = ({ code }) => { streams.delete(data.id); port.postMessage({ id: data.id, type: 'CLOSE', code }) }
    } else if (data.type === 'UNSUBSCRIBE') streams.get(data.id)?.close()
    else if (data.type === 'DATA' && data.data !== undefined) streams.get(data.id)?.send(data.data)
  }
  return () => {
    for (const stream of streams.values()) stream.close()
    port.close()
  }
}

export function workerSockets(port: MessagePort) {
  let serial = 0
  const streams = new Map<number, LogicalSocket>()
  port.onmessage = ({ data }: MessageEvent<WorkerCommand>) => {
    streams.get(data.id)?.receive(data.type, data.data, data.code)
    if (data.type === 'CLOSE') streams.delete(data.id)
  }
  return (url: URL) => {
    const id = ++serial
    const socket = new LogicalSocket((type, data) => port.postMessage({ type, id, data }))
    streams.set(id, socket)
    port.postMessage({ type: 'SUBSCRIBE', id, target: url.href })
    return socket as unknown as WebSocket
  }
}
