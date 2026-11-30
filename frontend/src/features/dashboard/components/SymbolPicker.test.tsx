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
  return { input: screen.getByRole('combobox'), onSelect, onClose }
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
    expect(screen.getByRole('button', { name: 'Hong Kong' })).toHaveAttribute('aria-pressed', 'true')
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
})
