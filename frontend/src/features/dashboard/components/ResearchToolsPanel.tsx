import { useEffect, useMemo, useState, type RefObject } from 'react'
import { Activity, ArrowUpRight, ChevronRight, ListFilter, ScanLine, Waves } from 'lucide-react'
import type { ReadLiveSnapshot } from '../../../components/KLineChart'
import { useI18n } from '../../../i18n/I18nProvider'
import { atr, sma, stdev } from '../../../lib/indicators/ta'
import type { LiveBasis, LiveRequest, VenueStatus } from '../../../lib/realtime/protocol'
import type { IndicatorBar } from '../../../types/indicator'
import { isIntradayTimeframe, type Timeframe } from '../chartPeriods'
import './ResearchToolsPanel.css'

export const RESEARCH_LOOKBACKS = [20, 60, 120] as const
export const RESEARCH_LEVEL_COLORS = { high: '#b3a0f2', low: '#64bcb0' }

export type ResearchRange = {
  start: number
  end: number
  high: number
  low: number
  position?: number
}

interface ResearchToolsDataOptions {
  bars: readonly IndicatorBar[]
  basis?: LiveBasis
  lookback: number
  liveRequest?: LiveRequest
  liveSnapshot: RefObject<ReadLiveSnapshot | null>
  enabled: boolean
}

type LiveData = LiveBasis & { bars: IndicatorBar[] }
const EMPTY_BARS: IndicatorBar[] = []

function sameLiveData(previous: LiveData, next: LiveData) {
  return previous.source === next.source && previous.adjustment === next.adjustment &&
    previous.volume_unit === next.volume_unit && previous.bars.length === next.bars.length &&
    previous.bars.every((bar, index) => {
      const incoming = next.bars[index]
      return bar.timestamp === incoming.timestamp && bar.open === incoming.open && bar.high === incoming.high &&
        bar.low === incoming.low && bar.close === incoming.close && bar.volume === incoming.volume
    })
}

