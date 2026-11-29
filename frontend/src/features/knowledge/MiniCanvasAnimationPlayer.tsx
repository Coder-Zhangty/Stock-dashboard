import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Pause, Play, RotateCcw } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import type { MicroScript, Scenario, ScenarioId } from './contracts'

const studies = ['#f5bf78', '#ab9afd', '#74cace', '#ed8aba', '#a4d077']

function paint(canvas: HTMLCanvasElement, scenario: Scenario, frame: number) {
  const context = canvas.getContext('2d')
  if (!context) return
  const width = Math.max(1, canvas.clientWidth), height = Math.max(1, canvas.clientHeight)
  const ratio = Math.min(devicePixelRatio || 1, 3)
  const pixelWidth = Math.round(width * ratio), pixelHeight = Math.round(height * ratio)
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth
    canvas.height = pixelHeight
  }
  context.setTransform(ratio, 0, 0, ratio, 0, 0)
  context.clearRect(0, 0, width, height)
  const { bars, key_levels: levels, annotations } = scenario
  const max = Math.max(...bars.map((bar) => bar.h), ...levels.map((level) => level.price))
  const min = Math.min(...bars.map((bar) => bar.l), ...levels.map((level) => level.price))
  const scale = (value: number) => (max - value) * (height * .54) / (max - min || 1) + 17
  const right = width - 55
  const stride = Math.max(1, (right - 14) / bars.length)
  const x = (i: number) => 14 + stride * (i + .5)
  context.font = '11px system-ui'
  for (let i = 0; i < 4; i++) {
    const value = max - (max - min) * i / 3, y = scale(value)
    context.fillStyle = '#a6a4bc'
    context.fillText(value.toLocaleString(undefined, { maximumFractionDigits: 2 }), right + 5, y + 3)
    context.strokeStyle = '#2b3041'
    context.beginPath(); context.moveTo(0, y); context.lineTo(right, y); context.stroke()
  }
  const visible = bars.slice(0, frame + 1)
  visible.forEach((bar, index) => {
    const center = x(index)
    if (annotations.some((item) => item.bar_index === index)) {
      context.fillStyle = index === frame ? '#c0a8ff25' : '#c0a8ff0c'
      context.fillRect(center - stride / 2, 0, stride, height * .66)
    }
    const color = bar.c >= bar.o ? '#68c6aa' : '#e886a0'
    context.strokeStyle = color
    context.fillStyle = color
    context.beginPath(); context.moveTo(center, scale(bar.h)); context.lineTo(center, scale(bar.l)); context.stroke()
    const body = Math.min(13, stride * .64)
    context.fillRect(center - body / 2, Math.min(scale(bar.o), scale(bar.c)), body, Math.max(1.3, Math.abs(scale(bar.o) - scale(bar.c))))
  })
  const firstMark = annotations[0]?.bar_index ?? Math.max(0, bars.length - 2)
  for (const level of levels) {
    if ((level.bar_index ?? firstMark) > frame) continue
    const y = scale(level.price)
    context.strokeStyle = level.type === 'entry' ? '#76d2b0' : '#f39aab'
    context.setLineDash([5, 4])
    context.beginPath(); context.moveTo(x(level.bar_index ?? firstMark), y); context.lineTo(right, y); context.stroke()
    context.setLineDash([])
  }
  const keys = [...new Set(bars.flatMap((bar) => [...Object.keys(bar.studies ?? {}), ...(bar.rsi == null ? [] : ['RSI'])]))].slice(0, 5)
  const maximumVolume = Math.max(1, ...bars.map((bar) => bar.v))
  context.fillStyle = '#47496c'
  for (const [index, bar] of visible.entries()) {
    const h = (bar.v / maximumVolume) * height * .12
    context.fillRect(x(index) - Math.min(3, stride * .3), height - 14 - h, Math.min(6, stride * .6), h)
  }
  for (const [index, key] of keys.entries()) {
    const values = bars.map((bar) => key === 'RSI' ? bar.rsi : bar.studies?.[key])
    const known = values.filter((value): value is number => typeof value === 'number')
    if (!known.length) continue
    const min = Math.min(...known), max = Math.max(...known)
    context.strokeStyle = studies[index]
    context.lineWidth = 1.5
    context.beginPath()
    let started = false
    for (let i = 0; i <= frame; i++) {
      const value = values[i]
      if (typeof value !== 'number') { started = false; continue }
      const y = height * .72 + (max - value) / (max - min || 1) * height * .16
      if (started) context.lineTo(x(i), y)
      else context.moveTo(x(i), y)
      started = true
    }
    context.stroke()
  }
  context.lineWidth = 1
}

