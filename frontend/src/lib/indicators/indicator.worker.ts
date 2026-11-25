import type { IndicatorJob, IndicatorWorkerReply } from '../../types/indicator'
import { computeIndicator } from './compute'

self.onmessage = ({ data }: MessageEvent<IndicatorJob>) => {
  let reply: IndicatorWorkerReply
  try {
    reply = { job: data.job, payload: computeIndicator(data) }
  } catch (error) {
    reply = { job: data.job, error: error instanceof Error ? error.message : String(error) }
  }
  self.postMessage(reply)
}
