import { Activity, Bell, BookOpen, Bot, ChartNoAxesCombined, ChevronRight, ListFilter, Newspaper, Plus, Search, Star } from 'lucide-react'
import { useState } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { useWatchlist } from '../../hooks/useMarket'
import { defaultPeriod } from '../../components/settings/terminalPreferences'
import { chartPeriodLabel } from '../dashboard/chartPeriods'
import type { WorkspaceSymbol } from '../dashboard/workspacePreferences'
import SymbolPicker from '../dashboard/components/SymbolPicker'
import InstrumentIcon from '../dashboard/components/InstrumentIcon'
import type { Page } from './tabs'

const entries = [
  { key: 'workspace.screener', Icon: ListFilter, type: 'market' },
  { key: 'workspace.watchlist', Icon: Star, type: 'watchlist' },
  { key: 'workspace.news', Icon: Newspaper, type: 'news' },
  { key: 'workspace.ai', Icon: Bot, type: 'ai' },
  { key: 'knowledge.title', Icon: BookOpen, type: 'knowledge' },
  { key: 'workspace.alerts', Icon: Bell, type: 'alerts' },
] as const

export default function DesktopHome({ recent, period, openPrimary, open }: {
  recent: WorkspaceSymbol
  period: string
  openPrimary: () => void
  open: (page: Page, chat?: boolean) => void
}) {
  const { t } = useI18n()
  const [searching, setSearching] = useState(false)
  const { data: watchlist } = useWatchlist()
  const chart: Page = { view: 'chart', stock: recent, period }
  const destinations = {
    market: { ...chart, view: 'screener' },
    watchlist: { ...chart, view: 'screener', screenerTab: 'watchlist' },
    news: { ...chart, initialPanel: 'news' },
    ai: chart,
    knowledge: { ...chart, initialKnowledge: true },
    alerts: { ...chart, initialPanel: 'alerts' },
  } satisfies Record<(typeof entries)[number]['type'], Page>
  return <div className="desktop-home">
    <section className="desktop-home-start" aria-labelledby="desktop-charts">
      <header>
        <h1 id="desktop-charts">{t('desktop.supercharts')}</h1>
        <button type="button" className="desktop-home-search" onClick={() => setSearching(true)}>
          <Search size={19} />{t('workspace.symbolSearch')}
        </button>
      </header>
      <div className="desktop-layouts">
        <button className="desktop-layout-new" type="button" onClick={() => open({ ...chart, period: defaultPeriod(recent) })}>
          <Plus size={21} />{t('desktop.createLayout')}
        </button>
        <button className="desktop-layout-recent" type="button" onClick={openPrimary}>
           <InstrumentIcon symbol={recent} size={24} />
          <strong>{t('desktop.lastLayout')}</strong>
          <small>{recent.code} · {chartPeriodLabel(period)} · {recent.market}</small>
        </button>
      </div>
    </section>
    <section className="desktop-home-tools" aria-label={t('workspace.navigation')}>
      <div className="desktop-home-grid">
        {entries.map(({ key, Icon, type }) => <button key={key} className="desktop-home-card" type="button"
          onClick={() => open(destinations[type], type === 'ai')}>
          <span className="desktop-card-art" data-feature={type} aria-hidden="true">
            <span className="desktop-card-motif"><Activity size={96} /><ChartNoAxesCombined size={110} /></span>
            <span className="desktop-card-icon"><Icon size={43} strokeWidth={1.55} /></span>
          </span>
          <span className="desktop-card-label">{t(key)}<ChevronRight size={16} /></span>
        </button>)}
      </div>
    </section>
    {searching && <SymbolPicker symbol={recent} watchlist={watchlist} onClose={() => setSearching(false)}
       onSelect={(stock) => open({ view: 'chart', stock, period: defaultPeriod(stock) })} />}
  </div>
}
