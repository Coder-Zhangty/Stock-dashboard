import { useEffect, useMemo, useRef, useState } from 'react'
import type { UTCTimestamp } from 'lightweight-charts'
import { createDrawing, drawingPoints, DRAWING_TOOLS, readDrawings, saveDrawings, type Drawing, type DrawingTool } from '../../lib/chartDrawings'
import { useChatContext } from '../../contexts/ChatContext'
import { useCloudWorkspace } from '../../contexts/CloudWorkspaceContext'
import { requestJson } from '../../services/api'
import { entityKey } from '../../services/workspaceSync'
import type { Timeframe } from './chartPeriods'
import { workspaceSymbolKey, type WorkspaceSymbol } from './workspacePreferences'

export type DrawingObject = {
  drawing_id: string
  symbol: string
  market: WorkspaceSymbol['market']
  tool_type: (typeof DRAWING_TOOLS)[DrawingTool]
  points: { timestamp: number; price: number }[]
  style?: Drawing['style']
  label?: string
  visible_timeframes: Timeframe[]
  alert_enabled: boolean
}

const WRITE_HEADERS = { 'X-Workspace-Request': '1', 'Content-Type': 'application/json' }
const TOOLS = Object.fromEntries(Object.entries(DRAWING_TOOLS).map(([kind, name]) => [name, kind])) as Record<DrawingObject['tool_type'], DrawingTool>

function fromObject(value: DrawingObject): Drawing | undefined {
  const kind = TOOLS[value.tool_type]
  const geometry = kind && createDrawing(kind, value.points.map(({ timestamp, price }) => ({ time: (timestamp / 1000) as UTCTimestamp, price })))
  return geometry && { ...geometry, id: value.drawing_id, style: value.style, label: value.label, visible_timeframes: value.visible_timeframes, alert_enabled: value.alert_enabled }
}

export function toDrawingObject(symbol: WorkspaceSymbol, drawing: Drawing, id: string): DrawingObject {
  const points = drawingPoints(drawing)
  return {
    drawing_id: id, market: symbol.market, symbol: symbol.code, tool_type: DRAWING_TOOLS[drawing.kind],
    points: points.map(({ time, price }) => ({ timestamp: Math.round(time * 1000), price })),
    style: drawing.style, label: drawing.label, visible_timeframes: drawing.visible_timeframes ?? [], alert_enabled: drawing.alert_enabled ?? false,
  }
}

function legacyId(drawing: Drawing, index: number) {
  let hash = 2166136261
  for (const character of Array.from(JSON.stringify(drawing))) hash = Math.imul(hash ^ character.charCodeAt(0), 16777619)
  return `legacy_${(hash >>> 0).toString(16)}_${index}`
}

