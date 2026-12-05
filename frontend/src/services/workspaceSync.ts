import { ApiError, requestJson, WORKSPACE_HEADERS } from './api'
import type { WorkspaceAssets } from '../types/cloudWorkspace'
import { platformBridge, updateNative } from '../../../packages/platform-bridge/src'
import {
  applyResults, emptySync, entityKey, opKey, receive, type Edit, type EntityType, type Operation, type Result,
  type SyncEntity, type SyncStore,
} from '../../../packages/sync-client/src/delta'
import { readPrivate, savePrivate, type PrivateRule } from './offlinePlaybook'
import { browserLocalDb } from './browserLocalDb'

export { appendEdits, applyResults, emptySync, entityKey, visibleEntities } from '../../../packages/sync-client/src/delta'
export type { Edit, EntityType, PendingEdit, SyncEntity, SyncStore } from '../../../packages/sync-client/src/delta'
type Payload = Record<string, unknown>

async function access<T>(name: 'workspace' | 'cache', key: string, fallback: () => T, update?: (value: T) => T) {
  const native = platformBridge()
  if (native) return updateNative(native, name, key, fallback, update)
  return browserLocalDb(name, key, fallback, update)
}

export const cached = <T>(key: string) => access<T | undefined>('cache', key, () => undefined)
export const cache = <T>(key: string, value: T) => access<T>('cache', key, () => value, () => value)
export const updateCache = <T>(key: string, fallback: () => T, update: (value: T) => T) => access('cache', key, fallback, update)
export const readSync = (owner: string, update?: (value: SyncStore) => SyncStore) => access('workspace', owner, emptySync, update)

export async function drain(owner: string, signal: AbortSignal) {
  const headers = { ...WORKSPACE_HEADERS, 'X-Workspace-User': owner }
  const options = { headers, signal, cache: 'no-store' as const }
  async function pull() {
    let more = true
    while (!signal.aborted && more) {
      const { cursor: after } = await readSync(owner)
      let page
      try {
        page = await requestJson<{ cursor: number; has_more: boolean; entities: SyncEntity[] }>(`/api/v1/sync/pull?since_rev=${after}`, options)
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
        selected.length = 0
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
          if (bytes + size > 1_800_000) return entry
          bytes += size
          selected.push(entry.op)
          return { ...entry, sent: true }
        })
        return store
      })
      if (!selected.length || signal.aborted) break
      const operations = await Promise.all(selected.map(async (op) => {
        if (op.entity_type !== 'PLAYBOOK') return op
        const draft = await readPrivate<PrivateRule>(owner, op.entity_id).catch(() => undefined)
        return draft ? { ...op, changes: { ...draft } } : undefined
      }))
      const missing = selected.filter((_, index) => !operations[index])
      if (missing.length) {
        await readSync(owner, (store) => applyResults(store, missing.map((op) => ({
          operation_id: op.operation_id, status: 'rejected', reason: 'The queued Playbook rule could not be read from the private vault.',
          conflicting_fields: [], entity: null,
        }))))
      }
      const batch = operations.filter((op) => op !== undefined)
      if (!batch.length) continue
      const response = await requestJson<{ results: Result[] }>('/api/v1/sync/push',
        { ...options, method: 'POST', body: JSON.stringify({ operations: batch }) })
      await readSync(owner, (store) => applyResults(store, response.results))
      const applied = new Set(response.results.filter((item) => item.status === 'applied').map((item) => item.operation_id))
      await Promise.allSettled(selected.filter((op) => op.entity_type === 'PLAYBOOK' && applied.has(op.operation_id))
        .map((op) => savePrivate(owner, op.entity_id, null)))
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
    add('WATCH_GROUP', id, { ...group, watch_order: items.map((item) => `${item.market}:${item.code}`) })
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
    if (Array.isArray(group.payload.watch_order)) {
      const rank = new Map(group.payload.watch_order.map((item, index) => [`${id}:${item}`, index]))
      ordered.sort((left, right) => (rank.get(left.entity_id) ?? Number.MAX_SAFE_INTEGER) - (rank.get(right.entity_id) ?? Number.MAX_SAFE_INTEGER))
    }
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
