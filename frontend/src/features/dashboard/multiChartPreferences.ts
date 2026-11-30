import { chartPeriods } from './chartPeriods'
import { GRID_KEY, localLayoutKey, parseWorkspaceSymbol, type WorkspaceSymbol } from './workspacePreferences'
import type { IndicatorPreferences } from '../../types/indicator'
import type { LayoutGrid } from '../../types/cloudWorkspace'
import type { Adjustment } from '../../types/research'

export const LAYOUTS = [1, 2, 4, 6, 8] as const
export type PaneCount = (typeof LAYOUTS)[number]
export type Pane = { symbol: WorkspaceSymbol | null; period: string; indicators?: IndicatorPreferences; ratio?: number; adjustment?: Adjustment }
export type GridPreferences = { count: PaneCount; crosshair: boolean; sharedAxis: boolean; linked: boolean; panes: Pane[] }
export const GRID_NAMES: Record<PaneCount, LayoutGrid> = { 1: '1x1', 2: '2x1', 4: '2x2', 6: '3x2', 8: '4x2' }
export const PANES_BY_GRID: Record<LayoutGrid, PaneCount> = { '1x1': 1, '2x1': 2, '2x2': 4, '3x2': 6, '4x2': 8 }
export const EMPTY_PREFERENCES: IndicatorPreferences = {}

const DEFAULTS: GridPreferences = {
  count: 1, crosshair: true, sharedAxis: false, linked: false,
  panes: ['60min', '15min', 'weekly', '30min', 'monthly', '5min', 'daily'].map((period) => ({ symbol: null, period })),
}

export function readGridPreferences(tab?: string): GridPreferences {
  try {
    const saved = JSON.parse(localStorage.getItem(localLayoutKey(GRID_KEY, tab)) ?? '{}')
    return {
      count: LAYOUTS.includes(saved.count) ? saved.count : DEFAULTS.count,
      crosshair: saved.crosshair !== false,
      sharedAxis: saved.sharedAxis === true,
      linked: saved.linked === true,
      panes: DEFAULTS.panes.map((fallback, index) => {
        const pane = saved.panes?.[index]
        const market = pane?.symbol?.market
        const symbol = ['CN', 'HK', 'US', 'CRYPTO'].includes(market) && typeof pane?.symbol?.code === 'string'
          ? parseWorkspaceSymbol(pane.symbol.code, market) : null
        return {
          symbol, period: chartPeriods(symbol ?? 'CN', true).includes(pane?.period) ? pane.period : fallback.period,
          indicators: pane?.indicators && typeof pane.indicators === 'object' ? pane.indicators : undefined,
          ratio: typeof pane?.ratio === 'number' && pane.ratio >= .45 && pane.ratio <= .9 ? pane.ratio : undefined,
          adjustment: pane?.adjustment === 'forward' || pane?.adjustment === 'unadjusted' ? pane.adjustment : undefined,
        }
      }),
    }
  } catch {
    return DEFAULTS
  }
}

export function saveGridPreferences(preferences: GridPreferences, tab?: string) {
  try {
    localStorage.setItem(localLayoutKey(GRID_KEY, tab), JSON.stringify(preferences))
  } catch {
    // A blocked local store does not affect the current layout.
  }
}