export function useWorkspaceDrawings(symbol: WorkspaceSymbol, migrate = true) {
  const { isLoggedIn } = useChatContext()
  const { subscribe, delta } = useCloudWorkspace()
  const key = workspaceSymbolKey(symbol)
  const { market, code } = symbol
  const query = new URLSearchParams({ market, symbol: code }).toString()
  const [drawings, setDrawings] = useState<Drawing[]>(() => isLoggedIn ? [] :
    readDrawings(key).map((drawing, index) => ({ ...drawing, id: drawing.id ?? legacyId(drawing, index) })))
  const [ready, setReady] = useState(!isLoggedIn)
  const [error, setError] = useState(false)
  const submitting = useRef(false)
  const [revision, setRevision] = useState(0)
  const imported = useRef(false)

  useEffect(() => subscribe((delta) => {
    if (delta.kind === 'drawings' && delta.resource === key || delta.kind === 'alerts') setRevision((value) => value + 1)
  }), [subscribe, key])

  useEffect(() => {
    if (!isLoggedIn) return
    let active = true
    const load = async () => {
      // Stable IDs and create-only writes make import safe across tabs and retries.
      const local = migrate && !imported.current ? readDrawings(key) : []
      for (const [index, drawing] of local.entries()) {
        if (!active) return
        const body = JSON.stringify(toDrawingObject({ market, code }, drawing, drawing.id ?? legacyId(drawing, index)))
        await requestJson('/api/drawings?create_only=true', { method: 'PUT', headers: WRITE_HEADERS, body })
      }
      if (active) imported.current = true
      const result = await requestJson<DrawingObject[]>(`/api/drawings?${query}`, { cache: 'no-store' })
      if (active) { setDrawings(result.flatMap((row) => fromObject(row) ?? [])); setReady(true); setError(false) }
    }
    void load().catch(() => { if (active) setError(true) })
    return () => { active = false }
  }, [isLoggedIn, key, query, market, code, revision, migrate])

  const synced = useMemo(() => {
    if (!delta?.store.initialized) return undefined
    return Object.values(delta.entities).filter((item) => item.entity_type === 'DRAWING' && item.payload
      && item.payload.market === market && item.payload.symbol === code).flatMap((item) => {
        const drawing = fromObject(item.payload as DrawingObject)
        if (!drawing) return []
        const cloudDrawing = drawings.find((value) => value.id === drawing.id)
        return { ...drawing, alert_enabled: cloudDrawing?.alert_enabled ?? drawing.alert_enabled }
      })
  }, [delta?.entities, delta?.store.initialized, market, code, drawings])
  const visible = synced ?? drawings
  const [saving, setSaving] = useState(false)
  const [writeError, setWriteError] = useState(false)
  async function write(drawing: Drawing, remove = false) {
    if (!(ready || synced) || submitting.current) return
    const id = drawing.id ?? (globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`)
    const next = remove ? visible.filter((item) => item.id !== id)
      : drawing.id ? visible.map((item) => item.id === drawing.id ? drawing : item) : [...visible, { ...drawing, id }]
    submitting.current = true
    setSaving(true)
    try {
      if (delta && synced) {
        const resource = `${key}:${id}`
        const original = delta.entities[entityKey('DRAWING', resource)]
        const value = remove ? null : toDrawingObject(symbol, drawing, id)
        const normalized = value && { ...value, label: value.label ?? '', style: value.style ?? { color: '#60a5fa', lineWidth: 1.5, lineStyle: 'solid' },
          alert_enabled: original?.payload?.alert_enabled ?? false }
        await delta.enqueue([{ kind: 'DRAWING', id: resource, value: normalized, before: original?.payload ?? null,
          revision: original?.revision }])
      } else if (isLoggedIn) {
        if (remove) await requestJson(`/api/drawings/${id}?${query}`, { method: 'DELETE', headers: WRITE_HEADERS })
        else await requestJson('/api/drawings', { method: 'PUT', headers: WRITE_HEADERS, body: JSON.stringify(toDrawingObject(symbol, drawing, id)) })
      } else if (!saveDrawings(key, next)) {
        throw new Error('Drawing storage is unavailable')
      }
      if (!synced) setDrawings(next)
      setError(false)
      setWriteError(false)
    } catch {
      setWriteError(true)
    } finally {
      submitting.current = false
      setSaving(false)
    }
  }

  async function removeAll() {
    if (!(ready || synced) || submitting.current || !visible.length) return
    submitting.current = true
    setSaving(true)
    try {
      if (delta && synced) {
        const ops = visible.flatMap(({ id }) => {
          if (!id) return []
          const resource = `${key}:${id}`
          const original = delta.entities[entityKey('DRAWING', resource)]
          return original ? [{ kind: 'DRAWING' as const, id: resource, value: null, before: original.payload, revision: original.revision }] : []
        })
        for (let index = 0; index < ops.length; index += 40) await delta.enqueue(ops.slice(index, index + 40))
      } else if (isLoggedIn) {
        const deleted = new Set<string>()
        try {
          for (const { id } of visible) if (id) {
            await requestJson(`/api/drawings/${id}?${query}`, { method: 'DELETE', headers: WRITE_HEADERS })
            deleted.add(id)
          }
        } finally { setDrawings((current) => current.filter((drawing) => !drawing.id || !deleted.has(drawing.id))) }
      } else if (saveDrawings(key, [])) setDrawings([])
      else throw new Error('Drawing storage is unavailable')
      setWriteError(false)
    } catch { setWriteError(true) }
    finally { submitting.current = false; setSaving(false) }
  }

  return { drawings: visible, write, removeAll, ready: synced !== undefined || ready, saving, error: writeError || synced === undefined && error,
    retry: () => { delta?.refresh(); setRevision((value) => value + 1) } }
}
