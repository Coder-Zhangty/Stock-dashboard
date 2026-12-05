import { TIMEFRAMES } from '../features/dashboard/chartPeriods'
import { parseWorkspaceSymbol } from '../features/dashboard/workspacePreferences'

export type AlertNotice = {
  type: 'ALERT_TRIGGERED' | 'AUTOPILOT_NOTICE'
  event_id: string
  title: string
  message: string
  deep_link: string
}

export function alertTarget(url: URL) {
  const query = url.searchParams
  const market = query.get('market')
  const code = query.get('symbol')
  const period = Object.entries(TIMEFRAMES).find(([, value]) => value === query.get('timeframe'))?.[0]
  const timestamp = Number(query.get('bar_timestamp'))
  const id = query.get('alert_id')
  const event = query.get('event_id')
  if (!market || !['CN', 'US', 'HK', 'CRYPTO'].includes(market) || !code || code.length > 160 ||
      !period || !id || !/^alt_[a-z0-9]{32}$/.test(id) || !Number.isSafeInteger(timestamp) || timestamp <= 0) return
  const symbol = parseWorkspaceSymbol(code, market as Parameters<typeof parseWorkspaceSymbol>[1])
  if (symbol) return { symbol, period, timestamp, id, event: event && /^[a-f0-9]{32}$/.test(event) ? event : undefined }
}
