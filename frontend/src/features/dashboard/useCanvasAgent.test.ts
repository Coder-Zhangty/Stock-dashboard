import { describe, expect, it } from 'vitest'
import type { IndicatorPreference } from '../../types/indicator'
import type { CanvasView } from '../../types/canvasAgent'
import { prepareTransaction, reconcileTransaction } from './useCanvasAgent'

const view: CanvasView = { market: 'US', symbol: 'NVDA', timeframe: '1D' }
const ema = (length: number): IndicatorPreference => ({ indicatorId: 'talib_ema', enabled: true, params: { timeperiod: length }, colors: {} })

describe('canvas transactions', () => {
  it('undoes a grouped edit without overwriting independent indicator changes', () => {
    const before = { view, preferences: { fast: ema(7), slow: ema(55), other: ema(21) } }
    const tx = prepareTransaction('tx', 1, 'default', before, [
      { action_type: 'UPDATE_INDICATOR', instance_id: 'slow', indicator_id: 'talib_ema', params: { timeperiod: 60 }, colors: {}, title: 'EMA' },
      { action_type: 'REMOVE_INDICATOR', instance_id: 'fast', indicator_id: 'talib_ema', title: 'EMA' },
    ])
    const changed = reconcileTransaction(tx, before, true)!
    expect(changed.preferences).toEqual({ slow: ema(60), other: ema(21) })
    const current = { ...changed, preferences: { ...changed.preferences, other: ema(99), fresh: ema(105) } }
    const restored = reconcileTransaction(tx, current, false)!
    expect(Object.keys(restored.preferences)).toEqual(['fast', 'slow', 'other', 'fresh'])
    expect(restored.preferences).toEqual({ fast: ema(7), slow: ema(55), other: ema(99), fresh: ema(105) })
    expect(reconcileTransaction(tx, { ...current, preferences: { ...current.preferences, slow: ema(90) } }, false)).toBeNull()
  })

  it('restores a switched view and refuses stale targets', () => {
    const before = { view, preferences: { ema: ema(20) } }
    const next = { ...view, symbol: 'MSFT', timeframe: '1W' } as const
    const tx = prepareTransaction('tx', 0, 'default', before, [{ action_type: 'SWITCH_VIEW', view: next }])
    expect(reconcileTransaction(tx, before, true)?.view).toEqual(next)
    expect(reconcileTransaction(tx, tx.after, false)?.view).toEqual(view)
    expect(reconcileTransaction(tx, { ...before, view: { ...view, symbol: 'AAPL' } }, true)).toBeNull()
  })
})
