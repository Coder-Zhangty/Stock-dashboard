import type { KLineItem } from '../../types'
import type { IndicatorPayload, PlotValue } from '../../types/indicator'
import { plotValue, plotsFor } from './kernel'
import type { Study } from './protocol'

export function liveBar(values: Float64Array, offset: number, timeframe: string, previous?: KLineItem): KLineItem {
  const timestamp = values[offset]
  if (previous?.timestamp === timestamp && previous.open === values[offset + 1] && previous.high === values[offset + 2]
    && previous.low === values[offset + 3] && previous.close === values[offset + 4] && previous.volume === values[offset + 5]) return previous
  const trade_date = previous?.timestamp === timestamp ? previous.trade_date : new Date(timestamp).toISOString()
    .slice(0, timeframe === '1D' ? 10 : 16).replace('T', ' ')
  return { timestamp, open: values[offset + 1], high: values[offset + 2], low: values[offset + 3],
    close: values[offset + 4], volume: values[offset + 5], trade_date, amount: 0 }
}

export function livePayloads(rows: Float64Array, stride: number, studies: Study[]) {
  const timestamps = Array.from({ length: rows.length / stride }, (_, index) => rows[index * stride])
  return studies.map((study, studyIndex): IndicatorPayload => {
    const { manifest, id } = study
    return {
      indicator_id: manifest.indicator_id, instance_id: id, name: manifest.name,
      inputs: manifest.inputs, overlay: manifest.overlay, timestamps: timestamps.slice(),
      plots: plotsFor(study).map((plot) => ({ ...plot, data: timestamps.map((_, index) =>
        plotValue(plot, rows, index * stride + 6 + studyIndex * 3, study)) })),
    }
  })
}

export function patchPlot(payload: IndicatorPayload, stamp: number, values: Record<string, PlotValue>) {
  let index = payload.timestamps.length
  const last = payload.timestamps.at(-1)
  if (last === undefined || last < stamp) {
    payload.timestamps.push(stamp)
  } else if (last === stamp) {
    index--
  } else {
    index = payload.timestamps.indexOf(stamp, -3)
    if (index < 0) return []
  }
  return payload.plots.flatMap((plot) => {
    const value = values[plot.id] ?? null
    if (plot.data[index] === value) return []
    plot.data[index] = value
    return [{ instance: payload.instance_id!, plot, value }]
  })
}
