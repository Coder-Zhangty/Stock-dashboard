import type { KLineItem } from './index'
import type { Timeframe } from '../features/dashboard/chartPeriods'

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
  type: 'line' | 'histogram' | 'area' | 'band' | 'marker' | 'segments' | 'zones'
  pane: string
  color: string
  negative_color?: string
  graduated?: boolean
  separate_scale?: boolean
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
  short_name?: string
  aliases?: string[]
  tags?: string[]
  category?: 'Technicals' | 'Financials' | 'My Scripts' | 'Macro & EDB' | 'Sentiment'
  subcategory?: string
  provider?: string
  description?: string
  description_en?: string
  has_signals?: boolean
  markets?: Array<'CN' | 'HK' | 'US' | 'CRYPTO'>
  timeframes?: Timeframe[]
}

export interface IndicatorCatalogItem extends IndicatorManifest {
  name_zh: string
  inputs_schema: IndicatorInput[]
}

export type BandValue = { upper: number; lower: number }
export type StructureValue = { start: number; end: number; first: number; second: number }
export interface StructOverlayPayload {
  boxes: Array<{
    id: string
    start_ts: number
    end_ts: number | null
    top_price: number
    bottom_price: number
    fill_color: string
    border_color: string
    label?: string
  }>
  segments: Array<{
    id: string
    p1: { timestamp: number; price: number }
    p2: { timestamp: number; price: number }
    style: PlotSpec['lineStyle']
    color: string
    width: number
  }>
}
export type PlotValue = number | boolean | BandValue | StructureValue | null
export type PlotPayload = PlotSpec & { data: PlotValue[]; colors?: (string | null)[] }

export interface IndicatorPayload {
  indicator_id: string
  instance_id?: string
  name: string
  overlay: boolean
  inputs: IndicatorInput[]
  timestamps: number[]
  plots: PlotPayload[]
  source?: string
}

export interface IndicatorPreference {
  enabled: boolean
  indicatorId?: string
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

export type IndicatorWorkerBatch = {
  series: string
  intraday: boolean
  from: number
  bars: IndicatorBar[]
  studies: Array<Pick<IndicatorJob, 'job' | 'manifest' | 'params'>>
}
