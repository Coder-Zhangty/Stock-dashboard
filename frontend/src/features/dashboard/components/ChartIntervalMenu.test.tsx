import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../../../i18n/I18nProvider'
import ChartIntervalMenu from './ChartIntervalMenu'

afterEach(() => localStorage.clear())

it('shows interval groups and keeps unsupported data and favorites distinct', () => {
  localStorage.setItem('aurora-locale', 'en-US')
  const select = vi.fn()
  const renderMenu = () => render(<I18nProvider>
    <ChartIntervalMenu symbol={{ market: 'CN', code: '600519' }} period="15min" onPeriodChange={select} />
  </I18nProvider>)

  const first = renderMenu()
  const details = first.container.querySelector('details')!
  details.open = true
  expect(screen.getByText('Snapshot')).toBeInTheDocument()
  expect(within(screen.getByRole('group', { name: 'Ticks' })).getByRole('button', { name: '1T · No data feed' })).toBeDisabled()
  expect(within(screen.getByRole('group', { name: 'Seconds' })).getByRole('button', { name: '1s · No data feed' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '1m · No data feed' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '4H' })).toBeEnabled()

  const toolbar = screen.getByRole('group', { name: 'Favorite intervals' })
  fireEvent.click(screen.getByRole('button', { name: 'Favorite 4H' }))
  fireEvent.click(within(toolbar).getByRole('button', { name: '4H' }))
  expect(select).toHaveBeenCalledExactlyOnceWith('240min')
  expect(details.open).toBe(false)

  first.unmount()
  renderMenu()
  expect(within(screen.getByRole('group', { name: 'Favorite intervals' })).getByRole('button', { name: '4H' })).toBeInTheDocument()
})

it('shows the active interval in the compact trigger and updates favorites in the primary toolbar', () => {
  localStorage.setItem('aurora-locale', 'en-US')
  const view = render(<I18nProvider>
    <ChartIntervalMenu symbol={{ market: 'CRYPTO', code: 'BTC-USD' }} period="5min" onPeriodChange={vi.fn()} compact />
    <ChartIntervalMenu symbol={{ market: 'CN', code: '600519' }} period="daily" onPeriodChange={vi.fn()} live />
  </I18nProvider>)
  expect(view.container.querySelector('summary')).toHaveTextContent('5m')
  expect(screen.getByText('Live')).toBeInTheDocument()
  const [compact, primary] = screen.getAllByRole('group', { name: 'Chart interval' })
  expect(within(compact).queryByRole('group', { name: 'Favorite intervals' })).not.toBeInTheDocument()
  compact.querySelector('details')!.open = true
  fireEvent.click(within(compact).getByRole('button', { name: 'Favorite 4H' }))
  const favorites = within(primary).getByRole('group', { name: 'Favorite intervals' })
  expect(within(favorites).getByRole('button', { name: '4H' })).toBeInTheDocument()
})
