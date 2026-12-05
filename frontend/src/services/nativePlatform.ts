import { Capacitor, registerPlugin } from '@capacitor/core'
import { App } from '@capacitor/app'
import { PushNotifications } from '@capacitor/push-notifications'
import { attachPlatform, type PlatformBridge, type StoredValue } from '../../../packages/platform-bridge/src'
import { activateNativeAccount } from './platformAccount'
import { getApiBaseUrl } from './api'
import { LogicalSocket } from '../../../packages/sync-client/src/gateway'
import { registerDesktopGateway } from './clientGateway'

type StreamEvent = { kind: 'headers'; status: number; headers: [string, string][] } |
  { kind: 'data'; data: string } | { kind: 'end' } | { kind: 'error'; message: string }
type SocketEvent = { kind: 'open' } | { kind: 'data'; data: string } | { kind: 'close'; code: number }
type TauriApi = {
  core: { invoke<T>(command: string, data?: object): Promise<T>; Channel: new <T>() => { onmessage: (event: T) => void } }
  event: { listen<T>(event: string, handler: (event: { payload: T }) => void): Promise<() => void> }
  webviewWindow: { getCurrentWebviewWindow(): { label: string } }
}
type MobileApi = {
  secretGet(input: { key: string }): Promise<{ value: string | null }>
  secretSet(input: { key: string; value: string | null }): Promise<void>
  localRead(input: { namespace: string; key: string }): Promise<StoredValue>
  localCompareAndSet(input: { namespace: string; key: string; revision: number; value: string }): Promise<{ swapped: boolean }>
  browser(input: { url: string }): Promise<void>
  webReady(): Promise<void>
  biometricStatus(): Promise<{ enabled: boolean; locked: boolean }>
  biometricAuthenticate(input: { enabled?: boolean }): Promise<void>
}

function tauri(api: TauriApi): PlatformBridge {
  const invoke = api.core.invoke
  const base64 = (buffer: ArrayBuffer) => {
    const bytes = new Uint8Array(buffer)
    let raw = ''
    for (let index = 0; index < bytes.length; index += 16_384) raw += String.fromCharCode(...bytes.subarray(index, index + 16_384))
    return btoa(raw)
  }
  const getBytes = (value: string) => Uint8Array.from(atob(value), (byte) => byte.charCodeAt(0))
  function connect(url: URL) {
    const channel = new api.core.Channel<SocketEvent>()
    const id = crypto.randomUUID()
    const stream = new class extends LogicalSocket {
      override close(code = 1000) {
        if (this.readyState !== WebSocket.CLOSED) void invoke('write_gateway_socket', { id, code }).catch(() => {})
        this.receive('CLOSE', undefined, code)
      }
    }((type, data) => {
      if (type !== 'DATA' || !(data instanceof ArrayBuffer)) return
      void invoke('write_gateway_socket', { id, data: base64(data) }).catch(() => stream.close(1012))
    })
    channel.onmessage = (event) => {
      if (event.kind === 'open') stream.receive('OPEN')
      else if (event.kind === 'data') stream.receive('DATA', getBytes(event.data).buffer)
      else stream.receive('CLOSE', undefined, event.code)
    }
    void invoke('connect_gateway_socket', { id, url: url.href, channel }).catch(() => stream.receive('CLOSE', undefined, 1012))
    return stream as unknown as WebSocket
  }
  async function nativeFetch(url: string, init: RequestInit, provider: boolean): Promise<Response> {
    const request = new Request(url, init)
    const encoded = request.body ? base64(await request.arrayBuffer()) : null
    return new Promise((resolve, reject) => {
      if (init.signal?.aborted) { reject(init.signal.reason); return }
      const channel = new api.core.Channel<StreamEvent>()
      const id = crypto.randomUUID()
      let output: ReadableStreamDefaultController<Uint8Array<ArrayBuffer>> | undefined
      let delivered = false
      const detach = () => init.signal?.removeEventListener('abort', cancel)
      function cancel() {
        void invoke('cancel_gateway_request', { id }).catch(() => {})
        fail(init.signal?.reason ?? new DOMException('Request cancelled', 'AbortError'))
      }
      function fail(reason: unknown) {
        detach()
        if (delivered) { output?.error(reason); output = undefined }
        else reject(reason)
      }
      init.signal?.addEventListener('abort', cancel, { once: true })
      channel.onmessage = (event) => {
        switch (event.kind) {
          case 'headers': {
            const canHaveBody = ![204, 205, 304].includes(event.status) && init.method !== 'HEAD'
            const stream = canHaveBody ? new ReadableStream<Uint8Array<ArrayBuffer>>({
              start: (controller) => { output = controller },
              cancel: () => { output = undefined; cancel() },
            }) : null
            delivered = true
            resolve(new Response(stream, { status: event.status, headers: event.headers }))
            break
          }
          case 'data': output?.enqueue(getBytes(event.data)); break
          case 'end': output?.close(); output = undefined; detach(); break
          case 'error': fail(new TypeError(event.message)); break
        }
      }
      void invoke('gateway_request', { id, url, method: request.method, headers: [...request.headers],
        body: encoded, provider, channel }).catch((error) => fail(new TypeError(String(error))))
    })
  }
  return {
    platform: 'DESKTOP',
    secureStorage: {
      get: (key) => invoke('secret_get', { key }),
      set: (key, value) => invoke('secret_set', { key, value }),
    },
    localDb: {
      read: (namespace, key) => invoke('local_read', { namespace, key }),
      compareAndSet: (namespace, key, revision, value) => invoke('local_compare_and_set', { namespace, key, revision, value }),
    },
    deepLink: {
      openBrowser: (url) => invoke('open_system_browser', { url }),
      listen: async (listener) => {
        const stop = await api.event.listen<string>('app-deep-link', (event) => listener(event.payload))
        for (const url of await invoke<string[]>('take_launch_links')) queueMicrotask(() => listener(url))
        return stop
      },
    },
    pushNotification: {
      show: (notice) => invoke('native_notice', { notice }),
      register: async () => () => {},
    },
    openWindow: (query) => invoke('open_chart_window', { query }),
    gatewaySocket: connect,
    gatewayFetch: (url, init) => nativeFetch(url, init, false),
    providerFetch: (url, init) => nativeFetch(url, init, true),
    indicators: {
      reset: (id, intraday, settings, bars, forming) => invoke('indicator_reset', { id, intraday, settings, bars, forming }),
      sample: (id, bar, closed) => invoke('indicator_sample', { id, bar, closed }),
      close: (id) => invoke('indicator_close', { id }),
    },
  }
}

