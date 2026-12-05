import { platformBridge } from '../../../packages/platform-bridge/src'

export type PrivateRule = { title: string; content_markdown: string }
type Ciphertext = { iv: Uint8Array<ArrayBuffer>; data: ArrayBuffer }

export function privateRuleKey(owner: string, id: string) {
  return `rule-${owner}-${id}`
}

async function browserStore<T>(name: string, key: string, value?: T, initialize = false): Promise<T | undefined> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('trade-private-outbox', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('data')
    request.onerror = () => reject(request.error)
    request.onsuccess = () => resolve(request.result)
  })
  try {
    return await new Promise<T | undefined>((resolve, reject) => {
      const tx = db.transaction('data', value === undefined ? 'readonly' : 'readwrite')
      const store = tx.objectStore('data')
      const id = `${name}:${key}`
      const read = store.get(id)
      let result: T | undefined
      read.onsuccess = () => {
        result = read.result as T | undefined
        if (value !== undefined && (!initialize || result === undefined)) {
          if (value === null) store.delete(id)
          else store.put(value, id)
          result = value
        }
      }
      tx.oncomplete = () => resolve(result)
      tx.onabort = () => reject(tx.error ?? new Error('Private outbox transaction failed'))
    })
  } finally {
    db.close()
  }
}

export async function savePrivate<T>(owner: string, id: string, value: T | null) {
  const bridge = platformBridge()
  const key = privateRuleKey(owner, id)
  if (bridge) { await bridge.secureStorage.set(key, value === null ? null : JSON.stringify(value)); return }
  if (value === null) { await browserStore('content', key, null); return }
  const generated = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
  const secret = await browserStore('key', owner, generated, true)
  if (!secret) throw new Error('Private outbox is unavailable.')
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const encode = new TextEncoder()
  const data = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: encode.encode(key) }, secret, encode.encode(JSON.stringify(value)))
  await browserStore<Ciphertext>('content', key, { iv, data })
}

export async function readPrivate<T>(owner: string, id: string): Promise<T | undefined> {
  const bridge = platformBridge()
  const key = privateRuleKey(owner, id)
  if (bridge) {
    const value = await bridge.secureStorage.get(key)
    return value ? JSON.parse(value) as T : undefined
  }
  const entry = await browserStore<Ciphertext>('content', key)
  if (!entry) return undefined
  const secret = await browserStore<CryptoKey>('key', owner)
  if (!secret) throw new Error('Private outbox credentials are unavailable.')
  const bytes = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: entry.iv, additionalData: new TextEncoder().encode(key) }, secret, entry.data)
  return JSON.parse(new TextDecoder().decode(bytes)) as T
}
