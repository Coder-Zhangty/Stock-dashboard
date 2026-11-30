const assert = require('node:assert/strict')
const { randomUUID } = require('node:crypto')
const { mkdtempSync, rmSync } = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')
const { MAIN_WINDOW, Workbench } = require('./workbench')

function fixture(t) {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'trade-workbench-'))
  t.after(() => rmSync(dir, { recursive: true }))
  return new Workbench(path.join(dir, 'windows.json'))
}

const chart = (code, period = 'daily', props) => ({
  id: randomUUID(), page: { view: 'chart', stock: { market: 'US', code }, period }, ...props,
})

function save(store, id, items, active = items[0].id) {
  return store.save(id, store.session(id).revision, { items, active })
}

test('cross-window transfers are atomic, reject stale saves, and restore ownership after restart', (t) => {
  const store = fixture(t)
  const target = store.add()
  const keep = chart('AAPL', 'daily', { primary: true })
  const move = chart('MSFT', '15min', { pinned: true })
  const anchor = chart('NVDA')
  save(store, MAIN_WINDOW, [keep, move], move.id)
  save(store, target, [anchor])
  const source = store.session(MAIN_WINDOW)
  assert.equal(store.transfer(MAIN_WINDOW, target, move.id, { anchor: anchor.id, after: true }), true)
  assert.deepEqual(store.save(MAIN_WINDOW, source.revision, source.state), [MAIN_WINDOW])
  assert.equal(store.session(MAIN_WINDOW).state.active, keep.id)
  assert.equal(store.session(target).state.active, move.id)
  assert.equal(store.session(target).state.items[0].id, move.id)
  const loaded = new Workbench(store.file)
  assert.deepEqual(loaded.session(MAIN_WINDOW).state.items.map((tab) => tab.id), [keep.id])
  assert.deepEqual(loaded.session(target).state.items.map((tab) => tab.id), [move.id, anchor.id])
})

test('a link group supplies its existing symbol; period sync requires opt-in', (t) => {
  const store = fixture(t)
  const target = store.add()
  const first = chart('NVDA', 'daily', { group: 2 })
  const second = chart('AAPL', '15min')
  save(store, MAIN_WINDOW, [first])
  save(store, target, [second])
  assert.equal(store.link(target, second.id, 2), true)
  assert.equal(store.session(target).state.items[0].page.stock.code, 'NVDA')
  assert.equal(store.session(target).state.items[0].page.period, '15min')
  const updated = { ...first, page: { ...first.page, stock: { market: 'US', code: 'MSFT' }, period: '60min' } }
  assert.deepEqual(save(store, MAIN_WINDOW, [updated]), [target])
  assert.equal(store.session(target).state.items[0].page.stock.code, 'MSFT')
  assert.equal(store.session(target).state.items[0].page.period, '15min')
  store.setPreferences({ ...store.preferences,
    groups: store.preferences.groups.map((entry, index) => index === 2 ? { ...entry, interval: true } : entry),
  })
  save(store, MAIN_WINDOW, [{ ...updated, page: { ...updated.page, period: '5min' } }])
  assert.equal(store.session(target).state.items[0].page.period, '5min')
})

test('closed tabs and windows reopen in order, retaining pin and placement', (t) => {
  const store = fixture(t)
  const first = chart('NVDA', 'daily', { pinned: true })
  const second = chart('AAPL')
  const child = store.add()
  save(store, MAIN_WINDOW, [first, second])
  save(store, child, [chart('MSFT')])
  store.setBounds(child, { x: 60, y: 100, width: 900, height: 750, maximized: true })
  assert.equal(store.closeTabs(MAIN_WINDOW, [first.id]), true)
  store.remove(child, true)
  assert.deepEqual(store.reopen(MAIN_WINDOW), { id: child, window: true })
  assert.equal(store.windows.get(child).bounds.maximized, true)
  assert.deepEqual(store.reopen(MAIN_WINDOW), { id: MAIN_WINDOW, window: false })
  assert.equal(store.session(MAIN_WINDOW).state.items[0].pinned, true)
  assert.equal(store.session(MAIN_WINDOW).state.active, first.id)
  store.closeTabs(MAIN_WINDOW, [first.id, second.id])
  assert.equal(store.session(MAIN_WINDOW).state.items[0].page, null)
})