function capacitor(): PlatformBridge {
  const plugin = registerPlugin<MobileApi>('TradePlatform')
  const platform = Capacitor.getPlatform() === 'ios' ? 'IOS' : 'ANDROID'
  return {
    platform,
    biometrics: {
      status: () => plugin.biometricStatus(),
      authenticate: (enabled) => plugin.biometricAuthenticate({ enabled }),
    },
    secureStorage: {
      get: async (key) => (await plugin.secretGet({ key })).value,
      set: (key, value) => plugin.secretSet({ key, value }),
    },
    localDb: {
      read: (namespace, key) => plugin.localRead({ namespace, key }),
      compareAndSet: async (namespace, key, revision, value) =>
        (await plugin.localCompareAndSet({ namespace, key, revision, value })).swapped,
    },
    deepLink: {
      openBrowser: (url) => plugin.browser({ url }),
      listen: async (listener) => {
        const link = await App.addListener('appUrlOpen', ({ url }) => listener(url))
        const launch = await App.getLaunchUrl()
        if (launch?.url) queueMicrotask(() => listener(launch.url))
        const push = await PushNotifications.addListener('pushNotificationActionPerformed', ({ notification }) => {
          if (typeof notification.data?.deep_link === 'string') listener(notification.data.deep_link)
        })
        return () => { void link.remove(); void push.remove() }
      },
    },
    pushNotification: {
      show: async () => false,
      register: async (listener) => {
        const registration = await PushNotifications.addListener('registration',
          ({ value }) => listener({ channel: platform === 'IOS' ? 'APNS' : 'FCM', token: value }))
        try {
          const { receive } = await PushNotifications.checkPermissions()
          const permission = receive === 'prompt' || receive === 'prompt-with-rationale'
            ? (await PushNotifications.requestPermissions()).receive : receive
          if (permission === 'granted') await PushNotifications.register()
          return () => { void registration.remove() }
        } catch (error) {
          await registration.remove()
          throw error
        }
      },
    },
  }
}

export async function installNativePlatform() {
  const windows = (window as Window & { __TAURI__?: TauriApi }).__TAURI__
  if (windows) {
    attachPlatform(tauri(windows))
    registerDesktopGateway(windows.webviewWindow.getCurrentWebviewWindow().label === 'main')
  }
  else if (Capacitor.isNativePlatform()) attachPlatform(capacitor())
  else return
  const origin = new URL(getApiBaseUrl()).origin
  if (!origin.startsWith('https://')) throw new Error('Native clients require an HTTPS gateway.')
  await activateNativeAccount(origin)
  if (Capacitor.getPlatform() === 'android') {
    window.addEventListener('trade:web-ready', () => {
      void registerPlugin<MobileApi>('TradePlatform').webReady().catch(() => {})
    }, { once: true })
  }
  if (windows) void windows.core.invoke<string | null>('prepare_update').then((version) => {
    if (version && window.confirm(`Trade Dashboard ${version} 已准备就绪。现在重启更新？`)) {
      return windows.core.invoke('apply_update')
    }
  }).catch(() => {})
}
