import { useState, type ReactNode } from 'react'
import { Activity, ArrowRight, BarChart3, Bell, BellPlus, Bot, CalendarDays, Layers, ListFilter, Newspaper, Plus, Search, ShieldCheck, Sparkles, Star, Trash2, Waves, X } from 'lucide-react'
import NewsFeed from '../../../components/NewsFeed'
import NewsArticleDrawer from '../../../components/NewsArticleDrawer'
import { useNews, useWatchlistQuotes } from '../../../hooks/useMarket'
import { useI18n } from '../../../i18n/I18nProvider'
import type { Drawing } from '../../../lib/chartDrawings'
import type { MarketContext, NewsItem, StockQuote, WatchlistItem } from '../../../types'
import { toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from '../workspacePreferences'
import { TIMEFRAMES, type Timeframe } from '../chartPeriods'
import QuoteStatus from './QuoteStatus'

export const WORKSPACE_PANELS = [
  { key: 'watchlist', icon: Star },
  { key: 'research', icon: BarChart3 },
  { key: 'studio', icon: Sparkles },
  { key: 'alerts', icon: Bell },
  { key: 'events', icon: CalendarDays },
  { key: 'radar', icon: Activity },
  { key: 'micro', icon: Waves },
  { key: 'trading', icon: ShieldCheck },
  { key: 'scan', icon: ListFilter },
  { key: 'news', icon: Newspaper },
  { key: 'objects', icon: Layers },
] as const

export type WorkspacePanel = (typeof WORKSPACE_PANELS)[number]['key']

export const direction = (value: number | undefined) => value == null || value === 0 ? 'flat' : value > 0 ? 'up' : 'down'
export const valueText = (value: number | undefined) => value == null ? '—' : value.toFixed(2)
export const changeText = (value: number | undefined) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`

interface Props {
  panel: WorkspacePanel
  close: () => void
  symbol: WorkspaceSymbol
  quote: StockQuote | null
  quoteError: boolean
  watchlist: WatchlistItem[]
  watchlistLoading: boolean
  addCurrent: () => void
  adding: boolean
  onSelectSymbol: (symbol: WorkspaceSymbol) => void
  onOpenScreener: () => void
  onOpenDetails: () => void
  onChatWithAI: (context: MarketContext) => void
  drawings: Drawing[]
  onDeleteDrawing: (index: number) => void
  onDrawingTimeframes: (index: number, timeframes: Timeframe[]) => void
  onDrawingAlert: (id: string) => void
  drawingBusy: boolean
  detailsAvailable: boolean
  research: ReactNode
  studio: ReactNode
  alerts: ReactNode
  events: ReactNode
  radar: ReactNode
  scan: ReactNode
  micro: ReactNode
  trading: ReactNode
}

export default function WorkspaceSidebar(props: Props) {
  const { t } = useI18n()
  return (
    <aside className="workspace-sidebar" aria-label={t(`workspace.${props.panel}`)}>
      <header className="workspace-sidebar-heading">
        <h2>{t(`workspace.${props.panel}`)}{props.panel === 'watchlist' && <small>{props.watchlist.length}</small>}</h2>
        <button type="button" className="workspace-tool" onClick={props.close} aria-label={t('workspace.closePanel')} title={t('workspace.closePanel')}>
          <X size={16} />
        </button>
      </header>
      {props.panel === 'watchlist' && <WatchlistPanel {...props} />}
      {props.panel === 'research' && props.research}
      {props.panel === 'studio' && props.studio}
      {props.panel === 'alerts' && props.alerts}
      {props.panel === 'events' && props.events}
      {props.panel === 'radar' && props.radar}
      {props.panel === 'scan' && props.scan}
      {props.panel === 'micro' && props.micro}
      {props.panel === 'trading' && props.trading}
      {props.panel === 'news' && <NewsPanel />}
      {props.panel === 'objects' && (
        <div className="workspace-object-list">
          {props.drawings.map((drawing, index) => (
            <div key={drawing.id ?? index} className="workspace-object">
              <div>
                 <span>{drawing.label || t(`chart.${drawing.kind}`)} <small>#{index + 1}</small></span>
                {drawing.id && ['horizontal', 'trend', 'ray'].includes(drawing.kind) &&
                  <button type="button" className="workspace-tool" disabled={props.drawingBusy}
                    aria-label={t('alerts.bind')} title={t('alerts.bind')} onClick={() => props.onDrawingAlert(drawing.id!)}><BellPlus size={14} /></button>}
                <button type="button" className="workspace-tool" disabled={props.drawingBusy} onClick={() => props.onDeleteDrawing(index)}
                  aria-label={`${t('workspace.deleteDrawing')} ${index + 1}`} title={t('workspace.deleteDrawing')}><Trash2 size={15} /></button>
              </div>
              <details>
                <summary>{t('workspace.drawingVisibility')}: {drawing.visible_timeframes?.join(' / ') || t('workspace.range.ALL')}</summary>
                <div className="workspace-drawing-timeframes">
                  {Object.values(TIMEFRAMES).map((timeframe) => {
                    const visible = drawing.visible_timeframes ?? []
                    return <button key={timeframe} type="button" className="workspace-tool" aria-pressed={visible.includes(timeframe)}
                      disabled={props.drawingBusy} onClick={() => props.onDrawingTimeframes(index,
                        visible.includes(timeframe) ? visible.filter((item) => item !== timeframe) : [...visible, timeframe])}>{timeframe}</button>
                  })}
                </div>
              </details>
            </div>
          ))}
          {!props.drawings.length && <p className="workspace-panel-message">{t('workspace.noDrawings')}</p>}
        </div>
      )}
    </aside>
  )
}

function WatchlistPanel({ watchlist, watchlistLoading, symbol, quote, quoteError, onSelectSymbol, onOpenScreener,
  onOpenDetails, onChatWithAI, addCurrent, adding, detailsAvailable }: Props) {
  const { t } = useI18n()
  const { quotes } = useWatchlistQuotes(watchlist)
  const [query, setQuery] = useState('')
  const selected = workspaceSymbolKey(symbol)
  const saved = watchlist.some((item) => item.code === symbol.code && toWorkspaceMarket(item.market) === symbol.market)
  const search = query.trim().toLowerCase()
  const rows = watchlist.map((item) => {
    const itemSymbol = { code: item.code, market: toWorkspaceMarket(item.market) }
    const key = workspaceSymbolKey(itemSymbol)
    return { item, itemSymbol, key, snap: key === selected && quote ? quote : quotes[item.code] }
  }).filter(({ item }) => `${item.code} ${item.name}`.toLowerCase().includes(search))
  const positive = rows.filter(({ snap }) => direction(snap?.change_pct) === 'up').length
  const negative = rows.filter(({ snap }) => direction(snap?.change_pct) === 'down').length
  return (
    <div className="workspace-watch-panel">
      <div className="workspace-watch-controls">
        <label className="workspace-watch-search">
          <Search size={14} aria-hidden="true" />
          <input type="search" aria-label={t('workspace.watchlistSearch')} placeholder={t('workspace.watchlistSearch')}
            value={query} onChange={(event) => setQuery(event.target.value)} />
        </label>
        <div className="workspace-watch-summary">
          <strong>{t('workspace.watchlistAll')} <small>{rows.length}</small></strong>
          <span data-direction="up">{t('workspace.watchlistUp').replace('{count}', String(positive))}</span>
          <span data-direction="down">{t('workspace.watchlistDown').replace('{count}', String(negative))}</span>
        </div>
      </div>
      <div className="workspace-watchlist">
        <table>
          <thead><tr>
            <th scope="col">{t('dashboard.stocklist.name')}</th>
            <th scope="col">{t('dashboard.stocklist.price')}</th>
            <th scope="col">{t('dashboard.stocklist.change')}</th>
          </tr></thead>
          {(['CN', 'HK', 'US'] as const).map((market) => {
            const group = rows.filter(({ itemSymbol }) => itemSymbol.market === market)
            if (!group.length) return null
            return (
              <tbody key={market}>
                <tr className="workspace-watch-group"><th colSpan={3} scope="rowgroup">{t(`workspace.market.${market}`)} <small>{group.length}</small></th></tr>
                {group.map(({ item, itemSymbol, key, snap }) => (
                  <tr key={key} data-active={key === selected} onClick={() => onSelectSymbol(itemSymbol)}>
                    <td>
                      <button type="button" title={`${item.name} ${item.code}`} onClick={(event) => { event.stopPropagation(); onSelectSymbol(itemSymbol) }}>
                        <strong>{item.name}</strong><small>{item.code}{['SH', 'SZ', 'BJ'].includes(item.market) ? `.${item.market}` : ''}</small>
                      </button>
                    </td>
                    <td>{valueText(snap?.latest_price)}</td>
                    <td data-direction={direction(snap?.change_pct)}>{changeText(snap?.change_pct)}</td>
                  </tr>
                ))}
              </tbody>
            )
          })}
        </table>
        {!watchlist.length && <p className="workspace-panel-message">{t(watchlistLoading ? 'dashboard.watchlist.loading' : 'dashboard.watchlist.empty')}</p>}
        {watchlist.length > 0 && !rows.length && <p className="workspace-panel-message">{t('workspace.watchlistNoMatches')}</p>}
        <div className="workspace-watch-actions">
          <button type="button" className="workspace-tool" onClick={addCurrent} disabled={!quote || saved || adding}>
            <Plus size={15} /> {t('workspace.addCurrent')}
          </button>
          <button type="button" className="workspace-tool" onClick={() => onOpenScreener()}>{t('workspace.screener')} <ArrowRight size={14} /></button>
        </div>
      </div>
      <section className="workspace-quote-panel" aria-label={t('workspace.details')}>
        <div className="workspace-quote-symbol"><strong>{quote?.name ?? symbol.code}</strong><small>{symbol.code} · {symbol.market}</small></div>
        {quote && <>
          <div className="workspace-quote-value">
            <strong>{valueText(quote.latest_price)}</strong>
            <small>{quote.currency ?? (symbol.market === 'CN' ? 'CNY' : symbol.market === 'HK' ? 'HKD' : 'USD')}</small>
            <span data-direction={direction(quote.change_pct)}>{changeText(quote.change_pct)}</span>
          </div>
          <QuoteStatus quote={quote} interrupted={quoteError} />
          <dl className="workspace-quote-grid">
            <div><dt>{t('stockdetail.quote.open')}</dt><dd>{valueText(quote.open)}</dd></div>
            <div><dt>{t('stockdetail.quote.prevClose')}</dt><dd>{valueText(quote.prev_close)}</dd></div>
            <div><dt>{t('stockdetail.quote.high')}</dt><dd>{valueText(quote.high)}</dd></div>
            <div><dt>{t('stockdetail.quote.low')}</dt><dd>{valueText(quote.low)}</dd></div>
          </dl>
        </>}
        <div className="workspace-watch-actions">
          {detailsAvailable && <button type="button" className="workspace-tool" onClick={onOpenDetails}>
            {t('workspace.details')} <ArrowRight size={14} />
          </button>}
          {quote && <button type="button" className="workspace-tool" onClick={() => onChatWithAI({
            code: quote.code, name: quote.name, price: quote.latest_price, prevClose: quote.prev_close,
            changePct: quote.change_pct, changeAmount: quote.change_amount, open: quote.open, high: quote.high,
            low: quote.low, volume: quote.volume, amount: quote.amount, turnover: quote.turnover ?? 0,
          })}><Bot size={15} /> {t('stockdetail.aiChat')}</button>}
        </div>
      </section>
    </div>
  )
}

function NewsPanel() {
  const { data, loading, loadingMore, hasMore, loadMore } = useNews()
  const [article, setArticle] = useState<NewsItem | null>(null)
  return (
    <>
      <NewsFeed data={data} loading={loading} loadingMore={loadingMore} hasMore={hasMore}
        onLoadMore={loadMore} onSelectArticle={setArticle} />
      <NewsArticleDrawer open={!!article} article={article} onClose={() => setArticle(null)} />
    </>
  )
}
