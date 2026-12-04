import { Star, Trash2 } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import type { StockQuote, WatchlistItem } from '../../../types'
import { toWorkspaceMarket } from '../workspacePreferences'
import InstrumentIcon from './InstrumentIcon'
import QuoteStatus from './QuoteStatus'

interface WatchlistTabProps {
  watchlist: WatchlistItem[]
  loading: boolean
  quotes: Record<string, Partial<StockQuote>>
  connected: boolean
  onSelect: (code: string, market: string) => void
  onRemove: (code: string) => void
}

export function WatchlistTab({ watchlist, loading, quotes, connected, onSelect, onRemove }: WatchlistTabProps) {
  const { t } = useI18n()

  if (loading) {
    return <p className="text-text-secondary text-xs p-4">{t('dashboard.watchlist.loading')}</p>
  }

  if (watchlist.length === 0) {
    return <div className="terminal-empty"><Star size={25} aria-hidden="true" />{t('dashboard.watchlist.empty')}</div>
  }

  return (
    <div className="overflow-auto">
      {watchlist.some(({ market }) => market !== 'HK' && market !== 'US') && (
        <p className="px-3 py-1 text-[10px] text-text-secondary">
          {t(connected ? 'quote.watchlistPush' : 'quote.watchlistPolling')}
        </p>
      )}
      <table className="terminal-stock-table">
        <thead>
          <tr>
            <th scope="col">{t('dashboard.stocklist.name')}</th>
            <th scope="col">{t('dashboard.stocklist.price')}</th>
            <th scope="col">{t('dashboard.stocklist.change')}</th>
            <th scope="col" className="terminal-stock-action"><span className="sr-only">{t('terminal.removeWatchlist')}</span></th>
          </tr>
        </thead>
        <tbody>
          {watchlist.map((item) => {
            const q = quotes[item.code]
            const pct = q?.change_pct ?? 0
            return (
              <tr
                key={`${item.market}:${item.code}`}
                onClick={() => onSelect(item.code, item.market)}
              >
                <td>
                  <button type="button" className="terminal-symbol" onClick={(event) => { event.stopPropagation(); onSelect(item.code, item.market) }}>
                     <InstrumentIcon symbol={{ code: item.code, market: item.market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(item.market) }}
                       venue={item.market} kind={item.instrument_type} iconUrl={item.icon_url} underlyingCode={item.underlying_code} />
                     <span className="terminal-symbol-label"><strong title={item.name}>{item.name}</strong><small>{item.code}</small></span>
                  </button>
                  {q && <div className="whitespace-normal"><QuoteStatus quote={q} /></div>}
                </td>
                <td className="terminal-stock-price">
                  {q?.latest_price?.toFixed(2) ?? '—'}
                </td>
                <td>
                  <span className="terminal-move" data-direction={pct > 0 ? 'up' : pct < 0 ? 'down' : 'flat'}>
                    {q?.change_pct != null ? `${pct > 0 ? '+' : ''}${pct.toFixed(2)}%` : '—'}
                  </span>
                </td>
                <td className="terminal-stock-action">
                  <button
                    onClick={(e) => { e.stopPropagation(); onRemove(item.code) }}
                    className="terminal-icon-button terminal-icon-plain"
                    title={t('terminal.removeWatchlist')}
                    aria-label={`${t('terminal.removeWatchlist')} ${item.name}`}
                  >
                    <Trash2 size={12} />
                  </button>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
