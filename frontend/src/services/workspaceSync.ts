import { ApiError, requestJson, WORKSPACE_HEADERS } from './api'
import { fingerprint } from './cloudWorkspace'
import type { WorkspaceAssets } from '../types/cloudWorkspace'

export type EntityType = 'WORKSPACE' | 'DRAWING' | 'WATCHLIST' | 'WATCH_GROUP' | 'SCRIPT' | 'PREFERENCES'
type Payload = Record<string, unknown>
export type SyncEntity = {
  entity_type: EntityType; entity_id: string; revision: number; cursor: number; updated_at: number
  is_deleted: boolean; payload: Payload | null
}
type Operation = Pick<SyncEntity, 'entity_type' | 'entity_id'> & {
  operation_id: string; base_revision: number; changes: Payload; delete: boolean
}
type Result = {
  operation_id: string; status: 'applied' | 'conflict' | 'rejected'
  entity: SyncEntity | null; conflicting_fields: string[]; reason: string | null
}
export type PendingEdit = { op: Operation; sent: boolean; expected: Payload; failure?: Result; after?: string; notBefore?: number }
export type SyncStore = {
  cursor: number
  initialized: boolean
  entities: Record<string, SyncEntity>
  outbox: PendingEdit[]
}
export type Edit = { kind: EntityType; id: string; value: Payload | null; before: Payload | null; revision?: number }

export const emptySync = (): SyncStore => ({ cursor: 0, initialized: false, entities: {}, outbox: [] })
export const entityKey = (kind: EntityType, id: string) => `${kind}:${id}`
const opKey = (op: Operation) => entityKey(op.entity_type, op.entity_id)

let database: Promise<IDBDatabase> | undefined
function open() {
  if (!database) {
    database = new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('trade-dashboard-offline', 1)
      request.onupgradeneeded = () => {
        request.result.createObjectStore('workspace')
        request.result.createObjectStore('cache')
      }
      request.onsuccess = () => {
        const result = request.result
        result.onversionchange = () => { result.close(); database = undefined }
        resolve(result)
      }
      request.onerror = () => reject(request.error)
    }).catch((error: unknown) => { database = undefined; throw error })
  }
  return database
}

async function access<T>(name: 'workspace' | 'cache', key: string, fallback: () => T, update?: (value: T) => T) {
  const db = await open()
  return new Promise<T>((resolve, reject) => {
    const transaction = db.transaction(name, update ? 'readwrite' : 'readonly')
    const store = transaction.objectStore(name)
    const get = store.get(key)
    let value: T
    get.onsuccess = () => {
      try {
        value = get.result ?? fallback()
        if (update) {
          value = update(value)
          store.put(value, key)
        }
      } catch (error) {
        reject(error)
        transaction.abort()
      }
    }
    transaction.oncomplete = () => resolve(value)
    transaction.onabort = () => reject(transaction.error ?? new Error('Offline storage transaction aborted.'))
  })
}

export const cached = <T>(key: string) => access<T | undefined>('cache', key, () => undefined)
export const cache = <T>(key: string, value: T) => access<T>('cache', key, () => value, () => value)
export const updateCache = <T>(key: string, fallback: () => T, update: (value: T) => T) => access('cache', key, fallback, update)
export const readSync = (owner: string, update?: (value: SyncStore) => SyncStore) => access('workspace', owner, emptySync, update)

export function visibleEntities(store: SyncStore) {
  const entities = { ...store.entities }
  for (const { op } of store.outbox) {
    const key = opKey(op), current = entities[key]
    entities[key] = {
      entity_type: op.entity_type, entity_id: op.entity_id, revision: current?.revision ?? 0, cursor: current?.cursor ?? 0,
      updated_at: current?.updated_at ?? 0, is_deleted: op.delete,
      payload: op.delete ? null : { ...current?.payload, ...op.changes },
    }
  }
  return entities
}

const difference = (before: Payload | null, value: Payload) => Object.fromEntries(
  Object.entries(value).filter(([field, next]) => fingerprint(before?.[field]) !== fingerprint(next)),
)

