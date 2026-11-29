import type { Timeframe } from '../features/dashboard/chartPeriods'
import type { WorkspaceSymbol } from '../features/dashboard/workspacePreferences'

export type FlowBar = { timestamp: number; buy_vol: number; sell_vol: number; delta: number; cvd: number; divergence: 'bearish' | 'bullish' | null }
export type FlowPoint = { timestamp: number; bar_timestamp: number | null; price: number; buy_vol: number; sell_vol: number }
export type OrderFlow = { symbol: string; market: WorkspaceSymbol['market']; timeframe: Timeframe; source: string; method: 'aggressor' | 'quote_estimate' | 'minute_estimate' | 'minute_taker'; partial: boolean; bars: FlowBar[]; points: FlowPoint[] }
export type VolumeBin = { price_low: number; price_high: number; buy_vol: number; sell_vol: number; node_type: 'HVN' | 'LVN' | 'POC' | null }
export type VolumeProfile = { poc_price: number; vah_price: number; val_price: number; bins: VolumeBin[]
  method: OrderFlow['method'] | 'bar_estimate'; value_area: number; total_volume: number }
export type StrikeExposure = { strike: number; call_oi: number; put_oi: number; call_gex: number; put_gex: number }
export type OptionWall = { expiration: string; call_wall: number | null; put_wall: number | null; zero_gamma: number | null; max_pain: number; net_gex: number; strikes: StrikeExposure[] }
export type OptionWalls = { symbol: string; market: WorkspaceSymbol['market']; source: string; observed_at: number; spot: number; expirations: OptionWall[] }
export type ConePoint = { step: number; p25: number; p50_median: number; p75: number }
export type PatternMatch = { symbol: string; market: WorkspaceSymbol['market']; start: number; end: number; outcome_end: number; similarity: number; forward_return: number }
export type PatternMatching = {
  lookback_bars: number; forward_bars: number; top_matches_count: number; universe_size: number; query_end: number; last_price: number
  projection_cone: ConePoint[]; horizons: { forward_bars: number; win_rate_forward: number; median_return: number }[]; matches: PatternMatch[]
}
export type AgentRole = 'technical_agent' | 'fundamental_macro_agent' | 'red_team_risk_agent'
export type AgentReview = { role: AgentRole; bias: string; score: number | null; summary: string; invalidation_price: number | null; key_risks: string[] }
export type AgentUpdate = { role: AgentRole; review: AgentReview | null; error: string | null }
