import { useSpotList, useNews, useWatchlist, useWatchlistQuotes, useIndices, useNewsSummary, useBreadth, useMarketTurnover, useNorthboundFlow, useHKIndices, useUSIndices } from '../../hooks/useMarket'
import { refreshNews, searchStocks, fetchBatchQuotes } from '../../services/api'
import StockList from '../../components/StockList'
import SectorBoard from '../../components/SectorBoard'
import NewsFeed from '../../components/NewsFeed'
import { useToast } from '../../components/Toast'
import { useState, useEffect, useRef, useCallback, type CSSProperties } from 'react'
import { Activity, ChevronLeft, ChevronRight, Columns3, LayoutGrid, Newspaper, RefreshCw, Search, Sparkles, Star, X } from 'lucide-react'
import type { NewsItem, StockQuote } from '../../types'
import NewsArticleDrawer from '../../components/NewsArticleDrawer'
import { useI18n } from '../../i18n/I18nProvider'
import { useChatContext } from '../../contexts/ChatContext'
import MarketSwitcher, { type Market } from '../../components/MarketSwitcher'
import { IndicesBar } from './components/IndicesBar'
import { BreadthBar } from './components/BreadthBar'
import { FilterBar } from './components/FilterBar'
import { WatchlistTab } from './components/WatchlistTab'
import ResearchScanner from './components/ResearchScanner'
import ResearchRadar from './components/ResearchRadar'
import { toWorkspaceMarket } from './workspacePreferences'
import type { ScanSelection } from '../../types/research'

const MARKET_TABS = [
  { key: 'market', icon: Activity },
  { key: 'watchlist', icon: Star },
  { key: 'sectors', icon: LayoutGrid },
  { key: 'scan', icon: Sparkles },
  { key: 'radar', icon: Activity },
] as const

interface Props {
  onSelectStock: (code: string, market: string) => void
  onScanSelection: (selection: ScanSelection) => void
  initialIndicator?: string
  initialTab?: 'watchlist' | 'scan'
}

