import { ArrowUpRight, Bot, CalendarDays, Table2 } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import type { KLineItem, MarketContext, StockQuote } from '../../../types'
import type { TimelineEvent } from '../../../types/research'
import type { SymbolIdentity } from '../useSymbolIdentity'
import { useWorkspaceSeries } from '../useWorkspaceSeries'
import type { WorkspaceSymbol } from '../workspacePreferences'
import QuoteStatus from './QuoteStatus'
import { ExtendedQuote, useFutuSnapshot } from './FutuDataDialog'
import { changeAmountText, changeText, direction, priceDigits, valueText } from './workspaceQuote'
import { futuCode } from '../futuSymbols'
import { formatMarketTime } from '../../../lib/marketTime'
import InstrumentIcon from './InstrumentIcon'
import { f10Target } from '../../researchCenter/contracts'

const RETURN_PERIODS = ['1W', '1M', '3M', '6M', 'YTD', '1Y'] as const
const MONTHS = { '1M': 1, '3M': 3, '6M': 6, '1Y': 12 }
const CURRENCY = { CN: 'CNY', HK: 'HKD', US: 'USD', CRYPTO: undefined, FUTU: undefined }
const EXTENDED_SESSIONS = ['pre_market', 'after_market', 'overnight'] as const

interface Props {
  symbol: WorkspaceSymbol
  identity: SymbolIdentity
  quote: StockQuote | null
  quoteError: boolean
  latest?: KLineItem
  eventsForSymbol?: TimelineEvent[]
  onOpenEvents: () => void
  detailsAvailable: boolean
  onOpenDetails: () => void
  onOpenMarketData?: () => void
  onOpenF10?: (symbol: WorkspaceSymbol, kind?: string) => void
  onSelectSymbol: (symbol: WorkspaceSymbol) => void
  onChatWithAI: (data: MarketContext) => void
}

function periodStart(stamp: number, period: typeof RETURN_PERIODS[number]) {
  const date = new Date(stamp)
  const year = date.getUTCFullYear()
  if (period === '1W') return stamp - 7 * 86_400_000
  if (period === 'YTD') return Date.UTC(year - 1, 11, 31)
  const month = date.getUTCMonth() - MONTHS[period]
  return Date.UTC(year, month, Math.min(date.getUTCDate(), new Date(Date.UTC(year, month + 1, 0)).getUTCDate()))
}

