import { Activity, useEffect, useRef, useState, type CSSProperties, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { Bot, ChartCandlestick, ChevronDown, CircleHelp, ClipboardPaste, Ellipsis, ListFilter, Minus, PanelsTopLeft, Plus, Settings, UserRound, X } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { platformBridge } from '../../services/platformAccount'
import { toErrorMessage } from '../../services/api'
import { clearLocalLayout, copyLocalLayout, readWorkspacePreferences } from '../dashboard/workspacePreferences'
import InstrumentIcon from '../dashboard/components/InstrumentIcon'
import DesktopHome from './DesktopHome'
import type { SettingsPage } from '../../components/settings/SettingsDrawer'
import { useAppearance } from '../../contexts/AppearanceContext'
import DesktopTabMenu, { type TabCommand } from './DesktopTabMenu'
import { GROUP_COLORS, MAX_TABS, newTab, orderTabs, pageForLink, pageLink, type DesktopPreferences, type DesktopTab,
  type DesktopTabs, type Page, type TabQuote } from './tabs'
import './desktop.css'

const DRAG_TYPE = 'application/x-trade-dashboard-tab'
const ZOOMS = [0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2]

type TabActions = {
  setPage: (page: Page) => void
  setPeriod: (period: string) => void
  setChatOpen: (open: boolean) => void
  setQuote: (quote?: TabQuote) => void
  openHome: () => void
  openPrimary: () => void
}

export default function DesktopShell({ tabs, setTabs, zoom, preferences, changePreferences, flush, canReopen,
  onOpenSettings, accountName, offline, renderPage, renderNotice }: {
  tabs: DesktopTabs
  setTabs: Dispatch<SetStateAction<DesktopTabs>>
  zoom: number
  preferences: DesktopPreferences
  changePreferences: (next: DesktopPreferences) => void
  flush: () => void
  canReopen: boolean
  onOpenSettings: (page: SettingsPage) => void
  accountName?: string
  offline: boolean
  renderPage: (tab: DesktopTab & { page: Page }, actions: TabActions) => ReactNode
  renderNotice: (open: (page: Page) => void) => ReactNode
}) {
  const { t, locale } = useI18n()
  const { theme } = useAppearance()
  const [dropTarget, setDropTarget] = useState<{ id: string; side: 'before' | 'after' }>()
  const [context, setContext] = useState<{ id: string; left: number; top: number }>()
  const [reloads, setReloads] = useState<Record<string, number>>({})
  const [closed, setClosed] = useState<DesktopTab[]>([])
  const [previewZoom, setPreviewZoom] = useState(1)
  const [notice, setNotice] = useState('')
  const dragging = useRef<string | null>(null)
  const dragCancelled = useRef(false)
  const menu = useRef<HTMLDetailsElement>(null)
  const native = window.electronAPI
  const bridge = native?.workbench
  const current = tabs.items.find(({ id }) => id === tabs.active)!
  const primary = tabs.items.find((tab) => tab.primary)
  const { symbol, period } = readWorkspacePreferences()
  const recent = primary?.page?.stock ?? symbol
  const recentPeriod = primary?.page?.period ?? period
  useEffect(() => {
    document.getElementById(`desktop-tab-${tabs.active}`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [tabs.active])

  function select(id: string) {
    setTabs((prior) => prior.active === id ? prior : { ...prior, active: id })
  }

  function addPage(page: Page | null = null) {
    if (tabs.items.length >= MAX_TABS) return
    const tab = newTab(page)
    setTabs({ items: [...tabs.items, tab], active: tab.id })
  }

  function openHome() {
    const home = tabs.items.find((item) => !item.page)
    if (home) select(home.id)
    else addPage()
  }

  function close(id: string) {
    closeTabs([id])
  }

  function closeTabs(ids: string[]) {
    const index = tabs.items.findIndex(({ id }) => id === tabs.active)
    const removed = tabs.items.filter(({ id }) => ids.includes(id))
    if (!removed.length) return
    if (bridge) {
      flush()
      void bridge.command('close-tabs', { ids })
      return
    }
    setClosed((previous) => [...previous, ...removed].slice(-20))
    const items = tabs.items.filter((tab) => !ids.includes(tab.id))
    if (!items.length) items.push(newTab())
    const active = ids.includes(tabs.active) ? items[Math.min(index, items.length - 1)].id : tabs.active
    setTabs({ items, active })
    if (document.activeElement?.closest('.desktop-tab')) {
      requestAnimationFrame(() => document.getElementById(`desktop-tab-${active}`)?.focus())
    }
  }

  function restore() {
    if (bridge) { flush(); void bridge.command('reopen'); return }
    if (!closed.length || tabs.items.length >= MAX_TABS) return
    const tab = closed.at(-1)!
    setClosed(closed.slice(0, -1))
    const items = tabs.items.some((item) => item.primary) && tab.primary ? [...tabs.items, { ...tab, primary: undefined }] : [...tabs.items, tab]
    setTabs({ items: orderTabs(items), active: tab.id })
  }

  function duplicate(tab: DesktopTab) {
    if (tabs.items.length >= MAX_TABS) return
    const added = newTab(tab.page && { ...tab.page, chartRequest: undefined })
    copyLocalLayout(tab.id, added.id, !!tab.primary)
    const items = [...tabs.items]
    items.splice(items.indexOf(tab) + 1, 0, added)
    setTabs({ items: orderTabs(items), active: added.id })
  }

  function update(id: string, change: (tab: DesktopTab) => DesktopTab) {
    setTabs((prior) => {
      const old = prior.items.find((tab) => tab.id === id)
      if (!old) return prior
      const updated = change(old)
      if (updated === old) return prior
      const channels = !bridge && updated.group !== undefined && old.group === updated.group ? preferences.groups[updated.group] : undefined
      const next = old.page?.view === 'chart' && updated.page?.view === 'chart' ? updated.page : null
      const syncSymbol = next && channels?.symbol && (next.stock.code !== old.page?.stock.code || next.stock.market !== old.page.stock.market)
      const syncPeriod = next && channels?.interval && next.period !== old.page?.period
      const items = prior.items.map((tab) => tab.id === id ? updated :
        next && (syncSymbol || syncPeriod) && tab.group === updated.group && tab.page?.view === 'chart'
          ? { ...tab, quote: syncSymbol ? undefined : tab.quote, page: { ...tab.page, stock: syncSymbol ? next.stock : tab.page.stock,
            period: syncPeriod ? next.period : tab.page.period, chartRequest: undefined } } : tab)
      return items.every((tab, index) => tab === prior.items[index]) ? prior : { ...prior, items }
    })
  }

  async function openPrimary(page?: Page, chat?: boolean) {
    const nextPage: Page = page ?? { view: 'chart', stock: recent, period: recentPeriod }
    if (primary) {
      const shouldNavigate = page || primary.page?.view !== 'chart'
      setTabs({ active: primary.id, items: tabs.items.map((tab) => tab.id === primary.id
        ? { ...tab, page: shouldNavigate ? nextPage : tab.page, chatOpen: chat ?? tab.chatOpen } : tab) })
      return
    }
    if (bridge && !page && !chat && await bridge.command('primary')) return
    const useCurrent = !current.page || tabs.items.length >= MAX_TABS
    if (useCurrent) clearLocalLayout(current.id)
    const added: DesktopTab = { ...(useCurrent ? current : newTab()), page: nextPage, primary: true, chatOpen: chat }
    setTabs({ active: added.id, items: useCurrent
      ? tabs.items.map((tab) => tab.id === current.id ? added : tab) : [...tabs.items, added] })
  }

  function step(delta: number, focus: boolean) {
    const index = tabs.items.findIndex(({ id }) => id === tabs.active)
    const next = tabs.items[(index + delta + tabs.items.length) % tabs.items.length].id
    select(next)
    if (focus) document.getElementById(`desktop-tab-${next}`)?.focus()
  }

  function reorder(source: string, target: string, after: boolean) {
    if (source === target) return
    setTabs((prior) => {
      const moved = prior.items.find(({ id }) => id === source)
      if (!moved) return prior
      const items = prior.items.filter(({ id }) => id !== source)
      const index = items.findIndex(({ id }) => id === target)
      if (index < 0 || !!items[index].pinned !== !!moved.pinned) return prior
      items.splice(index + Number(after), 0, moved)
      return { ...prior, items }
    })
  }

  function changeZoom(direction: 'in' | 'out' | 'reset') {
    if (bridge) { void bridge.command('zoom', { direction }); return }
    setPreviewZoom((value) => direction === 'reset' ? 1
      : ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, ZOOMS.indexOf(value) + (direction === 'in' ? 1 : -1)))])
  }

  function newWindow() {
    if (bridge) { flush(); void bridge.command('new'); return }
    const url = new URL(pageLink(null))
    url.searchParams.set('window', crypto.randomUUID())
    window.open(url, '_blank', 'noopener')
  }

  async function clipboardLink(tab?: DesktopTab) {
    try {
      if (tab) {
        const text = pageLink(tab.page)
        if (bridge) await bridge.command('copy-link', { text })
        else await navigator.clipboard.writeText(text)
        return
      }
      const text = bridge ? await bridge.command('read-link') : await navigator.clipboard.readText()
      const linked = typeof text === 'string' && URL.canParse(text.trim()) ? pageForLink(new URL(text.trim())) : undefined
      if (linked === undefined) { setNotice(t('desktop.invalidLink')); return }
      addPage(linked)
    } catch { setNotice(t('desktop.invalidLink')) }
  }

  function reload(id: string) {
    setReloads((previous) => ({ ...previous, [id]: (previous[id] ?? 0) + 1 }))
  }

  function link(tab: DesktopTab, group: number) {
    if (!tab.page || tab.page.view !== 'chart') return
    const selected = tab.group === group ? undefined : group
    if (bridge) {
      flush()
      void bridge.command('link-tab', { tab: tab.id, group: selected })
    } else {
      const peer = selected === undefined ? undefined : tabs.items.find((item) => item.id !== tab.id && item.group === selected && item.page?.view === 'chart')
      const channels = selected === undefined ? undefined : preferences.groups[selected]
      update(tab.id, (old) => ({ ...old, group: selected, quote: undefined,
        page: peer?.page && old.page ? { ...old.page, stock: channels?.symbol ? peer.page.stock : old.page.stock,
          period: channels?.interval ? peer.page.period : old.page.period } : old.page }))
    }
  }

  function tabCommand(tab: DesktopTab, action: TabCommand) {
    setContext(undefined)
    switch (action) {
      case 'duplicate': duplicate(tab); break
      case 'reload': reload(tab.id); break
      case 'copy': void clipboardLink(tab); break
      case 'pin':
        setTabs({ ...tabs, items: orderTabs(tabs.items.map((item) =>
          item.id === tab.id ? { ...item, pinned: item.pinned ? undefined : true } : item)) }); break
      case 'detach': {
        flush()
        if (bridge) void bridge.command('detach', { tab: tab.id })
        else if (tab.page?.view === 'chart') {
          const { stock, period } = tab.page
          const query = new URLSearchParams({ symbol: stock.code, market: stock.market })
          if (period) query.set('period', period)
          void platformBridge()?.openWindow?.(query.toString()).then(() => close(tab.id)).catch((error: unknown) => setNotice(toErrorMessage(error)))
        }
        break
      }
      case 'title': onOpenSettings('appearance'); break
      case 'close': close(tab.id); break
      case 'others': closeTabs(tabs.items.filter((item) => item.id !== tab.id && !item.pinned).map(({ id }) => id)); break
      case 'right': closeTabs(tabs.items.slice(tabs.items.indexOf(tab) + 1).filter((item) => !item.pinned).map(({ id }) => id)); break
    }
  }

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && dragging.current) dragCancelled.current = true
      if (event.defaultPrevented || event.altKey || event.target instanceof HTMLElement && event.target.closest('dialog')) return
      if (event.key === 'F5') { event.preventDefault(); reload(tabs.active); return }
      if (!(event.ctrlKey || event.metaKey)) return
      const key = event.key.toLowerCase()
      if (key === 't') { event.preventDefault(); if (event.shiftKey) restore(); else addPage() }
      if (key === 'n' && !event.shiftKey) { event.preventDefault(); newWindow() }
      if ((key === 'w' || key === 'f4') && !event.shiftKey) { event.preventDefault(); close(tabs.active) }
      if (key === 'u' && !event.shiftKey) { event.preventDefault(); duplicate(current) }
      if (key === 'r' && !event.shiftKey) { event.preventDefault(); reload(tabs.active) }
      if (key === 'q' && event.shiftKey && bridge) { event.preventDefault(); flush(); void bridge.command('quit') }
      if (key === 'tab' || key === 'pagedown' || key === 'pageup') {
        event.preventDefault(); step(event.shiftKey || key === 'pageup' ? -1 : 1, true)
      }
      if (/^[1-9]$/.test(key)) {
        event.preventDefault()
        const tab = key === '9' ? tabs.items.at(-1) : tabs.items[Number(key) - 1]
        if (tab) select(tab.id)
      }
      if (key === '=' || key === '+' || key === '-' || key === '0') {
        event.preventDefault()
        changeZoom(key === '0' ? 'reset' : key === '-' ? 'out' : 'in')
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [tabs, closed, bridge])

  function run(action: () => void) {
    if (menu.current) menu.current.open = false
    action()
  }

  function title(tab: DesktopTab) {
    if (!tab.page) return t('desktop.newTab')
    if (tab.page.view === 'screener') return t(tab.page.screenerTab === 'watchlist' ? 'workspace.watchlist' : 'workspace.screener')
    if (tab.page.initialPanel) return `${tab.page.stock.code} · ${t(`workspace.${tab.page.initialPanel}`)}`
    return tab.page.stock.code
  }

  const contextTab = context && tabs.items.find((tab) => tab.id === context.id)
  const mod = native?.platform === 'darwin' ? '⌘' : 'Ctrl'

  function acceptsDrag(transfer: DataTransfer) {
    return !!dragging.current || !!bridge && transfer.types.includes(DRAG_TYPE)
  }

  function drop(transfer: DataTransfer, anchor?: string, after = true) {
    const source = transfer.getData(DRAG_TYPE)
    if (!source) return
    if (source === dragging.current && anchor) reorder(source, anchor, after)
    else if (source !== dragging.current) void bridge?.command('drop', { tab: source, anchor, after })
    setDropTarget(undefined)
  }

  return <div className="terminal-shell desktop-workbench" data-native={!!native}
    data-platform={native?.platform} data-theme={theme} data-view={current.page?.view ?? 'home'}
    style={!native ? { zoom: previewZoom, height: `${100 / previewZoom}dvh` } : undefined}>
    <header className="desktop-titlebar">
      <div className="desktop-titlebar-region">
        <button type="button" className="desktop-chrome-button desktop-home-button" aria-label={t('desktop.home')}
          title={t('desktop.home')} onClick={openHome} disabled={tabs.items.length >= MAX_TABS && tabs.items.every((tab) => tab.page)}>
          <PanelsTopLeft size={16} /><ChevronDown size={11} />
        </button>
        <div className="desktop-tab-strip" role="tablist" aria-label={t('desktop.tabList')} onKeyDown={(event) => {
          if ((event.key === 'ArrowRight' || event.key === 'ArrowLeft') && (event.target as HTMLElement).getAttribute('role') === 'tab') {
            event.preventDefault()
            const delta = event.key === 'ArrowRight' ? 1 : -1
            if (!event.shiftKey) step(delta, true)
            else {
              const adjacent = tabs.items[tabs.items.findIndex(({ id }) => id === tabs.active) + delta]
              if (adjacent) {
                reorder(tabs.active, adjacent.id, delta > 0)
                requestAnimationFrame(() => document.getElementById(`desktop-tab-${tabs.active}`)?.focus())
              }
            }
          }
        }} onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropTarget(undefined)
        }}>
          {tabs.items.map((tab) => {
            const selected = tabs.active === tab.id
            const Icon = tab.page?.view === 'screener' ? ListFilter : ChartCandlestick
            return <div className="desktop-tab" key={tab.id} data-active={selected}
              data-pinned={!!tab.pinned}
              style={{ '--desktop-group': tab.group === undefined ? undefined : GROUP_COLORS[tab.group] } as CSSProperties}
              data-drop={dropTarget?.id === tab.id ? dropTarget.side : undefined}
              onContextMenu={(event) => { event.preventDefault(); setContext({ id: tab.id, left: event.clientX, top: event.currentTarget.getBoundingClientRect().bottom }) }}
              onDragOver={(event) => {
                if (!acceptsDrag(event.dataTransfer)) return
                event.preventDefault()
                event.stopPropagation()
                event.dataTransfer.dropEffect = 'move'
                if (dragging.current === tab.id) { setDropTarget(undefined); return }
                const box = event.currentTarget.getBoundingClientRect()
                const side = event.clientX >= box.left + box.width / 2 ? 'after' : 'before'
                setDropTarget((prior) => prior?.id === tab.id && prior.side === side ? prior : { id: tab.id, side })
              }}
              onDrop={(event) => {
                if (!acceptsDrag(event.dataTransfer)) return
                event.preventDefault()
                event.stopPropagation()
                const box = event.currentTarget.getBoundingClientRect()
                drop(event.dataTransfer, tab.id, event.clientX >= box.left + box.width / 2)
              }}
              onAuxClick={(event) => { if (event.button === 1) { event.preventDefault(); close(tab.id) } }}>
              <button type="button" id={`desktop-tab-${tab.id}`} role="tab" aria-selected={selected} tabIndex={selected ? 0 : -1}
                aria-controls={`desktop-panel-${tab.id}`} aria-label={title(tab)} title={title(tab)} onClick={() => select(tab.id)} draggable
                onDragStart={(event) => {
                  dragging.current = tab.id
                  dragCancelled.current = false
                  event.dataTransfer.effectAllowed = 'move'
                  event.dataTransfer.setData(DRAG_TYPE, tab.id)
                  flush()
                  void bridge?.command('begin-drag', { tab: tab.id })
                }}
                onDragEnd={(event) => {
                  const detach = event.dataTransfer.dropEffect === 'none' && !dragCancelled.current && (event.screenX !== 0 || event.screenY !== 0)
                  dragging.current = null
                  setDropTarget(undefined)
                  void bridge?.command('end-drag', { tab: tab.id, detach })
                }}
                onKeyDown={(event) => {
                  if (event.key === 'ContextMenu' || event.key === 'F10' && event.shiftKey) {
                    event.preventDefault()
                    const box = event.currentTarget.getBoundingClientRect()
                    setContext({ id: tab.id, left: box.left, top: box.bottom })
                  }
                }}>
                 {tab.pinned ? tab.page?.view === 'chart' ? <InstrumentIcon symbol={tab.page.stock} {...tab.quote} size={18} eager /> :
                   <span className="desktop-tab-icon" aria-hidden="true"><Icon size={13} /></span> :
                  tab.page?.view !== 'chart' ? <span className="desktop-tab-label">{title(tab)}</span> :
                    preferences.title.filter((part) => part.enabled).map(({ id }) => {
                      const { price, change, layout } = tab.quote ?? {}
                       if (id === 'logo' && tab.page) return <InstrumentIcon key={id} symbol={tab.page.stock} {...tab.quote} size={18} eager />
                      if (id === 'symbol') return <span className="desktop-tab-label" key={id}>{title(tab)}</span>
                      if (id === 'layout') return layout && <span className="desktop-tab-layout" key={id}>{layout}</span>
                      if (id === 'price') return price !== undefined && <span className="desktop-tab-price" key={id}>
                        {price.toLocaleString(locale, { maximumFractionDigits: 4 })}
                      </span>
                      if (change === undefined) return null
                      return <span className="desktop-tab-quote" data-down={change < 0} key={id}>{id === 'direction'
                        ? change < 0 ? '▼' : change > 0 ? '▲' : '–'
                        : `${change > 0 ? '+' : ''}${change.toFixed(2)}%`}</span>
                    })}
              </button>
              {!tab.pinned && <button type="button" className="desktop-tab-close" tabIndex={selected ? 0 : -1}
                aria-label={`${t('desktop.closeTab')}: ${title(tab)}`} onClick={() => close(tab.id)}><X size={13} /></button>}
            </div>
          })}
        </div>
        <button type="button" className="desktop-chrome-button" aria-label={t('desktop.newTab')} title={t('desktop.newTab')}
          disabled={tabs.items.length >= MAX_TABS} onClick={() => addPage()}><Plus size={17} /></button>
        <div className="desktop-drag-space" onDragOver={(event) => {
          if (acceptsDrag(event.dataTransfer)) { event.preventDefault(); event.dataTransfer.dropEffect = 'move' }
        }} onDrop={(event) => {
          if (acceptsDrag(event.dataTransfer)) { event.preventDefault(); drop(event.dataTransfer, tabs.items.at(-1)?.id) }
        }} />
        {offline && <span className="desktop-connection-status" role="status">{t('desktop.offline')}</span>}
        <button type="button" className="desktop-chrome-button desktop-chrome-screener" aria-label={t('workspace.screener')}
          title={t('workspace.screener')} onClick={() => {
            const existing = tabs.items.find((tab) => tab.page?.view === 'screener' && !tab.page.screenerTab)
            if (existing) { select(existing.id); return }
            const page: Page = { view: 'screener', stock: recent }
            if (!current.page || tabs.items.length >= MAX_TABS) update(current.id, (tab) => ({ ...tab, page }))
            else {
              const tab = newTab(page)
              setTabs({ items: [...tabs.items, tab], active: tab.id })
            }
          }}><ListFilter size={17} /></button>
        <button type="button" className="desktop-chrome-button" aria-label={accountName ? t('settings.account') : t('cloud.signIn')}
          title={accountName ?? t('account.entry')} onClick={() => onOpenSettings('account')}><UserRound size={17} /></button>
        <details className="desktop-menu" ref={menu} onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false
        }} onKeyDown={(event) => {
          if (event.key === 'Escape') { event.currentTarget.open = false; event.currentTarget.querySelector('summary')?.focus() }
        }}>
          <summary className="desktop-chrome-button" aria-label={t('desktop.menu')} title={t('desktop.menu')}>
            <Ellipsis size={19} />
          </summary>
          <div className="desktop-menu-items">
             <button type="button" onClick={() => run(() => onOpenSettings('appearance'))}><Settings size={16} />{t('terminal.settings')}</button>
            <button type="button" onClick={() => run(() => addPage())} disabled={tabs.items.length >= MAX_TABS}>
              <Plus size={16} />{t('desktop.newTab')}<kbd>{mod} + T</kbd></button>
            <button type="button" onClick={() => run(newWindow)}><PanelsTopLeft size={16} />{t('desktop.newWindow')}<kbd>{mod} + N</kbd></button>
            {(canReopen || !!closed.length) && <button type="button" onClick={() => run(restore)}>{t('desktop.reopen')}<kbd>{mod} + Shift + T</kbd></button>}
            <button type="button" onClick={() => run(() => void clipboardLink())}><ClipboardPaste size={16} />{t('desktop.clipboardOpen')}</button>
            <div className="desktop-menu-zoom">
              <span>{t('desktop.zoom')}</span>
              <button type="button" aria-label={t('desktop.zoomOut')} onClick={() => changeZoom('out')}><Minus size={16} /></button>
              <button type="button" title={t('desktop.zoomReset')} onClick={() => changeZoom('reset')}>{Math.round((native ? zoom : previewZoom) * 100)}%</button>
              <button type="button" aria-label={t('desktop.zoomIn')} onClick={() => changeZoom('in')}><Plus size={17} /></button>
            </div>
            <button type="button" onClick={() => run(() => { void openPrimary() })}><ChartCandlestick size={16} />{t('desktop.lastLayout')}</button>
            <button type="button" onClick={() => run(() => {
              if (!current.page) void openPrimary(undefined, true)
              else update(current.id, (tab) => ({ ...tab, chatOpen: !tab.chatOpen }))
            })}><Bot size={16} />{t('workspace.ai')}</button>
            <a href="/intro/" target="_blank" rel="noreferrer" onClick={() => { if (menu.current) menu.current.open = false }}>
              <CircleHelp size={16} />{t('workspace.intro')}
            </a>
            {bridge && <button type="button" onClick={() => run(() => { flush(); void bridge.command('quit') })}>
              {t('desktop.quit')}<kbd>{mod} + Shift + Q</kbd>
            </button>}
          </div>
        </details>
      </div>
    </header>
    <main className="desktop-panels">
      {tabs.items.map((tab) => <Activity key={tab.id} mode={tab.id === tabs.active ? 'visible' : 'hidden'}>
        <div className="desktop-panel" key={reloads[tab.id] ?? 0} id={`desktop-panel-${tab.id}`} role="tabpanel" aria-labelledby={`desktop-tab-${tab.id}`}>
          {tab.page ? renderPage({ ...tab, page: tab.page }, {
            setPage: (page) => update(tab.id, (prior) => ({ ...prior, page,
              quote: prior.page?.stock.code === page.stock.code && prior.page.stock.market === page.stock.market ? prior.quote : undefined })),
            setPeriod: (period) => update(tab.id, (prior) => prior.page?.view === 'chart' && prior.page.period !== period
              ? { ...prior, page: { ...prior.page, period } } : prior),
            setChatOpen: (chatOpen) => update(tab.id, (prior) => ({ ...prior, chatOpen })),
            setQuote: (quote) => update(tab.id, (prior) => prior.quote?.price === quote?.price && prior.quote?.change === quote?.change &&
               prior.quote?.layout === quote?.layout && prior.quote?.kind === quote?.kind && prior.quote?.venue === quote?.venue &&
               prior.quote?.iconUrl === quote?.iconUrl && prior.quote?.underlyingCode === quote?.underlyingCode
              ? prior : { ...prior, quote }),
            openHome,
            openPrimary: () => openPrimary(),
          }) : <DesktopHome recent={recent} period={recentPeriod} openPrimary={() => openPrimary()}
            open={(page, chatOpen) => update(tab.id, (prior) => ({ ...prior, page, chatOpen }))} />}
        </div>
      </Activity>)}
    </main>
    {context && contextTab && <DesktopTabMenu tab={contextTab} left={context.left} top={context.top}
      native={!!bridge && tabs.items.length > 1 || contextTab.page?.view === 'chart' && !!platformBridge()?.openWindow} canDuplicate={tabs.items.length < MAX_TABS}
      canCloseOthers={tabs.items.some((item) => item.id !== contextTab.id && !item.pinned)}
      canCloseRight={tabs.items.slice(tabs.items.indexOf(contextTab) + 1).some((item) => !item.pinned)}
      close={() => setContext(undefined)} command={(action) => tabCommand(contextTab, action)}
      link={(group) => { setContext(undefined); link(contextTab, group) }}
      channels={contextTab.group === undefined ? undefined : preferences.groups[contextTab.group]}
      setChannel={(key, enabled) => changePreferences({ ...preferences, groups: preferences.groups.map((group, index) =>
        index === contextTab.group ? { ...group, [key]: enabled } : group) })} />}
    {notice && <div role="status" className="desktop-menu-notice">{notice}<button type="button" aria-label={t('workspace.close')}
      onClick={() => setNotice('')}><X size={16} /></button></div>}
    {renderNotice((page) => openPrimary(page))}
  </div>
}
