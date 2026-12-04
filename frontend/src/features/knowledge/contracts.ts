import type { CanvasView } from '../../types/canvasAgent'
import type { Adjustment } from '../../types/research'

export type ScenarioId = 'bullish_success' | 'false_breakout_trap'
export type MicroBar = { t: number; o: number; h: number; l: number; c: number; v: number; rsi?: number;
  studies?: Record<string, number | null> }
export type Scenario = { title: string; step_interval_ms: number; bars: MicroBar[];
  annotations: { bar_index: number; type: 'callout' | 'warning'; text: string }[];
  key_levels: { type: 'entry' | 'stop_loss'; price: number; label: string; bar_index?: number }[] }
export type MicroScript = { default_scenario: ScenarioId; scenarios: Record<ScenarioId, Scenario> }
export type CardSummary = { card_id: string; card_type: 'INDICATOR' | 'PATTERN'; name_zh: string; name_en: string;
  category: string; subcategory: string; difficulty: string; tags: string[]; indicator_ids: string[] }
export type QuantSpec = { formula?: string; geometric_rules?: string; synergy_indicators: string[]; pitfalls: string[];
  entry_and_stop: { entry_trigger: string; invalidation_stop: string } }
export type KnowledgeCard = CardSummary & { intuitive_guide: { analogy: string; why_it_works: string; animation_script: MicroScript };
  quant_rag_spec: QuantSpec; provenance: string[] }
export type CatalogPage = { source: 'postgresql' | 'built_in'; total: number; counts: Record<CardSummary['card_type'], number>; items: CardSummary[] }

export type FactInput = CanvasView & { adjustment?: Adjustment; visible?: [number, number]; research_snapshot_id?: string;
  indicators: { instance_id: string; indicator_id: string; params: Record<string, string | number | boolean> }[] }
export type BarStatus = 'CONFIRMED_CLOSED' | 'PENDING_CLOSE' | 'UNVERIFIED'
export type Anchor = { id: string; label: string; value: number; timestamp: number; status: BarStatus; source: string;
  period_end?: string; currency?: string; unit?: string; method?: string }
export type Claim = { text: string; anchor_ids: string[]; card_ids: string[];
  comparisons: { left: string; operator: 'ABOVE' | 'BELOW' | 'EQUAL'; right: string }[];
  level_id?: string; trigger?: 'CLOSE_BELOW' | 'CLOSE_ABOVE' }
export type GroundedReport = {
  diagnosis: Claim[]; confluence: Claim[]; invalidation: Claim[]
  freshness: { computed_at: number; as_of_timestamp: number; latest_bar_status: BarStatus; last_confirmed_timestamp: number | null;
    latest_bar_close_at: number | null; source: string; adjustment: string; gaps: string[] }
  fact_sheet: { symbol: string; timeframe: string; anchors: Record<string, Anchor>; moving_average_alignment: string;
    active_indicators: { instance_id: string; name: string; indicator_id: string; status: string; issue?: string; timestamps: number[];
      plots: { plot_id: string; title: string; slope: string; reads: (Record<string, string | boolean> | null)[] }[] }[];
    detected_patterns: { card_id: string; pattern_id: string; status: BarStatus; anchor_bar_timestamp: number }[];
    recent_events: { kind: string; instance_id: string; timestamp: number; status: BarStatus }[];
    structural_levels: { profile_window: [number, number] | null } }
  knowledge: (CardSummary & { retrieval: string[]; quant_rag_spec: QuantSpec })[]
  retrieval: 'hybrid' | 'keyword_metadata' | 'built_in' | 'unavailable'
  mode: 'model' | 'deterministic'
  model: string | null; note: string | null
}