export default function Dashboard({ onSelectStock, onScanSelection, initialIndicator, initialTab }: Props) {
  const { t } = useI18n()
  const [tab, setTab] = useState<(typeof MARKET_TABS)[number]['key']>(initialIndicator ? 'scan' : initialTab ?? 'market')
  const [expandedColumns, setExpandedColumns] = useState(false)
  const [marketWidth, setMarketWidth] = useState(70)
  const [newsOpen, setNewsOpen] = useState(false)
  const [market, setMarket] = useState<Market>('CN')
  const [searchText, setSearchText] = useState('')
  const [selectedArticle, setSelectedArticle] = useState<NewsItem | null>(null)
  const [articleDrawerOpen, setArticleDrawerOpen] = useState(false)
  const [sortBy, setSortBy] = useState('')
  const [sortOrder, setSortOrder] = useState('desc')
  const [filterPriceMin, setFilterPriceMin] = useState('')
  const [filterPriceMax, setFilterPriceMax] = useState('')
  const [filterChangeMin, setFilterChangeMin] = useState('')
  const [filterChangeMax, setFilterChangeMax] = useState('')
  const [filterVolumeMin, setFilterVolumeMin] = useState('')
  const [filterTurnoverMin, setFilterTurnoverMin] = useState('')
  const [filterTurnoverMax, setFilterTurnoverMax] = useState('')
  const [filterVolumeRatioMin, setFilterVolumeRatioMin] = useState('')
  const [filterVolumeRatioMax, setFilterVolumeRatioMax] = useState('')
  const [filterPeMin, setFilterPeMin] = useState('')
  const [filterPeMax, setFilterPeMax] = useState('')
  const [filterPbMin, setFilterPbMin] = useState('')
  const [filterPbMax, setFilterPbMax] = useState('')
  const [filterAmplitudeMin, setFilterAmplitudeMin] = useState('')
  const [filterAmplitudeMax, setFilterAmplitudeMax] = useState('')
  const [filterMcapMin, setFilterMcapMin] = useState('')
  const [filterMcapMax, setFilterMcapMax] = useState('')
  const [showFilters, setShowFilters] = useState(false)
  const filters: Record<string, number> = {}
  if (filterPriceMin) filters.price_min = Number(filterPriceMin)
  if (filterPriceMax) filters.price_max = Number(filterPriceMax)
  if (filterChangeMin) filters.change_min = Number(filterChangeMin)
  if (filterChangeMax) filters.change_max = Number(filterChangeMax)
  if (filterVolumeMin) filters.volume_min = Number(filterVolumeMin)
  if (filterTurnoverMin) filters.turnover_min = Number(filterTurnoverMin)
  if (filterTurnoverMax) filters.turnover_max = Number(filterTurnoverMax)
  if (filterVolumeRatioMin) filters.volume_ratio_min = Number(filterVolumeRatioMin)
  if (filterVolumeRatioMax) filters.volume_ratio_max = Number(filterVolumeRatioMax)
  if (filterPeMin) filters.pe_min = Number(filterPeMin)
  if (filterPeMax) filters.pe_max = Number(filterPeMax)
  if (filterPbMin) filters.pb_min = Number(filterPbMin)
  if (filterPbMax) filters.pb_max = Number(filterPbMax)
  if (filterAmplitudeMin) filters.amplitude_min = Number(filterAmplitudeMin)
  if (filterAmplitudeMax) filters.amplitude_max = Number(filterAmplitudeMax)
  if (filterMcapMin) filters.mcap_min = Number(filterMcapMin)
  if (filterMcapMax) filters.mcap_max = Number(filterMcapMax)
  const { data: marketData, loading: marketLoading, loadingMore, error: displayError, page: displayPage, total: displayTotal, pageSize, refresh: handleRefresh, loadPage: handleLoadPage, loadMore: handleLoadMore } =
    useSpotList(market, sortBy, sortOrder, filters, tab === 'market' && !(market === 'CN' && searchText.trim()))
  const { data: newsData, loading: newsLoading, loadingMore: newsLoadingMore, refreshing: newsRefreshing, hasMore: newsHasMore, reload: reloadNews, loadMore: loadMoreNews } = useNews(newsOpen)

  const handleSort = (column: string) => {
    if (sortBy === column) {
      setSortOrder(sortOrder === 'desc' ? 'asc' : 'desc')
    } else {
      setSortBy(column)
      setSortOrder('desc')
    }
  }
  const { data: indices, reload: reloadIndices } = useIndices(market === 'CN')
  const { data: breadth, reload: reloadBreadth } = useBreadth(market === 'CN')
  const { data: turnover } = useMarketTurnover(market === 'CN')
  const { data: northbound } = useNorthboundFlow(market === 'CN')
  const { data: watchlist, loading: wlLoading, add, remove } = useWatchlist()
  const { quotes: wlQuotes, connected: watchlistConnected } = useWatchlistQuotes(tab === 'watchlist' ? watchlist : [])
  const { summary, enabled: summaryEnabled, refreshing: summaryRefreshing, toggling: summaryToggling, toggle: toggleSummary, refresh: refreshSummary } = useNewsSummary(newsOpen)
  const { toast } = useToast()
  const { setMarketOverviewData, setMarketContext } = useChatContext()

  const { data: hkIndices, reload: hkIndicesReload } = useHKIndices(market === 'HK')
  const { data: usIndices, reload: usIndicesReload } = useUSIndices(market === 'US')

  // backend search
  const [searchResult, setSearchResult] = useState<{ query: string; data: StockQuote[] }>()
  const searchQuery = market === 'CN' && tab === 'market' ? searchText.trim() : ''

  useEffect(() => {
    if (!searchQuery) return
    let active = true
    const timer = setTimeout(async () => {
      try {
        const results = await searchStocks(searchQuery)
        if (!active) return
        const quotes: Record<string, Partial<StockQuote>> = results.length
          ? await fetchBatchQuotes(results.map((item) => item.code)).catch(() => ({}))
          : {}
        if (active) setSearchResult({ query: searchQuery, data: results.map((item) => ({
          latest_price: 0, prev_close: 0, change_pct: 0, change_amount: 0,
          open: 0, high: 0, low: 0, volume: 0, amount: 0, turnover: 0,
          turnover_rate: 0, volume_ratio: 0, pe: 0, pe_ttm: 0, pb: 0,
          amplitude: 0, total_market_cap: 0, circulating_market_cap: 0,
          ...quotes[item.code], ...item,
        })) })
      } catch {
        if (active) setSearchResult({ query: searchQuery, data: [] })
      }
    }, 300)
    return () => { active = false; clearTimeout(timer) }
  }, [searchQuery])

  const visibleSearch = searchResult?.query === searchQuery ? searchResult : undefined
  const displayData = searchQuery ? visibleSearch?.data ?? [] : marketData
  const displayLoading = searchQuery ? !visibleSearch : marketLoading
  const displayLoadingMore = !searchQuery && loadingMore
  const currentIndices = market === 'HK' ? hkIndices : market === 'US' ? usIndices : indices

  const handleAddToWatchlist = async (code: string, name: string, market: string) => {
    try {
      await add(code, name, market)
      toast(t('dashboard.watchlist.added').replace('{code}', code).replace('{name}', name), 'success')
    } catch {
      toast(t('workspace.watchlistError'), 'error')
    }
  }

  const [newsRefreshLoading, setNewsRefreshLoading] = useState(false)
  const rankOptions = [
    { key: 'gainers', by: 'change_pct', order: 'desc' },
    { key: 'losers', by: 'change_pct', order: 'asc' },
    ...(market === 'CN' ? [
      { key: 'amount', by: 'amount', order: 'desc' },
      { key: 'turnover', by: 'turnover', order: 'desc' },
    ] : []),
  ]
  const handleRefreshNews = async () => {
    setNewsRefreshLoading(true)
    try {
      const result = await refreshNews()
      toast(t('dashboard.news.refreshSuccess').replace('{total}', String(result.total)), 'success')
      await reloadNews()
    } catch {
      toast(t('dashboard.news.refreshError'), 'error')
    } finally {
      setNewsRefreshLoading(false)
    }
  }

  const marketScrollRef = useRef<HTMLDivElement>(null)
  const newsPanel = useRef<HTMLElement>(null)

  useEffect(() => {
    if (newsOpen && matchMedia('(max-width: 739px)').matches) newsPanel.current?.scrollIntoView({ block: 'start' })
  }, [newsOpen])

  const handleMarketScroll = useCallback(() => {
    if (tab !== 'market' || searchQuery) return
    const el = marketScrollRef.current
    if (!el || displayLoadingMore) return
    const { scrollTop, scrollHeight, clientHeight } = el
    if (scrollHeight - scrollTop - clientHeight < 80) {
      handleLoadMore()
    }
  }, [tab, handleLoadMore, displayLoadingMore, searchQuery])

  // Poll indices and breadth every 60s
  useEffect(() => {
    const id = setInterval(() => {
      if (market === 'CN') {
        reloadIndices()
        reloadBreadth()
      } else if (market === 'HK') {
        hkIndicesReload()
      } else if (market === 'US') {
        usIndicesReload()
      }
    }, 60000)
    return () => clearInterval(id)
  }, [market, reloadIndices, reloadBreadth, hkIndicesReload, usIndicesReload])

  // Poll news every 60s
  useEffect(() => {
    if (!newsOpen) return
    const id = setInterval(() => {
      reloadNews()
    }, 60000)
    return () => clearInterval(id)
  }, [newsOpen, reloadNews])

  const [summaryInterval, setSummaryInterval] = useState(0) // minutes, 0 = off

  // Clear stock context on mount (back from StockDetail)
  useEffect(() => {
    setMarketContext({ type: 'none', label: '', data: null })
  }, [setMarketContext])

  // Push market overview data to chat context for AI context
  useEffect(() => {
    if (market === 'CN' && indices.length > 0) {
      setMarketOverviewData({ indices, breadth, turnover, northbound })
    } else if (market === 'HK' && hkIndices.length > 0) {
      setMarketOverviewData({ indices: hkIndices, breadth: { up: 0, down: 0, flat: 0, total: 0 } })
    } else if (market === 'US' && usIndices.length > 0) {
      setMarketOverviewData({ indices: usIndices, breadth: { up: 0, down: 0, flat: 0, total: 0 } })
    }
  }, [market, indices, breadth, turnover, northbound, hkIndices, usIndices, setMarketOverviewData])

  // Auto-refresh AI summary based on selected interval
  useEffect(() => {
    if (!newsOpen || !summaryEnabled || summaryInterval <= 0) return
    const id = setInterval(() => {
      refreshSummary()
    }, summaryInterval * 60000)
    return () => clearInterval(id)
  }, [newsOpen, summaryEnabled, summaryInterval, refreshSummary])

  return (
    <div className="terminal-dashboard">
      <header className="terminal-overview">
        <h1>{t('workspace.screener')}</h1>
        <div className="terminal-screener-controls">
          <MarketSwitcher current={market} onChange={setMarket} />
          <button type="button" className="terminal-icon-button" aria-pressed={newsOpen}
            aria-label={t('dashboard.tab.news')} title={t('dashboard.tab.news')} onClick={() => setNewsOpen(!newsOpen)}>
            <Newspaper size={17} />
          </button>
        </div>
      </header>
      <div className="terminal-market-strip">
        <IndicesBar indices={currentIndices} />
        {market === 'CN' && <BreadthBar breadth={breadth} />}
      </div>
      <div className="terminal-columns" data-news={newsOpen} style={{ '--market-width': `${marketWidth}%` } as CSSProperties}>
      <section className="terminal-panel terminal-market-panel" aria-label={t('terminal.marketPanel')}>
        <nav className="terminal-tabs" aria-label={t('terminal.marketPanel')}>
          {MARKET_TABS.map(({ key, icon: Icon }) => (
            <button key={key} type="button" aria-pressed={tab === key} onClick={() => setTab(key)}>
              <Icon size={16} aria-hidden="true" />
              {t(key === 'scan' || key === 'radar' ? `research.${key}` : `dashboard.tab.${key}`)}
              {key === 'watchlist' && <span className="terminal-count">{watchlist.length}</span>}
            </button>
          ))}
        </nav>
        {market === 'CN' && tab === 'market' && (
        <div className="terminal-search-row" data-expanded={showFilters}>
          <div className="terminal-search">
            <Search size={16} aria-hidden="true" />
            <input
              type="text"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder={t('dashboard.search.placeholder')}
              aria-label={t('dashboard.search.placeholder')}
            />
            {searchText && (
              <button
                onClick={() => setSearchText('')}
                className="terminal-icon-button terminal-icon-plain"
                aria-label={t('terminal.clearSearch')}
              >
                <X size={15} />
              </button>
            )}
          </div>
          <FilterBar
            showFilters={showFilters}
            onToggle={() => setShowFilters(!showFilters)}
            filterCount={Object.keys(filters).length}
            filterPriceMin={filterPriceMin}
            filterPriceMax={filterPriceMax}
            filterChangeMin={filterChangeMin}
            filterChangeMax={filterChangeMax}
            filterVolumeMin={filterVolumeMin}
            filterTurnoverMin={filterTurnoverMin}
            filterTurnoverMax={filterTurnoverMax}
            filterVolumeRatioMin={filterVolumeRatioMin}
            filterVolumeRatioMax={filterVolumeRatioMax}
            filterPeMin={filterPeMin}
            filterPeMax={filterPeMax}
            filterPbMin={filterPbMin}
            filterPbMax={filterPbMax}
            filterAmplitudeMin={filterAmplitudeMin}
            filterAmplitudeMax={filterAmplitudeMax}
            filterMcapMin={filterMcapMin}
            filterMcapMax={filterMcapMax}
            onPriceMinChange={setFilterPriceMin}
            onPriceMaxChange={setFilterPriceMax}
            onChangeMinChange={setFilterChangeMin}
            onChangeMaxChange={setFilterChangeMax}
            onVolumeMinChange={setFilterVolumeMin}
            onTurnoverMinChange={setFilterTurnoverMin}
            onTurnoverMaxChange={setFilterTurnoverMax}
            onVolumeRatioMinChange={setFilterVolumeRatioMin}
            onVolumeRatioMaxChange={setFilterVolumeRatioMax}
            onPeMinChange={setFilterPeMin}
            onPeMaxChange={setFilterPeMax}
            onPbMinChange={setFilterPbMin}
            onPbMaxChange={setFilterPbMax}
            onAmplitudeMinChange={setFilterAmplitudeMin}
            onAmplitudeMaxChange={setFilterAmplitudeMax}
            onMcapMinChange={setFilterMcapMin}
            onMcapMaxChange={setFilterMcapMax}
            onClear={() => {
              setFilterPriceMin(''); setFilterPriceMax(''); setFilterChangeMin('')
              setFilterChangeMax(''); setFilterVolumeMin('')
              setFilterTurnoverMin(''); setFilterTurnoverMax('')
              setFilterVolumeRatioMin(''); setFilterVolumeRatioMax('')
              setFilterPeMin(''); setFilterPeMax('')
              setFilterPbMin(''); setFilterPbMax('')
              setFilterAmplitudeMin(''); setFilterAmplitudeMax('')
              setFilterMcapMin(''); setFilterMcapMax('')
            }}
          />
        </div>
        )}

        {tab === 'market' && (
            <div className="terminal-table-toolbar">
              {!searchQuery && (
                <div className="terminal-rankings">
                  {rankOptions.map(({ key, by, order }) => (
                    <button key={key} type="button" aria-pressed={sortBy === by && sortOrder === order}
                      onClick={() => { setSortBy(by); setSortOrder(order) }}>
                      {t(`dashboard.ranking.${key}`)}
                    </button>
                  ))}
                </div>
              )}
              <div className="terminal-pagination">
                <span className="terminal-page-info">
                  {searchQuery ? t('dashboard.market.searchResult').replace('{count}', String(displayData.length)) : displayError ? t('dashboard.market.loadError') : t('dashboard.market.pageInfo').replace('{page}', String(displayPage)).replace('{total}', String(displayTotal))}
                </span>
                <button type="button" className="terminal-icon-button" aria-pressed={expandedColumns} onClick={() => setExpandedColumns(!expandedColumns)}
                  aria-label={t('terminal.columns')} title={t('terminal.columns')}>
                  <Columns3 size={16} />
                </button>
                {!searchQuery && (
                  <>
                  <button
                    onClick={() => handleLoadPage(displayPage - 1)}
                    disabled={displayLoading || displayPage <= 1}
                    className="terminal-icon-button terminal-icon-plain" aria-label={t('terminal.previousPage')}
                  >
                    <ChevronLeft size={16} />
                  </button>
                  <button
                    onClick={() => handleLoadPage(displayPage + 1)}
                    disabled={displayLoading || displayPage * pageSize >= displayTotal}
                    className="terminal-icon-button terminal-icon-plain" aria-label={t('terminal.nextPage')}
                  >
                    <ChevronRight size={16} />
                  </button>
                  <button onClick={handleRefresh} disabled={displayLoading} className="terminal-icon-button"
                    title={t('dashboard.market.refresh')} aria-label={t('dashboard.market.refresh')}>
                    <RefreshCw size={15} />
                  </button>
                  </>
                )}
              </div>
            </div>
        )}
        <div className="terminal-market-scroll" ref={marketScrollRef} onScroll={handleMarketScroll}>
          {tab === 'market' ? (
            <StockList data={displayData} loading={displayLoading} loadingMore={displayLoadingMore}
              expandedColumns={expandedColumns} onSelect={(code) => onSelectStock(code, market)}
              onAddWatchlist={handleAddToWatchlist} sortBy={sortBy} sortOrder={sortOrder} onSort={handleSort} />
          ) : tab === 'watchlist' ? (
            <WatchlistTab
              watchlist={watchlist}
              loading={wlLoading}
              quotes={wlQuotes}
              connected={watchlistConnected}
              onSelect={onSelectStock}
              onRemove={remove}
            />
          ) : tab === 'scan' ? (
            <ResearchScanner initialIndicator={initialIndicator} onSelection={onScanSelection}
              watchlist={watchlist.map((item) => ({ code: item.code, market: toWorkspaceMarket(item.market) }))} />
          ) : tab === 'radar' ? (
            <ResearchRadar onSelect={onSelectStock} />
          ) : (
            <SectorBoard onSelectStock={(code) => onSelectStock(code, 'CN')} />
          )}
        </div>
      </section>
      {newsOpen && <><div
        className="terminal-splitter"
        role="separator"
        tabIndex={0}
        aria-orientation="vertical"
        aria-label={t('terminal.resizePanels')}
        aria-valuemin={55}
        aria-valuemax={77}
        aria-valuenow={marketWidth}
        onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
        onPointerMove={(event) => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
          const box = event.currentTarget.parentElement?.getBoundingClientRect()
          if (box && box.width) setMarketWidth(Math.round(Math.min(77, Math.max(55, (event.clientX - box.left) / box.width * 100))))
        }}
        onKeyDown={(event) => {
          if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
          event.preventDefault()
          setMarketWidth((width) => Math.min(77, Math.max(55, width + (event.key === 'ArrowLeft' ? -2 : 2))))
        }}
      />
      <aside ref={newsPanel} className="terminal-panel terminal-news-panel" aria-labelledby="terminal-news-title">
        <header className="terminal-panel-heading">
          <h2 id="terminal-news-title"><Newspaper size={17} aria-hidden="true" /> {t('dashboard.tab.news')}</h2>
          <div className="flex items-center gap-1">
            <button onClick={handleRefreshNews} disabled={newsRefreshLoading || newsRefreshing} className="terminal-icon-button"
              title={t('dashboard.news.refresh')} aria-label={t('dashboard.news.refresh')}>
              <RefreshCw size={15} className={newsRefreshLoading || newsRefreshing ? 'animate-spin' : ''} />
            </button>
            <button onClick={() => setNewsOpen(false)} className="terminal-icon-button terminal-icon-plain"
              title={t('workspace.closePanel')} aria-label={t('workspace.closePanel')}><X size={15} /></button>
          </div>
        </header>
        <div className="terminal-summary">
          <div className="terminal-summary-heading">
            <h3><Sparkles size={16} aria-hidden="true" /> {t('dashboard.news.aiSummary')}</h3>
            <button type="button" className="terminal-switch" role="switch" aria-checked={!!summaryEnabled}
              aria-label={t('dashboard.news.aiSummary')} onClick={toggleSummary} disabled={summaryToggling}>
              <span />
            </button>
          </div>
          {summaryEnabled && (
            <>
              <p className="terminal-summary-body">
                {summary || t(summaryRefreshing ? 'dashboard.news.generatingSummary' : 'dashboard.news.noSummary')}
              </p>
              <div className="terminal-summary-actions">
                <label>
                  {t('dashboard.news.autoRefresh')}
                  <select value={summaryInterval} onChange={(event) => setSummaryInterval(Number(event.target.value))}>
                    {[0, 1, 5, 10, 30].map((min) => (
                      <option key={min} value={min}>
                        {min === 0 ? t('dashboard.news.intervalOff') : t('dashboard.news.intervalMin').replace('{n}', String(min))}
                      </option>
                    ))}
                  </select>
                </label>
                <button onClick={refreshSummary} disabled={summaryRefreshing} className="terminal-icon-button terminal-icon-plain"
                  title={t('terminal.refreshSummary')} aria-label={t('terminal.refreshSummary')}>
                  <RefreshCw size={14} className={summaryRefreshing ? 'animate-spin' : ''} />
                </button>
              </div>
            </>
          )}
        </div>
        <NewsFeed data={newsData} loading={newsLoading} loadingMore={newsLoadingMore} hasMore={newsHasMore}
          onLoadMore={loadMoreNews} onSelectArticle={(item) => { setSelectedArticle(item); setArticleDrawerOpen(true) }} />
      </aside></>}
      </div>

    <NewsArticleDrawer
      open={articleDrawerOpen}
      article={selectedArticle}
      onClose={() => setArticleDrawerOpen(false)}
    />
    </div>
  )
}
