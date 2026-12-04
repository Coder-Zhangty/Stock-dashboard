import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../../i18n/I18nProvider'
import { requestJson } from '../../../services/api'
import type { WatchlistItem } from '../../../types'
import SymbolPicker from './SymbolPicker'

vi.mock('../../../services/api', () => ({ requestJson: vi.fn() }))
const mockSearch = vi.mocked(requestJson<unknown[]>)

const show = (watchlist: WatchlistItem[] = []) => {
  const onSelect = vi.fn()
  const onClose = vi.fn()
  render(
    <I18nProvider>
      <SymbolPicker symbol={{ code: '600519', market: 'CN' }} watchlist={watchlist} onSelect={onSelect} onClose={onClose} />
    </I18nProvider>,
  )
  return { input: screen.getByRole('combobox', { name: 'Symbol search' }), onSelect, onClose }
}

const queryOf = (path: string) => new URL(path, 'http://localhost').searchParams

beforeAll(() => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false } },
  })
})

beforeEach(() => {
  localStorage.setItem('aurora-locale', 'en-US')
  mockSearch.mockReset()
})

afterEach(cleanup)

describe('SymbolPicker', () => {
  it('searches all markets by default and opens the keyboard-highlighted result', async () => {
    mockSearch.mockImplementation(async (path) => {
      if (queryOf(path).get('q') !== 'ali') return []
      return [
        { code: '09988', name: 'Alibaba', market: 'HK', exchange: 'HKEX' },
        { code: 'BABA', name: 'Alibaba Group', market: 'US', exchange: 'NYSE' },
      ]
    })
    const { input, onSelect, onClose } = show()
    expect(input).toHaveFocus()
    expect(screen.getByRole('button', { name: 'All' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.change(input, { target: { value: 'Ali' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onSelect).not.toHaveBeenCalled()
    const hk = await screen.findByRole('option', { name: /09988/ })
    const us = screen.getByRole('option', { name: /^BABA / })
    expect(hk).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    expect(input).toHaveAttribute('aria-activedescendant', us.id)
    expect(us).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    expect(hk).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onSelect).toHaveBeenCalledWith({ code: 'BABA', market: 'US' })
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('ignores replaced requests and reuses previous catalog matches when offline', async () => {
    const found = { code: '00700', name: 'Tencent Holdings', market: 'HK', aliases: ['腾讯控股'] }
    let staleReply: (rows: unknown[]) => void = () => {}
    mockSearch.mockImplementation(async (path) => {
      const query = queryOf(path).get('q')
      if (query === 'tes') return new Promise((resolve) => { staleReply = resolve })
      if (query === 'tenc') return [found]
      if (query === '腾讯') throw new Error('Offline')
      return []
    })
    const { input } = show()
    fireEvent.change(input, { target: { value: 'tes' } })
    await waitFor(() => expect(requestJson).toHaveBeenCalledWith(
      expect.stringContaining('q=tes&'), expect.objectContaining({ signal: expect.any(AbortSignal) }),
    ))
    fireEvent.change(input, { target: { value: 'HK:tenc' } })
    const staleRequest = mockSearch.mock.calls.find(([path]) => queryOf(path).get('q') === 'tes')
    expect(staleRequest?.[1]?.signal?.aborted).toBe(true)
    expect(screen.getByRole('button', { name: 'Hong Kong' })).toBeInTheDocument()
    expect(await screen.findByRole('option', { name: /Tencent Holdings/ })).toBeInTheDocument()
    await act(async () => staleReply([{ code: 'TSLA', name: 'Tesla', market: 'US' }]))
    fireEvent.change(input, { target: { value: 'HK:腾讯' } })
    expect(screen.getByRole('option', { name: /Tencent Holdings/ })).toBeInTheDocument()
    await waitFor(() => expect(mockSearch.mock.calls.some(([path]) => (
      queryOf(path).get('q') === '腾讯' && queryOf(path).get('market') === 'HK'
    ))).toBe(true))
    expect(screen.getByRole('option', { name: /Tencent Holdings/ })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /Tesla/ })).not.toBeInTheDocument()
  })

  it('can open a watchlist match before searching and preserves synthetic chart input', () => {
    mockSearch.mockResolvedValue([])
    const { input, onSelect, onClose } = show([
      { code: '1810', name: 'Xiaomi', market: 'HK', added_at: '', notes: '' },
    ])
    fireEvent.change(input, { target: { value: 'xiao' } })
    expect(within(screen.getByRole('listbox')).getByRole('option', { name: /01810/ })).toBeInTheDocument()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onSelect).toHaveBeenLastCalledWith({ code: '01810', market: 'HK' })
    fireEvent.change(input, { target: { value: 'US:NVDA / US:QQQ' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onSelect).toHaveBeenLastCalledWith({ code: 'US:NVDA / US:QQQ', market: 'CN', expression: true })
    fireEvent(screen.getByRole('dialog'), new Event('cancel'))
    expect(onClose).toHaveBeenCalledTimes(3)
  })

  it('filters Futu results by type and opens mixed-case futures contract codes unchanged', async () => {
    mockSearch.mockImplementation(async (path) => path.includes('/futu/search') ? [
      { code: 'HK.HSImain', name: 'Hang Seng Futures', market: 'HK', sec_type: 'FUTURE' },
      { code: 'HK.800000', name: 'Hang Seng Index', market: 'HK', sec_type: 'IDX' },
      { code: 'US.ESmain', name: 'E-Mini Futures', market: 'US', sec_type: 'FUTURE' },
    ] : [])
    const { input, onSelect } = show()
    fireEvent.change(input, { target: { value: 'Hang Seng' } })
    fireEvent.click(screen.getByRole('button', { name: 'Futures' }))
    fireEvent.change(screen.getByRole('combobox', { name: 'Source' }), { target: { value: 'HK' } })
    const result = await screen.findByRole('option', { name: /Hang Seng Futures/ })
    expect(screen.queryByRole('option', { name: /Hang Seng Index|E-Mini/ })).not.toBeInTheDocument()
    fireEvent.click(result)
    expect(onSelect).toHaveBeenCalledWith({ market: 'FUTU', code: 'HK.HSImain' })
  })

  it('previews slash pairs after typing and narrows cached results without stale matches', async () => {
    mockSearch.mockImplementation(async (path) => {
      if (!path.includes('/futu/search') || queryOf(path).get('q') !== 'eur/usd') return []
      return [{ code: 'FX.EURUSD', name: 'Euro / US Dollar', sec_type: 'FOREX' }]
    })
    const { input, onSelect } = show()
    fireEvent.click(screen.getByRole('button', { name: 'Forex' }))
    fireEvent.change(input, { target: { value: 'EUR/USD' } })
    expect(await screen.findByRole('option', { name: /FX.EURUSD/ })).toBeVisible()
    fireEvent.change(input, { target: { value: 'EUR/US' } })
    expect(screen.getByRole('option', { name: /FX.EURUSD/ })).toBeVisible()
    fireEvent.change(input, { target: { value: 'USDJPY' } })
    expect(screen.queryByRole('option', { name: /FX.EURUSD/ })).not.toBeInTheDocument()
    expect(onSelect).not.toHaveBeenCalled()
  })

  it.each([
    ['Bonds', 'BD.112345', 'BOND', '11234'],
    ['Economy', 'MACRO.US.1003000001', 'EC', 'cpi'],
    ['Options', 'US.AAPL261218C350000', 'DRVT', 'aapl26'],
    ['Event contracts', 'EC.KXNBA-27-SAS', 'PREDICTION', 'kxnba'],
    ['Other', 'FTSN.1234', 'OTC_STRUCT_NOTES', '1234'],
  ])('shows a type-specific live preview under More: %s', async (label, code, type, inputText) => {
    mockSearch.mockImplementation(async (path) => queryOf(path).get('q') === inputText && path.includes('/futu/search')
      ? [{ code, name: `Matching ${label}`, sec_type: type }]
      : [])
    const { input, onSelect } = show()
    const more = screen.getByText('More', { selector: 'summary' }).closest('details')!
    more.open = true
    fireEvent.click(within(more).getByRole('button', { name: label }))
    fireEvent.change(input, { target: { value: inputText } })
    const result = await screen.findByRole('option', { name: new RegExp(`Matching ${label}`) })
    expect(onSelect).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(result).toBeInTheDocument()
    expect(onSelect).toHaveBeenCalledWith({ market: 'FUTU', code })
  })

  it.each([
    ['Funds', 'US.SPY', 'ETF', 'SPY'],
    ['Crypto', 'CC.BTCUSDT', 'CRYPTO', 'BTC/USDT'],
    ['Indices', 'US..IXIC', 'IDX', 'nasdaq'],
  ])('updates the preview while typing in the %s tab', async (label, code, type, inputText) => {
    mockSearch.mockImplementation(async (path) => path.includes('/futu/search') && queryOf(path).get('q') === inputText.toLowerCase()
      ? [{ code, name: `${label} from Futu`, sec_type: type }] : [])
    const { input } = show()
    fireEvent.click(screen.getByRole('button', { name: label }))
    fireEvent.change(input, { target: { value: inputText } })
    expect(await screen.findByRole('option', { name: new RegExp(`${label} from Futu`) })).toBeVisible()
  })
})
