import { authenticateWebSocket, getApiBaseUrl, requestJson, WORKSPACE_HEADERS } from './api'
import type { WorkspaceLayout, Snapshot, VersionedAssets, WorkspaceState, HistoryEntry, ObjectVersion } from '../types/cloudWorkspace'

const ROOT = '/api/cloud-workspace'
const fresh = { cache: 'no-store' as const }
export const getCloudState = () => requestJson<WorkspaceState>(ROOT, fresh)
export const getLayout = (id: string) => requestJson<Snapshot>(`${ROOT}/layouts/${id}`, fresh)

function write<T>(path: string, method: string, body?: object) {
  return requestJson<T>(`${ROOT}${path}`, { method, headers: WORKSPACE_HEADERS, body: body && JSON.stringify(body), ...fresh })
}

export const putLayout = (id: string, workspace_name: string, version: number, layout: WorkspaceLayout) =>
  write<Snapshot>(`/layouts/${id}`, 'PUT', { ...layout, workspace_name, version })

export const deleteLayout = (id: string, version: number) => write<void>(`/layouts/${id}?version=${version}`, 'DELETE')
export const putAssets = (data: VersionedAssets) => write<VersionedAssets>('/assets', 'PUT', data)
export const revisionHistory = (path: string) => requestJson<HistoryEntry[]>(`${ROOT}${path}/history`, fresh)
export const objectHistory = (kind: ObjectVersion['kind']) => requestJson<ObjectVersion[]>(`${ROOT}/objects/${kind}/history`, fresh)
export const restoreLayout = (id: string, version: number, target_version: number) =>
  write<Snapshot>(`/layouts/${id}/restore`, 'POST', { version, target_version })
export const restoreAssets = (version: number, target_version: number) =>
  write<VersionedAssets>('/assets/restore', 'POST', { version, target_version })
export const restoreObject = (row: ObjectVersion, version: number) =>
  write<void>(`/objects/${row.kind}/restore?${new URLSearchParams({ resource: row.resource })}`, 'POST',
    { version, target_version: row.version })

export function openWorkspaceSocket(cursor: number, owner: string, delta = false) {
  const server = new URL(getApiBaseUrl() || '/', window.location.origin)
  server.protocol = server.protocol === 'https:' ? 'wss:' : 'ws:'
  server.pathname = `${server.pathname.replace(/\/$/, '')}${ROOT}/socket`
  server.search = new URLSearchParams({ after: String(cursor), owner }).toString()
  if (delta) server.searchParams.set('delta', 'true')
  const socket = new WebSocket(server)
  socket.addEventListener('open', () => authenticateWebSocket(socket), { once: true })
  return socket
}

// Stable fingerprints compare server data with the same draft written from React state.
export function fingerprint(value: unknown): string {
  return JSON.stringify(value, (_, item: unknown) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a.localeCompare(b))) : item,
  )
}

export function readCloudDraft<T>(key: string): T | undefined {
  try { return JSON.parse(sessionStorage.getItem(`trade-dashboard:cloud-draft:${key}`) ?? 'null') ?? undefined }
  catch { return undefined }
}

export function writeCloudDraft(key: string, value: unknown) {
  try {
    const scoped = `trade-dashboard:cloud-draft:${key}`
    if (value === undefined) sessionStorage.removeItem(scoped)
    else sessionStorage.setItem(scoped, JSON.stringify(value))
  } catch { /* the live draft remains in React state */ }
}
