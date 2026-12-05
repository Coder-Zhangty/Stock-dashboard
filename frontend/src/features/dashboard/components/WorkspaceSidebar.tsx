import { useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { Activity, AlarmClock, ArrowDown, BarChart3, BellPlus, Bookmark, CalendarDays, ChevronDown, Ellipsis, Layers, ListFilter, Newspaper, Plus, Search, ShieldCheck, Sparkles, Trash2, Waves, X } from 'lucide-react'
import NewsFeed from '../../../components/NewsFeed'
import NewsArticleDrawer from '../../../components/NewsArticleDrawer'
import { useNews, useWatchlistQuotes } from '../../../hooks/useMarket'
import { latestFutuQuote, type FutuPushQuotes } from '../../../hooks/useFutuQuoteStream'
import { useI18n } from '../../../i18n/I18nProvider'
import type { Drawing } from '../../../lib/chartDrawings'
import type { KLineItem, MarketContext, NewsItem, StockQuote, WatchlistItem } from '../../../types'
import type { TimelineEvent } from '../../../types/research'
import { formatMarketTime } from '../../../lib/marketTime'
import { toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from '../workspacePreferences'
import { TIMEFRAMES, type Timeframe } from '../chartPeriods'
import type { SymbolIdentity } from '../useSymbolIdentity'
import { FUTU_TYPES, futuCode } from '../futuSymbols'
import type { ArtworkHint } from '../instrumentArtwork'
import InstrumentIcon from './InstrumentIcon'
import SymbolPicker from './SymbolPicker'
import WorkspaceSymbolOverview from './WorkspaceSymbolOverview'
import { changeAmountText, changeText, direction, priceDigits, valueText } from './workspaceQuote'
import { f10Target } from '../../researchCenter/contracts'

export const WORKSPACE_PANELS = [
  { key: 'watchlist', icon: Bookmark },
  { key: 'alerts', icon: AlarmClock },
  { key: 'objects', icon: Layers },
  { key: 'research', icon: BarChart3 },
  { key: 'studio', icon: Sparkles },
  { key: 'events', icon: CalendarDays },
  { key: 'radar', icon: Activity },
  { key: 'micro', icon: Waves },
  { key: 'trading', icon: ShieldCheck },
  { key: 'scan', icon: ListFilter },
  { key: 'news', icon: Newspaper },
] as const

export type WorkspacePanel = (typeof WORKSPACE_PANELS)[number]['key']

interface Props {
  panel: WorkspacePanel
  close: () => void
  symbol: WorkspaceSymbol
  identity: SymbolIdentity
  quote: StockQuote | null
  quoteError: boolean
  pushed: FutuPushQuotes
  latest?: KLineItem
  eventsForSymbol?: TimelineEvent[]
  onOpenEvents: () => void
  watchlist: WatchlistItem[]
  watchlistLoading: boolean
  onAddSymbol: (symbol: WorkspaceSymbol, name?: string, exchange?: string | null, artwork?: ArtworkHint) => void
  adding: boolean
  onSelectSymbol: (symbol: WorkspaceSymbol) => void
  onOpenScreener: () => void
  onOpenDetails: () => void
  onOpenMarketData?: () => void
  onOpenF10?: (symbol: WorkspaceSymbol, kind?: string) => void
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
      {props.panel !== 'watchlist' && <header className="workspace-sidebar-heading">
        <h2>{t(`workspace.${props.panel}`)}</h2>
        <button type="button" className="workspace-tool" onClick={props.close} aria-label={t('workspace.closePanel')} title={t('workspace.closePanel')}>
          <X size={16} />
        </button>
      </header>}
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

const WATCH_COLUMNS = ['symbol', 'latest_price', 'change_amount', 'change_pct'] as const
type WatchColumn = typeof WATCH_COLUMNS[number]
const WATCH_COLUMN_LABELS: Record<WatchColumn, string> = {
  symbol: 'workspace.watchlistSymbol', latest_price: 'dashboard.stocklist.price',
  change_amount: 'workspace.watchlistChange', change_pct: 'dashboard.stocklist.change',
}

function WatchlistPanel(props: Props) {
  const { watchlist, watchlistLoading, symbol, quote, onSelectSymbol, onOpenScreener, onAddSymbol, adding } = props
  const { t, locale } = useI18n()
  const pushedAt = (code: string, market: string) => {
    const key = futuCode({ code, market: toWorkspaceMarket(market) })
    return key ? props.pushed[key] : undefined
  }
  const { quotes } = useWatchlistQuotes(watchlist, true, (code, market) => {
    const push = pushedAt(code, market)
    return !!push && !push.disconnected && Date.now() - push.data_time_ms < 15_000
  })
  const layout = useRef<HTMLDivElement>(null)
  const [query, setQuery] = useState('')
  const [searching, setSearching] = useState(false)
  const [picker, setPicker] = useState(false)
  const [folded, setFolded] = useState<Set<string>>(new Set())
  const [market, setMarket] = useState('ALL')
  const [detailSize, setDetailSize] = useState(44)
  const [sort, setSort] = useState<{ column: WatchColumn; descending: boolean }>()
  const selected = workspaceSymbolKey(symbol)
  const groupBy = (market: string, kind?: string) => market === 'FUTU' && kind && FUTU_TYPES[kind] ? kind : market
  const watchMarket = (market: string) => market === 'CRYPTO' ? 'CRYPTO' as const : toWorkspaceMarket(market)
  const saved = watchlist.some((item) => item.code === symbol.code && watchMarket(item.market) === symbol.market)
  const search = query.trim().toLowerCase()
  const rows = watchlist.map((item) => {
    const itemSymbol = { code: item.code, market: watchMarket(item.market) }
    const key = workspaceSymbolKey(itemSymbol)
    const push = pushedAt(item.code, item.market)
    const batched = push ? latestFutuQuote(quotes[item.code] ?? {}, push) : quotes[item.code]
    const snap = key === selected && quote && !(batched?.quote_at && (
      !quote.quote_at || Date.parse(batched.quote_at) > Date.parse(quote.quote_at)
    )) ? quote : batched
    const name = (key === selected ? props.identity.name : undefined) ??
      (snap?.name && snap.name !== item.code ? snap.name : item.name)
    return { item, itemSymbol, key, snap, name, group: groupBy(itemSymbol.market, item.instrument_type) }
  }).filter(({ item, itemSymbol, name }) => (market === 'ALL' || market === itemSymbol.market) &&
    `${item.code} ${name}`.toLowerCase().includes(search))
  if (sort) rows.sort((left, right) => {
    const factor = sort.descending ? -1 : 1
    if (sort.column === 'symbol') return factor * left.item.code.localeCompare(right.item.code, undefined, { numeric: true })
    const a = left.snap?.[sort.column], b = right.snap?.[sort.column]
    if (a == null) return b == null ? 0 : 1
    if (b == null) return -1
    return factor * (a - b)
  })
  const closeMenu = (element: HTMLElement) => element.closest('details')?.removeAttribute('open')
  const resizeDetails = (value: number) => setDetailSize(Math.max(20, Math.min(75, Math.round(value))))

  return (
    <div className="workspace-watch-panel" ref={layout} style={{ '--workspace-details-size': `${detailSize}%` } as CSSProperties}>
      <header className="workspace-sidebar-heading workspace-watch-heading">
        <details className="workspace-menu workspace-watch-market">
          <summary className="workspace-tool"><h2>{t('workspace.watchlist')}</h2><ChevronDown size={14} /></summary>
          <div className="workspace-menu-content">
            {(['ALL', 'CN', 'HK', 'US', 'CRYPTO', 'FUTU'] as const).map((item) => <button key={item} type="button" className="workspace-tool"
              aria-pressed={market === item} onClick={(event) => { setMarket(item); closeMenu(event.currentTarget) }}>
              {t(item === 'ALL' ? 'workspace.watchlistAll' : `workspace.market.${item}`)}
            </button>)}
          </div>
        </details>
        <div className="workspace-watch-buttons">
          <button type="button" className="workspace-tool" onClick={() => setPicker(true)} disabled={adding}
            aria-label={t('workspace.watchlistAddSymbol')} title={t('workspace.watchlistAddSymbol')}><Plus size={20} /></button>
          <button type="button" className="workspace-tool" aria-pressed={searching}
            aria-label={t('workspace.watchlistSearch')} title={t('workspace.watchlistSearch')}
            onClick={() => { if (searching) setQuery(''); setSearching(!searching) }}><Search size={17} /></button>
          <details className="workspace-menu workspace-watch-more">
            <summary className="workspace-tool" aria-label={t('workspace.watchlistActions')} title={t('workspace.watchlistActions')}>
              <Ellipsis size={20} />
            </summary>
            <div className="workspace-menu-content">
              <button type="button" className="workspace-tool" onClick={(event) => {
                 closeMenu(event.currentTarget); onAddSymbol(symbol, props.identity.name, props.identity.exchange, props.identity)
              }} disabled={symbol.expression || symbol.market === 'CRYPTO' || saved || adding}>{t('workspace.addCurrent')}</button>
              <button type="button" className="workspace-tool" onClick={(event) => {
                setSort(undefined); closeMenu(event.currentTarget)
              }} disabled={!sort}>{t('workspace.watchlistResetSort')}</button>
              <button type="button" className="workspace-tool" onClick={(event) => { closeMenu(event.currentTarget); onOpenScreener() }}>
                {t('workspace.screener')}
              </button>
              <button type="button" className="workspace-tool" onClick={props.close}>{t('workspace.closePanel')}</button>
            </div>
          </details>
        </div>
      </header>
      {searching && <div className="workspace-watch-controls">
        <label className="workspace-watch-search">
          <Search size={14} aria-hidden="true" />
          <input autoFocus type="search" aria-label={t('workspace.watchlistSearch')} placeholder={t('workspace.watchlistSearch')}
            value={query} onChange={(event) => setQuery(event.target.value)} />
        </label>
      </div>}
      <div className="workspace-watchlist">
        <table>
          <thead><tr>
            {WATCH_COLUMNS.map((column) => <th key={column} scope="col" aria-sort={sort?.column === column ?
              sort.descending ? 'descending' : 'ascending' : undefined}>
              <button type="button" onClick={() => setSort({ column, descending: sort?.column === column ? !sort.descending : column !== 'symbol' })}>
                {t(WATCH_COLUMN_LABELS[column])}{sort?.column === column && <ArrowDown size={10} aria-hidden="true"
                  style={{ rotate: sort.descending ? undefined : '180deg' }} />}
              </button>
            </th>)}
          </tr></thead>
          {[...new Set(['CN', 'HK', 'US', 'CRYPTO', ...rows.map(({ group }) => group)])].map((market) => {
            const group = rows.filter((item) => item.group === market)
            if (!group.length) return null
            return (
              <tbody key={market}>
                <tr className="workspace-watch-group"><th colSpan={4} scope="rowgroup">
                  <button type="button" aria-expanded={!folded.has(market)} onClick={() => setFolded((previous) => {
                    const next = new Set(previous)
                    if (next.has(market)) next.delete(market)
                    else next.add(market)
                    return next
                  })}><ChevronDown size={13} aria-hidden="true" />
                    {FUTU_TYPES[market]?.[locale === 'zh-CN' ? 0 : 1] ?? t(`workspace.market.${market}`)} <small>{group.length}</small></button>
                </th></tr>
                {!folded.has(market) && group.map(({ item, itemSymbol, key, snap, name }) => {
                  const digits = priceDigits(snap?.latest_price, snap?.prev_close)
                  const stale = snap?.stale || (snap === quote && props.quoteError)
                  const stamp = Date.parse(snap?.quote_at ?? '')
                  const time = Number.isFinite(stamp) ? `${formatMarketTime(stamp, locale, {
                    dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23',
                  })} UTC+8` : null
                  const status = [snap?.source && t(`quote.source.${snap.source}`), stale && t('quote.cached'), time].filter(Boolean).join(' · ')
                  return (
                    <tr key={key} data-active={key === selected} onClick={() => onSelectSymbol(itemSymbol)}>
                      <td>
                        <button type="button" title={`${name} · ${item.code}`} aria-current={key === selected || undefined}
                          onClick={(event) => { event.stopPropagation(); onSelectSymbol(itemSymbol) }}>
                           <InstrumentIcon symbol={itemSymbol} venue={item.market} kind={item.instrument_type}
                             iconUrl={item.icon_url ?? (key === selected ? props.identity.iconUrl : undefined)}
                             underlyingCode={item.underlying_code ?? (key === selected ? props.identity.underlyingCode : undefined)} size={23} />
                           <span className="workspace-watch-identity"><strong>{itemSymbol.market === 'FUTU' ? item.code.slice(item.code.indexOf('.') + 1) : item.code}</strong>
                             {name !== item.code && <small>{name}</small>}</span>
                         </button>
                         {props.onOpenF10 && f10Target(itemSymbol, item.instrument_type) &&
                           <button type="button" className="workspace-tool research-f10-row" aria-label={`F10 ${item.code}`}
                             onClick={(event) => { event.stopPropagation(); props.onOpenF10?.(itemSymbol, item.instrument_type) }}>F10</button>}
                      </td>
                      <td data-quote-stale={!!stale} title={status || undefined}>{valueText(snap?.latest_price, digits)}</td>
                      <td data-direction={direction(snap?.change_amount)}>{changeAmountText(snap?.change_amount, digits)}</td>
                      <td data-direction={direction(snap?.change_pct)}>{changeText(snap?.change_pct)}</td>
                    </tr>
                  )
                })}
              </tbody>
            )
          })}
        </table>
        {!watchlist.length && <p className="workspace-panel-message">{t(watchlistLoading ? 'dashboard.watchlist.loading' : 'dashboard.watchlist.empty')}</p>}
        {watchlist.length > 0 && !rows.length && <p className="workspace-panel-message">{t('workspace.watchlistNoMatches')}</p>}
      </div>
      <div className="workspace-watch-divider" role="separator" tabIndex={0} aria-orientation="horizontal"
        aria-label={t('workspace.watchlistResize')} aria-valuemin={20} aria-valuemax={75} aria-valuenow={detailSize}
        onPointerDown={(event) => { if (event.button === 0) event.currentTarget.setPointerCapture(event.pointerId) }}
        onPointerMove={(event) => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId) || !layout.current) return
          const bounds = layout.current.getBoundingClientRect()
          resizeDetails((bounds.bottom - event.clientY) / bounds.height * 100)
        }}
        onKeyDown={(event) => {
          if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
          event.preventDefault()
          resizeDetails(detailSize + (event.key === 'ArrowUp' ? 5 : -5))
        }} />
      <WorkspaceSymbolOverview key={selected} {...props} />
      {picker && <SymbolPicker symbol={symbol} watchlist={watchlist} onClose={() => setPicker(false)}
         onAdd={(row) => onAddSymbol(row, row.name, row.exchange, row)} />}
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
