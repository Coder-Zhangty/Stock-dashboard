import { requestJson, WORKSPACE_HEADERS } from './api'
import type { Snapshot } from '../types/cloudWorkspace'
import type { Broker } from '../types/trading'

export const AUTOPILOT = '/api/v1/autopilot'
export type Level = 'L1' | 'L2' | 'L3'
export type Policy = {
  autonomy_level: Level
  max_risk_per_trade_pct: string
  daily_max_drawdown_pct: string
  max_correlation_threshold: string
  cooldown_after_loss_minutes: number
  enabled_daemons: string[]
}
export type PolicyState = { configured: Policy; effective: Policy; version: number }
export type Capabilities = { enabled: boolean; risk_disclosure: string; risk_disclosure_text: string; passkey_available: boolean;
  daemon_available: boolean; playbook_available: boolean }
export type Draft = {
  draft_id: string; revision: number; status: 'STAGED_PENDING' | 'RULE_ARMED' | 'CONFIRMED_SENT' | 'REJECTED' | 'EXPIRED'
  market: string; symbol: string; broker: Broker; side: 'BUY' | 'SELL'; currency: string
  entry_price: number; stop_loss_price: number; take_profit_price: number
  recommended_qty: string; max_loss_amount: string; risk_reward_ratio: string | null
  risk_check_passed: boolean; risk_warnings: string[]
  risk_budget?: number; buying_power?: number; lot_size?: number
}
export type DraftPrice = 'entry_price' | 'stop_loss_price' | 'take_profit_price'
export type RulePreview = { token: string | null; backtest: { validated: boolean; confirmed_bars: number; triggers: number;
  completed_positions: number; net_result_per_unit: number } }
export type Receipt = {
  plan_id: string; intent_summary: string; autonomy_level_applied: Level; applied: boolean
  execution_steps_trace: { step: number; tool: string; status: string; result_count: number; reason?: string;
    coverage: { count?: number; unavailable?: number; excluded?: Record<string, number>; fanout_limit?: number } }[]
  candidates: { market: string; symbol: string; volume_ratio: number; call_wall_space_pct?: number; rank_score?: number }[]
  workspace_reconstruction: { layout_grid: string; snapshot?: Snapshot } | null
  staged_draft_orders: Draft[]; draft_specs: unknown[]
  empty_reasons: Record<string, number>; suggested_relaxations: string[]
  playbook_alignment_note?: string
  playbook_matches?: { market: string; symbol: string; matches: PlaybookMatch[] }[]
  historical_analogs?: { market: string; symbol: string; analogs: Analogs }[]
}
export type AppliedPlan = Pick<Receipt, 'plan_id' | 'intent_summary'> & { workspace_id: string | null }
export type Notice = { broker: Broker; trade_day: string; created_at: number }
export type Analogs = { top_matches_count: number; universe_size: number; earliest_sample?: number | null; requested_history_years?: number;
  horizons: {
  forward_bars: number; win_rate_forward: number; median_return: number }[] }
export type PlaybookMatch = { memory_id: string; memory_type: string; title: string; similarity: number;
  checks: { condition: string; observed: number | null; expected: number; state: string }[];
  historical: Record<string, unknown>; current: Record<string, unknown> }
export type Memory = { memory_id: string; memory_type: string; title: string; content_markdown: string;
  structured_conditions: Record<string, unknown>; market_context_snapshot: Record<string, unknown> }
export type SnapshotChart = {
  source: string; timeframe: string; bars: { timestamp: number; open: number; high: number; low: number; close: number }[];
  annotations: Record<string, number | null>; indicators: Record<string, number | boolean | null>
}
export type ResearchItem = { market: string; symbol: string; chart: SnapshotChart | null; flags?: string[];
  unlocks?: { name: string; event_date?: string }[]; fear_greed?: number | null; catalyst?: object | null }
export type IntelCard = {
  id: string; kind: string; priority: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL'; occurred_at: number;
  headline: string; summary?: string; market?: string; symbol?: string; original_thesis?: string; current_deviations?: string[];
  recommended_actions?: { action_id: string; action_type: string; label: string; target_price?: number }[];
  related?: ResearchItem[]; opportunities?: ResearchItem[]; risks?: ResearchItem[];
  related_reason?: string;
  release?: { actual?: number; consensus?: number; source: string; unit?: string }; surprise?: number | null;
  opening_gap?: number | null; options?: { value?: number; source: string };
  market_mappings?: { symbol: string; return_pct?: number | null; source?: string }[];
  edb?: { code: string; change_pct: number | null; source?: string }[];
  calendar?: { event_id: string; title: string; display_time?: string; display_date?: string }[];
  historical_analogs?: Analogs | null; playbook_matches?: PlaybookMatch[];
  audit?: { closed_trades: number; unverified_sentiment: number;
    chase: { overheated_count: number; comparison_count: number; win_rate: number | null; comparison_win_rate: number | null };
    after_loss: { exposed_count: number; comparison_count: number; drawdown_multiple: number | null };
    recommended_controls: { kind: string; label: string }[] }
}
export type Position = { position_id: string; broker: string; market: string; symbol: string; quantity: number; basis: number;
  status: string; opened_at: number; closed_at: number | null; mfe: number | null; mae: number | null;
  entry: TradeCapture; archive?: { entry: TradeCapture; exit: TradeCapture; comment: string; return_pct: number;
    mfe: number | null; mae: number | null; realized_pnl: number; classification: string; fees_verified: boolean } | null }
type TradeCapture = { chart?: SnapshotChart; intraday_chart?: SnapshotChart; stop?: number; target?: number; timing?: string;
  thesis?: string; fear_greed?: number | null; f10?: { flags: { id: string; status: string }[] } }

export function autopilot<T>(path: string, method = 'GET', payload?: object, signal?: AbortSignal) {
  return requestJson<T>(`${AUTOPILOT}/${path}`, {
    method, signal, cache: 'no-store', headers: WORKSPACE_HEADERS,
    body: payload === undefined ? undefined : JSON.stringify(payload),
  })
}
