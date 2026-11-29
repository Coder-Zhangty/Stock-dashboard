import type { IndicatorBar, IndicatorWorkerBatch, IndicatorWorkerReply } from '../../types/indicator'
import { IndicatorStream } from './stream'

let tape: { series: string; bars: IndicatorBar[] } | undefined
let latest: { key: string; engine: IndicatorStream } | undefined

self.onmessage = ({ data }: MessageEvent<IndicatorWorkerBatch>) => {
  const replies: IndicatorWorkerReply[] = []
  const studies = data.studies.filter((study) => {
    const { indicator_id: id } = study.manifest
    if ((id === 'macd' || id === 'ma_cross') && Number(study.params.fast) >= Number(study.params.slow)) {
      replies.push({ job: study.job, error: 'Fast period must be less than slow period' })
      return false
    }
    return true
  })
  try {
    if (tape?.series !== data.series) tape = { series: data.series, bars: [] }
    const { bars } = tape
    const previousLength = bars.length
    const previousTail = bars.at(-1)?.timestamp
    if (data.from < 0 || data.from > previousLength) throw new Error('Indicator update is missing its base history')
    bars.length = data.from
    for (const bar of data.bars) bars.push(bar)
    const key = JSON.stringify([data.series, studies.map(({ manifest, params }) => [manifest.indicator_id, params])])
    const reusable = latest?.key === key && previousLength > 0 && data.from >= previousLength - 1
      && bars[previousLength - 1]?.timestamp === previousTail
    const engine = reusable ? latest!.engine : new IndicatorStream(studies, data.intraday)
    const start = reusable ? data.from : 0
    for (let index = start; index < bars.length; index++) engine.push(bars[index])
    latest = { key, engine }
    studies.forEach((study, index) => replies.push({ job: study.job, payload: engine.payload(index) }))
  } catch (error) {
    latest = undefined
    for (const study of studies) replies.push({ job: study.job, error: error instanceof Error ? error.message : String(error) })
  }
  self.postMessage(replies)
}