export default function WorkspaceSymbolOverview({ symbol, identity, quote, quoteError, latest, eventsForSymbol,
  onOpenEvents, detailsAvailable, onOpenDetails, onOpenMarketData, onOpenF10, onSelectSymbol, onChatWithAI }: Props) {
  const { t, locale, formatDate } = useI18n()
  const stock = symbol.market !== 'CRYPTO' && symbol.market !== 'FUTU' && !symbol.expression
  const { series } = useWorkspaceSeries(stock ? symbol : null, 'daily', 'forward', false, true)
  const snapshot = useFutuSnapshot(quote?.source === 'futu' ? futuCode(symbol) : undefined)
  const daily = series?.bars ?? []
  const dailyLast = daily.at(-1)
  const price = quote?.latest_price ?? latest?.close
  const digits = priceDigits(price, quote?.prev_close, quote?.open, quote?.high, quote?.low)
  const currency = quote?.currency ?? (stock ? CURRENCY[symbol.market] : undefined)
  const extended = EXTENDED_SESSIONS.flatMap((key) => {
    const fields = quote?.futu_fields?.[key]
    if (!fields || typeof fields !== 'object') return []
    const session = fields as { price?: number; change_val?: number; change_rate?: number; data_time_ms?: number }
    if (typeof session.price !== 'number' || session.price <= 0) return []
    return [{ key, ...session, price: session.price }]
  })
  const quoteDay = quote?.quote_at && Date.parse(quote.quote_at)
  const dateLabel = quoteDay ? new Intl.DateTimeFormat('en-CA', {
    timeZone: symbol.market === 'US' ? 'America/New_York' : 'Asia/Hong_Kong',
    year: 'numeric', month: '2-digit', day: '2-digit',
  }).format(quoteDay) : ''
  const compact = new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 2 })
  const sized = (value: number | undefined) => value == null ? '—' : compact.format(value)
  const metric = (name: string) => typeof snapshot?.[name] === 'number' && snapshot[name] !== 0 ? snapshot[name] : undefined
  const priorVolumes = dateLabel && series?.volume_unit === 'shares'
    ? daily.filter((bar) => new Date(bar.timestamp).toISOString().slice(0, 10) < dateLabel).slice(-30) : []
  const averageVolume = priorVolumes.length === 30 ? priorVolumes.reduce((sum, bar) => sum + bar.volume, 0) / 30 : undefined
  const volume = quote?.volume
  const volumeWidth = volume != null && averageVolume != null && volume + averageVolume > 0 ? volume / (volume + averageVolume) * 100 : undefined
  const state = quote?.suspended ? 'suspended' : quote?.regular_open === true ? 'open' : quote?.regular_open === false ? 'closed' : null
  const recentEvent = eventsForSymbol?.filter((event) => event.kind !== 'macro' && event.importance === 'high' &&
    event.timestamp >= Date.now() - 14 * 86_400_000 && event.timestamp <= Date.now()).at(-1)
  const stats = [
    ['stockdetail.quote.open', valueText(quote?.open, digits)],
    ['stockdetail.quote.prevClose', quote?.prev_close ? valueText(quote.prev_close, digits) : '—'],
    ['stockdetail.quote.high', valueText(quote?.high, digits)],
    ['stockdetail.quote.low', valueText(quote?.low, digits)],
    ['stockdetail.quote.amount', sized(quote?.amount)],
    ['stockdetail.quote.turnover', quote?.turnover != null ? `${valueText(quote.turnover)}%` : '—'],
    ...(stock ? [
      ['dashboard.stocklist.marketCap', sized(quote?.total_market_cap || metric('total_market_val'))],
      ['dashboard.stocklist.pe', valueText(quote?.pe_ttm || quote?.pe || metric('pe_ttm_ratio') || metric('pe_ratio'))],
      ['workspace.high52', valueText(metric('highest52weeks_price'))],
      ['workspace.low52', valueText(metric('lowest52weeks_price'))],
    ] : []),
  ]
  return (
    <section className="workspace-quote-panel" aria-label={t('workspace.details')}>
      <header className="workspace-overview-heading">
         <InstrumentIcon symbol={symbol} venue={identity.exchange} {...identity} size={30} eager />
        <strong>{symbol.code}</strong>
        <div className="workspace-watch-buttons">
          {onOpenF10 && f10Target(symbol, identity.kind) && <button type="button" className="workspace-tool"
            aria-label={`F10 ${symbol.code}`} title="F10" onClick={() => onOpenF10(symbol, identity.kind)}>F10</button>}
          {onOpenMarketData && <button type="button" className="workspace-tool" onClick={onOpenMarketData}
            aria-label={t('workspace.marketData')} title={t('workspace.marketData')}><Table2 size={18} /></button>}
          {detailsAvailable && <button type="button" className="workspace-tool" onClick={onOpenDetails}
            aria-label={t('workspace.details')} title={t('workspace.details')}><ArrowUpRight size={18} /></button>}
          {quote && <button type="button" className="workspace-tool" aria-label={t('stockdetail.aiChat')} title={t('stockdetail.aiChat')}
            onClick={() => onChatWithAI({
              code: quote.code, name: identity.name ?? quote.name, price: quote.latest_price, prevClose: quote.prev_close,
              changePct: quote.change_pct, changeAmount: quote.change_amount, open: quote.open, high: quote.high,
              low: quote.low, volume: quote.volume, amount: quote.amount, turnover: quote.turnover ?? 0,
            })}><Bot size={17} /></button>}
        </div>
      </header>
      <div className="workspace-quote-symbol">
        <strong title={identity.name}>{identity.name ?? symbol.code}</strong>
        <small>{[identity.exchange, t(`workspace.market.${symbol.market}`)].filter(Boolean).join(' · ')}</small>
      </div>
      <div className="workspace-overview-price">
        <div className="workspace-quote-value">
          <strong>{valueText(price, digits)}</strong><small>{currency}</small>
          {quote && <span data-direction={direction(quote.change_pct)}>
            {changeAmountText(quote.change_amount, digits)} <b>{changeText(quote.change_pct)}</b>
          </span>}
        </div>
        {state && <span className="workspace-market-session" data-open={state === 'open'}>{t(`workspace.marketSession.${state}`)}</span>}
        {quote ? <QuoteStatus quote={quote} interrupted={quoteError} precise /> : latest && <small>{t('workspace.lastChartClose')}</small>}
      </div>
      {extended.map((item) => <div className="workspace-extended-session" key={item.key}>
        <small>{t(`workspace.session.${item.key}`)}</small>
        <div><strong>{valueText(item.price, priceDigits(item.price))}</strong> <small>{currency}</small>
          {item.change_val != null && <span data-direction={direction(item.change_val)}>
            {changeAmountText(item.change_val, priceDigits(item.price))} {item.change_rate != null && changeText(item.change_rate)}
          </span>}
        </div>
        {!!item.data_time_ms && <time dateTime={new Date(item.data_time_ms).toISOString()}>
          {formatMarketTime(item.data_time_ms, locale, { dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23' })} UTC+8
        </time>}
      </div>)}
      {quote?.futu_fields && <ExtendedQuote quote={quote} onSymbol={(code) => onSelectSymbol({ market: 'FUTU', code })} />}
      {(stock || quote) && <>
        <div className="workspace-volume-block">
          <div><span>{t('stockdetail.quote.volume')}</span><strong>{sized(volume)}</strong></div>
          {stock && <div><span>{t('workspace.averageVolume30')}</span><strong>{sized(averageVolume)}</strong></div>}
          {volumeWidth != null && <div className="workspace-volume-track" aria-hidden="true"><i style={{ width: `${volumeWidth}%` }} /></div>}
        </div>
        {recentEvent && <button type="button" className="workspace-overview-event" onClick={onOpenEvents}>
          <span><CalendarDays size={15} /> {t('workspace.events')} · {formatDate(recentEvent.timestamp)}</span>
          <strong>{recentEvent.title}</strong>
          <small>{t('workspace.moreEvents')} →</small>
        </button>}
        <div className="workspace-overview-section">
          <h3>{t('workspace.keyStatistics')}</h3>
          <dl className="workspace-quote-grid">{stats.map(([label, value]) =>
            <div key={label}><dt>{t(label)}</dt><dd>{value}</dd></div>)}</dl>
        </div>
        {stock && <div className="workspace-overview-section">
          <div className="workspace-returns-header"><h3>{t('workspace.priceReturns')}</h3><small>{t('workspace.returnsBasis')}</small></div>
          <div className="workspace-returns-grid">
            {RETURN_PERIODS.map((period) => {
              const start = dailyLast ? daily.findLast((bar) => bar.timestamp <= periodStart(dailyLast.timestamp, period)) : undefined
              const value = start && dailyLast && start.close > 0 ? (dailyLast.close / start.close - 1) * 100 : undefined
              return <div key={period} data-direction={direction(value)}><strong>{changeText(value)}</strong><span>{period}</span></div>
            })}
          </div>
        </div>}
      </>}
    </section>
  )
}
