import type { Adjustment } from './research'
import type { Broker } from './trading'
import type { WatchlistItem } from './index'
import type { WorkspaceTier } from './auth'
import type { WorkspaceSymbol } from '../features/dashboard/workspacePreferences'
import type { Timeframe } from '../features/dashboard/chartPeriods'

export type LayoutGrid = '1x1' | '2x1' | '2x2' | '3x2' | '4x2'
export type IndicatorInstance = {
  instance_id: string
  indicator_id: string
  params: Record<string, number | boolean | string>
  colors: Record<string, string>
  enabled: boolean
}
export type WorkspacePane = {
  pane_index: number
  symbol: string | null
  market: WorkspaceSymbol['market']
  timeframe: Timeframe
  adjustment: Adjustment | null
  active_indicators: IndicatorInstance[]
  main_pane_ratio: number
}
export type WorkspaceLayout = {
  layout_grid: LayoutGrid
  panes: WorkspacePane[]
  crosshair: boolean
  shared_time_axis?: boolean
  symbol_link: boolean
  red_up: boolean
  show_volume: boolean
  chart_style: 'candles' | 'line'
}
export type LayoutSummary = { workspace_id: string; workspace_name: string; version: number; updated_at: number }
export type Snapshot = WorkspaceLayout & LayoutSummary & { user_id: string; tier: WorkspaceTier }
export type WatchGroup = { id: string; name: string; color: string; items: WatchlistItem[] }
export type TradePreferences = { broker: Broker; risk_percent: number }
export type WorkspaceAssets = { watch_groups: WatchGroup[]; favorite_indicators: string[]; trading: TradePreferences }
export type VersionedAssets = WorkspaceAssets & { version: number }
export type Quota = { panes: number; active_alerts: number; deep_agent_daily: number; concurrent_scans: number }
export type WorkspaceState = {
  cursor: number
  tier: WorkspaceTier
  quota: Quota
  layouts: LayoutSummary[]
  assets: VersionedAssets
  delta_sync?: boolean
  sync_region?: string | null
}
export type Delta = { cursor: number; kind: 'layout' | 'assets' | 'drawings' | 'scripts' | 'alerts' | 'tier' | 'ai_profiles'; resource: string }
export const AI_REMOTE_CHANGE = 'trade-ai-profiles-synced'
export type HistoryEntry = { version: number; updated_at: number; name: string }
export type ObjectVersion = HistoryEntry & { kind: 'drawings' | 'scripts'; resource: string; deleted: boolean }
