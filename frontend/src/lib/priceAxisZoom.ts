import { PriceScaleMode, type IChartApi, type IRange } from 'lightweight-charts'

export function scaledPriceRange(range: IRange<number>, anchor: number, delta: number, logarithmic = false): IRange<number> | null {
  if (!delta || !Number.isFinite(delta) || !Number.isFinite(range.from) || !Number.isFinite(range.to)
    || range.to <= range.from || logarithmic && range.from <= 0) return null
  const from = logarithmic ? Math.log(range.from) : range.from
  const to = logarithmic ? Math.log(range.to) : range.to
  const pivot = from + (to - from) * Math.max(0, Math.min(1, anchor))
  const factor = Math.exp(Math.max(-0.55, Math.min(0.55, delta * .0025)))
  const low = pivot + (from - pivot) * factor
  const high = pivot + (to - pivot) * factor
  const next = logarithmic ? { from: Math.exp(low), to: Math.exp(high) } : { from: low, to: high }
  return Number.isFinite(next.from) && Number.isFinite(next.to)
    && next.to - next.from > Math.max(Math.abs(next.from), Math.abs(next.to), 1) * 1e-10 ? next : null
}

export function bindPriceAxisZoom(chart: IChartApi, root: HTMLElement) {
  function wheel(event: WheelEvent) {
    if (event.ctrlKey || event.deltaY === 0) return
    const panes = chart.panes()
    for (const pane of panes) {
      const bounds = pane.getHTMLElement()?.getBoundingClientRect()
      if (!bounds || !bounds.height || event.clientY < bounds.top || event.clientY >= bounds.bottom) continue
      const right = pane.priceScale('right')
      const left = pane.priceScale('left')
      const scale = right.width() && event.clientX >= bounds.right - right.width() && event.clientX < bounds.right ? right
        : left.width() && event.clientX >= bounds.left && event.clientX < bounds.left + left.width() ? left : null
      if (!scale) return
      const visible = scale.getVisibleRange()
      if (!visible) return
      const { mode, invertScale, scaleMargins } = scale.options()
      const top = invertScale ? scaleMargins.bottom : scaleMargins.top
      const bottom = invertScale ? scaleMargins.top : scaleMargins.bottom
      const fraction = ((event.clientY - bounds.top) / bounds.height - top) / (1 - top - bottom)
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? bounds.height : 1)
      const next = scaledPriceRange(visible, invertScale ? fraction : 1 - fraction, delta, mode === PriceScaleMode.Logarithmic)
      event.preventDefault()
      event.stopImmediatePropagation()
      if (next) {
        scale.setVisibleRange(next)
        chart.applyOptions({})
      }
      return
    }
  }
  root.addEventListener('wheel', wheel, { passive: false, capture: true })
  return () => root.removeEventListener('wheel', wheel, true)
}
