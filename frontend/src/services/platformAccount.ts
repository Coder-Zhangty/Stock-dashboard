import { NativeAccount } from '../../../packages/sync-client/src/account'
import { platformBridge } from '../../../packages/platform-bridge/src'
import { TIMEFRAMES } from '../features/dashboard/chartPeriods'

export { platformBridge }
let current: NativeAccount | undefined
let pendingChart: string | undefined
export const nativeAccount = () => current

export function nativeChartTarget(url: URL) {
  const eventId = url.searchParams.get('event_id')
  const alertId = url.searchParams.get('alert_id')
  const market = url.searchParams.get('market')
  const symbol = url.searchParams.get('symbol')
  const timeframe = url.searchParams.get('timeframe') ?? '1D'
  const period = Object.entries(TIMEFRAMES).find(([, value]) => value === timeframe)?.[0]
  if (!market || !symbol || !period || !/^[A-Z0-9:^_./-]{1,160}$/i.test(symbol)
    || !/^[A-Z]{2,12}$/.test(market)) return
  const target = new URL(location.href)
  target.search = new URLSearchParams({ view: 'chart', market, symbol, timeframe, period }).toString()
  if (url.searchParams.get('autopilot') === '1') target.searchParams.set('autopilot', '1')
  if (eventId && alertId) {
    target.searchParams.set('event_id', eventId)
    target.searchParams.set('alert_id', alertId)
    target.searchParams.set('bar_timestamp', url.searchParams.get('bar_timestamp') ?? '0')
  }
  return target
}

export function takeNativeChartLink() {
  const link = pendingChart
  pendingChart = undefined
  return link
}

export async function activateNativeAccount(origin: string) {
  const bridge = platformBridge()
  if (!bridge) return
  current = new NativeAccount(bridge, origin, (revoked) => {
    if (revoked && bridge.platform === 'DESKTOP') {
      const channel = new BroadcastChannel('trade-dashboard:native-revocation')
      channel.postMessage('revoked')
      channel.close()
    }
    window.dispatchEvent(new Event('trade-dashboard:session-change'))
  })
  if (bridge.platform === 'DESKTOP') {
    const channel = new BroadcastChannel('trade-dashboard:native-revocation')
    channel.onmessage = ({ data }) => { if (data === 'revoked') current?.invalidate() }
  }
  await current.listen((url) => {
    const target = nativeChartTarget(url)
    if (!target) return
    pendingChart = target.href
    window.dispatchEvent(new CustomEvent('trade:chart-link', { detail: target.href }))
  }, (error) => window.dispatchEvent(new CustomEvent('trade:native-auth-error', {
    detail: error instanceof Error ? error.message : 'Native sign-in failed.',
  })))
}
