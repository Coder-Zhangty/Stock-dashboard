import { describe, expect, it } from 'vitest'
import { appendEdits, applyResults, emptySync, entityKey, visibleEntities, type SyncEntity } from './workspaceSync'

const key = entityKey('WATCH_GROUP', 'study')
const group = (payload: Record<string, unknown>, revision = 1): SyncEntity => ({
  entity_type: 'WATCH_GROUP', entity_id: 'study', revision, cursor: revision, updated_at: revision,
  payload, is_deleted: false,
})

describe('workspace outbox', () => {
  it('keeps required fields when coalescing changes to a group created offline', () => {
    const initial = { name: 'First name', color: '#332211' }
    const created = appendEdits(emptySync(), [{ kind: 'WATCH_GROUP', id: 'study', before: null, value: initial }])
    const changed = appendEdits(created, [{ kind: 'WATCH_GROUP', id: 'study', before: initial, value: { ...initial, name: 'New name' } }])
    expect(changed.outbox).toHaveLength(1)
    expect(changed.outbox[0].op.changes).toEqual({ name: 'New name', color: '#332211' })
    const removed = appendEdits(changed, [{ kind: 'WATCH_GROUP', id: 'study', before: initial, value: null }])
    expect(removed.outbox).toHaveLength(0)
  })

  it('drops a change reverted before the outbox was sent', () => {
    const initial = { name: 'Initial', color: '#332211' }
    const store = { ...emptySync(), entities: { [key]: group(initial) } }
    const edited = appendEdits(store, [{ kind: 'WATCH_GROUP', id: 'study', before: initial, value: { ...initial, name: 'Draft' } }])
    const undone = appendEdits(edited, [{ kind: 'WATCH_GROUP', id: 'study', before: { ...initial, name: 'Draft' }, value: initial }])
    expect(undone.outbox).toHaveLength(0)
  })

  it('keeps a later edit tied to its original revision when an ack includes unseen edits to the same field', () => {
    const initial = { name: 'Initial', color: '#332211' }
    const store = { ...emptySync(), entities: { [key]: group(initial) } }
    const first = appendEdits(store, [{ kind: 'WATCH_GROUP', id: 'study', before: initial, value: { ...initial, name: 'Draft' } }])
    const inFlight = first.outbox[0]
    inFlight.sent = true
    const local = { name: 'Draft', color: '#553311' }
    const second = appendEdits(first, [{ kind: 'WATCH_GROUP', id: 'study', before: { ...initial, name: 'Draft' }, value: local }])
    const receipt = { operation_id: inFlight.op.operation_id, status: 'applied' as const,
      conflicting_fields: [], reason: null, entity: group({ name: 'Draft', color: '#ffffff' }, 3) }
    const next = applyResults(second, [receipt])
    expect(next.outbox).toHaveLength(1)
    expect(next.outbox[0].after).toBeUndefined()
    expect(next.outbox[0].op.base_revision).toBe(1)
    expect(visibleEntities(next)[key].payload).toEqual(local)
  })
})
