export type EntityType = 'WORKSPACE' | 'DRAWING' | 'WATCHLIST' | 'WATCH_GROUP' | 'SCRIPT' | 'PREFERENCES' | 'AI_PROFILE' | 'PLAYBOOK'
type Payload = Record<string, unknown>
export type SyncEntity = {
  entity_type: EntityType; entity_id: string; revision: number; cursor: number; updated_at: number
  is_deleted: boolean; payload: Payload | null
}
export type Operation = Pick<SyncEntity, 'entity_type' | 'entity_id'> & {
  operation_id: string; base_revision: number; changes: Payload; delete: boolean
}
export type Result = {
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

export const pushDebounceMs = 800
export const emptySync = (): SyncStore => ({ cursor: 0, initialized: false, entities: {}, outbox: [] })
export const entityKey = (kind: EntityType, id: string) => `${kind}:${id}`
export const opKey = (op: Operation) => entityKey(op.entity_type, op.entity_id)

export function fingerprint(value: unknown): string {
  return JSON.stringify(value, (_, item: unknown) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a.localeCompare(b))) : item,
  )
}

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
    const notBefore = Date.now() + pushDebounceMs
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

export function receive(store: SyncStore, entities: SyncEntity[]) {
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
