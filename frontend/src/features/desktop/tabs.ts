import { chartPeriods } from '../dashboard/chartPeriods'
import { parseWorkspaceSymbol, type WorkspaceSymbol } from '../dashboard/workspacePreferences'
import type { WorkspacePanel } from '../dashboard/components/WorkspaceSidebar'
import type { IndicatorPreferences } from '../../types/indicator'
import type { ArtworkHint } from '../dashboard/instrumentArtwork'
import { MODULES, type EventRow, type Module } from '../researchCenter/contracts'

export type Page = {
  view: 'chart' | 'screener' | 'detail'
  stock: WorkspaceSymbol
  period?: string
  scanIndicator?: string
  screenerTab?: 'watchlist' | 'scan'
  initialPanel?: WorkspacePanel
  initialKnowledge?: boolean
  initialResearch?: Module
  chartRequest?: { period?: string; indicators?: IndicatorPreferences; alert?: { timestamp: number; event?: string }; researchEvent?: EventRow }
}

export type DesktopTab = {
  id: string
  page: Page | null
  primary?: true
  chatOpen?: boolean
  quote?: TabQuote
  pinned?: true
  group?: number
}

export type TabQuote = ArtworkHint & { price?: number; change?: number; layout?: string }

export type DesktopTabs = { active: string; items: DesktopTab[] }
export const MAX_TABS = 12
const storageKey = 'trade-dashboard:desktop-tabs'
const previewKey = () => {
  const id = new URLSearchParams(location.search).get('window')
  return id && /^[0-9a-f-]{36}$/i.test(id) ? `${storageKey}:${id}` : storageKey
}
export const GROUP_COLORS = ['#f23645', '#4caf50', '#2962ff', '#ffcc32', '#ff9100', '#00bcd4', '#9c27b0', '#ff78a6', '#651fff']
export const TITLE_FIELDS = ['logo', 'symbol', 'direction', 'price', 'change', 'layout'] as const
export type TitlePart = { id: (typeof TITLE_FIELDS)[number]; enabled: boolean }
export type LinkOptions = { symbol: boolean; interval: boolean }
export type DesktopPreferences = {
  title: TitlePart[]; restoreSymbols: boolean; crosshair: boolean; groups: LinkOptions[]; theme: 'dark' | 'light' | 'system'
}
export type DesktopSession = {
  id: string; revision: number; state: DesktopTabs | null; zoom: number; preferences: DesktopPreferences; canReopen: boolean
}
export const DEFAULT_DESKTOP_PREFERENCES: DesktopPreferences = {
  title: TITLE_FIELDS.map((id) => ({ id, enabled: true })), restoreSymbols: true, crosshair: false,
  groups: GROUP_COLORS.map(() => ({ symbol: true, interval: false })),
  theme: 'dark',
}

export function newTab(page: Page | null = null): DesktopTab {
  return { id: crypto.randomUUID(), page }
}

export function orderTabs(items: DesktopTab[]) {
  return [...items.filter((tab) => tab.pinned), ...items.filter((tab) => !tab.pinned)]
}

