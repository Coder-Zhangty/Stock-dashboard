import type { Timeframe } from '../features/dashboard/chartPeriods'
import type { WorkspaceSymbol } from '../features/dashboard/workspacePreferences'
import type { IndicatorParams } from './indicator'

export type Adjustment = 'forward' | 'unadjusted'
export type ScanOperator = 'gt' | 'gte' | 'lt' | 'lte' | 'true' | 'false'
export type ScanFactor = { indicator_id: string; plot_id: string; params: IndicatorParams; operator: ScanOperator; threshold: number }
export type ScanMatch = { market: WorkspaceSymbol['market']; symbol: string; name: string; confirmed_at: number; values: (number | boolean)[] }
export type ScanUpdate = { status: 'running' | 'done' | 'error'; total: number; processed: number; unavailable: number; matches: ScanMatch[]; message?: string }
export type ScanSelection = { row: ScanMatch; rows: ScanMatch[]; timeframe: Timeframe; factors: ScanFactor[] }

export type RadarEvent = {
  market: WorkspaceSymbol['market']; symbol: string; timestamp: number; kind: 'volume' | 'velocity' | 'breakout'
  close: number; volume_ratio: number | null; return_pct: number; level: number | null
}
type SectorPeer = { symbol: string; name: string; change_pct: number; amount: number; float_cap_cny: number | null }
export type RadarFeed = {
  updated_at: number | null; sectors_updated_at: number | null; requested: number; available: number; events: RadarEvent[]
  sectors: { sector: string; category: 'industry' | 'concept'; leader: SectorPeer; average_pct: number; advancing_pct: number; sample_size: number; laggards: SectorPeer[] }[]
}

export type TimelineEvent = {
  id: string; timestamp: number; bar_timestamp: number | null; precision: 'minute' | 'date'
  kind: 'earnings' | 'dividend' | 'split' | 'announcement' | 'macro'
  title: string; importance: 'high' | 'medium' | 'low'; source: string; url: string | null
  actual: number | null; estimate: number | null; revenue_actual: number | null; revenue_estimate: number | null
}
export type Timeline = {
  events: TimelineEvent[]; sources: string[]
  studies: { kind: string; completed: number; average_gap: number | null; fade_rate: number | null; median_five_day_return: number | null }[]
}
export type Attribution = { status: 'ok' | 'no_evidence' | 'unavailable'; summary: string; evidence: TimelineEvent[] }
