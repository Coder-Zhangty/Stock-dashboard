import type { StockQuote } from '../types'
import { ArrowDown, ArrowUp, ArrowUpDown, SearchX, Star } from 'lucide-react'
import { useI18n } from '../i18n/I18nProvider'
import { SkeletonTable } from './common/Skeleton'
import InstrumentIcon from '../features/dashboard/components/InstrumentIcon'
import { toWorkspaceMarket } from '../features/dashboard/workspacePreferences'

interface Props {
  data: StockQuote[]
  loading: boolean
  loadingMore?: boolean
  expandedColumns?: boolean
  onSelect: (code: string) => void
  onAddWatchlist?: (code: string, name: string, market: string) => void
  sortBy: string
  sortOrder: string
  onSort: (column: string) => void
}

const fmtNum = (n: number, decimals = 2) => {
  if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿'
  if (n >= 1e4) return (n / 1e4).toFixed(2) + '万'
  return n.toFixed(decimals)
}

const METRICS = [
  { key: 'volume', label: 'volume', format: fmtNum },
  { key: 'amount', label: 'amount', format: fmtNum },
  { key: 'turnover', label: 'turnover', format: (value: number) => `${value.toFixed(2)}%` },
  { key: 'volume_ratio', label: 'volumeRatio' },
  { key: 'pe', label: 'pe' },
  { key: 'pb', label: 'pb' },
  { key: 'amplitude', label: 'amplitude', format: (value: number) => `${value.toFixed(2)}%` },
  { key: 'total_market_cap', label: 'marketCap', format: fmtNum },
] as const

export default function StockList({ data, loading, loadingMore, expandedColumns = false, onSelect, onAddWatchlist, sortBy, sortOrder, onSort }: Props) {
  const { t } = useI18n()
  const metrics = expandedColumns ? METRICS : METRICS.slice(0, 2)
  const sortDirection = sortOrder === 'desc' ? 'descending' : 'ascending'

  if (loading) {
    return <SkeletonTable rows={8} cols={5} />
  }

  if (!data.length) {
    return <div className="terminal-empty"><SearchX size={25} aria-hidden="true" />{t('terminal.noStocks')}</div>
  }

  const heading = (key: string, label: string) => {
    const Arrow = sortBy !== key ? ArrowUpDown : sortOrder === 'desc' ? ArrowDown : ArrowUp
    return (
      <button type="button" className="terminal-sort" data-active={sortBy === key} onClick={() => onSort(key)}>
        {t(`dashboard.stocklist.${label}`)}
        <Arrow size={12} aria-hidden="true" />
      </button>
    )
  }

  return (
    <div>
      <table className="terminal-stock-table" data-expanded={expandedColumns}>
        <thead>
          <tr>
            <th scope="col" aria-sort={sortBy === 'name' || sortBy === 'code' ? sortDirection : undefined}>
              <div className="terminal-symbol-sort">{heading('name', 'name')}{heading('code', 'code')}</div>
            </th>
            <th scope="col" aria-sort={sortBy === 'latest_price' ? sortDirection : undefined}>{heading('latest_price', 'price')}</th>
            <th scope="col" aria-sort={sortBy === 'change_pct' ? sortDirection : undefined}>{heading('change_pct', 'change')}</th>
            {metrics.map(({ key, label }) => (
              <th key={key} scope="col" className="terminal-stock-metric" aria-sort={sortBy === key ? sortDirection : undefined}>
                {heading(key, label)}
              </th>
            ))}
            {onAddWatchlist && <th scope="col" className="terminal-stock-action"><span className="sr-only">{t('dashboard.tab.watchlist')}</span></th>}
          </tr>
        </thead>
        <tbody>
          {data.map((stock) => {
            const price = stock.latest_price ?? 0
            const move = stock.change_pct ?? 0
            return (
              <tr
                key={stock.code}
                onClick={() => onSelect(stock.code)}
              >
                <td>
                  <button type="button" className="terminal-symbol" onClick={(event) => { event.stopPropagation(); onSelect(stock.code) }}>
                     <InstrumentIcon symbol={{ code: stock.code, market: stock.market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(stock.market) }} venue={stock.market} />
                     <span className="terminal-symbol-label"><strong title={stock.name}>{stock.name}</strong><small>{stock.code}</small></span>
                  </button>
                </td>
                <td className="terminal-stock-price">{price > 0 ? price.toFixed(2) : '—'}</td>
                <td>
                  <span className="terminal-move" data-direction={!price || move === 0 ? 'flat' : move > 0 ? 'up' : 'down'}>
                    {price > 0 ? `${move > 0 ? '+' : ''}${move.toFixed(2)}%` : '—'}
                  </span>
                </td>
                {metrics.map((metric) => {
                  const value = stock[metric.key] ?? 0
                  return <td key={metric.key} className="terminal-stock-metric">{value ? ('format' in metric ? metric.format(value) : value.toFixed(2)) : '—'}</td>
                })}
                {onAddWatchlist && (
                  <td className="terminal-stock-action">
                    <button
                      onClick={(e) => { e.stopPropagation(); onAddWatchlist(stock.code, stock.name, stock.market) }}
                      className="terminal-icon-button terminal-icon-plain"
                      title={t('dashboard.watchlist.addTitle')}
                      aria-label={`${t('dashboard.watchlist.addTitle')} ${stock.name}`}
                    >
                      <Star size={15} />
                    </button>
                  </td>
                )}
              </tr>
            )
          })}
        </tbody>
      </table>
      {loadingMore && (
        <div className="text-text-secondary text-[10px] text-center py-2">{t('dashboard.market.loadingMore')}</div>
      )}
    </div>
  )
}
