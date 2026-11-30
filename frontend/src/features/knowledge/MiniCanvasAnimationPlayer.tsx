import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Pause, Play, RotateCcw } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import type { MicroScript, Scenario, ScenarioId } from './contracts'

const STUDY_COLORS = ['--knowledge-study-1', '--knowledge-study-2', '--knowledge-study-3', '--knowledge-study-4', '--knowledge-study-5']

function paint(canvas: HTMLCanvasElement, scenario: Scenario, frame: number, studyNames: string[], locale: string) {
  const context = canvas.getContext('2d')
  const { clientWidth: width, clientHeight: height } = canvas
  if (!context || width < 100 || !height) return

  const style = getComputedStyle(canvas)
  const color = (name: string) => style.getPropertyValue(name).trim()
  const up = color('--knowledge-price-up')
  const down = color('--knowledge-price-down')
  const grid = color('--knowledge-chart-grid')
  const ink = color('--knowledge-chart-text')
  const ratio = Math.min(devicePixelRatio || 1, 3)
  const pixelWidth = Math.round(width * ratio), pixelHeight = Math.round(height * ratio)
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth
    canvas.height = pixelHeight
  }
  context.setTransform(ratio, 0, 0, ratio, 0, 0)
  context.clearRect(0, 0, width, height)
  const { bars, key_levels: levels, annotations } = scenario
  const hasStudies = studyNames.length > 0
  const left = 12
  const right = width - 60
  const stride = (right - left) / bars.length
  const x = (index: number) => left + stride * (index + .5)
  const candleWidth = Math.min(30, stride * .58)
  const volumeWidth = Math.min(26, stride * .52)
  const priceTop = 18
  const priceBottom = Math.round(height * (hasStudies ? .56 : .68))
  const volumeTop = priceBottom + 19
  const volumeBottom = hasStudies ? Math.round(height * .77) : height - 12
  const chartBottom = height - 12
  const max = Math.max(...bars.map((bar) => bar.h), ...levels.map((level) => level.price))
  const min = Math.min(...bars.map((bar) => bar.l), ...levels.map((level) => level.price))
  const scale = (value: number) => max === min ? (priceTop + priceBottom) / 2
    : priceTop + (max - value) * (priceBottom - priceTop) / (max - min)
  const visible = bars.slice(0, frame + 1)
  const volumeMax = Math.max(1, ...bars.map((bar) => bar.v))
  const firstMark = annotations[0]?.bar_index ?? Math.max(0, bars.length - 2)
  const priceLabel = new Intl.NumberFormat(locale, { maximumFractionDigits: 2, notation: 'compact' })
  const zh = locale.startsWith('zh')

  context.strokeStyle = grid
  context.beginPath()
  context.moveTo(right + .5, 0)
  context.lineTo(right + .5, height)
  for (const y of [volumeTop - 8, ...(hasStudies ? [volumeBottom + 8] : [])]) {
    context.moveTo(0, y + .5)
    context.lineTo(width, y + .5)
  }
  context.stroke()

  context.font = '11px system-ui'
  context.textBaseline = 'middle'
  context.fillStyle = ink
  const ticks = max === min ? [max] : [max, max - (max - min) / 3, min + (max - min) / 3, min]
  for (const value of ticks) {
    const y = Math.round(scale(value)) + .5
    context.fillText(priceLabel.format(value), right + 7, y, 47)
    context.beginPath()
    context.moveTo(0, y)
    context.lineTo(right, y)
    context.stroke()
  }
  context.fillText(zh ? '成交量' : 'Volume', right + 7, volumeTop + 5)
  if (hasStudies) context.fillText(zh ? '指标' : 'Studies', right + 7, volumeBottom + 20)

  for (const [index, bar] of visible.entries()) {
    const center = x(index)
    if (annotations.some((item) => item.bar_index === index)) {
      context.fillStyle = color('--knowledge-accent')
      context.globalAlpha = index === frame ? .14 : .07
      context.fillRect(center - stride / 2, 0, stride, volumeTop - 8)
      context.globalAlpha = 1
    }
    const direction = bar.c >= bar.o ? up : down
    context.strokeStyle = direction
    context.fillStyle = direction
    context.beginPath()
    context.moveTo(center, scale(bar.h))
    context.lineTo(center, scale(bar.l))
    context.stroke()
    const open = scale(bar.o)
    const close = scale(bar.c)
    const candleHeight = Math.max(1.5, Math.abs(open - close))
    context.fillRect(center - candleWidth / 2, (open + close - candleHeight) / 2, candleWidth, candleHeight)

    const volumeHeight = (bar.v / volumeMax) * (volumeBottom - volumeTop)
    context.globalAlpha = .55
    context.fillRect(center - volumeWidth / 2, volumeBottom - volumeHeight, volumeWidth, volumeHeight)
    context.globalAlpha = 1
  }

  for (const level of levels) {
    const index = level.bar_index ?? firstMark
    if (index > frame) continue
    const y = scale(level.price)
    context.strokeStyle = color(level.type === 'entry' ? '--knowledge-level-entry' : '--knowledge-level-stop')
    context.setLineDash([5, 4])
    context.beginPath()
    context.moveTo(x(index), y)
    context.lineTo(right, y)
    context.stroke()
    context.setLineDash([])
  }

  const studyTop = volumeBottom + 16
  for (const [index, key] of studyNames.entries()) {
    const values = bars.map((bar) => key === 'RSI' ? bar.rsi ?? bar.studies?.[key] : bar.studies?.[key])
    const known = values.filter((value): value is number => typeof value === 'number')
    if (!known.length) continue
    const min = Math.min(...known), max = Math.max(...known)
    context.strokeStyle = color(STUDY_COLORS[index])
    context.lineWidth = 1.6
    context.beginPath()
    let started = false
    for (let i = 0; i <= frame; i++) {
      const value = values[i]
      if (typeof value !== 'number') { started = false; continue }
      const y = max === min ? (studyTop + chartBottom) / 2 : studyTop + (max - value) / (max - min) * (chartBottom - studyTop)
      if (started) context.lineTo(x(i), y)
      else context.moveTo(x(i), y)
      started = true
    }
    context.stroke()
  }
  context.lineWidth = 1
}

