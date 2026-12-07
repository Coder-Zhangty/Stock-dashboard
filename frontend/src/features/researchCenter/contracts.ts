import { useEffect, useState } from 'react'
import { ApiError, requestJson, toErrorMessage } from '../../services/api'
import type { WorkspaceSymbol } from '../dashboard/workspacePreferences'
import { viewForFutu } from '../dashboard/futuSymbols'

export const RESEARCH_API = '/api/v1/research-center'
export const INSTITUTIONAL_API = '/api/v1/institutional'
export const MODULES = ['f10', 'calendar', 'screen', 'macro', 'institutional', 'sentiment', 'portfolio', 'research_library',
  'daily_review', 'industry_workflow', 'archive'] as const
export type Module = typeof MODULES[number]
export type Market = 'CN' | 'HK' | 'US'
export type Target = { market: Market; code: string }
export type ArchiveKind = 'company' | 'debate' | 'event_study' | 'backtest' | 'note' | 'criterion'
export type ArchiveEntry = {
  record_id: string; kind: ArchiveKind; created_at: string; status: string; tags: string[]
  market: Market | null; code: string | null; title: string | null; topic: string | null; archive_removed_reason: string | null
}
export type Coverage = { state: string; source: string; reason?: string | null; data_as_of?: string | null }
export type Company = Target & { name: string; currency: string; industry?: string; industry_id?: string; industry_system?: string; description?: string }
export type Observation = {
  metric_id: string; value?: string | null; unit: 'currency' | 'per_share' | 'percent' | 'multiple'; currency?: string
  source: string; published_at?: string; published_date?: string; available_at?: string; period_end?: string; period_start?: string; valuation_date?: string
  standard?: string; revision?: string; method?: string; reason?: string
}
export type Capabilities = {
  features: Record<Exclude<Module, 'archive'>, boolean>
  markets: Record<Market, { financials: boolean; filings: boolean; availability: string }>
  report_markets: Market[]
  screen_explain?: boolean
  industry_workflow?: boolean
  earnings_preview?: boolean
  workflow?: { api_version: number; enabled: boolean; archive?: boolean; markets: Market[]; event_study_markets?: Market[];
    model_analysis?: boolean; debate?: boolean; share_cards?: boolean; document_model?: boolean; document_ocr?: boolean
    document_embeddings?: boolean
    criteria?: boolean; criteria_push?: boolean
    backtest_markets?: Market[]; backtest_model?: boolean; unlock_study?: boolean; reason?: string | null }
}
export type Summary = {
  instrument: Company; as_of: string; snapshot_id: string; financials: Observation[]; valuation: Observation[]
  coverage: Record<string, Coverage>
  overview?: { periods: StatementPeriod[]; flags: { id: string; evidence: Observation[] }[]; pe_reason?: string }
}
export type Page<T> = { items: T[]; total: number; cursor?: string | null }
export type StatementPeriod = { period_end: string; observations: Observation[] }
export type Period = 'quarter' | 'semiannual' | 'annual'
export type FinancialPeriod = Exclude<Period, 'semiannual'> | 'ttm'
export type Statement = 'income' | 'balance' | 'cash_flow'
export type Valuation = { points: { date: string; observations: Observation[] }[]; coverage: Coverage }
export type FilingCategory = 'periodic' | 'earnings' | 'payout' | 'ownership' | 'other'
export type Filing = { id: string; title: string; url: string; kind: string; source: string; published_date: string;
  published_at?: string; period_end?: string; amended: boolean; category: FilingCategory; session_date?: string; summary: string }
export type Compare = { as_of: string; comparable: Record<string, boolean>; industry_medians?: Record<string,
  { value: string; count: number; currency?: string; unit: Observation['unit'] }>; rows: {
  instrument: Company; metrics: Record<string, Observation>; trends: StatementPeriod[]; coverage: Record<string, Coverage>
}[] }
export type EventRow = {
  event_id: string; title: string; kind: string; region: Market; source: string; url?: string; status: string
  display_date: string; display_time?: string; instrument?: Target; occurred_at?: string; occurred_date?: string
  report_period?: string; actual?: string; estimate?: string; previous?: string; unit?: string
  chart_date?: string; filing_returns?: { before?: number; after?: number; source: string }
}
export type SeriesInfo = {
  id: string; title: string; frequency: 'daily' | 'monthly' | 'quarterly'; unit: string; source: string; region: Market
  seasonal_adjustment?: string; vintage: string; url: string
}
export type MacroSeries = { series: SeriesInfo; points: {
  period_start: string; value: string; percentile_3y?: string; sample_size: number; published_date?: string; available_at?: string
}[]; coverage: Coverage }
export type Industry = { id: string; name: string; system: string; symbols: (Target & { name: string })[] }

export const TARGET_KEY = (symbol: Target) => `${symbol.market}:${symbol.code}`
export const isTarget = (symbol: WorkspaceSymbol): symbol is WorkspaceSymbol & Target =>
  !symbol.expression && (symbol.market === 'CN' || symbol.market === 'US' || symbol.market === 'HK') && !symbol.code.startsWith('^')
export const isStockTarget = (symbol: WorkspaceSymbol, kind?: string): symbol is WorkspaceSymbol & Target =>
  isTarget(symbol) && (!kind || kind === 'STOCK')
export function f10Target(symbol: WorkspaceSymbol, kind?: string): Target | undefined {
  if (isStockTarget(symbol, kind)) return symbol
  if (symbol.market !== 'FUTU' || symbol.expression || kind !== 'STOCK') return undefined
  const mapped = viewForFutu({ code: symbol.code, sec_type: kind })
  return isStockTarget(mapped, kind) ? mapped : undefined
}
export const INSTRUMENT = (symbol: Target) => `${RESEARCH_API}/instruments/${symbol.market}/${encodeURIComponent(symbol.code)}`

export function researchModuleEnabled(capabilities: Capabilities, module: Module) {
  if (module === 'archive') return !!capabilities.workflow?.archive
  if (module === 'industry_workflow') return !!capabilities.industry_workflow
  return capabilities.features[module]
}

export function useResource<T>(url: string | null, revision = 0, privateRead = false) {
  const key = url ? `${url}:${revision}` : ''
  const [result, setResult] = useState<{ key: string; data?: T; error?: string; status?: number }>()
  useEffect(() => {
    if (!url) return
    const request = new AbortController()
    void requestJson<T>(url, { signal: request.signal, ...(privateRead ? { cache: 'no-store' } : {}) }).then((data) => {
      if (!request.signal.aborted) setResult({ key, data })
    }).catch((error: unknown) => {
      if (!request.signal.aborted) setResult({ key, error: toErrorMessage(error), status: error instanceof ApiError ? error.status : undefined })
    })
    return () => request.abort()
  }, [key, url, privateRead])
  return result?.key === key ? result : undefined
}

export function usePrivateResource<T>(url: string | null, revision = 0) {
  return useResource<T>(url, revision, true)
}

export function useResearchCapabilities() {
  return useResource<Capabilities>(`${RESEARCH_API}/capabilities`)
}