export function appendEdits(store: SyncStore, edits: Edit[]) {
  const outbox = [...store.outbox]
  for (const { kind, id, value, before, revision } of edits) {
    const key = entityKey(kind, id)
    const changes = value ? difference(before, value) : {}
    if (value && !Object.keys(changes).length) continue
    const index = outbox.findLastIndex(({ op }) => opKey(op) === key)
    const prior = outbox[index]
    if (prior?.failure) throw new Error('Resolve the existing sync conflict before editing this item.')
    if (!value && prior && !prior.sent && !prior.after && !store.entities[key] && prior.op.base_revision === 0) {
      outbox.splice(index, 1)
      continue
    }
    const op = {
      operation_id: crypto.randomUUID(), entity_type: kind, entity_id: id,
      base_revision: revision ?? store.entities[key]?.revision ?? 0, changes, delete: value === null,
    }
    const expected = before ?? {}
    const notBefore = Date.now() + 800
    if (prior && !prior.sent && prior.op.delete === op.delete) {
      const original = { ...expected, ...prior.expected }
      for (const field of Object.keys(prior.op.changes)) {
        if (!Object.hasOwn(prior.expected, field)) delete original[field]
      }
      const merged = difference(original, { ...prior.op.changes, ...changes })
      if (!op.delete && !Object.keys(merged).length) outbox.splice(index, 1)
      else outbox[index] = { ...prior, expected: original, notBefore, op: { ...prior.op, changes: merged } }
    } else {
      outbox.push({ op, sent: false, expected, after: prior?.op.operation_id, notBefore })
    }
  }
  return { ...store, outbox }
}

function receive(store: SyncStore, entities: SyncEntity[]) {
  for (const entity of entities) {
    const key = entityKey(entity.entity_type, entity.entity_id)
    if (!store.entities[key] || entity.cursor >= store.entities[key].cursor) store.entities[key] = entity
  }
}

export function applyResults(store: SyncStore, results: Result[]) {
  const byId = new Map(results.map((result) => [result.operation_id, result]))
  receive(store, results.flatMap(({ entity }) => entity ? [entity] : []))
  const next: PendingEdit[] = []
  for (const entry of store.outbox) {
    const result = byId.get(entry.op.operation_id)
    if (result?.status === 'applied') continue
    if (result) {
      next.push({ ...entry, failure: result })
      continue
    }
    const dependency = entry.after ? byId.get(entry.after) : undefined
    if (dependency?.status !== 'applied') {
      next.push(entry)
      continue
    }
    const payload = dependency.entity?.payload ?? null
    const fields = entry.op.delete ? Object.keys(entry.expected) : Object.keys(entry.op.changes)
    const unchanged = fields.every((field) => fingerprint(payload?.[field]) === fingerprint(entry.expected[field]))
    next.push({ ...entry, after: undefined,
      op: unchanged ? { ...entry.op, base_revision: dependency.entity?.revision ?? 0 } : entry.op })
  }
  return { ...store, outbox: next }
}

export async function drain(owner: string, signal: AbortSignal) {
  const headers = { ...WORKSPACE_HEADERS, 'X-Workspace-User': owner }
  const options = { headers, signal, cache: 'no-store' as const }
  async function pull() {
    let more = true
    while (!signal.aborted && more) {
      const { cursor: after } = await readSync(owner)
      let page
      try {
        page = await requestJson<{ cursor: number; has_more: boolean; entities: SyncEntity[] }>(`/api/v1/sync/pull?after=${after}`, options)
      } catch (error) {
        if (after > 0 && error instanceof ApiError && error.status === 409) {
          await readSync(owner, (store) => store.cursor === after ? { ...store, cursor: 0, initialized: false, entities: {} } : store)
          continue
        }
        throw error
      }
      await readSync(owner, (store) => {
        if (store.cursor !== after || signal.aborted) return store
        receive(store, page.entities)
        return { ...store, cursor: page.cursor, initialized: store.initialized || !page.has_more }
      })
      more = page.has_more
    }
  }
  async function run() {
    await pull()
    while (!signal.aborted) {
      const selected: Operation[] = []
      await readSync(owner, (store) => {
        const keys = new Set<string>()
        const encoder = new TextEncoder()
        let bytes = 0
        store.outbox = store.outbox.map((entry) => {
          const key = opKey(entry.op)
          if (keys.has(key) || selected.length >= 20) return entry
          keys.add(key)
          if (entry.failure || entry.after || (!entry.sent && (entry.notBefore ?? 0) > Date.now())) return entry
          const size = encoder.encode(JSON.stringify(entry.op)).length + 1
          if (size > 1_950_000) return { ...entry, failure: { operation_id: entry.op.operation_id,
            status: 'rejected', reason: 'The item is too large to sync.', conflicting_fields: [], entity: null } }
          if (bytes + size > 1_950_000) return entry
          bytes += size
          selected.push(entry.op)
          return { ...entry, sent: true }
        })
        return store
      })
      if (!selected.length || signal.aborted) break
      const response = await requestJson<{ results: Result[] }>('/api/v1/sync/push',
        { ...options, method: 'POST', body: JSON.stringify({ operations: selected }) })
      await readSync(owner, (store) => applyResults(store, response.results))
    }
    await pull()
    return readSync(owner)
  }
  return navigator.locks ? navigator.locks.request(`trade-dashboard-sync:${owner}`, { signal }, run) : run()
}

