import { useEffect, useRef, useState } from 'react'
import type { UTCTimestamp } from 'lightweight-charts'
import { DRAWING_TOOLS, readDrawings, saveDrawings, type Drawing, type DrawingPoint, type DrawingTool } from '../../lib/chartDrawings'
import { useChatContext } from '../../contexts/ChatContext'
import { requestJson } from '../../services/api'
import type { Timeframe } from './chartPeriods'
import { workspaceSymbolKey, type WorkspaceSymbol } from './workspacePreferences'

type DrawingObject = {
  drawing_id: string
  symbol: string
  market: WorkspaceSymbol['market']
  tool_type: (typeof DRAWING_TOOLS)[DrawingTool]
  points: { timestamp: number; price: number }[]
  style?: Drawing['style']
  visible_timeframes: Timeframe[]
  alert_enabled: boolean
}

const WRITE_HEADERS = { 'X-Workspace-Request': '1', 'Content-Type': 'application/json' }
const TOOLS = Object.fromEntries(Object.entries(DRAWING_TOOLS).map(([kind, name]) => [name, kind])) as Record<DrawingObject['tool_type'], DrawingTool>

function fromObject(value: DrawingObject): Drawing {
  const [start, end, third] = value.points.map(({ timestamp, price }) => ({ time: (timestamp / 1000) as UTCTimestamp, price }))
  const kind = TOOLS[value.tool_type]
  const geometry = kind === 'horizontal' ? { kind, start } : { kind, start, end, third }
  return { ...geometry, id: value.drawing_id, style: value.style, visible_timeframes: value.visible_timeframes, alert_enabled: value.alert_enabled }
}

function toObject(symbol: WorkspaceSymbol, drawing: Drawing, id: string): DrawingObject {
  const points = drawing.kind === 'horizontal' ? [drawing.start] : [drawing.start, drawing.end, drawing.third]
  return {
    drawing_id: id, market: symbol.market, symbol: symbol.code, tool_type: DRAWING_TOOLS[drawing.kind],
    points: points.filter((point): point is DrawingPoint => !!point).map(({ time, price }) => ({ timestamp: Math.round(time * 1000), price })),
    style: drawing.style, visible_timeframes: drawing.visible_timeframes ?? [], alert_enabled: drawing.alert_enabled ?? false,
  }
}

function legacyId(drawing: Drawing, index: number) {
  let hash = 2166136261
  for (const character of Array.from(JSON.stringify(drawing))) hash = Math.imul(hash ^ character.charCodeAt(0), 16777619)
  return `legacy_${(hash >>> 0).toString(16)}_${index}`
}

export function useWorkspaceDrawings(symbol: WorkspaceSymbol, migrate = true) {
  const { isLoggedIn } = useChatContext()
  const key = workspaceSymbolKey(symbol)
  const { market, code } = symbol
  const query = new URLSearchParams({ market, symbol: code }).toString()
  const [drawings, setDrawings] = useState<Drawing[]>(() => isLoggedIn ? [] :
    readDrawings(key).map((drawing, index) => ({ ...drawing, id: drawing.id ?? legacyId(drawing, index) })))
  const [ready, setReady] = useState(!isLoggedIn)
  const [error, setError] = useState(false)
  const submitting = useRef(false)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    if (!isLoggedIn) return
    let active = true
    const load = async () => {
      // Stable IDs and create-only writes make import safe across tabs and retries.
      const local = migrate ? readDrawings(key) : []
      for (const [index, drawing] of local.entries()) {
        if (!active) return
        const body = JSON.stringify(toObject({ market, code }, drawing, drawing.id ?? legacyId(drawing, index)))
        await requestJson('/api/drawings?create_only=true', { method: 'PUT', headers: WRITE_HEADERS, body })
      }
      const result = await requestJson<DrawingObject[]>(`/api/drawings?${query}`)
      if (active) { setDrawings(result.map(fromObject)); setReady(true); setError(false) }
    }
    void load().catch(() => { if (active) setError(true) })
    return () => { active = false }
  }, [isLoggedIn, key, query, market, code, revision, migrate])

  const [saving, setSaving] = useState(false)
  async function write(drawing: Drawing, remove = false) {
    if (!ready || submitting.current) return
    const id = drawing.id ?? (globalThis.crypto?.randomUUID?.() ?? `${Date.now()}_${Math.random().toString(36).slice(2)}`)
    const next = remove ? drawings.filter((item) => item !== drawing)
      : drawing.id ? drawings.map((item) => item.id === drawing.id ? drawing : item) : [...drawings, { ...drawing, id }]
    submitting.current = true
    setSaving(true)
    try {
      if (isLoggedIn) {
        if (remove) await requestJson(`/api/drawings/${id}?${query}`, { method: 'DELETE', headers: WRITE_HEADERS })
        else await requestJson('/api/drawings', { method: 'PUT', headers: WRITE_HEADERS, body: JSON.stringify(toObject(symbol, drawing, id)) })
      } else if (!saveDrawings(key, next)) {
        throw new Error('Drawing storage is unavailable')
      }
      setDrawings(next)
      setError(false)
    } catch {
      setError(true)
    } finally {
      submitting.current = false
      setSaving(false)
    }
  }

  return { drawings, write, ready, saving, error, retry: () => setRevision((value) => value + 1) }
}
