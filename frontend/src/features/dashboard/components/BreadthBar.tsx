import { useI18n } from '../../../i18n/I18nProvider'

interface BreadthBarProps {
  breadth: { up: number; down: number; flat: number; total: number }
}

export function BreadthBar({ breadth }: BreadthBarProps) {
  const { t } = useI18n()
  if (breadth.total === 0) return null

  return (
    <div className="terminal-breadth">
      <span className="terminal-index-name">{t('dashboard.breadth.title')}</span>
      <div className="flex h-1.5 gap-px overflow-hidden rounded-full bg-bg-primary" aria-hidden="true">
        <span className="bg-up" style={{ width: `${(breadth.up / breadth.total) * 100}%` }} />
        <span className="bg-text-secondary/40" style={{ width: `${(breadth.flat / breadth.total) * 100}%` }} />
        <span className="bg-down" style={{ width: `${(breadth.down / breadth.total) * 100}%` }} />
      </div>
      <div className="flex justify-between gap-2 whitespace-nowrap text-xs tabular-nums text-text-secondary">
        <span className="text-up">↑ {breadth.up}</span>
        <span>{breadth.flat} {t('dashboard.breadth.flat')}</span>
        <span className="text-down">↓ {breadth.down}</span>
      </div>
    </div>
  )
}
