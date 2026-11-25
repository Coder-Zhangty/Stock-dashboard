import { chartPeriods } from './chartPeriods'
import { parseWorkspaceSymbol, type WorkspaceSymbol } from './workspacePreferences'

export const LAYOUTS = [1, 2, 4, 6] as const
export type PaneCount = (typeof LAYOUTS)[number]
export type Pane = { symbol: WorkspaceSymbol | null; period: string }
type GridPreferences = { count: PaneCount; crosshair: boolean; linked: boolean; panes: Pane[] }

const KEY = 'trade-dashboard:chart-grid'
const DEFAULTS: GridPreferences = {
  count: 1, crosshair: true, linked: false,
  panes: ['60min', '15min', 'weekly', '30min', 'monthly'].map((period) => ({ symbol: null, period })),
}

export function readGridPreferences(): GridPreferences {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}')
    return {
      count: LAYOUTS.includes(saved.count) ? saved.count : DEFAULTS.count,
      crosshair: saved.crosshair !== false,
      linked: saved.linked === true,
      panes: DEFAULTS.panes.map((fallback, index) => {
        const pane = saved.panes?.[index]
        const market = pane?.symbol?.market
        const symbol = ['CN', 'HK', 'US', 'CRYPTO'].includes(market) && typeof pane?.symbol?.code === 'string'
          ? parseWorkspaceSymbol(pane.symbol.code, market) : null
        return { symbol, period: chartPeriods(symbol?.market ?? 'CN', true).includes(pane?.period) ? pane.period : fallback.period }
      }),
    }
  } catch {
    return DEFAULTS
  }
}

export function saveGridPreferences(preferences: GridPreferences) {
  try {
    localStorage.setItem(KEY, JSON.stringify(preferences))
  } catch {
    // A blocked local store does not affect the current layout.
  }
}
