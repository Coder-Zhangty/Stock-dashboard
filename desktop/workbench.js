const { randomUUID } = require('node:crypto')
const { readFileSync, renameSync, writeFileSync } = require('node:fs')

const MAIN_WINDOW = 'main'
const MAX_WINDOWS = 8
const MAX_TABS = 12
const tabId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const zoomLevels = [0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2]
const titleFields = ['logo', 'symbol', 'direction', 'price', 'change', 'layout']

function cleanPreferences(value) {
  const title = titleFields.map((id) => ({ id, enabled: true }))
  const order = Array.isArray(value?.title) ? value.title.slice(0, titleFields.length) : []
  const fields = new Map()
  for (const part of order) {
    if (titleFields.includes(part?.id) && !fields.has(part.id)) fields.set(part.id, { id: part.id, enabled: part.enabled !== false })
  }
  for (const part of title) if (!fields.has(part.id)) fields.set(part.id, part)
  const groups = Array.from({ length: 9 }, (_, index) => ({
    symbol: value?.groups?.[index]?.symbol !== false, interval: value?.groups?.[index]?.interval === true,
  }))
  return { title: [...fields.values()], restoreSymbols: value?.restoreSymbols !== false, crosshair: value?.crosshair === true, groups,
    theme: ['dark', 'light', 'system'].includes(value?.theme) ? value.theme : 'dark' }
}

function cleanPage(page) {
  if (!page || !['chart', 'screener', 'detail'].includes(page.view)) return null
  const { stock } = page
  if (!stock || !['CN', 'HK', 'US', 'CRYPTO', 'FUTU'].includes(stock.market) ||
    typeof stock.code !== 'string' || !/^[ A-Z\d^:.,()+*/_-]{1,160}$/i.test(stock.code) ||
    (page.view === 'detail' && stock.market === 'FUTU')) return null
  return {
    view: page.view, stock: { code: stock.code, market: stock.market, expression: stock.expression === true || undefined },
    period: typeof page.period === 'string' && /^(?:\d{1,3}min|daily|weekly|monthly|quarterly|semiannual|yearly)$/.test(page.period) ? page.period : undefined,
    screenerTab: ['watchlist', 'scan'].includes(page.screenerTab) ? page.screenerTab : undefined,
    initialPanel: ['news', 'alerts'].includes(page.initialPanel) ? page.initialPanel : undefined,
  }
}

function cleanState(state) {
  const items = []
  let hasPrimary = false
  if (Array.isArray(state?.items)) for (const tab of state.items.slice(0, MAX_TABS)) {
    if (!tab || typeof tab.id !== 'string' || !tabId.test(tab.id) || items.some((item) => item.id === tab.id)) continue
    const page = cleanPage(tab.page)
    if (tab.page !== null && !page) continue
    const primary = !!page && tab.primary === true && !hasPrimary
    if (primary) hasPrimary = true
    items.push({
      id: tab.id, page, primary: primary || undefined,
      pinned: tab.pinned === true || undefined,
      group: page?.view === 'chart' && Number.isInteger(tab.group) && tab.group >= 0 && tab.group < 9 ? tab.group : undefined,
    })
  }
  if (!items.length) items.push({ id: randomUUID(), page: null })
  items.sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned))
  return { items, active: items.some((tab) => tab.id === state?.active) ? state.active : items[0].id }
}

function cleanBounds(bounds) {
  if (!bounds || !['x', 'y', 'width', 'height'].every((key) => Number.isInteger(bounds[key]))) return undefined
  const { x, y, width, height } = bounds
  if (width < 760 || height < 540 || width > 10000 || height > 10000) return undefined
  return { x, y, width, height, maximized: bounds.maximized === true }
}

const newWindow = (state, bounds) => ({ state, bounds, revision: 0 })
const inBounds = (point, rect) => point.x >= rect.x && point.x < rect.x + rect.width &&
  point.y >= rect.y && point.y < rect.y + rect.height
const sameSymbol = (left, right) => left.code === right.code && left.market === right.market