export function MiniCanvasAnimationPlayer({ script }: { script: MicroScript }) {
  const { t, locale } = useI18n()
  const replayLabel = locale.startsWith('zh') ? '重播' : 'Replay'
  const [key, select] = useState<ScenarioId>(script.default_scenario)
  const [frame, move] = useState(0)
  const [playing, play] = useState(true)
  const canvas = useRef<HTMLCanvasElement>(null)
  const scenario = script.scenarios[key]
  const studyNames = useMemo(() => [...new Set(scenario.bars.flatMap((bar) => [
    ...Object.keys(bar.studies ?? {}), ...(bar.rsi == null ? [] : ['RSI']),
  ]))].slice(0, STUDY_COLORS.length), [scenario])
  const end = scenario.bars.length - 1
  const bar = scenario.bars[frame]
  const note = scenario.annotations.filter((item) => item.bar_index <= frame)
    .sort((a, b) => b.bar_index - a.bar_index)[0]
  useEffect(() => {
    if (!playing) return
    const timer = window.setTimeout(() => {
      if (frame < end) move(frame + 1)
      if (frame >= end - 1) play(false)
    }, scenario.step_interval_ms)
    return () => window.clearTimeout(timer)
  }, [playing, frame, end, scenario])

  useLayoutEffect(() => {
    const node = canvas.current
    if (!node) return
    const render = () => paint(node, scenario, frame, studyNames, locale)
    const listener = new ResizeObserver(render)
    listener.observe(node)
    const theme = node.closest('.desktop-workbench')
    const workspace = node.closest('.workspace')
    const themeObserver = new MutationObserver(render)
    if (theme) themeObserver.observe(theme, { attributes: true, attributeFilter: ['data-theme'] })
    if (workspace) themeObserver.observe(workspace, { attributes: true, attributeFilter: ['data-red-up'] })
    render()
    return () => { listener.disconnect(); themeObserver.disconnect() }
  }, [scenario, frame, studyNames, locale])

  function seek(index: number) {
    play(false)
    move(Math.max(0, Math.min(end, index)))
  }

  return <section className="micro-animation" aria-label={t('knowledge.animation')}>
    <div className="micro-animation-header">
      <div className="knowledge-actions" role="group" aria-label={t('knowledge.animation')}>
        {(['bullish_success', 'false_breakout_trap'] as const).map((id) => <button type="button" className="workspace-tool" key={id}
          aria-pressed={key === id} onClick={() => { select(id); move(0); play(true) }}>{t(`knowledge.${id}`)}</button>)}
      </div>
      <small>{t('knowledge.synthetic')}</small>
    </div>
    <p className="micro-animation-title">{scenario.title}</p>
    <div className="micro-animation-board">
      <canvas ref={canvas} role="img" aria-label={t('knowledge.animation')} />
    </div>
    <div className="knowledge-actions micro-animation-controls">
      <button type="button" className="workspace-tool" aria-label={t('knowledge.previous')} disabled={frame === 0} onClick={() => seek(frame - 1)}><ChevronLeft size={16} /></button>
      <button type="button" className="workspace-tool" aria-label={t(playing ? 'knowledge.pause' : 'knowledge.play')} onClick={() => {
        if (frame === end) move(0)
        play(!playing)
      }}>{playing ? <Pause size={16} /> : <Play size={16} />}</button>
      <button type="button" className="workspace-tool" aria-label={t('knowledge.next')} disabled={frame === end} onClick={() => seek(frame + 1)}><ChevronRight size={16} /></button>
      <input type="range" min={0} max={end} value={frame} aria-label={t('knowledge.progress')} onChange={(event) => seek(Number(event.target.value))} />
      <output aria-live="off">{frame + 1}/{end + 1}</output>
      <button type="button" className="workspace-tool micro-animation-replay" onClick={() => { move(0); play(true) }}>
        <RotateCcw size={14} />{replayLabel}
      </button>
    </div>
    {note && <aside className="micro-animation-note" data-warning={note.type === 'warning'} role="status">{note.text}</aside>}
    <div className="micro-animation-readings">
      {studyNames.map((id, i) => {
        const value = id === 'RSI' ? bar.rsi ?? bar.studies?.[id] : bar.studies?.[id]
        return <span key={id} style={{ color: `var(${STUDY_COLORS[i]})` }}>{id}: {value == null ? '—'
          : value.toLocaleString(locale, { maximumFractionDigits: 4 })}</span>
      })}
      {scenario.key_levels.filter((level) => (level.bar_index ?? scenario.annotations[0]?.bar_index ?? Math.max(0, end - 1)) <= frame).map((level) =>
        <span key={`${level.type}:${level.price}`} data-level={level.type}>{level.label}: {level.price.toLocaleString(locale, { maximumFractionDigits: 6 })}</span>)}
    </div>
  </section>
}
