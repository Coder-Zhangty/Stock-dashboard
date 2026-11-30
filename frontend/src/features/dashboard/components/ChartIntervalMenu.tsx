import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { ChevronDown, Star } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { chartPeriodLabel, chartPeriods, TIMEFRAMES } from '../chartPeriods'
import type { WorkspaceSymbol } from '../workspacePreferences'
import './ChartIntervalMenu.css'

const GROUPS = [
  ['ticks', ['1T', '10T', '100T', '1000T']],
  ['seconds', ['1s', '5s', '10s', '15s', '30s', '45s']],
  ['minutes', ['1min', '2min', '3min', '5min', '10min', '15min', '30min', '45min']],
  ['hours', ['60min', '120min', '180min', '240min']],
  ['days', ['daily', 'weekly', 'monthly', 'quarterly', 'semiannual', 'yearly']],
  ['ranges', ['1R', '10R', '100R', '1000R']],
] as const

const LABELS = {
  'zh-CN': {
    ticks: '逐笔', seconds: '秒', minutes: '分钟', hours: '小时', days: '日及以上', ranges: '价格范围',
    pin: '收藏', unpin: '取消收藏', favorites: '收藏周期', unavailable: '无数据源',
    snapshots: '快照会定期刷新；合成周期仅显示已收完的 K 线。',
  },
  'en-US': {
    ticks: 'Ticks', seconds: 'Seconds', minutes: 'Minutes', hours: 'Hours', days: 'Days and longer', ranges: 'Ranges',
    pin: 'Favorite', unpin: 'Unfavorite', favorites: 'Favorite intervals', unavailable: 'No data feed',
    snapshots: 'Snapshots refresh periodically. Aggregated intervals show only completed candles.',
  },
  'ja-JP': {
    ticks: 'ティック', seconds: '秒', minutes: '分', hours: '時間', days: '日以上', ranges: 'レンジ',
    pin: 'お気に入りに追加', unpin: 'お気に入りから削除', favorites: 'お気に入りの時間足', unavailable: 'データなし',
    snapshots: 'スナップショットは定期的に更新されます。集約した時間足には確定したローソク足のみ表示されます。',
  },
  'es-ES': {
    ticks: 'Ticks', seconds: 'Segundos', minutes: 'Minutos', hours: 'Horas', days: 'Días y superiores', ranges: 'Rangos',
    pin: 'Añadir a favoritos', unpin: 'Quitar de favoritos', favorites: 'Intervalos favoritos', unavailable: 'Sin fuente de datos',
    snapshots: 'Las instantáneas se actualizan periódicamente. Los intervalos agregados solo muestran velas cerradas.',
  },
}

const STORAGE_KEY = 'trade-dashboard:chart-interval-favorites'
const FAVORITES_CHANGED = 'chart-interval-favorites-changed'
const DEFAULT_FAVORITES = ['15min', '60min', 'daily', 'weekly']

function savedFavorites(): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null')
    if (Array.isArray(saved)) return Object.keys(TIMEFRAMES).filter((period) => saved.includes(period))
  } catch { /* Storage may be unavailable. */ }
  return DEFAULT_FAVORITES
}

interface Props {
  symbol: WorkspaceSymbol
  period: string
  onPeriodChange: (period: string) => void
  live?: boolean
  compact?: boolean
}