class Workbench {
  constructor(file) {
    this.file = file
    this.windows = new Map()
    this.zoom = 1
    this.preferences = cleanPreferences()
    this.history = []
    this.focused = null
    try {
      const saved = JSON.parse(readFileSync(file, 'utf8'))
      if (zoomLevels.includes(saved.zoom)) this.zoom = saved.zoom
      this.preferences = cleanPreferences(saved.preferences)
      this.focused = typeof saved.focused === 'string' ? saved.focused : null
      if (saved.windows && typeof saved.windows === 'object') for (const [id, record] of Object.entries(saved.windows).slice(0, MAX_WINDOWS)) {
        if (!record || id !== MAIN_WINDOW && !tabId.test(id)) continue
        this.windows.set(id, newWindow(record.state ? cleanState(record.state) : null, cleanBounds(record.bounds)))
      }
    } catch { /* A first launch (or unreadable snapshot) starts with the existing browser tabs. */ }
    if (!this.windows.size) this.windows.set(MAIN_WINDOW, newWindow(null))
    // Older versions can have copied storage. Keep a single authoritative owner for every tab and for the cloud chart.
    const ids = new Set()
    let primary = false
    for (const record of this.windows.values()) if (record.state) {
      record.state = cleanState({ ...record.state, items: record.state.items.filter(({ id }) => !ids.has(id)).map((tab) => {
        ids.add(tab.id)
        if (!tab.primary) return tab
        if (primary) return { ...tab, primary: undefined }
        primary = true
        return tab
      }) })
      if (!this.preferences.restoreSymbols) {
        for (const tab of record.state.items) if (tab.page?.view === 'chart') tab.page = {
          ...tab.page, stock: { code: '600519', market: 'CN' }, period: 'daily',
        }
      }
    }
  }

  persist() {
    const temp = `${this.file}.new`
    try {
      writeFileSync(temp, JSON.stringify({ zoom: this.zoom, preferences: this.preferences, focused: this.focused,
        windows: Object.fromEntries(this.windows) }), { mode: 0o600 })
      renameSync(temp, this.file)
    } catch (error) {
      console.error(`Cannot save desktop workbench: ${error.message}`)
    }
  }

  session(id) {
    const record = this.windows.get(id)
    return record && { id, state: record.state, revision: record.revision, zoom: this.zoom, preferences: this.preferences,
      canReopen: this.history.length > 0 }
  }

  setBounds(id, bounds) {
    const record = this.windows.get(id)
    if (record) record.bounds = cleanBounds(bounds)
  }

  save(id, revision, state) {
    const record = this.windows.get(id)
    if (!record || revision !== record.revision) return [id]
    const existing = record.state
    const foreign = [...this.windows.entries()].filter(([other]) => id !== other)
      .flatMap(([, other]) => other.state?.items ?? [])
    const next = cleanState(state)
    record.state = cleanState({ ...next, items: next.items.filter((tab) => !foreign.some((other) => other.id === tab.id))
      .map((tab) => tab.primary && foreign.some((other) => other.primary) ? { ...tab, primary: undefined } : tab) })
    const changes = []
    for (const tab of record.state.items) {
      if (tab.group === undefined || tab.page?.view !== 'chart') continue
      const prior = existing?.items.find(({ id }) => id === tab.id)
      if (prior?.group !== tab.group || prior.page?.view !== 'chart') continue
      const channels = this.preferences.groups[tab.group]
      const symbol = channels.symbol && !sameSymbol(prior.page.stock, tab.page.stock)
      const interval = channels.interval && prior.page.period !== tab.page.period
      if (symbol || interval) changes.push({ edited: tab, symbol, interval })
    }
    const refreshed = new Set()
    for (const { edited, symbol, interval } of changes) {
      for (const [targetId, target] of this.windows) {
        let dirty = false
        target.state?.items.forEach((tab) => {
          if (tab.id === edited.id || tab.group !== edited.group || tab.page?.view !== 'chart') return
          if ((!symbol || sameSymbol(tab.page.stock, edited.page.stock)) && (!interval || tab.page.period === edited.page.period)) return
          tab.page = { ...tab.page, stock: symbol ? edited.page.stock : tab.page.stock,
            period: interval ? edited.page.period : tab.page.period }
          dirty = true
        })
        if (dirty) refreshed.add(targetId)
      }
    }
    if (record.state.items.length !== next.items.length ||
      record.state.items.some((tab, index) => tab.primary !== next.items[index].primary)) refreshed.add(id)
    for (const peer of refreshed) this.windows.get(peer).revision++
    this.persist()
    return [...refreshed]
  }

  add() {
    if (this.windows.size >= MAX_WINDOWS) return null
    const id = randomUUID()
    this.windows.set(id, newWindow(cleanState(null)))
    return id
  }

  remove(id, remember = false) {
    const record = this.windows.get(id)
    if (record?.state && remember) this.pushHistory({ id, record })
    this.windows.delete(id)
    this.persist()
  }

