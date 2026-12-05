import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { toErrorMessage } from '../services/api'
import { appendEdits, drain, emptySync, entityKey, readSync, visibleEntities, type Edit, type EntityType, type SyncStore } from '../services/workspaceSync'
import { pushDebounceMs } from '../../../packages/sync-client/src/delta'

const ignore = () => {}

export function useDeltaWorkspace(owner: string | null, enabled: boolean) {
  const [store, setStore] = useState(emptySync)
  const [error, setError] = useState('')
  const channel = useRef<BroadcastChannel | null>(null)
  const wake = useRef(ignore)
  const pullNow = useRef(ignore)
  const force = useRef<(() => Promise<void>) | undefined>(undefined)
  const active = useRef(false)
  const notify = useCallback((kind: 'queued' | 'updated') => channel.current?.postMessage(kind), [])
  const refresh = useCallback(() => wake.current(), [])
  const catchUp = useCallback(() => pullNow.current(), [])
  const syncNow = useCallback(() => force.current?.() ?? Promise.resolve(), [])

  useEffect(() => {
    if (!owner || !enabled) return
    active.current = true
    const controller = new AbortController()
    const { signal } = controller
    let timer = 0
    let flight: Promise<void> | undefined
    const read = () => readSync(owner).then((value) => { if (!signal.aborted) setStore(value) })
      .catch((cause: unknown) => { if (!signal.aborted) setError(toErrorMessage(cause)) })
    function run() {
      if (!navigator.onLine || signal.aborted) return Promise.reject(new Error('Cloud sync is offline.'))
      flight ??= drain(owner!, signal).then(() => {
        if (!signal.aborted) setError('')
      }).catch((cause: unknown) => {
        if (!signal.aborted) setError(toErrorMessage(cause))
        throw cause
      }).finally(async () => {
        if (!signal.aborted) { await read(); notify('updated') }
        flight = undefined
      })
      return flight
    }
    function schedule() {
      clearTimeout(timer)
      timer = window.setTimeout(() => void run().catch(() => {}), pushDebounceMs)
    }
    wake.current = schedule
    pullNow.current = () => { void run().catch(() => {}) }
    force.current = async () => {
      clearTimeout(timer)
      if (flight) await flight.catch(() => {})
      await run()
    }
    if (typeof BroadcastChannel !== 'undefined') {
      channel.current = new BroadcastChannel(`trade-dashboard-sync:${owner}`)
      channel.current.onmessage = ({ data }) => {
        void read()
        if (data === 'queued') schedule()
      }
    }
    window.addEventListener('online', schedule)
    const poll = window.setInterval(schedule, 15_000)
    void read()
    void run().catch(() => {})
    return () => {
      active.current = false
      wake.current = ignore
      pullNow.current = ignore
      force.current = undefined
      controller.abort()
      clearTimeout(timer)
      clearInterval(poll)
      window.removeEventListener('online', schedule)
      channel.current?.close()
      channel.current = null
    }
  }, [owner, enabled, notify])

  const update = useCallback(async (change: (state: SyncStore) => SyncStore) => {
    if (!owner || !enabled || !active.current) throw new Error('Offline workspace is unavailable.')
    const next = await readSync(owner, change)
    if (active.current) setStore(next)
    notify('queued')
    refresh()
  }, [owner, enabled, notify, refresh])
  const enqueue = useCallback((edits: Edit[]) => update((state) => appendEdits(state, edits)), [update])
  const resolve = useCallback((kind: EntityType, id: string, keepLocal: boolean) => update((state) => {
    const key = entityKey(kind, id)
    const related = (entry: SyncStore['outbox'][number]) => entityKey(entry.op.entity_type, entry.op.entity_id) === key
    const local = visibleEntities(state)[key]
    const current = state.entities[key]
    const clean = { ...state, outbox: state.outbox.filter((entry) => !related(entry)) }
    if (!keepLocal || !local) return clean
    // A retry only reapplies fields the user edited, including fields in later dependent edits.
    const changes = Object.assign({}, ...state.outbox.filter(related).map(({ op }) => op.changes))
    return appendEdits(clean, [{ kind, id, before: current?.payload ?? null,
      value: local.is_deleted ? null : current?.payload ? { ...current.payload, ...changes } : local.payload,
      revision: current?.revision ?? 0 }])
  }), [update])

  const entities = useMemo(() => visibleEntities(store), [store])
  return useMemo(() => ({ enabled, store, entities, enqueue, resolve, refresh, catchUp, syncNow, error }),
    [enabled, store, entities, enqueue, resolve, refresh, catchUp, syncNow, error])
}
