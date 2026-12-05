import { decode } from '@msgpack/msgpack'
import { configuration, customStudy, Kernel, loadKernel, nativeStudy } from './kernel'
import { nativeReadout } from './nativeKernel'
import { isBar, readFrame, type Bar, type Frame, type LiveRequest, type Snapshot, type Study, type StudyPacket, type WorkerReply } from './protocol'
import { SharedWriter } from './ring'
import { workerSockets } from '../../../../packages/sync-client/src/gateway'

type Start = { request: LiveRequest; base: string; wasm: string; buffer?: SharedArrayBuffer; access?: string | null;
  port?: MessagePort; replayViaSocket?: boolean; indicatorPort?: MessagePort }
const emit = (message: WorkerReply, transfer: Transferable[] = []) => self.postMessage(message, { transfer })
const BACKLOG = 4096

self.onmessage = ({ data }: MessageEvent<Start>) => {
  self.onmessage = null
  void run(data).catch(() => emit({ type: 'status', status: 'snapshot' }))
}

async function run({ request, base, wasm, buffer, access, port, replayViaSocket, indicatorPort }: Start) {
  const connectSocket = port ? workerSockets(port) : (url: URL) => new WebSocket(url)
  function websocket(path: string, params: URLSearchParams) {
    const address = new URL(`${base}${path}?${params}`, self.location.origin)
    address.protocol = address.protocol === 'https:' ? 'wss:' : 'ws:'
    return connectSocket(address)
  }
  const studies = request.studies.filter(nativeStudy)
  let native = indicatorPort
  let engine = native ? undefined : await loadKernel(wasm)
  let nativeQueue = Promise.resolve()
  const stride = 6 + studies.length * 3
  const writer = buffer ? new SharedWriter(buffer, stride) : undefined
  const queries = () => new URLSearchParams({ symbol: request.symbol, market: request.market, timeframe: request.timeframe })
  let kernel: Kernel | undefined
  let cursor = { id: 0, seconds: 0, epoch: '', seq: -1 }
  let length = 0, latest = -1, settled = false, delay = 500
  let source: string | undefined
  let statuses = ''
  function status(stage: 'live' | 'connecting' | 'recovering' | 'snapshot') {
    const tag = `${stage}:${source}`
    if (tag === statuses) return
    statuses = tag
    emit({ type: 'status', status: stage, source, memory: writer ? 'shared' : 'transfer' })
  }
  let customSockets: WebSocket[] = []
  let studyGeneration = 0
  let awaitingSession = false
  let lastRenewal = -Infinity
  self.onmessage = ({ data }: MessageEvent<{ type: string; access?: string | null }>) => {
    if (data.type === 'study-session-ready' && awaitingSession) {
      access = data.access
      awaitingSession = false
      restartStudies()
    }
  }
  function restartStudies() {
    const generation = ++studyGeneration
    for (const socket of customSockets) socket.close()
    customSockets = []
    if (request.owner) for (const study of request.studies.filter(customStudy)) connectStudy(study, generation)
  }
  function connectStudy(study: Study, generation: number) {
    if (generation !== studyGeneration) return
    const args = queries()
    if (request.owner) args.set('owner', request.owner)
    const socket = websocket('/api/v1/market/study-stream', args)
    customSockets.push(socket)
    socket.onopen = () => {
      if (access) socket.send(new TextEncoder().encode(JSON.stringify({ type: 'AUTH', token: access })))
      socket.send(JSON.stringify({
        indicator_id: study.manifest.indicator_id, instance_id: study.id, params: study.params,
      }))
    }
    socket.onmessage = ({ data }) => {
      if (generation !== studyGeneration || typeof data !== 'string') return
      try {
        const packet = JSON.parse(data) as StudyPacket
        if (packet.instance_id === study.id && (packet.type === 'full' || packet.type === 'tail')) emit({ type: 'study', packet })
      } catch { socket.close() }
    }
    socket.onclose = (event) => {
      customSockets = customSockets.filter((item) => item !== socket)
      if (generation !== studyGeneration || event.code === 1008) return
      if (event.code === 4401) {
        if (!awaitingSession && performance.now() - lastRenewal > 30_000) {
          awaitingSession = true
          lastRenewal = performance.now()
          emit({ type: 'study-session-expired' })
        }
      } else {
        self.setTimeout(() => connectStudy(study, generation), 4_000)
      }
    }
  }

  function sample(bar: Bar, closed: boolean, target?: Float64Array, offset = 0, nativeValues?: Float64Array) {
    const stamp = bar[0]
    if (stamp < latest || stamp === latest && settled || stamp > latest && latest !== -1 && !settled) {
      throw new Error('Invalid market bar transition')
    }
    const values = nativeValues ?? kernel!.sample(bar, closed)
    if (stamp !== latest) length++
    latest = stamp
    settled = closed
    if (writer) writer.write(length - 1, bar, values)
    else {
      target!.set(bar, offset)
      target!.set(values, offset + 6)
    }
  }

  function publish(rows?: Float64Array, reset = false) {
    if (writer) {
      if (writer.end(length, cursor.seq)) emit({ type: 'dirty' })
    } else {
      emit({ type: 'rows', epoch: cursor.epoch, seq: cursor.seq, reset, cursor: reset ? 0 : length - 1, rows: rows! }, [rows!.buffer as ArrayBuffer])
    }
  }

  async function reset(snapshot: Snapshot, signal: AbortSignal) {
    const { bars, forming, seq, epoch, symbol_id: id, timeframe_s: seconds } = snapshot
    if (!/^[a-f0-9]{32}$/.test(epoch) || !Number.isSafeInteger(seq) || seq < 0 || !Number.isSafeInteger(id) || id < 1
      || ![300, 900, 1800, 3600, 86400].includes(seconds) || !Array.isArray(bars) || bars.length < 1 || bars.length > 10_000
      || !bars.every((bar, index) => isBar(bar) && (!index || bar[0] > bars[index - 1][0]))
      || forming !== null && forming !== bars.at(-1)?.[0]) throw new Error('Invalid market snapshot')
    let values: Float64Array | undefined
    const width = studies.length * 3
    if (native) {
      try {
        values = await nativeReadout(native, {
          type: 'reset', intraday: !['1D', '1W', '1M'].includes(request.timeframe),
          settings: studies.map((study) => configuration(study)!), bars, forming,
        }, bars.length * width)
      } catch {
        native.close()
        native = undefined
      }
    }
    if (!values && !engine) engine = await loadKernel(wasm)
    if (signal.aborted) return
    kernel?.destroy()
    kernel = values ? undefined : new Kernel(engine!, studies, request.timeframe)
    latest = -1
    settled = false
    length = 0
    cursor = { epoch, seq, id, seconds }
    source = snapshot.source
    const rows = writer ? undefined : new Float64Array(bars.length * stride)
    writer?.begin()
    const generation = writer?.reset()
    try {
      for (let index = 0; index < bars.length; index++) {
        sample(bars[index], bars[index][0] !== forming, rows, index * stride, values?.subarray(index * width, (index + 1) * width))
      }
      emit({ type: 'fence', epoch, generation, basis: {
        source: snapshot.source, adjustment: snapshot.adjustment, volume_unit: snapshot.volume_unit,
      } })
    } finally {
      publish(rows, true)
    }
    restartStudies()
  }

  function canAdvance(frame: Frame) {
    if (frame.id !== cursor.id || frame.seconds !== cursor.seconds
      || request.market === 'CRYPTO' && frame.bar[0] % (cursor.seconds * 1000)) {
      throw new Error('Market frame belongs to a different stream')
    }
    if (frame.seq <= cursor.seq) return false
    if (frame.seq !== cursor.seq + 1) throw new Error('Market replay gap')
    return true
  }

  function advance(frame: Frame, values?: Float64Array) {
    if (!canAdvance(frame)) return
    const data = writer ? undefined : new Float64Array(stride)
    writer?.begin()
    try {
      sample(frame.bar, frame.closed, data, 0, values)
      cursor.seq = frame.seq
    } finally {
      publish(data)
    }
  }

  function open() {
    const args = queries()
    if (cursor.epoch) { args.set('epoch', cursor.epoch); args.set('after', String(cursor.seq)) }
    const socket = websocket('/api/v1/market/stream', args)
    const abort = new AbortController()
    socket.binaryType = 'arraybuffer'
    status(cursor.epoch ? 'recovering' : 'connecting')
    let recovering = false
    const queued: Frame[] = []

    function replace() {
      cursor.epoch = ''
      abort.abort()
      socket.close(4000)
    }
    async function backfill(frame?: Frame) {
      if (replayViaSocket) { abort.abort(); socket.close(4000); return }
      recovering = true
      if (frame) queued.push(frame)
      status('recovering')
      const epoch = cursor.epoch
      const query = new URLSearchParams({ symbol_id: String(cursor.id), epoch, from_seq: String(cursor.seq + 1) })
      try {
        const response = await fetch(`${base}/api/v1/market/gap-fill?${query}`, { signal: abort.signal, cache: 'no-store' })
        if (!response.ok) throw new Error('Market replay expired')
        const missing = decode(await response.arrayBuffer(), {
          maxArrayLength: BACKLOG, maxBinLength: 96, maxMapLength: 0, maxStrLength: 0, maxExtLength: 0,
        })
        if (abort.signal.aborted || epoch !== cursor.epoch) return
        if (!Array.isArray(missing)) throw new Error('Invalid market replay')
        for (const payload of missing) {
          if (!(payload instanceof Uint8Array)) throw new Error('Invalid market replay record')
          advance(readFrame(payload))
        }
        for (const entry of queued) advance(entry)
        status('live')
      } catch {
        if (!abort.signal.aborted && cursor.epoch === epoch) replace()
      } finally {
        queued.length = 0
        recovering = false
      }
    }

    async function receive({ data }: MessageEvent) {
      if (abort.signal.aborted) return
      try {
        if (typeof data === 'string') {
          const message = JSON.parse(data)
          if (message.type === 'snapshot') {
            await reset(message, abort.signal)
            if (abort.signal.aborted) return
            delay = 500
            status('live')
          } else if (message.type === 'waiting') {
            status(cursor.epoch ? 'recovering' : 'connecting')
          } else if (message.type === 'heartbeat' && message.epoch === cursor.epoch) {
            if (message.seq > cursor.seq && !recovering) void backfill()
            else if (message.seq === cursor.seq && !recovering) status('live')
          }
          return
        }
        const frame = readFrame(data)
        if (recovering) {
          if (queued.length >= BACKLOG) replace()
          else queued.push(frame)
          return
        }
        if (!cursor.epoch) { replace(); return }
        if (frame.seq > cursor.seq + 1) { void backfill(frame); return }
        let values: Float64Array | undefined
        if (native && canAdvance(frame)) {
          try {
            values = await nativeReadout(native, { type: 'sample', bar: frame.bar, closed: frame.closed }, studies.length * 3)
          } catch (error) {
            native.close()
            native = undefined
            throw error
          }
          if (abort.signal.aborted) return
        }
        advance(frame, values)
        delay = 500
        status('live')
      } catch {
        if (!abort.signal.aborted) replace()
      }
    }
    let pending = 0
    if (indicatorPort) {
      socket.onmessage = (event) => {
        if (abort.signal.aborted) return
        if (pending >= BACKLOG) { replace(); return }
        pending++
        nativeQueue = nativeQueue.then(() => receive(event)).finally(() => { pending-- })
      }
    } else socket.onmessage = receive
    socket.onclose = () => {
      abort.abort()
      // An in-flight native call may finish after this socket closes. Start from a
      // new snapshot rather than replaying a bar the Rust engine already consumed.
      if (native && pending) cursor.epoch = ''
      status(cursor.epoch ? 'recovering' : 'snapshot')
      self.setTimeout(open, delay)
      delay = Math.min(15_000, delay * 2)
    }
  }
  open()
}
