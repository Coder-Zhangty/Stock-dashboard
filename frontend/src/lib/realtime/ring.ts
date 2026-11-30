import type { Bar } from './protocol'

export const CAPACITY = 10_000
const HEADER = 64
const REVISION = 0, GENERATION = 1, LENGTH = 2, DIRTY = 3
const SEQ_LOW = 4, SEQ_HIGH = 5
const MAX_RENDER_CATCHUP = 24

export function createBuffer(stride: number) {
  return new SharedArrayBuffer(HEADER + stride * CAPACITY * Float64Array.BYTES_PER_ELEMENT)
}

export class SharedWriter {
  private header: Int32Array
  private rows: Float64Array

  constructor(buffer: SharedArrayBuffer, private stride: number) {
    this.header = new Int32Array(buffer, 0, HEADER / 4)
    this.rows = new Float64Array(buffer, HEADER)
  }

  begin() { Atomics.add(this.header, REVISION, 1) }

  reset() { return Atomics.add(this.header, GENERATION, 1) + 1 }

  write(index: number, bar: Bar, values: Float64Array) {
    const position = (index % CAPACITY) * this.stride
    this.rows.set(bar, position)
    this.rows.set(values, position + 6)
  }

  end(length: number, seq: number) {
    Atomics.store(this.header, LENGTH, length)
    Atomics.store(this.header, SEQ_LOW, seq >>> 0)
    Atomics.store(this.header, SEQ_HIGH, Math.floor(seq / 2 ** 32))
    Atomics.add(this.header, REVISION, 1)
    return Atomics.or(this.header, DIRTY, 1) === 0
  }
}

export class SharedReader {
  private header: Int32Array
  private rows: Float64Array
  private generation = 0
  private length = 0
  private scratch = new Float64Array(0)

  constructor(buffer: SharedArrayBuffer, private stride: number) {
    this.header = new Int32Array(buffer, 0, HEADER / 4)
    this.rows = new Float64Array(buffer, HEADER)
  }

  pull(expectedGeneration?: number) {
    if (Atomics.exchange(this.header, DIRTY, 0) === 0) return null
    const version = Atomics.load(this.header, REVISION)
    const generation = Atomics.load(this.header, GENERATION)
    if (version & 1 || expectedGeneration !== undefined && generation !== expectedGeneration) {
      Atomics.or(this.header, DIRTY, 1)
      return { retry: true } as const
    }
    const length = Atomics.load(this.header, LENGTH)
    const seq = Atomics.load(this.header, SEQ_HIGH) * 2 ** 32 + (Atomics.load(this.header, SEQ_LOW) >>> 0)
    const reset = generation !== this.generation || length - this.length > MAX_RENDER_CATCHUP
    const from = reset ? Math.max(0, length - CAPACITY) : Math.max(0, this.length - 1)
    const count = Math.max(0, length - from)
    if (this.scratch.length < count * this.stride) this.scratch = new Float64Array(count * this.stride)
    const delta = this.scratch.subarray(0, count * this.stride)
    for (let index = 0; index < count; index++) {
      const start = ((from + index) % CAPACITY) * this.stride
      delta.set(this.rows.subarray(start, start + this.stride), index * this.stride)
    }
    if (version !== Atomics.load(this.header, REVISION)) {
      Atomics.or(this.header, DIRTY, 1)
      return { retry: true } as const
    }
    this.generation = generation
    this.length = length
    return { reset, rows: delta, cursor: from, seq } as const
  }
}