export function MiniCanvasAnimationPlayer({ script }: { script: MicroScript }) {
  const { t } = useI18n()
  const [key, select] = useState<ScenarioId>(script.default_scenario)
  const [frame, move] = useState(0)
  const [playing, play] = useState(false)
  const canvas = useRef<HTMLCanvasElement>(null)
  const scenario = script.scenarios[key]
  const end = scenario.bars.length - 1
  const bar = scenario.bars[frame]
  const note = scenario.annotations.find((item) => item.bar_index === frame)
  useEffect(() => {
    if (!playing) return
    const timer = window.setTimeout(() => {
      if (frame < end) move(frame + 1)
      if (frame >= end - 1) play(false)
    }, scenario.step_interval_ms)
    return () => window.clearTimeout(timer)
  }, [playing, frame, end, scenario.step_interval_ms])

  useLayoutEffect(() => {
    const node = canvas.current
    if (!node) return
    const render = () => paint(node, scenario, frame)
    const listener = new ResizeObserver(render)
    listener.observe(node)
    render()
    return () => listener.disconnect()
  }, [scenario, frame])

  function seek(index: number) {
    play(false)
    move(Math.max(0, Math.min(end, index)))
  }

  return <section className="micro-animation" aria-label={t('knowledge.animation')}>
    <div className="knowledge-actions">
      {(['bullish_success', 'false_breakout_trap'] as const).map((id) => <button type="button" className="workspace-tool" key={id}
        aria-pressed={key === id} onClick={() => { select(id); seek(0) }}>{t(`knowledge.${id}`)}</button>)}
    </div>
    <p className="knowledge-muted">{scenario.title} · {t('knowledge.synthetic')}</p>
    <div className="micro-animation-board">
      <canvas ref={canvas} role="img" aria-label={t('knowledge.animation')} />
      {note && <aside className="micro-animation-note" data-warning={note.type === 'warning'} role="status">{note.text}</aside>}
    </div>
    <div className="knowledge-actions">
      <button type="button" className="workspace-tool" aria-label={t('knowledge.previous')} disabled={frame === 0} onClick={() => seek(frame - 1)}><ChevronLeft size={16} /></button>
      <button type="button" className="workspace-tool" aria-label={t(playing ? 'knowledge.pause' : 'knowledge.play')} onClick={() => {
        if (frame === end) move(0)
        play(!playing)
      }}>{playing ? <Pause size={16} /> : <Play size={16} />}</button>
      <button type="button" className="workspace-tool" aria-label={t('knowledge.next')} disabled={frame === end} onClick={() => seek(frame + 1)}><ChevronRight size={16} /></button>
      <button type="button" className="workspace-tool" aria-label={t('knowledge.reset')} onClick={() => seek(0)}><RotateCcw size={15} /></button>
      <input type="range" min={0} max={end} value={frame} aria-label={t('knowledge.progress')} onChange={(event) => seek(Number(event.target.value))} />
      <output>{frame + 1}/{end + 1}</output>
    </div>
    <div className="micro-animation-readings">
      {Object.entries({ ...(bar.studies ?? {}), ...(bar.rsi == null ? {} : { RSI: bar.rsi }) }).map(([id, value], i) =>
        <span key={id} style={{ color: studies[i % studies.length] }}>{id}: {value == null ? '—' : value.toLocaleString(undefined, { maximumFractionDigits: 4 })}</span>)}
      {scenario.key_levels.filter((level) => (level.bar_index ?? scenario.annotations[0]?.bar_index ?? end - 1) <= frame).map((level) =>
        <span key={`${level.type}:${level.price}`} data-level={level.type}>{level.label}: {level.price.toLocaleString(undefined, { maximumFractionDigits: 6 })}</span>)}
    </div>
  </section>
}
