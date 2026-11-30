import { useEffect, useRef, useState } from 'react'
import {
  DEFAULT_DESKTOP_PREFERENCES, readTabs, saveTabs, tabSnapshot,
  type DesktopPreferences, type DesktopSession, type DesktopTabs, type Page,
} from './tabs'

const browserPreferencesKey = 'trade-dashboard:desktop-preferences'

export function useDesktopTabs(enabled: boolean, entry?: { page: Page; chatOpen: boolean }) {
  const bridge = enabled ? window.electronAPI?.workbench : undefined
  const [initial] = useState(() => bridge?.session() ?? null)
  const native = useRef(initial)
  const lastSent = useRef('')
  const [tabs, setTabs] = useState<DesktopTabs>(() =>
    enabled ? readTabs(entry, initial?.state) : { active: '', items: [] })
  const [zoom, setZoom] = useState(initial?.zoom ?? 1)
  const [canReopen, setCanReopen] = useState(initial?.canReopen ?? false)
  const [preferences, setPreferences] = useState(() => {
    if (initial) return initial.preferences
    if (enabled) try {
      const saved = JSON.parse(localStorage.getItem(browserPreferencesKey) ?? 'null')
      if (Array.isArray(saved?.title) && saved.title.length === DEFAULT_DESKTOP_PREFERENCES.title.length) {
        return { ...DEFAULT_DESKTOP_PREFERENCES, ...saved } as DesktopPreferences
      }
    } catch { /* Optional preferences. */ }
    return DEFAULT_DESKTOP_PREFERENCES
  })

  useEffect(() => {
    return bridge?.onSession((session: DesktopSession) => {
      if (session.id !== native.current?.id || session.revision < native.current.revision) return
      const changed = session.revision > native.current.revision
      native.current = session
      setZoom(session.zoom)
      setPreferences(session.preferences)
      setCanReopen(session.canReopen)
      if (!changed || !session.state) return
      const incoming = readTabs(undefined, session.state)
      lastSent.current = JSON.stringify(tabSnapshot(incoming))
      setTabs((prior) => ({
        active: incoming.active,
        items: incoming.items.map((tab) => {
          const old = prior.items.find((item) => item.id === tab.id)
          if (!old) return tab
          const same = old.page?.stock.code === tab.page?.stock.code && old.page?.stock.market === tab.page?.stock.market
          return { ...tab, chatOpen: old.chatOpen, quote: same ? old.quote : undefined,
            page: tab.page && { ...old.page, ...tab.page, chartRequest: same ? old.page?.chartRequest : undefined } }
        }),
      }))
    })
  }, [bridge])

  function flush() {
    if (!enabled) return
    const snapshot = tabSnapshot(tabs)
    const json = JSON.stringify(snapshot)
    if (json === lastSent.current) return
    lastSent.current = json
    if (bridge && native.current) bridge.save(native.current.revision, snapshot)
    else saveTabs(json)
  }

  useEffect(flush, [tabs, enabled])

  function changePreferences(next: DesktopPreferences) {
    setPreferences(next)
    if (bridge && native.current) void bridge.command('preferences', next)
    else try { localStorage.setItem(browserPreferencesKey, JSON.stringify(next)) } catch { /* Memory fallback. */ }
  }

  return { tabs, setTabs, zoom, preferences, changePreferences, flush, canReopen }
}
