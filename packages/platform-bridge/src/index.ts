import type { Bar, KernelConfig } from '../../core-engine/src/contracts'

export type DevicePlatform = 'DESKTOP' | 'ANDROID' | 'IOS'
export type Subscription = () => void
export type Notice = { title: string; message: string; deep_link: string }
export type PushCredential = { channel: 'APNS' | 'FCM'; token: string }
export type StoredValue = { revision: number; value: string | null }

export interface PlatformBridge {
  platform: DevicePlatform
  secureStorage: {
    get(key: string): Promise<string | null>
    set(key: string, value: string | null): Promise<void>
  }
  deepLink: {
    openBrowser(url: string): Promise<void>
    listen(listener: (url: string) => void): Promise<Subscription>
  }
  localDb: {
    read(namespace: string, key: string): Promise<StoredValue>
    compareAndSet(namespace: string, key: string, revision: number, value: string): Promise<boolean>
  }
  pushNotification: {
    show(notice: Notice): Promise<boolean>
    register(listener: (credential: PushCredential) => void): Promise<Subscription>
  }
  biometrics?: {
    status(): Promise<{ enabled: boolean; locked: boolean }>
    authenticate(enabled?: boolean): Promise<void>
  }
  gatewayFetch?: (url: string, request: RequestInit) => Promise<Response>
  gatewaySocket?: (url: URL) => WebSocket
  providerFetch?: (url: string, request: RequestInit) => Promise<Response>
  indicators?: {
    reset(id: string, intraday: boolean, settings: KernelConfig[], bars: Bar[], forming: number | null): Promise<ArrayBuffer>
    sample(id: string, bar: Bar, closed: boolean): Promise<ArrayBuffer>
    close(id: string): Promise<void>
  }
  openWindow?(query: string): Promise<void>
}

let current: PlatformBridge | undefined
export const platformBridge = () => current
export const attachPlatform = (value: PlatformBridge) => { current = value }

export async function updateNative<T>(bridge: PlatformBridge, namespace: string, key: string, fallback: () => T, update?: (value: T) => T) {
  for (let attempt = 0; attempt < 16; attempt++) {
    const entry = await bridge.localDb.read(namespace, key)
    const previous = entry.value === null ? fallback() : JSON.parse(entry.value) as T
    if (!update) return previous
    const next = update(previous)
    if (await bridge.localDb.compareAndSet(namespace, key, entry.revision, JSON.stringify(next))) return next
  }
  throw new Error('Local storage is busy. Retry the change.')
}
