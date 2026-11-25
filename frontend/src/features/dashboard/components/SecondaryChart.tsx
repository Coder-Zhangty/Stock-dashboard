import { useLayoutEffect, useRef, useState } from 'react'
import { ArrowUpLeft, Search } from 'lucide-react'
import KLineChart from '../../../components/KLineChart'
import { useI18n } from '../../../i18n/I18nProvider'
import type { ChartSync } from '../../../lib/chartSync'
import type { Drawing } from '../../../lib/chartDrawings'
import type { WatchlistItem } from '../../../types'
import { chartPeriods, toTimeframe } from '../chartPeriods'
import { useWorkspaceSeries } from '../useWorkspaceSeries'
import { useWorkspaceDrawings } from '../useWorkspaceDrawings'
import type { WorkspaceSymbol } from '../workspacePreferences'
import SymbolPicker from './SymbolPicker'

interface Props {
  id: number
  symbol: WorkspaceSymbol
  period: string
  prices: { up: string; down: string }
  sync?: ChartSync
  watchlist: WatchlistItem[]
  sharedDrawings?: Drawing[]
  setSymbol: (symbol: WorkspaceSymbol) => void
  setPeriod: (period: string) => void
  promote: () => void
}

export default function SecondaryChart({ id, symbol, period, prices, sync, watchlist, sharedDrawings, setSymbol, setPeriod, promote }: Props) {
  const { t } = useI18n()
  const [picker, setPicker] = useState(false)
  const surface = useRef<HTMLDivElement>(null)
  const [height, setHeight] = useState(170)
  const { data, error, loading } = useWorkspaceSeries(symbol, period)
  const { drawings } = useWorkspaceDrawings(symbol, false)
  const timeframe = toTimeframe(period)
  useLayoutEffect(() => {
    if (!surface.current) return
    const resize = new ResizeObserver(([entry]) => setHeight(Math.max(130, Math.floor(entry.contentRect.height))))
    resize.observe(surface.current)
    return () => resize.disconnect()
  }, [])
  return (
    <section className="workspace-secondary" aria-label={`${t('workspace.chart')} ${id + 1}`}>
      <header>
        <button type="button" className="workspace-tool workspace-secondary-symbol" onClick={() => setPicker(true)}
          aria-label={`${t('workspace.symbolSearch')} (${symbol.code})`} title={symbol.code}><Search size={13} /><strong>{symbol.code}</strong></button>
        <select value={period} onChange={(event) => setPeriod(event.target.value)} aria-label={t('workspace.interval')}>
          {chartPeriods(symbol.market, true).map((key) => <option key={key} value={key}>{t(`stockdetail.period.${key}`)}</option>)}
        </select>
        <button type="button" className="workspace-tool" title={t('workspace.promoteChart')}
          aria-label={t('workspace.promoteChart')} onClick={promote}><ArrowUpLeft size={15} /></button>
      </header>
      <div className="workspace-canvas" ref={surface}>
        {loading ? <div className="workspace-chart-placeholder">{t('workspace.loadingChart')}</div> :
          <KLineChart terminal data={data} error={error} height={height} showMA={false} showBoll={false} showVolume={false}
            subIndicators={[]} priceColors={prices} crosshairSync={sync ? { controller: sync, id, timeframe } : undefined}
            drawings={(sharedDrawings ?? drawings).filter((drawing) => !drawing.visible_timeframes?.length || drawing.visible_timeframes.includes(timeframe))} />}
      </div>
      {picker && <SymbolPicker symbol={symbol} watchlist={watchlist} onSelect={setSymbol} onClose={() => setPicker(false)} />}
    </section>
  )
}
