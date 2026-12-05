import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError, refreshSession, SESSION_CHANGE, toErrorMessage } from '../services/api'
import { useDeltaWorkspace } from '../hooks/useDeltaWorkspace'
import { cache, cached, diffAssets, projectAssets } from '../services/workspaceSync'
import type { AlertNotice } from '../services/alertLinks'
import { platformBridge } from '../services/platformAccount'
import { getCloudState, openWorkspaceSocket, putAssets, readCloudDraft, writeCloudDraft } from '../services/cloudWorkspace'
import { AI_REMOTE_CHANGE, type Delta, type VersionedAssets, type WorkspaceAssets, type WorkspaceState } from '../types/cloudWorkspace'

type Listener = (delta: Delta) => void
type Sync = { connected: boolean; error: string | null; assetError: string | null; assetsDirty: boolean; latency?: number }
type Cloud = {
  userId: string | null
  state?: WorkspaceState
  assets?: VersionedAssets
  sync: Sync
  reload: () => Promise<void>
  syncNow: () => Promise<void>
  discardAssetDraft: () => Promise<void>
  editAssets: (mutate: (current: WorkspaceAssets) => WorkspaceAssets) => void
  subscribe: (listener: Listener) => () => void
  delta: ReturnType<typeof useDeltaWorkspace> | null
  notice?: AlertNotice
  noticeCount: number
  dismissNotice: () => void
}

const initialSync = { connected: false, error: null, assetError: null, assetsDirty: false }
const idle = async () => {}
const CloudContext = createContext<Cloud>({
  userId: null, sync: initialSync, reload: idle, syncNow: idle, discardAssetDraft: idle, editAssets: () => {}, subscribe: () => () => {},
  delta: null, noticeCount: 0, dismissNotice: () => {},
})

export const useCloudWorkspace = () => useContext(CloudContext)

