import { decode } from '@msgpack/msgpack'
import type { IndicatorManifest, IndicatorParams, IndicatorPayload, PlotValue } from '../../types/indicator'

export type Study = { id: string; manifest: IndicatorManifest; params: IndicatorParams }
export type LiveRequest = { symbol: string; market: 'CRYPTO' | 'CN' | 'HK' | 'US'; timeframe: string; owner?: string; studies: Study[] }
export type Bar = [stamp: number, open: number, high: number, low: number, close: number, volume: number]
export type Frame = { id: number; seconds: number; seq: number; closed: boolean; bar: Bar }
export type Snapshot = {
  type: 'snapshot'; epoch: string; seq: number; symbol_id: number; timeframe_s: number; forming: number | null;
  source: string; adjustment: 'forward' | 'unadjusted' | 'provider' | 'synthetic';
  volume_unit: 'shares' | 'base_asset' | 'provider' | 'none'; bars: Bar[]
}
export type LiveBasis = Pick<Snapshot, 'source' | 'adjustment' | 'volume_unit'>
export type StudyPacket = { epoch: string; seq: number; instance_id: string } & (
  { type: 'full'; payload: IndicatorPayload } |
  { type: 'tail'; payload: { timestamps: number[]; plots: Record<string, PlotValue[]> } }
)

export function liveEnabled(symbol: string, market: string, timeframe: string) {
  return market === 'CRYPTO' && /^[A-Z0-9]{2,12}-(?:USD|USDC|USDT|EUR|GBP|BTC)$/.test(symbol)
    && (symbol.endsWith('-USDT') ? ['5m', '15m', '1H', '1D'].includes(timeframe) : timeframe === '5m')
}

const whole = (value: unknown): value is number => typeof value === 'number' && value >= 0 && Number.isSafeInteger(value)
export function isBar(bar: unknown): bar is Bar {
  if (!Array.isArray(bar) || bar.length !== 6 || !whole(bar[0]) || !bar.every(Number.isFinite)) return false
  const [, open, high, low, close, volume] = bar
  return high >= Math.max(open, close) && low <= Math.min(open, close) && volume >= 0
}

export function readFrame(bytes: ArrayBuffer | Uint8Array): Frame {
  const data = decode(bytes, { maxArrayLength: 10, maxStrLength: 0, maxBinLength: 0, maxMapLength: 0, maxExtLength: 0 })
  if (!Array.isArray(data) || data.length !== 10) throw new Error('Invalid market frame')
  const [id, seconds, seq, stamp, flags, ...prices] = data
  if (![id, seconds, seq, stamp, flags].every(whole) || !id || !seconds || !seq || flags > 63) throw new Error('Invalid market cursor')
  const bar = [stamp * 1000, ...prices.map((value: number, i) =>
    flags & (2 << i) ? value / (i === 4 ? 100_000_000 : 100) : value)]
  if (!isBar(bar)) throw new Error('Invalid market bar')
  return { id, seconds, seq, closed: (flags & 1) !== 0, bar }
}

export type VenueStatus = 'connecting' | 'live' | 'recovering' | 'snapshot'
export type WorkerReply =
  | { type: 'status'; status: VenueStatus; source?: string; memory?: 'shared' | 'transfer' }
  | { type: 'dirty' }
  | { type: 'study-session-expired' }
  | { type: 'fence'; epoch: string; basis: LiveBasis; generation?: number }
  | { type: 'rows'; reset: boolean; cursor: number; rows: Float64Array; epoch: string; seq: number }
  | { type: 'study'; packet: StudyPacket }
