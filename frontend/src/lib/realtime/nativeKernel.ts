import type { KernelConfig } from '../../../../packages/core-engine/src/contracts'
import type { PlatformBridge } from '../../../../packages/platform-bridge/src'
import type { Bar } from './protocol'

type Calculation =
  | { type: 'reset'; settings: KernelConfig[]; intraday: boolean; bars: Bar[]; forming: number | null }
  | { type: 'sample'; bar: Bar; closed: boolean }
type Readout = { values: ArrayBuffer } | { error: true }

export function connectNativeKernel(indicators: NonNullable<PlatformBridge['indicators']>) {
  const channel = new MessageChannel()
  const id = crypto.randomUUID()
  let closed = false
  let active: Promise<void> = Promise.resolve()
  channel.port1.onmessage = ({ data }: MessageEvent<Calculation>) => {
    if (closed) return
    active = (async () => {
      try {
        const values = data.type === 'reset'
          ? await indicators.reset(id, data.intraday, data.settings, data.bars, data.forming)
          : await indicators.sample(id, data.bar, data.closed)
        if (!(values instanceof ArrayBuffer)) throw new Error('Native indicator readout is not binary')
        if (!closed) channel.port1.postMessage({ values } satisfies Readout, [values])
      } catch {
        if (!closed) channel.port1.postMessage({ error: true } satisfies Readout)
      }
    })()
  }
  return {
    port: channel.port2,
    close() {
      closed = true
      channel.port1.close()
      void active.then(() => indicators.close(id)).catch(() => {})
    },
  }
}

// The worker sends one calculation at a time, including across socket reconnects.
export function nativeReadout(port: MessagePort, input: Calculation, count: number): Promise<Float64Array> {
  return new Promise((resolve, reject) => {
    const timeout = self.setTimeout(() => {
      port.onmessage = null
      reject(new Error('Native indicator calculation timed out'))
    }, 5_000)
    port.onmessage = ({ data }: MessageEvent<Readout>) => {
      self.clearTimeout(timeout)
      port.onmessage = null
      if ('values' in data && data.values.byteLength === count * Float64Array.BYTES_PER_ELEMENT)
        resolve(new Float64Array(data.values))
      else reject(new Error('Native indicator calculation failed'))
    }
    port.postMessage(input)
  })
}