  pushHistory(entry) {
    this.history.push(entry)
    if (this.history.length > 20) this.history.shift()
  }

  closeTabs(id, ids) {
    const record = this.windows.get(id)
    if (!record?.state || !Array.isArray(ids) || ids.length > MAX_TABS) return false
    const { items, active } = record.state
    const removed = items.map((tab, index) => ({ tab, index })).filter(({ tab }) => ids.includes(tab.id))
    if (!removed.length) return false
    for (const entry of removed) this.pushHistory({ id, ...entry })
    const remaining = items.filter((tab) => !ids.includes(tab.id))
    const activeIndex = items.findIndex((item) => item.id === active)
    const index = items.slice(0, activeIndex).filter((tab) => !ids.includes(tab.id)).length
    record.state = cleanState({ items: remaining, active: ids.includes(active) ? remaining[Math.min(index, remaining.length - 1)]?.id : active })
    record.revision++
    this.persist()
    return true
  }

  reopen(fallbackId) {
    const entry = this.history.at(-1)
    if (!entry) return null
    if (entry.record) {
      if (this.windows.size >= MAX_WINDOWS || this.windows.has(entry.id)) return null
      this.history.pop()
      entry.record.revision++
      this.windows.set(entry.id, entry.record)
      this.persist()
      return { id: entry.id, window: true }
    }
    const id = this.windows.has(entry.id) ? entry.id : fallbackId
    const target = this.windows.get(id)
    if (!target?.state || target.state.items.length >= MAX_TABS || target.state.items.some((tab) => tab.id === entry.tab.id)) return null
    this.history.pop()
    const items = [...target.state.items]
    const tab = entry.tab.primary && this.primary() ? { ...entry.tab, primary: undefined } : entry.tab
    items.splice(Math.min(entry.index, items.length), 0, tab)
    target.state = cleanState({ items, active: tab.id })
    target.revision++
    this.persist()
    return { id, window: false }
  }

  link(id, tabId, group) {
    const record = this.windows.get(id)
    const tab = record?.state?.items.find((tab) => tab.id === tabId)
    if (tab?.page?.view !== 'chart' || (group !== undefined && (!Number.isInteger(group) || group < 0 || group >= 9))) return false
    if (group !== undefined) {
      const peer = [...this.windows.values()].flatMap((item) => item.state?.items ?? [])
        .find((item) => item.id !== tab.id && item.group === group && item.page?.view === 'chart')
      const channels = this.preferences.groups[group]
      if (peer) tab.page = { ...tab.page,
        stock: channels.symbol ? peer.page.stock : tab.page.stock,
        period: channels.interval ? peer.page.period : tab.page.period }
    }
    tab.group = group
    record.revision++
    this.persist()
    return true
  }

  primary() {
    for (const [id, record] of this.windows) if (record.state?.items.some((tab) => tab.primary)) return id
    return null
  }

  transfer(sourceId, targetId, id, placement) {
    const source = this.windows.get(sourceId)
    const target = this.windows.get(targetId)
    if (sourceId === targetId || !source?.state || !target?.state ||
      (target.state.items.length >= MAX_TABS && !placement?.fresh)) return false
    const from = source.state.items.findIndex((tab) => tab.id === id)
    if (from === -1) return false
    const moved = source.state.items[from]
    const remaining = source.state.items.filter((tab) => tab.id !== id)
    const targetItems = placement?.fresh ? [] : [...target.state.items]
    const relative = targetItems.findIndex((tab) => tab.id === placement?.anchor)
    const destination = relative >= 0 && !!targetItems[relative].pinned === !!moved.pinned
      ? relative + Number(placement.after) : targetItems.length
    targetItems.splice(destination, 0, moved)
    source.state = cleanState({ items: remaining, active: source.state.active === id
      ? remaining[Math.min(from, remaining.length - 1)]?.id : source.state.active })
    target.state = cleanState({ items: targetItems, active: id })
    source.revision++
    target.revision++
    this.persist()
    return true
  }

  zoomBy(action) {
    const current = zoomLevels.indexOf(this.zoom)
    this.zoom = action === 'reset' ? 1 : zoomLevels[Math.max(0, Math.min(zoomLevels.length - 1, current + (action === 'in' ? 1 : -1)))]
    this.persist()
    return this.zoom
  }

  setPreferences(value) {
    this.preferences = cleanPreferences(value)
    this.persist()
  }
}

module.exports = { Workbench, MAIN_WINDOW, inBounds }
