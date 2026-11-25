import { useI18n } from '../../../i18n/I18nProvider'
import type { StockQuote } from '../../../types'

export default function QuoteStatus({ quote, interrupted = false }: { quote: Partial<StockQuote>; interrupted?: boolean }) {
  const { t, formatDate } = useI18n()
  const time = quote.quote_at ?? quote.snapshot_at
  const validTime = time && Number.isFinite(Date.parse(time))
  const stale = quote.stale || interrupted
  return (
    <span className={`text-[10px] ${stale ? 'text-amber-400' : 'text-text-secondary'}`}>
      {quote.source ? `${t(`quote.source.${quote.source}`)} · ` : ''}
      {t(stale ? 'quote.cached' : 'quote.snapshot')}
      {validTime && <> · <time dateTime={time}>{formatDate(time)}</time></>}
    </span>
  )
}
