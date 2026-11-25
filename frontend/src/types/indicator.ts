import type { KLineItem } from './index'

export type ParamValue = number | string | boolean
export type IndicatorParams = Record<string, ParamValue>

export interface IndicatorInput {
  id: string
  label: string
  label_en: string
  type: 'int' | 'float' | 'bool' | 'select' | 'source'
  default: ParamValue
  min?: number
  max?: number
  step?: number
  options?: string[]
}

export interface PlotSpec {
  id: string
  title: string
  type: 'line' | 'histogram' | 'area' | 'band' | 'marker'
  pane: string
  color: string
  negative_color?: string
  graduated?: boolean
  lineWidth: number
  lineStyle: 'solid' | 'dotted' | 'dashed'
  position?: 'aboveBar' | 'belowBar'
  shape?: 'arrowUp' | 'arrowDown' | 'circle' | 'square'
  text?: string
}

export interface IndicatorManifest {
  indicator_id: string
  name: string
  name_en: string
  overlay: boolean
  inputs: IndicatorInput[]
  plots: PlotSpec[]
  execution: 'worker' | 'server'
  needs_volume: boolean
}

export type PlotValue = number | boolean | { upper: number; lower: number } | null
export type PlotPayload = PlotSpec & { data: PlotValue[]; colors?: (string | null)[] }

export interface IndicatorPayload {
  indicator_id: string
  name: string
  overlay: boolean
  inputs: IndicatorInput[]
  timestamps: number[]
  plots: PlotPayload[]
}

export interface IndicatorPreference {
  enabled: boolean
  params: IndicatorParams
  colors: Record<string, string>
}

export type IndicatorPreferences = Record<string, IndicatorPreference>

export type IndicatorBar = Pick<KLineItem, 'open' | 'high' | 'low' | 'close' | 'volume'> & { timestamp: number }

export interface IndicatorJob {
  job: number
  manifest: IndicatorManifest
  params: IndicatorParams
  bars: IndicatorBar[]
  intraday: boolean
}

export type IndicatorWorkerReply = { job: number } & ({ payload: IndicatorPayload } | { error: string })