/** Reuse the rendered stream snapshot when it owns the candles, otherwise use the chart's canonical bars. */
export function useResearchToolsData({ bars, basis, lookback, liveRequest, liveSnapshot, enabled }: ResearchToolsDataOptions) {
  const [live, setLive] = useState<{ request: LiveRequest; data: LiveData }>()
  useEffect(() => {
    if (!enabled || !liveRequest) return

    function refresh() {
      if (document.hidden || !liveRequest) return
      const snapshot = liveSnapshot.current?.()
      if (!snapshot?.bars.length) {
        setLive((previous) => previous?.request === liveRequest ? undefined : previous)
        return
      }
      const { bars, source, adjustment, volume_unit } = snapshot
      const next = { bars, source, adjustment, volume_unit }
      setLive((previous) => previous?.request === liveRequest && sameLiveData(previous.data, next)
        ? previous : { request: liveRequest, data: next })
    }

    // The chart renders ticks outside React; sample only while research or its overlay is in use.
    refresh()
    const timer = window.setInterval(refresh, 1000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [enabled, liveRequest, liveSnapshot])

  const rendered = enabled && live && live.request === liveRequest ? live.data : undefined
  const actualBars = enabled ? rendered?.bars ?? bars : EMPTY_BARS
  const actualBasis = rendered ?? basis
  const volumeUnit = actualBasis?.volume_unit
  const context = useMemo(() => calculateContext(actualBars, volumeUnit), [actualBars, volumeUnit])
  const metrics = useMemo(() => calculateRange(actualBars, lookback, context.latestClose), [actualBars, lookback, context.latestClose])
  return { ...metrics, ...context, available: actualBars.length, basis: actualBasis, fromStream: !!rendered }
}

const finite = (value: number | undefined) => value !== undefined && Number.isFinite(value) ? value : undefined
const positive = (value: number) => Number.isFinite(value) && value > 0
const validVolume = (value: number) => Number.isFinite(value) && value >= 0
const average = (series: number[], length: number) => finite(sma(series.slice(-length), length).at(-1))

function calculateRange(bars: readonly IndicatorBar[], lookback: number, latestClose?: number) {
  const window = bars.slice(-lookback)
  const first = window[0]
  const latest = window.at(-1)

  let range: ResearchRange | undefined
  if (first && latest && window.every((bar) => Number.isFinite(bar.high) && Number.isFinite(bar.low) && bar.high >= bar.low)) {
    const high = Math.max(...window.map((bar) => bar.high))
    const low = Math.min(...window.map((bar) => bar.low))
    const position = latestClose !== undefined && low <= latestClose && latestClose <= high && high > low
      ? finite((latestClose - low) / (high - low)) : undefined
    range = { start: first.timestamp, end: latest.timestamp, high, low, position }
  }

  let windowReturn: number | undefined, maxDrawdown: number | undefined, drawdown: number | undefined
  if (first && latest && window.length >= 2 && window.every((bar) => positive(bar.close))) {
    windowReturn = finite((latest.close / first.close) - 1)
    let peak = first.close
    maxDrawdown = 0
    for (const bar of window) {
      peak = Math.max(peak, bar.close)
      maxDrawdown = Math.min(maxDrawdown, (bar.close / peak) - 1)
    }
    drawdown = (latest.close / peak) - 1
  }

  const closeReturns = window.slice(1).map((bar, index) =>
    positive(bar.close) && positive(window[index].close) ? Math.log(bar.close) - Math.log(window[index].close) : NaN)
  const volatility = closeReturns.length >= 2 ? finite(stdev(closeReturns, closeReturns.length).at(-1)) : undefined
  return { count: window.length, range, windowReturn, maxDrawdown, drawdown, volatility }
}

function calculateContext(bars: readonly IndicatorBar[], volumeUnit?: LiveBasis['volume_unit']) {
  const latest = bars.at(-1)
  const latestClose = finite(latest?.close)
  const closes = bars.map((bar) => bar.close)
  const atrValue = finite(atr(bars.map((bar) => bar.high), bars.map((bar) => bar.low), closes, 14).at(-1))
  const atrPercent = atrValue !== undefined && latestClose !== undefined && latestClose > 0
    ? finite(atrValue / latestClose) : undefined
  const fast = average(closes, 20)
  const slow = average(closes, 50)
  const trend: 'up' | 'down' | 'mixed' | undefined = latestClose === undefined || fast === undefined || slow === undefined ? undefined
    : latestClose > fast && fast > slow ? 'up'
    : latestClose < fast && fast < slow ? 'down' : 'mixed'
  const aboveFast = latestClose !== undefined && latestClose > 0 && fast !== undefined && fast > 0
    ? finite((latestClose / fast) - 1) : undefined

  const hasVolume = !!volumeUnit && volumeUnit !== 'none'
  const latestVolume = hasVolume && latest && validVolume(latest.volume) ? latest.volume : undefined
  const previousVolumes = hasVolume ? bars.slice(-21, -1).map((bar) => validVolume(bar.volume) ? bar.volume : NaN) : []
  const averageVolume = average(previousVolumes, 20)
  const relativeVolume = latestVolume !== undefined && averageVolume !== undefined && averageVolume > 0
    ? finite(latestVolume / averageVolume) : undefined

  return {
    latest, latestClose, atrValue, atrPercent, fast, slow, trend, aboveFast, hasVolume, latestVolume, averageVolume, relativeVolume,
  }
}

const labels = {
  en: {
    primary: 'Primary chart',
    coverage: 'Bars used: {used} / {requested}',
    lastBar: 'Latest bar',
    latestClose: 'Latest close',
    noBars: 'No chart bars are available for this interval.',
    partial: 'Showing the available bars in this window.',
    width: 'Range width',
    position: 'Close in range',
    focus: 'Fit window',
    risk: 'Risk & return',
    windowReturn: 'Window return',
    drawdown: 'Current drawdown',
    atrPct: 'ATR / close',
    volatility: 'Volatility / bar',
    trend: 'Trend',
    up: 'Uptrend',
    down: 'Downtrend',
    mixed: 'Mixed',
    aboveFast: 'Close vs. SMA 20',
    volume: 'Volume',
    latestVolume: 'Latest bar',
    averageVolume: 'Prior 20 average',
    relativeVolume: 'Relative volume',
    shares: 'Shares',
    base_asset: 'Base asset',
    provider: 'Provider units',
    noVolume: 'Volume is unavailable for these chart bars.',
    actions: 'Continue research',
    scanHint: 'Compare ATR across a symbol universe.',
    radarHint: 'Monitor intraday moves and volume spikes.',
    structureHint: 'Explore volume profile, flow and price analogs.',
    methods: 'How metrics are calculated',
    rangeMethod: 'The range uses intrabar highs and lows. Return compares the first and latest closes. Drawdowns use closing peaks reached within this window.',
    riskMethod: 'ATR uses Wilder’s 14-bar smoothing of true range. Volatility is the standard deviation of close-to-close log returns in the window, expressed per bar.',
    trendMethod: 'Trend compares the close, SMA 20 and SMA 50. Relative volume divides the latest bar’s volume by the mean of the preceding 20 bars.',
    liveMethod: 'The latest bar may still be forming. A dash means the metric needs more history or compatible prices or volume.',
  },
  zh: {
    primary: '主图',
    coverage: '使用 K 线：{used} / {requested} 根',
    lastBar: '最新 K 线',
    latestClose: '最新收盘价',
    noBars: '当前周期没有可用的图表 K 线。',
    partial: '当前窗口使用已有的 K 线。',
    width: '区间宽度',
    position: '收盘价在区间中的位置',
    focus: '缩放至区间',
    risk: '风险与收益',
    windowReturn: '区间收益',
    drawdown: '当前回撤',
    atrPct: 'ATR / 收盘价',
    volatility: '单根波动率',
    trend: '趋势',
    up: '上升趋势',
    down: '下降趋势',
    mixed: '方向混合',
    aboveFast: '收盘价偏离 SMA 20',
    volume: '成交量',
    latestVolume: '最新 K 线',
    averageVolume: '前 20 根均量',
    relativeVolume: '相对成交量',
    shares: '股',
    base_asset: '基础资产',
    provider: '供应商单位',
    noVolume: '当前图表 K 线没有可用的成交量数据。',
    actions: '继续研究',
    scanHint: '在标的池中横向比较 ATR。',
    radarHint: '跟踪盘中涨跌与放量。',
    structureHint: '查看成交量分布、订单流与相似走势。',
    methods: '计算说明',
    rangeMethod: '区间使用 K 线最高价和最低价；收益比较首尾收盘价；回撤以区间内已出现的收盘峰值计算。',
    riskMethod: 'ATR 对真实波幅进行 14 根 Wilder 平滑。波动率为区间内相邻收盘价对数收益的标准差，以单根 K 线计。',
    trendMethod: '趋势比较收盘价、SMA 20 和 SMA 50。相对成交量为最新成交量除以前 20 根平均成交量。',
    liveMethod: '最新一根 K 线可能尚未结束。横线表示需要更多历史数据或有效价格、成交量。',
  },
}

interface Props {
  data: ReturnType<typeof useResearchToolsData>
  symbol: string
  timeframe: Timeframe
  lookback: number
  showLevels: boolean
  onLookbackChange: (lookback: number) => void
  onShowLevelsChange: (show: boolean) => void
  onFocusRange: (range: ResearchRange) => void
  onOpenScanner: (indicator: 'atr') => void
  onOpenRadar: () => void
  onOpenStructure: () => void
  status?: VenueStatus
  loading?: boolean
  error?: string | null
}

function Metric({ label, value, direction }: { label: string; value: string; direction?: 'up' | 'down' }) {
  return <div className="research-tools-metric"><dt>{label}</dt><dd data-direction={direction}>{value}</dd></div>
}

const directionFor = (value?: number) => !value ? undefined : value > 0 ? 'up' : 'down'

export default function ResearchToolsPanel({
  data, symbol, timeframe, lookback, showLevels, onLookbackChange, onShowLevelsChange,
  onFocusRange, onOpenScanner, onOpenRadar, onOpenStructure, status, loading, error,
}: Props) {
  const { t, locale } = useI18n()
  const copy = labels[locale === 'zh-CN' ? 'zh' : 'en']
  const formatters = useMemo(() => ({
    price: new Intl.NumberFormat(locale, { maximumFractionDigits: 6 }),
    scientific: new Intl.NumberFormat(locale, { notation: 'scientific', maximumFractionDigits: 3 }),
    percent: new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 }),
    signed: new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2, signDisplay: 'exceptZero' }),
    volume: new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 2 }),
    ratio: new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }),
    date: new Intl.DateTimeFormat(locale, {
      dateStyle: 'medium', timeZone: 'UTC', ...(isIntradayTimeframe(timeframe) ? { timeStyle: 'short' } : {}),
    }),
  }), [locale, timeframe])
  const price = (value?: number) => value === undefined ? '—'
    : (value !== 0 && Math.abs(value) < 1e-6 ? formatters.scientific : formatters.price).format(value)
  const percent = (value?: number, signed = false) => value === undefined ? '—'
    : (signed ? formatters.signed : formatters.percent).format(value)
  const volume = (value?: number) => value === undefined ? '—' : formatters.volume.format(value)
  const { basis, range, latest, latestClose } = data
  const windowSize = Math.min(lookback, data.available)
  const volumeUnit = basis?.volume_unit
  const liveStatus = data.fromStream ? status ?? 'snapshot' : 'snapshot'
  const actions = [
    { icon: ListFilter, label: t('research.scan'), hint: copy.scanHint, run: () => onOpenScanner('atr') },
    { icon: Activity, label: t('research.radar'), hint: copy.radarHint, run: onOpenRadar },
    { icon: Waves, label: t('workspace.micro'), hint: copy.structureHint, run: onOpenStructure },
  ]

  return <div className="research-tools">
    <div className="research-tools-context">
      <div className="research-tools-context-row">
        <small>{copy.primary}</small>
        {latest && <span className="research-tools-source" data-live={liveStatus === 'live'}>
          {t(`realtime.${liveStatus}`)}
        </span>}
      </div>
      <strong>{symbol} <span>· {timeframe}</span></strong>
      {latest && <div className="research-tools-meta">
        {basis && <p>{basis.source} · {t(`studio.adjustment.${basis.adjustment}`)}</p>}
        <p>{copy.lastBar}: <time dateTime={new Date(latest.timestamp).toISOString()}>
          {formatters.date.format(latest.timestamp)} UTC
        </time></p>
      </div>}
    </div>

    <section className="research-tools-card">
      <h3>{t('workspace.priceRange')}</h3>
      <div className="research-tools-lookback" role="group" aria-label={t('workspace.priceRange')}>
        {RESEARCH_LOOKBACKS.map((size) => <button key={size} type="button" className="workspace-tool"
          aria-pressed={lookback === size} aria-label={t('workspace.rangeBars').replace('{count}', String(size))}
          disabled={!data.available}
          onClick={() => onLookbackChange(size)}>{t('workspace.rangeBarsShort').replace('{count}', String(size))}</button>)}
      </div>
      {data.available > 1 && <label className="research-tools-window">
        <span>{t('workspace.rangeWindow')}<output>{t('workspace.rangeBarsShort').replace('{count}', String(windowSize))}</output></span>
        <input type="range" min={1} max={data.available} step={1} value={windowSize}
          aria-label={t('workspace.rangeWindow')}
          aria-valuetext={t('workspace.rangeBars').replace('{count}', String(windowSize))}
          onChange={(event) => onLookbackChange(event.currentTarget.valueAsNumber)} />
      </label>}
      {data.count > 0 && <p className="research-tools-coverage">
        {copy.coverage.replace('{used}', String(data.count)).replace('{requested}', String(lookback))}
        {data.count < lookback && <span>{copy.partial}</span>}
      </p>}
      {range ? <>
        <div className="research-tools-range" aria-hidden="true"
          style={{ background: `linear-gradient(90deg, ${RESEARCH_LEVEL_COLORS.low}, ${RESEARCH_LEVEL_COLORS.high})` }}>
          {range.position !== undefined && <i style={{ left: `${Math.max(0, Math.min(1, range.position)) * 100}%` }} />}
        </div>
        <dl className="research-tools-grid">
          <Metric label={t('workspace.rangeLow')} value={price(range.low)} />
          <Metric label={t('workspace.rangeHigh')} value={price(range.high)} />
          <Metric label={copy.width} value={price(finite(range.high - range.low))} />
          <Metric label={copy.position} value={percent(range.position)} />
        </dl>
      </> : <p className="research-tools-note" role="status">
        {loading ? t('workspace.loadingChart') : error || (data.count ? t('workspace.rangeUnavailable') : copy.noBars)}
      </p>}
      <div className="research-tools-chart-actions">
        <label><input type="checkbox" checked={showLevels} disabled={!range && !showLevels}
          onChange={(event) => onShowLevelsChange(event.target.checked)} />{t('workspace.showLevels')}</label>
        <button type="button" className="workspace-tool" disabled={!range || range.start >= range.end}
          onClick={() => { if (range) onFocusRange(range) }}><ScanLine size={14} aria-hidden="true" />{copy.focus}</button>
      </div>
    </section>

    {!!data.count && <>
      <section className="research-tools-card">
        <h3>{copy.risk}</h3>
        <dl className="research-tools-grid">
          <Metric label={copy.windowReturn} value={percent(data.windowReturn, true)} direction={directionFor(data.windowReturn)} />
          <Metric label={t('studio.drawdown')} value={percent(data.maxDrawdown)} direction={directionFor(data.maxDrawdown)} />
          <Metric label={copy.drawdown} value={percent(data.drawdown)} direction={directionFor(data.drawdown)} />
          <Metric label={copy.volatility} value={percent(data.volatility)} />
          <Metric label="ATR (14)" value={price(data.atrValue)} />
          <Metric label={copy.atrPct} value={percent(data.atrPercent)} />
        </dl>
      </section>

      <section className="research-tools-card">
        <h3>{copy.trend}
          {data.trend && <small data-direction={data.trend === 'mixed' ? undefined : data.trend}>{copy[data.trend]}</small>}
        </h3>
        <dl className="research-tools-grid">
          <Metric label={copy.latestClose} value={price(latestClose)} />
          <Metric label={copy.aboveFast} value={percent(data.aboveFast, true)} direction={directionFor(data.aboveFast)} />
          <Metric label="SMA 20" value={price(data.fast)} />
          <Metric label="SMA 50" value={price(data.slow)} />
        </dl>
      </section>

      <section className="research-tools-card">
        <h3>{copy.volume}{volumeUnit && volumeUnit !== 'none' && <small>{copy[volumeUnit]}</small>}</h3>
        {data.hasVolume ? <dl className="research-tools-grid">
          <Metric label={copy.latestVolume} value={volume(data.latestVolume)} />
          <Metric label={copy.averageVolume} value={volume(data.averageVolume)} />
          <Metric label={copy.relativeVolume} value={data.relativeVolume === undefined ? '—' : `${formatters.ratio.format(data.relativeVolume)}×`} />
        </dl> : <p className="research-tools-note">{copy.noVolume}</p>}
      </section>
    </>}

    <section className="research-tools-card">
      <h3>{copy.actions}</h3>
      <div className="research-tools-links">
        {actions.map(({ icon: Icon, label, hint, run }, index) => <button key={label} type="button" onClick={run} aria-label={label}>
          <Icon size={16} aria-hidden="true" />
          <span><strong>{label}</strong><small>{hint}</small></span>
          {index === 0 ? <ArrowUpRight size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
        </button>)}
      </div>
    </section>

    <details className="research-tools-method">
      <summary>{copy.methods}</summary>
      <p>{copy.rangeMethod}</p><p>{copy.riskMethod}</p><p>{copy.trendMethod}</p><p>{copy.liveMethod}</p>
    </details>
  </div>
}
