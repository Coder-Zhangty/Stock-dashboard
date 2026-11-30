import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { readWorkspacePreferences } from '../features/dashboard/workspacePreferences'

export const MARKET_COLOR_MODES = ['green-up', 'red-up', 'colorblind'] as const
export type MarketColorMode = typeof MARKET_COLOR_MODES[number]
export type ThemePreference = 'system' | 'light' | 'dark'

const COLORS = {
  dark: {
    'green-up': { up: '#00c781', down: '#ff465c' },
    'red-up': { up: '#ff465c', down: '#00c781' },
    colorblind: { up: '#47a5ff', down: '#ff9b35' },
  },
  light: {
    'green-up': { up: '#008452', down: '#c9233d' },
    'red-up': { up: '#c9233d', down: '#008452' },
    colorblind: { up: '#075dc6', down: '#a54c00' },
  },
}

const PALETTE_KEY = 'trade-dashboard:market-colors'
const THEME_KEY = 'trade-dashboard:web-theme'

function readColorMode(): MarketColorMode | null {
  try {
    const value = localStorage.getItem(PALETTE_KEY)
    return MARKET_COLOR_MODES.find((mode) => mode === value) ?? null
  } catch { return null }
}

function readTheme(): ThemePreference {
  try {
    const value = localStorage.getItem(THEME_KEY)
    if (value === 'light' || value === 'dark' || value === 'system') return value
  } catch { /* Use the original web theme by default. */ }
  return 'dark'
}

function save(key: string, value: string) {
  try { localStorage.setItem(key, value) } catch { /* Apply in memory when storage is unavailable. */ }
}

export const marketColors = (mode: MarketColorMode, theme: 'light' | 'dark') => COLORS[theme][mode]
const channels = (color: string) => [1, 3, 5].map((index) => parseInt(color.slice(index, index + 2), 16)).join(' ')

const AppearanceContext = createContext({
  mode: 'green-up' as MarketColorMode,
  setMode: (_: MarketColorMode) => {},
  migrateRedUp: () => {},
  theme: 'dark' as 'dark' | 'light',
  themePreference: 'dark' as ThemePreference,
  setTheme: (_: ThemePreference) => {},
  prices: COLORS.dark['green-up'],
})

export const useAppearance = () => useContext(AppearanceContext)

export function AppearanceProvider({ children, desktopTheme, changeDesktopTheme }: {
  children: ReactNode
  desktopTheme?: ThemePreference
  changeDesktopTheme: (value: ThemePreference) => void
}) {
  const [legacyMode] = useState<MarketColorMode>(() => readWorkspacePreferences().redUp ? 'red-up' : 'green-up')
  const [savedMode, setSavedMode] = useState(readColorMode)
  const currentChoice = useRef(savedMode)
  const [webTheme, setWebTheme] = useState(readTheme)
  const [systemDark, setSystemDark] = useState(() => matchMedia('(prefers-color-scheme: dark)').matches)
  const themePreference = desktopTheme ?? webTheme
  const theme = themePreference === 'system' ? systemDark ? 'dark' : 'light' : themePreference
  const mode = savedMode ?? legacyMode
  const prices = marketColors(mode, theme)

  useEffect(() => {
    const query = matchMedia('(prefers-color-scheme: dark)')
    const systemChanged = () => setSystemDark(query.matches)
    function sync(event: StorageEvent) {
      if (event.key === PALETTE_KEY || !event.key) {
        currentChoice.current = readColorMode()
        setSavedMode(currentChoice.current)
      }
      if (event.key === THEME_KEY || !event.key) setWebTheme(readTheme())
    }
    query.addEventListener('change', systemChanged)
    window.addEventListener('storage', sync)
    return () => {
      query.removeEventListener('change', systemChanged)
      window.removeEventListener('storage', sync)
    }
  }, [])

  useLayoutEffect(() => {
    const root = document.documentElement
    root.style.setProperty('--db-up', channels(prices.up))
    root.style.setProperty('--db-down', channels(prices.down))
    root.dataset.theme = theme
    root.dataset.marketColors = mode
  }, [mode, prices, theme])

  function selectMode(next: MarketColorMode) {
    currentChoice.current = next
    save(PALETTE_KEY, next)
    setSavedMode(next)
  }

  return <AppearanceContext.Provider value={{
    mode, prices, theme, themePreference,
    setMode: selectMode,
    migrateRedUp: () => { if (!currentChoice.current && !readColorMode()) selectMode('red-up') },
    setTheme: (next) => {
      if (desktopTheme) changeDesktopTheme(next)
      else { save(THEME_KEY, next); setWebTheme(next) }
    },
  }}>{children}</AppearanceContext.Provider>
}
