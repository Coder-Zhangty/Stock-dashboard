import { type ReactNode, useState, useEffect } from 'react'
import { Activity, Bot, ChartCandlestick, CircleHelp, ListFilter, Settings, UserRound } from 'lucide-react'
import { useI18n } from '../i18n/I18nProvider'
import { MARKET_DISPLAY_TIME_ZONE } from '../lib/marketTime'

const marketClock = new Intl.DateTimeFormat('en-GB', {
  timeZone: MARKET_DISPLAY_TIME_ZONE, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

function useClock() {
  const [now, setNow] = useState(new Date())
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(id)
  }, [])
  return marketClock.format(now)
}

export function ExchangeClock() {
  return <time className="tabular-nums">{useClock()} UTC+8</time>
}

interface Props {
  children: ReactNode
  view: 'chart' | 'screener'
  onNavigate: (view: Props['view']) => void
  onOpenChat: () => void
  onOpenSettings: () => void
  onOpenAccount: () => void
  accountName?: string
}

export default function Layout({ children, view, onNavigate, onOpenChat, onOpenSettings, onOpenAccount, accountName }: Props) {
  const { t } = useI18n()

  return (
    <div className="terminal-shell">
      <header className="terminal-header">
        <div className="terminal-header-inner">
          <div className="terminal-brand">
            <span className="terminal-brand-icon"><Activity size={16} aria-hidden="true" /></span>
            <span className="terminal-brand-name">Trade Dashboard</span>
          </div>
          <nav className="terminal-app-nav" aria-label={t('workspace.navigation')}>
            <button type="button" aria-current={view === 'chart' ? 'page' : undefined} onClick={() => onNavigate('chart')}>
              <ChartCandlestick size={15} aria-hidden="true" />{t('workspace.chart')}
            </button>
            <button type="button" aria-current={view === 'screener' ? 'page' : undefined} onClick={() => onNavigate('screener')}>
              <ListFilter size={15} aria-hidden="true" />{t('workspace.screener')}
            </button>
          </nav>
          <div className="terminal-app-actions">
            <a href="/intro/" className="terminal-icon-button terminal-icon-plain" aria-label={t('workspace.intro')} title={t('workspace.intro')}>
              <CircleHelp size={17} />
            </a>
            <button type="button" onClick={onOpenChat} className="terminal-icon-button terminal-icon-plain" aria-label={t('workspace.ai')} title={t('workspace.ai')}>
              <Bot size={17} />
            </button>
            <button type="button" onClick={onOpenSettings} className="terminal-icon-button terminal-icon-plain" aria-label={t('terminal.settings')} title={t('terminal.settings')}>
              <Settings size={17} />
            </button>
            <button type="button" onClick={onOpenAccount} className="terminal-account-button"
              aria-label={accountName ? t('settings.account') : t('cloud.signIn')} title={accountName ?? t('account.entry')}>
              <UserRound size={16} aria-hidden="true" /><span>{accountName ?? t('cloud.signIn')}</span>
            </button>
          </div>
        </div>
      </header>
      <main className="min-h-0 flex-1 overflow-auto">{children}</main>
    </div>
  )
}
