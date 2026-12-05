import { useEffect, useRef, type RefObject } from 'react'
import { currentAccessToken, getApiBaseUrl, refreshSession } from '../../services/api'
import { linkMarketWorker } from '../../services/clientGateway'
import { platformBridge } from '../../services/platformAccount'
import { nativeStudy } from './kernel'
import { connectNativeKernel } from './nativeKernel'
import type { LiveBasis, LiveRequest, Study, StudyPacket, VenueStatus, WorkerReply } from './protocol'
import { CAPACITY, createBuffer, SharedReader } from './ring'
import { cancelFrame, queueFrame } from './frameQueue'

export type ChartFrame = { reset: boolean; rows: Float64Array; stride: number; studies: Study[]; epoch: string; seq: number; basis: LiveBasis }
export type LiveStatus = { status: VenueStatus; source?: string; memory?: 'shared' | 'transfer' }

export function useLiveWorker(
  request: LiveRequest | undefined,
  element: RefObject<HTMLElement | null>,
  onFrame: (frame: ChartFrame) => void,
  onStudy: (packet: StudyPacket) => void,
  onStatus?: (status: LiveStatus) => void,
  chartBinding?: unknown,
) {
  const callbacks = useRef({ onFrame, onStudy, onStatus })
  callbacks.current = { onFrame, onStudy, onStatus }
  useEffect(() => {
    if (!request) return
    const native = request.studies.filter(nativeStudy)
    const stride = 6 + native.length * 3
    const shared = globalThis.crossOriginIsolated && typeof SharedArrayBuffer !== 'undefined'
      ? createBuffer(stride) : undefined
    const reader = shared ? new SharedReader(shared, stride) : undefined
    let epoch = '', renderedSeq = -1
    let basis: LiveBasis | undefined
    let generation: number | undefined
    let dirty = false, onscreen = true, reset = false, closed = false, renewing = false
    const transferred = new Map<number, Float64Array>()
    const studyPackets = new Map<string, { full?: StudyPacket; tails: StudyPacket[] }>()
    const worker = new Worker(new URL('./market.worker.ts', import.meta.url), { type: 'module' })

    function schedule() {
      if (!closed && dirty && onscreen && !document.hidden) queueFrame(render)
    }
    function visibility() {
      if (!onscreen || document.hidden) {
        cancelFrame(render)
      } else {
        if (!closed && dirty) queueFrame(render, true)
      }
    }
    function render() {
      if (document.hidden || !onscreen) return
      dirty = false
      const delta = basis ? reader?.pull(generation) : null
      if (delta && 'retry' in delta) {
        dirty = true
        schedule()
        return
      }
      if (delta && 'rows' in delta && basis) {
        callbacks.current.onFrame({ reset: delta.reset, rows: delta.rows, stride, studies: native, epoch, seq: delta.seq, basis })
        renderedSeq = delta.seq
      } else if (transferred.size && basis) {
        const rows = new Float64Array(transferred.size * stride)
        let offset = 0
        for (const point of transferred.values()) {
          rows.set(point, offset)
          offset += stride
        }
        callbacks.current.onFrame({ reset, rows, stride, studies: native, epoch, seq: renderedSeq, basis })
        transferred.clear()
        reset = false
      }
      for (const [id, entry] of studyPackets) {
        if (entry.full && entry.full.epoch === epoch && entry.full.seq <= renderedSeq) {
          callbacks.current.onStudy(entry.full)
          entry.full = undefined
        }
        if (!entry.full) {
          const eligible = entry.tails.filter((packet) => packet.epoch === epoch && packet.seq <= renderedSeq)
          for (const packet of eligible) callbacks.current.onStudy(packet)
          entry.tails = entry.tails.slice(eligible.length)
        }
        if (!entry.full && !entry.tails.length) studyPackets.delete(id)
      }
      schedule()
    }
    const observer = element.current && typeof IntersectionObserver !== 'undefined' ? new IntersectionObserver(([entry]) => {
      onscreen = entry.isIntersecting
      visibility()
    }) : null
    if (observer && element.current) observer.observe(element.current)
    document.addEventListener('visibilitychange', visibility)
    worker.onmessage = ({ data }: MessageEvent<WorkerReply>) => {
      if (data.type === 'status') {
        callbacks.current.onStatus?.(data)
        return
      }
      if (data.type === 'study-session-expired') {
        if (renewing) return
        renewing = true
        void refreshSession().then((ready) => {
          if (ready && !closed) worker.postMessage({ type: 'study-session-ready', access: currentAccessToken() })
        }).catch(() => {}).finally(() => { renewing = false })
        return
      }
      if (data.type === 'fence') {
        epoch = data.epoch
        basis = data.basis
        generation = data.generation
        renderedSeq = -1
        studyPackets.clear()
        dirty = true
        schedule()
        return
      }
      if (data.type === 'rows') {
        if (data.epoch !== epoch) return
        if (data.reset) { reset = true; transferred.clear() }
        for (let row = 0; row < data.rows.length / stride; row++) {
          transferred.set(data.cursor + row, data.rows.subarray(row * stride, (row + 1) * stride))
        }
        if (transferred.size > CAPACITY) {
          transferred.delete(transferred.keys().next().value!)
          reset = true
        }
        renderedSeq = data.seq
      } else if (data.type === 'study') {
        const packet = data.packet
        if (packet.epoch !== epoch) return
        const entry = studyPackets.get(packet.instance_id) ?? { tails: [] }
        if (packet.type === 'full') {
          entry.full = packet
          entry.tails = []
        } else {
          // Keep the final observation for each last timestamp, while retaining intervening closed bars.
          const previous = entry.tails.at(-1)
          if (previous?.type === 'tail' && previous.payload.timestamps.at(-1) === packet.payload.timestamps.at(-1)) entry.tails.pop()
          entry.tails.push(packet)
          if (entry.tails.length > CAPACITY) entry.tails.shift()
        }
        studyPackets.set(packet.instance_id, entry)
      }
      dirty = true
      schedule()
    }
    worker.onerror = () => callbacks.current.onStatus?.({ status: 'snapshot' })
    const connection = linkMarketWorker()
    const platform = platformBridge()
    const calculation = platform?.indicators && native.length ? connectNativeKernel(platform.indicators) : undefined
    worker.postMessage({
      request, buffer: shared, base: getApiBaseUrl(), wasm: `${import.meta.env.BASE_URL}realtime_core.wasm`,
      replayViaSocket: platform?.platform === 'DESKTOP',
      access: currentAccessToken(), port: connection.port, indicatorPort: calculation?.port,
    }, calculation ? [connection.port, calculation.port] : [connection.port])
    return () => {
      closed = true
      connection.close()
      calculation?.close()
      worker.terminate()
      cancelFrame(render)
      observer?.disconnect()
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [request, element, chartBinding])
}
