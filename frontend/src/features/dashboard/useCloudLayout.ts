import { useCallback, useEffect, useRef, useState } from 'react'
import { useCloudWorkspace } from '../../contexts/CloudWorkspaceContext'
import { ApiError, toErrorMessage } from '../../services/api'
import { deleteLayout, fingerprint, getLayout, putLayout, readCloudDraft, restoreLayout, writeCloudDraft } from '../../services/cloudWorkspace'
import { entityKey } from '../../services/workspaceSync'
import type { Snapshot, WorkspaceLayout } from '../../types/cloudWorkspace'
import { GRID_NAMES, type PaneCount } from './multiChartPreferences'

type LocalSnapshot = Snapshot & { sync_revision?: number }

function snapshotContent(snapshot: LocalSnapshot): WorkspaceLayout {
  const { user_id, tier, workspace_id, workspace_name, version, updated_at, sync_revision, ...layout } = snapshot
  return { ...layout, shared_time_axis: layout.shared_time_axis ?? false }
}

const preferenceKey = (user: string) => `trade-dashboard:active-cloud-layout:${user}`
const draftKey = (snapshot: Snapshot) => `${snapshot.user_id}:layout:${snapshot.workspace_id}`
function selectedLayout(user: string) {
  try { return localStorage.getItem(preferenceKey(user)) ?? 'default' } catch { return 'default' }
}