export function ChartIntervalMenu({ symbol, period, onPeriodChange, live = false, compact = false }: Props) {
  const { locale, t } = useI18n()
  const labels = LABELS[locale]
  const menu = useRef<HTMLDetailsElement>(null)
  const trigger = useRef<HTMLElement>(null)
  const [favorites, setFavorites] = useState(savedFavorites)
  const [compactPosition, setCompactPosition] = useState<CSSProperties>()
  const supported = chartPeriods(symbol, true)
  const shownFavorites = compact ? [] : favorites.filter((key) => supported.includes(key))

  useEffect(() => {
    function closeOutside(event: PointerEvent) {
      if (menu.current?.open && !menu.current.contains(event.target as Node)) menu.current.open = false
    }
    function onEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || !menu.current?.open) return
      event.stopPropagation()
      menu.current.open = false
      trigger.current?.focus()
    }
    function onStorage(event: StorageEvent) {
      if (!event.key || event.key === STORAGE_KEY) setFavorites(savedFavorites())
    }
    function onFavoritesChanged(event: Event) {
      setFavorites((event as CustomEvent<string[]>).detail)
    }
    document.addEventListener('pointerdown', closeOutside)
    document.addEventListener('keydown', onEscape, true)
    window.addEventListener('storage', onStorage)
    window.addEventListener(FAVORITES_CHANGED, onFavoritesChanged)
    return () => {
      document.removeEventListener('pointerdown', closeOutside)
      document.removeEventListener('keydown', onEscape, true)
      window.removeEventListener('storage', onStorage)
      window.removeEventListener(FAVORITES_CHANGED, onFavoritesChanged)
    }
  }, [])

  function select(nextPeriod: string) {
    if (menu.current?.open) {
      menu.current.open = false
      trigger.current?.focus()
    }
    onPeriodChange(nextPeriod)
  }

  function toggleFavorite(key: string) {
    const selected = favorites.includes(key) ? favorites.filter((item) => item !== key) : [...favorites, key]
    const next = Object.keys(TIMEFRAMES).filter((item) => selected.includes(item))
    setFavorites(next)
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(next)) } catch { /* The menu still works without storage. */ }
    window.dispatchEvent(new CustomEvent(FAVORITES_CHANGED, { detail: next }))
  }

  function placeCompactPopup() {
    if (!compact || !menu.current?.open || !trigger.current) return
    const anchor = trigger.current.getBoundingClientRect()
    const width = Math.min(268, window.innerWidth - 16)
    const spaceAbove = anchor.top - 14
    const spaceBelow = window.innerHeight - anchor.bottom - 14
    const openAbove = spaceBelow < 420 && spaceAbove > spaceBelow
    setCompactPosition({
      left: Math.max(8, Math.min(anchor.left, window.innerWidth - width - 8)),
      top: openAbove ? 'auto' : anchor.bottom + 6,
      bottom: openAbove ? window.innerHeight - anchor.top + 6 : 'auto',
      maxHeight: Math.min(500, openAbove ? spaceAbove : spaceBelow),
    })
  }

  return (
    <div className={`workspace-toolbar-group ${compact ? 'chart-interval-compact' : 'workspace-periods'}`} role="group" aria-label={t('workspace.interval')}>
      {!compact && (
        <div className="chart-interval-favorites" role="group" aria-label={labels.favorites}>
          {shownFavorites.map((key) => (
            <button key={key} type="button" className="workspace-tool" aria-pressed={key === period} onClick={() => select(key)}>
              {chartPeriodLabel(key)}
            </button>
          ))}
        </div>
      )}
      <details className="workspace-menu chart-interval-menu" ref={menu} onToggle={placeCompactPopup}>
        <summary
          ref={trigger}
          className="workspace-tool"
          data-active={!shownFavorites.includes(period)}
          aria-label={`${t('workspace.moreIntervals')} · ${chartPeriodLabel(period)}`}
          title={t('workspace.moreIntervals')}
        >
          {!shownFavorites.includes(period) && chartPeriodLabel(period)}
          <ChevronDown size={13} />
        </summary>
        <div className="workspace-menu-content chart-interval-popup" style={compactPosition}>
          {GROUPS.map(([group, periods]) => (
            <div key={group} className="chart-interval-section" role="group" aria-label={labels[group]}>
              <div className="chart-interval-heading">
                {labels[group]}
                {!periods.some((key) => supported.includes(key)) && <small>{labels.unavailable}</small>}
              </div>
              <div className="chart-interval-options">
                {periods.map((key) => {
                  const available = supported.includes(key)
                  const favorite = favorites.includes(key)
                  const label = chartPeriodLabel(key)
                  const starLabel = `${favorite ? labels.unpin : labels.pin} ${label}`
                  return (
                    <div key={key} className="chart-interval-option">
                      <button
                        type="button" className="workspace-tool"
                        aria-pressed={period === key} disabled={!available}
                        title={available ? undefined : labels.unavailable}
                        aria-label={available ? undefined : `${label} · ${labels.unavailable}`}
                        onClick={() => select(key)}
                      >{label}</button>
                      {available && (
                        <button
                          type="button" className="chart-interval-star workspace-tool"
                          aria-pressed={favorite} aria-label={starLabel} title={starLabel}
                          onClick={() => toggleFavorite(key)}
                        ><Star size={13} fill={favorite ? 'currentColor' : 'none'} /></button>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          ))}
          <p className="chart-interval-note">{labels.snapshots}</p>
        </div>
      </details>
      {!compact && (
        <span className="chart-interval-status" data-live={live} title={live ? undefined : labels.snapshots}>
          {t(live ? 'realtime.live' : 'realtime.snapshot')}
        </span>
      )}
    </div>
  )
}

export default ChartIntervalMenu
