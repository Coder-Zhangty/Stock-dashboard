import { useEffect, useState } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { autopilot, type Capabilities, type IntelCard, type Notice } from '../../services/autopilot'

export default function RiskNotice({ owner }: { owner: string | null }) {
  const { locale } = useI18n()
  const [notices, setNotices] = useState<Notice[]>([])
  const [high, setHigh] = useState<IntelCard>()
  useEffect(() => {
    setNotices([])
    setHigh(undefined)
    if (!owner) return
    const abort = new AbortController()
    let timer: number
    async function load(daemon: boolean) {
      try {
        const [result, cards] = await Promise.all([autopilot<Notice[]>('notices', 'GET', undefined, abort.signal),
          daemon ? autopilot<IntelCard[]>('intelligence?limit=10', 'GET', undefined, abort.signal) : Promise.resolve([])])
        if (!abort.signal.aborted) {
          setNotices(result)
          setHigh(cards.find((item) => ['HIGH', 'CRITICAL'].includes(item.priority) && Date.now() - item.occurred_at < 180_000))
        }
      } finally {
        if (!abort.signal.aborted) timer = window.setTimeout(() => void load(daemon).catch(() => {}), 3000)
      }
    }
    void autopilot<Capabilities>('capabilities', 'GET', undefined, abort.signal).then((value) => {
      if (value.enabled && !abort.signal.aborted) return load(value.daemon_available)
    }).catch(() => {})
    return () => { abort.abort(); window.clearTimeout(timer) }
  }, [owner])
  const link = high?.market && high.symbol ? `/?view=chart&autopilot=1&market=${encodeURIComponent(high.market)}&symbol=${encodeURIComponent(high.symbol)}`
    : '/?view=chart&autopilot=1'
  return notices.length || high ? <div role="alert" className="fixed bottom-4 left-4 z-50 max-w-[calc(100%-4rem)] rounded border border-red-500 bg-bg-card p-3 text-text-primary shadow-lg">
    {notices.map((notice) => <p key={`${notice.broker}:${notice.trade_day}`}>
      <strong>{notice.broker}</strong> · {locale.startsWith('zh') ? '日内风控熔断：未成交挂单已撤销，当日新开仓已锁定。'
        : 'Daily kill switch: unfilled orders cancelled; new positions locked for the day.'}
    </p>)}
    {high && <a href={link} className="underline">{high.headline} · {locale.startsWith('zh') ? '查看情报' : 'View intelligence'}</a>}
  </div> : null
}
