import { MismatchDirection, type ISeriesApi, type ISeriesPrimitive, type Logical, type SeriesAttachedParameter } from 'lightweight-charts'
import type { KLineItem } from '../types'
import { chartBarIndex, toChartTime } from './chartSync'

export const DENSE_BAR_COUNT = 5_000

/** Query a column's range without looping over all the underlying candles per frame. */
export class OHLCVIndex {
  private readonly size: number
  private readonly high: Float64Array
  private readonly low: Float64Array
  private readonly volume: Float64Array

  constructor(private readonly bars: readonly KLineItem[]) {
    this.size = 2 ** Math.ceil(Math.log2(Math.max(1, bars.length)))
    this.high = new Float64Array(2 * this.size).fill(-Infinity)
    this.low = new Float64Array(2 * this.size).fill(Infinity)
    this.volume = new Float64Array(bars.length + 1)
    for (let i = 0; i < bars.length; i++) {
      this.high[this.size + i] = bars[i].high
      this.low[this.size + i] = bars[i].low
      this.volume[i + 1] = this.volume[i] + bars[i].volume
    }
    for (let i = this.size - 1; i > 0; i--) {
      this.high[i] = Math.max(this.high[2 * i], this.high[2 * i + 1])
      this.low[i] = Math.min(this.low[2 * i], this.low[2 * i + 1])
    }
  }

  range(start: number, end: number) {
    let left = start + this.size, right = end + this.size
    let high = -Infinity, low = Infinity
    while (left < right) {
      if (left % 2) {
        high = Math.max(high, this.high[left])
        low = Math.min(low, this.low[left++])
      }
      if (right % 2) {
        high = Math.max(high, this.high[--right])
        low = Math.min(low, this.low[right])
      }
      left >>>= 1
      right >>>= 1
    }
    return { open: this.bars[start].open, high, low, close: this.bars[end - 1].close, volume: this.volume[end] - this.volume[start] }
  }
}

export class DenseCandles implements ISeriesPrimitive {
  private attachedTo?: SeriesAttachedParameter
  private readonly index: OHLCVIndex

  constructor(private readonly candles: ISeriesApi<'Candlestick'>, private readonly bars: readonly KLineItem[],
    private readonly colors: { up: string; down: string }, private readonly showVolume: boolean) {
    this.index = new OHLCVIndex(bars)
  }

  attached(attached: SeriesAttachedParameter) { this.attachedTo = attached }
  detached() { this.attachedTo = undefined }

  private readonly view: ReturnType<NonNullable<ISeriesPrimitive['paneViews']>>[number] = {
    zOrder: () => 'bottom',
    renderer: () => ({
      draw: (target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        const scale = this.attachedTo?.chart.timeScale()
        const visible = scale?.getVisibleRange()
        const origin = scale?.logicalToCoordinate(0 as Logical)
        if (!scale || !visible || origin == null || typeof visible.from !== 'number' || typeof visible.to !== 'number') return
        const first = chartBarIndex(this.bars, visible.from), last = chartBarIndex(this.bars, visible.to, true)
        if (last - first <= DENSE_BAR_COUNT) return
        const spacing = scale.options().barSpacing
        const columns: { x: number; value: ReturnType<OHLCVIndex['range']> }[] = []
        let maxVolume = 0
        const firstIndex = scale.timeToIndex(toChartTime(this.bars[0])), lastIndex = scale.timeToIndex(toChartTime(this.bars[this.bars.length - 1]))
        const contiguous = firstIndex != null && lastIndex != null && lastIndex - firstIndex === this.bars.length - 1
        const barIndex = (logical: number) => {
          if (contiguous) return Math.max(0, Math.min(this.bars.length, logical - firstIndex))
          const point = this.candles.dataByIndex(logical, MismatchDirection.NearestRight)
          return point && typeof point.time === 'number' ? chartBarIndex(this.bars, point.time) : this.bars.length
        }
        let start = barIndex(Math.ceil(-origin / spacing))
        for (let x = 0; x < mediaSize.width && start < this.bars.length; x++) {
          const end = barIndex(Math.ceil((x + 1 - origin) / spacing))
          if (end <= start) continue
          const value = this.index.range(start, end)
          maxVolume = Math.max(maxVolume, value.volume)
          columns.push({ x, value })
          start = end
        }
        context.save()
        for (const { x, value } of columns) {
          const color = value.close >= value.open ? this.colors.up : this.colors.down
          const y = this.candles.priceToCoordinate(value.high), bottom = this.candles.priceToCoordinate(value.low)
          if (y != null && bottom != null) {
            context.fillStyle = color
            context.fillRect(x, y, 1, Math.max(1, bottom - y))
          }
          if (this.showVolume && maxVolume && value.volume) {
            const height = value.volume / maxVolume * mediaSize.height * .22
            context.fillStyle = `${color}80`
            context.fillRect(x, mediaSize.height - height, 1, height)
          }
        }
        context.restore()
      }),
    }),
  }

  paneViews() { return [this.view] }
}

export function visibleBarCount(bars: readonly KLineItem[], from: number, to: number) {
  return chartBarIndex(bars, to, true) - chartBarIndex(bars, from)
}
