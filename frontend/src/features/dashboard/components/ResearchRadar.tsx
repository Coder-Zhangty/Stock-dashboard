import { useEffect, useState } from 'react'
import { Activity } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { getApiBaseUrl } from '../../../services/api'
import type { RadarFeed } from '../../../types/research'

export default function ResearchRadar({ onSelect }: { onSelect: (symbol: string, market: string) => void }) {
  const { t, locale } = useI18n()
  const [data, setData] = useState<RadarFeed>()
  const [offline, setOffline] = useState(false)
  const numbers = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })
  const stamps = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' })
  useEffect(() => {
    const stream = new EventSource(`${getApiBaseUrl()}/api/research/radar/stream`)
    stream.onmessage = (event) => { setData(JSON.parse(event.data) as RadarFeed); setOffline(false) }
    stream.onerror = () => setOffline(true)
    return () => stream.close()
  }, [])
  return <div className="research-surface radar-panel">
    <div className="studio-context"><Activity size={16} />{t('research.radar')}</div>
    <p>{t('research.radarHint')}</p>
    <p role="status">{offline ? t('research.streamOffline') : data?.updated_at
      ? `${stamps.format(data.updated_at)} · ${data.available}/${data.requested} ${t('research.covered')}` : t('indicator.loading')}</p>
    <ul className="research-results">
      {data?.events.map((event) => <li key={`${event.market}:${event.symbol}:${event.timestamp}:${event.kind}`}>
        <button className="workspace-tool" type="button" onClick={() => onSelect(event.symbol, event.market)}>
          <strong>{event.symbol}</strong><span>{t(`research.radar.${event.kind}`)}</span>
          <span>{numbers.format(event.return_pct)}%{event.volume_ratio != null && ` · ${numbers.format(event.volume_ratio)}×`}</span>
          <time>{stamps.format(event.timestamp)}</time>
        </button>
      </li>)}
    </ul>
    {!data?.events.length && <p>{t('research.noAnomaly')}</p>}
    <h3>{t('research.sectors')}</h3>
    {data?.sectors_updated_at && <p>{stamps.format(data.sectors_updated_at)}</p>}
    {!data?.sectors.length && <p>{t('research.noSector')}</p>}
    {data?.sectors.map((sector) => <article key={`${sector.category}:${sector.sector}`} className="alert-card">
      <strong>{sector.sector}</strong> · {t(`research.sector.${sector.category}`)}
      <p>{t('research.sectorSample')}: {sector.sample_size} · {t('research.sectorMean')}: {numbers.format(sector.average_pct)}% · {t('research.sectorAdvance')}: {numbers.format(sector.advancing_pct)}%</p>
      <div className="studio-actions">
        <button className="workspace-tool research-primary" type="button" onClick={() => onSelect(sector.leader.symbol, 'CN')}>
          {t('research.leader')} · {sector.leader.name} · {numbers.format(sector.leader.change_pct)}%
        </button>
        {sector.laggards.map((peer) => <button className="workspace-tool" key={peer.symbol} type="button" onClick={() => onSelect(peer.symbol, 'CN')}>
          {peer.name} · {numbers.format(peer.change_pct)}%
        </button>)}
      </div>
    </article>)}
  </div>
}