export function assetEntities(assets: WorkspaceAssets) {
  const entities = new Map<string, Edit>()
  function add(kind: EntityType, id: string, value: Payload) {
    entities.set(entityKey(kind, id), { kind, id, value, before: null })
  }
  add('PREFERENCES', 'workspace', { trading_broker: assets.trading.broker, risk_percent: assets.trading.risk_percent,
    favorite_indicators: assets.favorite_indicators })
  for (const { id, items, ...group } of assets.watch_groups) {
    add('WATCH_GROUP', id, group)
    for (const { id: _, ...item } of items) add('WATCHLIST', `${id}:${item.market}:${item.code}`, { ...item, group_id: id })
  }
  return entities
}

export function diffAssets(before: WorkspaceAssets, after: WorkspaceAssets, store: SyncStore) {
  const old = assetEntities(before), next = assetEntities(after)
  const added = Array.from(next, ([key, edit]) => ({
    ...edit, before: old.get(key)?.value ?? null, revision: store.entities[key]?.revision ?? 0,
  })).reverse()
  // Insert missing groups before items; remove items before groups. Prepend in reverse display order.
  added.sort((a, b) => Number(b.kind === 'WATCH_GROUP') - Number(a.kind === 'WATCH_GROUP'))
  const removed = Array.from(old, ([key, edit]) => next.has(key) ? null : {
    ...edit, value: null, before: edit.value, revision: store.entities[key]?.revision ?? 0,
  }).filter((item) => item !== null).reverse()
  return [...added, ...removed]
}

export function projectAssets(base: WorkspaceAssets, entities: Record<string, SyncEntity>): WorkspaceAssets {
  const watch_groups: WorkspaceAssets['watch_groups'] = []
  const valid = Object.values(entities).filter((entity) => !entity.is_deleted && entity.payload)
  const groups = new Map(valid.filter((entity) => entity.entity_type === 'WATCH_GROUP').map((entity) => [entity.entity_id, entity]))
  const order = [...new Set([...base.watch_groups.map((group) => group.id), ...groups.keys()])]
  for (const id of order) {
    const group = groups.get(id)
    if (!group?.payload) continue
    const items = valid.filter((entity) => entity.entity_type === 'WATCHLIST' && entity.payload?.group_id === id)
    const old = base.watch_groups.find((item) => item.id === id)?.items ?? []
    const known = new Set(old.map((item) => `${id}:${item.market}:${item.code}`))
    const newItems = items.filter((item) => !known.has(item.entity_id)).reverse()
    const ordered = [...newItems, ...old.flatMap((item) => {
      const entity = entities[entityKey('WATCHLIST', `${id}:${item.market}:${item.code}`)]
      return entity && !entity.is_deleted ? [entity] : []
    })]
    watch_groups.push({ id, name: String(group.payload.name), color: String(group.payload.color),
      items: ordered.map((item) => {
        const { code, market, name, notes, added_at } = item.payload!
        return { code: String(code), market: String(market), name: String(name), notes: String(notes), added_at: String(added_at) }
      }) })
  }
  const preferences = entities[entityKey('PREFERENCES', 'workspace')]?.payload
  return { watch_groups, favorite_indicators: (preferences?.favorite_indicators ?? base.favorite_indicators) as string[],
    trading: { broker: (preferences?.trading_broker ?? base.trading.broker) as WorkspaceAssets['trading']['broker'],
      risk_percent: Number(preferences?.risk_percent ?? base.trading.risk_percent) } }
}