export function readTabs(entry?: { page: Page; chatOpen: boolean }, native?: DesktopTabs | null): DesktopTabs {
  let items: DesktopTab[] = []
  let active = ''
  try {
    const saved = native ?? JSON.parse(localStorage.getItem(previewKey()) ?? '{}')
    active = saved.active
    let primaryFound = false
    if (Array.isArray(saved.items)) for (const tab of saved.items.slice(0, MAX_TABS)) {
      if (!tab || typeof tab.id !== 'string' || !/^[\da-f-]{36}$/.test(tab.id) || items.some(({ id }) => id === tab.id)) continue
      if (tab.page === null) {
        items.push({ id: tab.id, page: null, pinned: tab.pinned === true ? true : undefined })
        continue
      }
      const { stock, view, period, screenerTab, initialPanel } = tab.page ?? {}
      if (!['chart', 'screener', 'detail'].includes(view) || !['CN', 'US', 'HK', 'CRYPTO', 'FUTU'].includes(stock?.market) ||
        typeof stock?.code !== 'string') continue
      const symbol = parseWorkspaceSymbol(stock.code, stock.market)
      if (!symbol || view === 'detail' && (symbol.market === 'CRYPTO' || symbol.market === 'FUTU' || symbol.expression)) continue
      const restored: DesktopTab = {
        id: tab.id, pinned: tab.pinned === true ? true : undefined,
        group: view === 'chart' && Number.isInteger(tab.group) && GROUP_COLORS[tab.group] ? tab.group : undefined,
        page: {
        view, stock: symbol,
        period: chartPeriods(symbol, true).includes(period) ? period : undefined,
        screenerTab: screenerTab === 'watchlist' || screenerTab === 'scan' ? screenerTab : undefined,
        initialPanel: initialPanel === 'news' || initialPanel === 'alerts' ? initialPanel : undefined,
        },
      }
      if (tab.primary === true && !primaryFound) {
        restored.primary = true
        primaryFound = true
      }
      items.push(restored)
    }
  } catch { /* Fall back to an empty workspace if storage is unavailable. */ }
  if (entry) {
    const existing = items.find((item) => item.primary)
    if (existing) {
      items = items.map((item) => item.id === existing.id ? { ...item, ...entry } : item)
      active = existing.id
    } else {
      const tab = { ...newTab(entry.page), primary: true as const, chatOpen: entry.chatOpen }
      items = [tab, ...items].slice(0, MAX_TABS)
      active = tab.id
    }
  }
  if (!items.length) items = [newTab()]
  return { items: orderTabs(items), active: items.some(({ id }) => id === active) ? active : items[0].id }
}

export function tabSnapshot(tabs: DesktopTabs): DesktopTabs {
  return {
    active: tabs.active,
    items: tabs.items.map(({ id, page, primary, pinned, group }) => ({
      id, primary, pinned, group: page?.view === 'chart' ? group : undefined,
      page: page && {
        view: page.view, stock: page.stock, period: page.period,
        screenerTab: page.screenerTab, initialPanel: page.initialPanel,
      },
    })),
  }
}

export function saveTabs(json: string) {
  try {
    localStorage.setItem(previewKey(), json)
  } catch { /* Tabs still work for the current session. */ }
}

export function pageLink(page: Page | null) {
  const url = new URL('/', location.origin)
  url.searchParams.set('desktop', '1')
  if (page) {
    url.searchParams.set('view', page.view)
    url.searchParams.set('market', page.stock.market)
    url.searchParams.set('symbol', page.stock.code)
    if (page.period) url.searchParams.set('period', page.period)
    if (page.screenerTab) url.searchParams.set('list', page.screenerTab)
    if (page.initialPanel) url.searchParams.set('panel', page.initialPanel)
  }
  return url.href
}

export function pageForLink(url: URL): Page | null | undefined {
  if (url.origin !== location.origin || !['/', '/index.html'].includes(url.pathname)) return undefined
  const view = url.searchParams.get('view')
  const market = url.searchParams.get('market')
  const code = url.searchParams.get('symbol')
  if (!view && !code) return url.searchParams.get('desktop') === '1' ? null : undefined
  if ((view !== 'chart' && view !== 'screener' && view !== 'detail') ||
    (market !== 'US' && market !== 'CN' && market !== 'HK' && market !== 'CRYPTO' && market !== 'FUTU') || !code) return undefined
  const stock = parseWorkspaceSymbol(code, market)
  if (!stock || (view === 'detail' && (market === 'CRYPTO' || market === 'FUTU' || stock.expression))) return undefined
  const period = url.searchParams.get('period')
  const list = url.searchParams.get('list')
  const panel = url.searchParams.get('panel')
  const research = url.searchParams.get('research')
  return { view, stock, period: period && chartPeriods(stock, true).includes(period) ? period : undefined,
    screenerTab: list === 'watchlist' || list === 'scan' ? list : undefined,
    initialPanel: panel === 'news' || panel === 'alerts' ? panel : undefined,
    initialResearch: view === 'chart' ? MODULES.find((item) => item === research) : undefined }
}
