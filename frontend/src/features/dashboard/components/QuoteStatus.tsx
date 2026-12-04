import { useI18n } from '../../../i18n/I18nProvider'
import type { StockQuote } from '../../../types'
import { formatMarketTime } from '../../../lib/marketTime'

export default function QuoteStatus({ quote, interrupted = false, precise = false }: {
  quote: Partial<StockQuote>; interrupted?: boolean; precise?: boolean
}) {
  const { t, locale, formatDate } = useI18n()
  const time = quote.quote_at ?? (precise ? undefined : quote.snapshot_at)
  const supportedTime = time && Number.isFinite(Date.parse(time)) ? time : undefined
  const stale = quote.stale || interrupted
  const source = quote.source ? t(`quote.source.${quote.source}`) : ''
  const label = t(stale ? 'quote.cached' : quote.pushed ? 'realtime.live' : 'quote.snapshot')
  return (
    <span className={`text-[10px] ${stale ? 'text-amber-400' : 'text-text-secondary'}`} data-quote-stale={!!stale}>
      {source ? `${source} · ` : ''}{label}
      {supportedTime && <> · <time dateTime={supportedTime}>{precise ? formatMarketTime(Date.parse(supportedTime), locale, {
        dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23',
      }) : formatDate(supportedTime)}</time>{precise && ' UTC+8'}</>}
    </span>
  )
}