export function CloudWorkspaceProvider({ userId, children }: { userId: string | null; children: ReactNode }) {
  const [state, setState] = useState<WorkspaceState>()
  const [draft, setDraft] = useState<VersionedAssets>()
  const [sync, setSync] = useState<Sync>(initialSync)
  const [notices, setNotices] = useState<AlertNotice[]>([])
  const delta = useDeltaWorkspace(userId, state?.delta_sync === true)
  const audio = useRef<AudioContext | null>(null)
  const listeners = useRef(new Set<Listener>())
  const latest = useRef<WorkspaceState | undefined>(undefined)
  const pending = useRef<VersionedAssets | undefined>(undefined)
  const loading = useRef(0)
  const mounted = useRef(false)
  const assetBusy = useRef(false)
  const [saveCycle, setSaveCycle] = useState(0)
  const draftKey = `${userId}:assets`
  const recovered = useRef(false)

  const reload = useCallback(async (strict = false) => {
    if (!userId) return
    const index = ++loading.current
    try {
      const started = performance.now()
      const result = await getCloudState()
      const latency = Math.round(performance.now() - started)
      if (!mounted.current || index !== loading.current) return
      if (!recovered.current) {
        recovered.current = true
        const saved = readCloudDraft<VersionedAssets>(draftKey)
        if (saved) {
          pending.current = saved
          setDraft(saved)
          setSync((old) => ({ ...old, assetsDirty: true, assetError: saved.version === result.assets.version ? null : 'conflict' }))
        }
      }
      latest.current = result
      setState(result)
      if (result.delta_sync) void cache(`${userId}:workspace`, result).catch(() => {})
      setSync((previous) => ({ ...previous, error: null, latency }))
    } catch (error) {
      if (!latest.current && !(error instanceof ApiError && (error.status === 401 || error.status === 409))) {
        const saved = await cached<WorkspaceState>(`${userId}:workspace`).catch(() => undefined)
        if (saved && mounted.current && index === loading.current) {
          latest.current = saved
          setState(saved)
        }
      }
      if (mounted.current && index === loading.current) setSync((previous) => ({ ...previous, error: toErrorMessage(error) }))
      if (strict) throw error
    }
  }, [userId, draftKey])

  useEffect(() => {
    mounted.current = true
    void reload()
    const online = () => void reload()
    window.addEventListener('online', online)
    return () => { mounted.current = false; ++loading.current; window.removeEventListener('online', online) }
  }, [reload])

  const startAt = useRef<number | null>(null)
  if (state && startAt.current == null) startAt.current = state.cursor
  const ready = startAt.current !== null
  const supportsDelta = state?.delta_sync === true

  useEffect(() => {
    if (!supportsDelta) return
    const enableAudio = () => {
      if (!window.AudioContext) return
      const context = audio.current ?? new AudioContext()
      audio.current = context
      void context.resume().catch(() => {})
    }
    window.addEventListener('pointerdown', enableAudio, { once: true })
    return () => {
      window.removeEventListener('pointerdown', enableAudio)
      void audio.current?.close().catch(() => {})
      audio.current = null
    }
  }, [supportsDelta])

  useEffect(() => {
    if (!userId || !ready) return
    let cursor = startAt.current ?? 0
    let socket: WebSocket
    let timer: number
    let attempts = 0
    let stopped = false
    const seen = new Set<string>()
    const foreground = () => !document.hidden && document.hasFocus()
    const presence = () => {
      if (supportsDelta && socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'PRESENCE', foreground: foreground() }))
    }
    function connect() {
      if (stopped || !userId) return
      socket = openWorkspaceSocket(cursor, userId, supportsDelta)
      socket.onopen = () => {
        setSync((old) => ({ ...old, connected: true }))
        window.dispatchEvent(new CustomEvent(AI_REMOTE_CHANGE, { detail: userId }))
        presence()
        delta.catchUp()
      }
      socket.onmessage = ({ data }) => {
        const message = JSON.parse(data) as Delta | AlertNotice | { type: 'SYNC_DELTA_AVAILABLE' | 'AI_PROFILE_SYNCED'; cursor: number }
          | { type: 'SYNC_DELTA'; latest_rev: number }
        if ('type' in message) {
          if (message.type === 'SYNC_DELTA_AVAILABLE' || message.type === 'SYNC_DELTA') delta.catchUp()
          if (message.type === 'AI_PROFILE_SYNCED') {
            cursor = Math.max(cursor, message.cursor)
            startAt.current = cursor
            window.dispatchEvent(new CustomEvent(AI_REMOTE_CHANGE, { detail: userId }))
            for (const listener of listeners.current) listener({ cursor, kind: 'ai_profiles', resource: '' })
          }
          if ((message.type === 'ALERT_TRIGGERED' || message.type === 'AUTOPILOT_NOTICE') && foreground()) {
            if (!seen.has(message.event_id)) {
              seen.add(message.event_id)
              if (seen.size > 100) seen.delete(seen.values().next().value!)
              setNotices((current) => [...current.slice(-199), message])
              const bridge = platformBridge()
              if (bridge) {
                const delivery = socket
                void bridge.pushNotification.show(message).then((shown) => {
                  if (shown && delivery.readyState === WebSocket.OPEN)
                    delivery.send(JSON.stringify({ type: message.type === 'AUTOPILOT_NOTICE' ? 'AUTOPILOT_ACK' : 'ALERT_ACK', event_id: message.event_id }))
                }).catch(() => {})
              } else if (message.type === 'ALERT_TRIGGERED') {
                socket.send(JSON.stringify({ type: 'ALERT_ACK', event_id: message.event_id }))
              }
              const context = audio.current
              if (context?.state === 'running') {
                const tone = context.createOscillator()
                const gain = context.createGain()
                tone.frequency.value = 880
                gain.gain.setValueAtTime(.15, context.currentTime)
                gain.gain.exponentialRampToValueAtTime(.001, context.currentTime + .35)
                tone.connect(gain).connect(context.destination)
                tone.start()
                tone.stop(context.currentTime + .36)
              }
            }
          }
          return
        }
        cursor = Math.max(cursor, message.cursor)
        startAt.current = cursor
        attempts = 0
        if (['layout', 'assets', 'tier'].includes(message.kind)) void reload()
        for (const listener of listeners.current) listener(message)
      }
      socket.onclose = ({ code }) => {
        if (stopped) return
        setSync((old) => ({ ...old, connected: false }))
        if (code === 4401) void refreshSession().then((valid) => {
          if (!valid) window.dispatchEvent(new Event(SESSION_CHANGE))
        }).catch(() => {})
        timer = window.setTimeout(connect, Math.min(15_000, 1_000 * 2 ** Math.min(attempts++, 4)))
      }
    }
    const heartbeat = window.setInterval(presence, 12_000)
    document.addEventListener('visibilitychange', presence)
    window.addEventListener('focus', presence)
    window.addEventListener('blur', presence)
    connect()
    return () => {
      stopped = true
      window.clearTimeout(timer)
      window.clearInterval(heartbeat)
      document.removeEventListener('visibilitychange', presence)
      window.removeEventListener('focus', presence)
      window.removeEventListener('blur', presence)
      socket?.close()
    }
  }, [userId, ready, reload, supportsDelta, delta.catchUp])

  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener)
    return () => { listeners.current.delete(listener) }
  }, [])

  const projected = useMemo(() => state?.assets && supportsDelta && delta.store.initialized
    ? { ...projectAssets(state.assets, delta.entities), version: state.assets.version }
    : undefined, [state?.assets, supportsDelta, delta.store.initialized, delta.entities])

  const editAssets = useCallback((update: (current: WorkspaceAssets) => WorkspaceAssets) => {
    if (projected && !pending.current) {
      const edits = diffAssets(projected, update(projected), delta.store)
      void delta.enqueue(edits).catch((error: unknown) => setSync((old) => ({ ...old, assetError: toErrorMessage(error) })))
      return
    }
    const base = pending.current ?? latest.current?.assets
    if (!base) return
    const next = { ...update(base), version: base.version }
    pending.current = next
    writeCloudDraft(draftKey, next)
    setDraft(next)
    setSync((old) => ({ ...old, assetError: null, assetsDirty: true }))
  }, [draftKey, projected, delta.store, delta.enqueue])

  const discardAssetDraft = async () => {
    if (assetBusy.current) return
    pending.current = undefined
    writeCloudDraft(draftKey, undefined)
    setDraft(undefined)
    setSync((old) => ({ ...old, assetError: null, assetsDirty: false }))
    await reload()
  }

  useEffect(() => {
    if (!draft || assetBusy.current || sync.assetError) return
    const timer = window.setTimeout(async () => {
      if (assetBusy.current || pending.current !== draft) return
      assetBusy.current = true
      try {
        const saved = await putAssets(draft)
        if (!mounted.current) return
        const current = latest.current
        if (current && saved.version >= current.assets.version) {
          latest.current = { ...current, assets: saved }
          setState(latest.current)
        }
        const next = pending.current === draft ? undefined : pending.current && { ...pending.current, version: saved.version }
        pending.current = next
        writeCloudDraft(draftKey, next)
        setDraft(next)
        setSync((old) => ({ ...old, assetError: null, assetsDirty: !!next }))
      } catch (error) {
        if (mounted.current) setSync((old) => ({ ...old,
          assetError: error instanceof ApiError && error.status === 409 ? 'conflict' : toErrorMessage(error),
        }))
      } finally {
        assetBusy.current = false
        if (mounted.current) setSaveCycle((old) => old + 1)
      }
    }, 800)
    return () => window.clearTimeout(timer)
  }, [draft, saveCycle, sync.assetError, draftKey])

  const synchronized = { ...sync, assetsDirty: sync.assetsDirty || delta.store.outbox.some(({ op }) =>
    ['WATCH_GROUP', 'WATCHLIST', 'PREFERENCES'].includes(op.entity_type)) }
  return <CloudContext.Provider value={{ userId, state, assets: draft ?? projected ?? state?.assets, sync: synchronized,
     reload, syncNow: async () => {
       if (supportsDelta) await delta.syncNow()
       await reload(true)
     }, discardAssetDraft, editAssets, subscribe, delta: supportsDelta ? delta : null,
    notice: notices[0], noticeCount: notices.length, dismissNotice: () => setNotices((current) => current.slice(1))
  }}>{children}</CloudContext.Provider>
}
