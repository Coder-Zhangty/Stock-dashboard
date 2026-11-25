import { useI18n } from '../../../i18n/I18nProvider'
import { ArrowDownRight, ArrowUpRight, Minus } from 'lucide-react'

interface IndicesBarProps {
  indices: Array<{
    code: string
    name: string
    latest_price: number
    change_pct: number
  }>
}

export function IndicesBar({ indices }: IndicesBarProps) {
  const { t } = useI18n()

  return (
    <div className="terminal-indices" tabIndex={0} aria-label={t('terminal.indices')}>
      {indices.map((idx) => {
        const move = idx.change_pct
        const Direction = move > 0 ? ArrowUpRight : move < 0 ? ArrowDownRight : Minus
        return (
          <article key={idx.code} className="terminal-index">
            <span className="terminal-index-name">{idx.name}</span>
            <div className="terminal-index-values">
              <strong>{idx.latest_price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong>
              <span className="terminal-move" data-direction={move > 0 ? 'up' : move < 0 ? 'down' : 'flat'}>
                <Direction size={13} aria-hidden="true" />
                {move > 0 ? '+' : ''}{move.toFixed(2)}%
              </span>
            </div>
          </article>
        )
      })}
      {indices.length === 0 && (
        <span className="terminal-index terminal-index-empty">{t('dashboard.indices.loading')}</span>
      )}
    </div>
  )
}