export function useCloudLayout(draft: WorkspaceLayout, apply: (layout: WorkspaceLayout) => void, defaultName: string, localOnly = false) {
  const cloud = useCloudWorkspace()
  const { userId, state, reload: refreshCloud } = cloud
  const delta = cloud.delta
  const deltaRef = useRef(delta)
  deltaRef.current = delta
  const workspace = useRef(state)
  workspace.current = state
  const [active, setActive] = useState<LocalSnapshot>()
  const [status, setStatus] = useState<'loading' | 'saved' | 'pending' | 'saving' | 'conflict' | 'error'>('loading')
  const [error, setError] = useState('')
  const current = useRef<LocalSnapshot | undefined>(undefined)
  const latest = useRef({ draft, apply })
  latest.current = { draft, apply }
  const mounted = useRef(false)
  const busy = useRef(false)
  const fetching = useRef(0)
  const externalSnapshot = useRef<Snapshot | undefined>(undefined)
  const digest = fingerprint(draft)
  const deltaReady = !delta || delta.store.initialized

  const readLayout = useCallback(async (id: string): Promise<LocalSnapshot> => {
    const sync = deltaRef.current
    const state = workspace.current
    if (!sync || !state || !userId) return getLayout(id)
    const entity = sync.entities[entityKey('WORKSPACE', id)]
    if (!entity?.payload) throw new Error('This layout is no longer available.')
    const version = state.layouts.find((row) => row.workspace_id === id)?.version ?? 0
    return { ...entity.payload, version, user_id: userId, tier: state.tier, workspace_id: id,
      updated_at: entity.updated_at, sync_revision: entity.revision } as LocalSnapshot
  }, [userId])

  const writeLayout = useCallback(async (id: string, name: string, version: number, content: WorkspaceLayout, before?: LocalSnapshot) => {
    const sync = deltaRef.current
    const state = workspace.current
    if (!sync || !state || !userId) return putLayout(id, name, version, content)
    const revision = before?.sync_revision ?? 0
    await sync.enqueue([{ kind: 'WORKSPACE', id, revision, value: { ...content, workspace_name: name },
      before: before ? { ...snapshotContent(before), workspace_name: before.workspace_name } : null }])
    return { ...content, workspace_id: id, workspace_name: name, version, updated_at: Date.now(),
      user_id: userId, tier: state.tier, sync_revision: revision }
  }, [userId])

  const bind = useCallback((snapshot: LocalSnapshot, loadState: boolean) => {
    if (!mounted.current || snapshot.user_id !== userId) return
    current.current = snapshot
    if (loadState) latest.current.apply(snapshotContent(snapshot))
    setActive(snapshot)
    setStatus('saved')
    setError('')
    try { localStorage.setItem(preferenceKey(snapshot.user_id), snapshot.workspace_id) } catch { /* memory fallback */ }
  }, [userId])

  const fail = (cause: unknown) => {
    if (!mounted.current) return
    setError(toErrorMessage(cause))
    setStatus(cause instanceof ApiError && cause.status === 409 ? 'conflict' : 'error')
  }

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; busy.current = false; ++fetching.current }
  }, [])

  const ready = !!state
  useEffect(() => {
    if (localOnly || !userId || !ready || !deltaReady || current.current || busy.current || !state) return
    busy.current = true
    const generation = ++fetching.current
    const id = selectedLayout(userId)
    const local = deltaRef.current?.entities
    const choices = local ? Object.values(local).filter((item) => item.entity_type === 'WORKSPACE' && !item.is_deleted)
      .map((item) => item.entity_id) : state.layouts.map((item) => item.workspace_id)
    const selected = choices.includes(id) ? id : choices[0]
    const count = Math.min(latest.current.draft.panes.length, state.quota.panes) as PaneCount
    const seed = { ...latest.current.draft, layout_grid: GRID_NAMES[count], panes: latest.current.draft.panes.slice(0, count) }
    const defaultEntity = local?.[entityKey('WORKSPACE', 'default')]
    const seedId = defaultEntity?.is_deleted ? crypto.randomUUID() : 'default'
    const load = selected ? readLayout(selected) : writeLayout(seedId, defaultName, 0, seed)
      .catch((cause: unknown) => {
        if (cause instanceof ApiError && cause.status === 409) return getLayout('default')
        throw cause
      })
    void load.then((snapshot) => {
      if (fetching.current !== generation) return
      busy.current = false
      bind(snapshot, true)
      const saved = readCloudDraft<{ version: number; content: WorkspaceLayout }>(draftKey(snapshot))
      if (saved && fingerprint(saved.content) !== fingerprint(snapshotContent(snapshot))) {
        latest.current.apply(saved.content)
        if (saved.version !== snapshot.version) {
          setStatus('conflict')
          setError('Another device updated this layout.')
        }
      }
      if (!selected) void refreshCloud()
    }).catch((cause: unknown) => {
      if (fetching.current !== generation) return
      busy.current = false
      fail(cause)
    })
  }, [localOnly, userId, ready, deltaReady, state, bind, defaultName, refreshCloud, readLayout, writeLayout, active])

  const save = async (name = current.current?.workspace_name) => {
    const previous = current.current
    if (!previous || !name || busy.current) return false
    const content = latest.current.draft
    if (name === previous.workspace_name && fingerprint(content) === fingerprint(snapshotContent(previous))) return true
    busy.current = true
    setStatus('saving')
    try {
      const saved = await writeLayout(previous.workspace_id, name, previous.version, content, previous)
      bind(saved, false)
      writeCloudDraft(draftKey(saved), fingerprint(content) === fingerprint(latest.current.draft)
        ? undefined : { version: saved.version, content: latest.current.draft })
      if (!deltaRef.current) void refreshCloud()
      return true
    } catch (cause) {
      fail(cause)
      return false
    } finally {
      busy.current = false
    }
  }

  useEffect(() => {
    if (!active || digest === fingerprint(snapshotContent(active))) return
    if (status === 'conflict') {
      const previous = readCloudDraft<{ version: number }>(draftKey(active))
      writeCloudDraft(draftKey(active), { version: previous?.version ?? active.version, content: latest.current.draft })
      return
    }
    writeCloudDraft(draftKey(active), { version: active.version, content: latest.current.draft })
    if (busy.current || status === 'error') return
    if (delta) { void save(); return }
    setStatus('pending')
    const timeout = window.setTimeout(() => void save(), 800)
    return () => window.clearTimeout(timeout)
  }, [active, digest, status, !!delta])

  const load = async (id: string, discard = false) => {
    if (busy.current) return
    if (!discard && !(await save())) return
    busy.current = true
    setStatus('loading')
    try {
      if (discard && delta) await delta.resolve('WORKSPACE', id, false)
      const snapshot = discard && delta
        ? await readLayout(id).then((value) => {
          const canonical = delta.store.entities[entityKey('WORKSPACE', id)]
          return canonical?.payload ? { ...value, ...canonical.payload, sync_revision: canonical.revision } as LocalSnapshot : value
        })
        : await readLayout(id)
      if (discard) writeCloudDraft(draftKey(snapshot), undefined)
      bind(snapshot, true)
    } catch (cause) { fail(cause) } finally { busy.current = false }
  }

  useEffect(() => cloud.subscribe((event) => {
    if (delta) return
    const previous = current.current
    if (event.kind !== 'layout' || event.resource !== previous?.workspace_id || busy.current) return
    const generation = ++fetching.current
    void getLayout(previous.workspace_id).then((snapshot) => {
      if (fetching.current !== generation || current.current !== previous || snapshot.version <= previous.version) return
      if (busy.current) return
      if (fingerprint(latest.current.draft) !== fingerprint(snapshotContent(previous))) {
        setStatus('conflict')
        setError('Another device updated this layout.')
      } else bind(snapshot, true)
    }).catch((cause: unknown) => {
      if (fetching.current === generation && current.current === previous && !busy.current) fail(cause)
    })
  }), [cloud.subscribe, bind, !!delta])

  useEffect(() => {
    const previous = current.current
    if (!delta?.store.initialized || !previous || busy.current) return
    const entity = delta.entities[entityKey('WORKSPACE', previous.workspace_id)]
    if (!entity) return
    if (entity.is_deleted) {
      const fallback = Object.values(delta.entities).find((item) => item.entity_type === 'WORKSPACE' && !item.is_deleted)
      if (fallback) void readLayout(fallback.entity_id).then((snapshot) => bind(snapshot, true)).catch(fail)
      else {
        current.current = undefined
        setActive(undefined)
        setStatus('loading')
      }
      return
    }
    const version = state?.layouts.find((row) => row.workspace_id === previous.workspace_id)?.version ?? previous.version
    const received = externalSnapshot.current
    if (received?.workspace_id === previous.workspace_id) {
      if (version < received.version || entity.updated_at < received.updated_at) return
      externalSnapshot.current = undefined
    }
    const snapshot = { ...previous, ...entity.payload, version, updated_at: entity.updated_at || previous.updated_at,
      sync_revision: entity.revision } as LocalSnapshot
    if (fingerprint(latest.current.draft) !== fingerprint(snapshotContent(previous))) return
    const changed = fingerprint(snapshotContent(snapshot)) !== fingerprint(snapshotContent(previous))
    if (changed || snapshot.workspace_name !== previous.workspace_name || snapshot.version !== previous.version ||
        snapshot.sync_revision !== previous.sync_revision) bind(snapshot, changed)
  }, [delta?.entities, delta?.store.initialized, state?.layouts, bind, readLayout, active])

  const create = async (name: string) => {
    if (busy.current || !name.trim()) return
    busy.current = true
    const count = Math.min(latest.current.draft.panes.length, state?.quota.panes ?? 1) as PaneCount
    const layout = { ...latest.current.draft, layout_grid: GRID_NAMES[count], panes: latest.current.draft.panes.slice(0, count) }
    try {
      bind(await writeLayout(crypto.randomUUID(), name, 0, layout), true)
      if (!deltaRef.current) void refreshCloud()
    } catch (cause) { fail(cause) } finally { busy.current = false }
  }

  const restore = async (version: number) => {
    const previous = current.current
    if (!previous || busy.current || !(await save())) return
    if (delta?.store.outbox.some(({ op }) => op.entity_type === 'WORKSPACE' && op.entity_id === previous.workspace_id)) return
    busy.current = true
    try {
      const restored = await restoreLayout(previous.workspace_id, current.current!.version, version)
      if (delta) delta.refresh()
      else bind(restored, true)
      void refreshCloud()
    } catch (cause) { fail(cause) } finally { busy.current = false }
  }

  const remove = async () => {
    const previous = current.current
    if (!previous || busy.current || !state) return
    const fallback = layouts.find((item) => item.workspace_id !== previous.workspace_id)
    if (!fallback) return
    busy.current = true
    try {
      if (delta) {
        const entity = delta.entities[entityKey('WORKSPACE', previous.workspace_id)]
        await delta.enqueue([{ kind: 'WORKSPACE', id: previous.workspace_id, before: entity?.payload ?? null, value: null,
          revision: entity?.revision ?? 0 }])
      } else await deleteLayout(previous.workspace_id, previous.version)
      bind(await readLayout(fallback.workspace_id), true)
      if (!delta) void refreshCloud()
    } catch (cause) { fail(cause) } finally { busy.current = false }
  }

  const layouts = delta?.store.initialized ? Object.values(delta.entities)
    .filter((entity) => entity.entity_type === 'WORKSPACE' && entity.payload)
    .map((entity) => ({
      workspace_id: entity.entity_id, workspace_name: String(entity.payload?.workspace_name), updated_at: entity.updated_at,
      version: state?.layouts.find((row) => row.workspace_id === entity.entity_id)?.version ?? 0,
    })) : state?.layouts ?? []
  const queued = delta?.store.outbox.find(({ op }) => op.entity_type === 'WORKSPACE' && op.entity_id === active?.workspace_id)
  const acceptSnapshot = (snapshot: Snapshot) => {
    if (current.current?.workspace_id !== snapshot.workspace_id || current.current.version > snapshot.version) return
    ++fetching.current
    if (deltaRef.current) externalSnapshot.current = snapshot
    writeCloudDraft(draftKey(snapshot), undefined)
    bind(snapshot, true)
  }
  return { active, status: queued?.failure ? 'conflict' as const : queued && status === 'saved' ? 'pending' as const : status,
    error: queued?.failure?.reason ?? error, load, save, create, restore, remove, quota: state?.quota,
    maxPanes: state?.quota.panes ?? 1, layouts, acceptSnapshot }
}
