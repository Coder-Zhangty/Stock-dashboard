import type { Timeframe } from '../features/dashboard/chartPeriods'
import type { GeneratedSummary } from '../features/dashboard/useIndicatorStudio'
import type { DrawingObject } from '../features/dashboard/useWorkspaceDrawings'
import type { WorkspaceSymbol } from '../features/dashboard/workspacePreferences'
import type { IndicatorBar, IndicatorParams, PlotPayload } from './indicator'

export type CanvasView = { symbol: string; market: WorkspaceSymbol['market']; timeframe: Timeframe }
export type MountedIndicator = {
  instance_id: string
  indicator_id: string
  params: IndicatorParams
  colors: Record<string, string>
  timestamps: number[]
  plots: PlotPayload[]
  status: 'ready' | 'pending' | 'unavailable'
}
export type SemanticChart = {
  swings: { timestamp: number; price: number; kind: 'high' | 'low'; confirmed_at: number }[]
  indicators: { instance_id: string; events: string[]; directions: Record<string, string> }[]
}
export type CanvasContext = CanvasView & {
  pane: number
  source: string
  adjustment: 'forward' | 'unadjusted' | 'provider' | 'synthetic'
  volume_unit: 'shares' | 'base_asset' | 'provider' | 'none'
  visible: [number, number]
  bars: IndicatorBar[]
  indicators: MountedIndicator[]
  drawings: DrawingObject[]
  drawings_truncated: boolean
  semantic?: SemanticChart
}

export type CanvasAction =
  | { action_type: 'ADD_INDICATOR' | 'UPDATE_INDICATOR'; instance_id: string; indicator_id: string; params: IndicatorParams
      colors: Record<string, string>; title: string; script?: GeneratedSummary }
  | { action_type: 'REMOVE_INDICATOR'; instance_id: string; indicator_id: string; title: string }
  | { action_type: 'DRAW_SHAPE'; drawing: DrawingObject }
  | { action_type: 'SWITCH_VIEW'; view: CanvasView }

export type AgentChartResponse = {
  route_notice?: string
  auto_apply_drawings?: boolean
  message_id: string
  analysis_markdown: string
  evidence: {
    data_cutoff: number
    last_confirmed_open?: number
    last_confirmed_close?: number
    latest_is_confirmed: boolean
    gaps: string[]
  }
  transaction_id?: string
  undoable: boolean
  canvas_actions: CanvasAction[]
  offline: boolean
}
