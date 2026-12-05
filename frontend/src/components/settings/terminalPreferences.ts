import { type ChartPeriod, chartPeriods } from '../../features/dashboard/chartPeriods'
import type { WorkspaceSymbol } from '../../features/dashboard/workspacePreferences'

export const shortcuts = {
  research: ['Mod+K', 'Mod+Alt+R', 'off'],
  institutional: ['Mod+Shift+J', 'Mod+Alt+J', 'off'],
  symbol: ['Mod+Shift+K', 'Mod+Alt+S', 'off'],
  indicators: ['/', 'Mod+Alt+I', 'off'],
  settings: ['Mod+,', 'Mod+Alt+P', 'off'],
} as const
export type Shortcut = keyof typeof shortcuts
type ChartSettings = { period: ChartPeriod; shortcuts: Record<Shortcut, string> }
const defaults: ChartSettings = { period: 'daily', shortcuts: {
  research: 'Mod+K', institutional: 'Mod+Shift+J', symbol: 'Mod+Shift+K', indicators: '/', settings: 'Mod+,',
} }
const chartKey = 'trade-dashboard:chart-defaults'

export function chartDefaults(): ChartSettings {
  try {
    const saved = JSON.parse(localStorage.getItem(chartKey) ?? '{}') as Partial<ChartSettings>
    return { ...defaults, ...saved, shortcuts: { ...defaults.shortcuts, ...saved.shortcuts } }
  } catch { return defaults }
}

export function defaultPeriod(symbol: WorkspaceSymbol) {
  const period = chartDefaults().period
  return chartPeriods(symbol, true).includes(period) ? period : 'daily'
}

export const saveChartDefaults = (value: ChartSettings) => localStorage.setItem(chartKey, JSON.stringify(value))

export function matchesShortcut(event: KeyboardEvent, action: Shortcut) {
  if (event.defaultPrevented || event.repeat || event.isComposing || document.querySelector('dialog[open]')) return false
  if (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, [contenteditable="true"]')) return false
  const keys = chartDefaults().shortcuts[action].split('+')
  return keys.at(-1)?.toLowerCase() === event.key.toLowerCase() &&
    keys.includes('Mod') === (event.ctrlKey || event.metaKey) && keys.includes('Alt') === event.altKey &&
    keys.includes('Shift') === event.shiftKey
}

type AIStyle = { debate_depth: 0 | 1 | 2; report_style: 'standard' | 'brief' | 'structured'; auto_draw: boolean }
const aiKey = (owner: string) => `trade-dashboard:ai-style:${owner}`
const aiDefaults: AIStyle = { debate_depth: 0, report_style: 'standard', auto_draw: true }

export function readAIStyle(owner: string): AIStyle {
  try { return { ...aiDefaults, ...JSON.parse(localStorage.getItem(aiKey(owner)) ?? '{}') } }
  catch { return aiDefaults }
}

export const saveAIStyle = (owner: string, value: AIStyle) => localStorage.setItem(aiKey(owner), JSON.stringify(value))
