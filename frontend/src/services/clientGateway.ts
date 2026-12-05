import { decode, encode } from '@msgpack/msgpack'
import { linkWorker, LogicalSocket, multiplex } from '../../../packages/sync-client/src/gateway'
import { acceptAccessToken, currentAccessToken, getApiBaseUrl, SESSION_CHANGE } from './api'
import { nativeAccount, platformBridge } from './platformAccount'

let gateway: ReturnType<typeof multiplex> | undefined
let windowSocket: ((url: URL) => LogicalSocket) | undefined

type WindowFrame = {
  client: string
  id: number
  reply?: true
  type: string
  target?: string
  code?: number
  data?: ArrayBuffer | string
}

export function registerDesktopGateway(primary: boolean) {
  const channel = new BroadcastChannel('trade-dashboard:windows-gateway')
  if (primary) {
    const streams = new Map<string, LogicalSocket>()
    channel.onmessage = ({ data: frame }: MessageEvent<WindowFrame>) => {
      if (!frame || frame.reply || typeof frame.client !== 'string' || !Number.isSafeInteger(frame.id)) return
      const key = `${frame.client}:${frame.id}`
      const respond = (type: string, data?: WindowFrame['data'], code?: number) =>
        channel.postMessage({ client: frame.client, id: frame.id, reply: true, type, data, code })
      const existing = streams.get(key)
      if (frame.type === 'SUBSCRIBE' && frame.target && !existing) {
        if (streams.size >= 45) { respond('CLOSE', undefined, 1013); return }
        let target: URL
        try { target = new URL(frame.target) } catch { respond('CLOSE', undefined, 1008); return }
        const stream = transport().open(target)
        streams.set(key, stream)
        stream.onopen = () => respond('OPEN')
        stream.onmessage = ({ data }) => respond('DATA', data)
        stream.onclose = ({ code }) => { streams.delete(key); respond('CLOSE', undefined, code) }
      } else if (frame.type === 'UNSUBSCRIBE') {
        existing?.close()
      } else if (frame.type === 'DATA' && typeof frame.data === 'string' && existing?.readyState === WebSocket.OPEN) {
        existing.send(frame.data)
      }
    }
    return
  }
  const client = crypto.randomUUID()
  let nextId = 0
  const streams = new Map<number, LogicalSocket>()
  channel.onmessage = ({ data: frame }: MessageEvent<WindowFrame>) => {
    if (!frame?.reply || frame.client !== client) return
    const stream = streams.get(frame.id)
    if (frame.type === 'CLOSE') streams.delete(frame.id)
    stream?.receive(frame.type, frame.data, frame.code)
  }
  windowSocket = (url) => {
    const id = ++nextId
    const stream = new LogicalSocket((type, data) => {
      if (type === 'UNSUBSCRIBE') streams.delete(id)
      if (typeof data === 'string' || type === 'UNSUBSCRIBE') channel.postMessage({ client, id, type, data })
    })
    streams.set(id, stream)
    channel.postMessage({ client, id, type: 'SUBSCRIBE', target: url.href })
    return stream
  }
  window.addEventListener('pagehide', () => {
    for (const stream of streams.values()) stream.close()
  })
}

function transport() {
  if (!gateway) {
    const url = new URL('/ws', getApiBaseUrl() || location.origin)
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    gateway = multiplex(url, { encode, decode }, currentAccessToken, () => {
      const account = nativeAccount()
      if (account) {
        void account.signOut(false).catch(() => {})
        window.dispatchEvent(new Event('trade:remote-logout'))
      }
      else {
        acceptAccessToken()
        window.dispatchEvent(new Event(SESSION_CHANGE))
      }
    }, platformBridge()?.gatewaySocket)
  }
  return gateway
}

export const rotateGatewayIdentity = (force = false) => gateway?.updateIdentity(force)
const open = (url: URL) => windowSocket ? windowSocket(url) : transport().open(url)
export const openClientSocket = (url: URL) => open(url) as unknown as WebSocket

export function linkMarketWorker() {
  const { port1, port2 } = new MessageChannel()
  return { port: port2, close: linkWorker(port1, open) }
}
