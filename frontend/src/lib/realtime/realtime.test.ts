/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { encode } from '@msgpack/msgpack'
import { describe, expect, it } from 'vitest'
import type { IndicatorManifest } from '../../types/indicator'
import { Kernel } from './kernel'
import { readFrame, type Bar, type Study } from './protocol'
import { CAPACITY, createBuffer, SharedReader, SharedWriter } from './ring'

const bar = (index: number, price = 100 + index): Bar => [1_800_000_000_000 + index * 300_000,
  price, price + 2, price - 2, price, 1.25]

describe('realtime worker contracts', () => {
  it('decodes scaled prices and off-grid floats without changing values', () => {
    const message = encode([1, 300, 42, 1_800_000_000, 1 | 2 | 4 | 32, 10000, 10200, 98.125, 101.875, 125000000])
    expect(readFrame(message)).toEqual({
      id: 1, seconds: 300, seq: 42, closed: true, bar: [1_800_000_000_000, 100, 102, 98.125, 101.875, 1.25],
    })
    expect(() => readFrame(encode([1, 2]))).toThrow()
  })

  it('publishes one dirty bit and cannot skip a close when reading after an overlap', () => {
    const buffer = createBuffer(7)
    const writer = new SharedWriter(buffer, 7)
    const reader = new SharedReader(buffer, 7)
    const values = new Float64Array([101])
    writer.begin()
    writer.reset()
    writer.write(0, bar(0), values)
    expect(writer.end(1, 1)).toBe(true)
    writer.begin()
    writer.write(0, bar(0, 102), values)
    writer.write(1, bar(1), values)
    expect(writer.end(2, 3)).toBe(false)
    expect(reader.pull(2)).toEqual({ retry: true })
    const result = reader.pull(1)
    expect(result).toMatchObject({ reset: true, cursor: 0, seq: 3, rows: new Float64Array([...bar(0, 102), 101, ...bar(1), 101]) })
    expect(reader.pull()).toBeNull()
    writer.begin()
    for (let i = 2; i <= CAPACITY + 2; i++) writer.write(i, bar(i), values)
    writer.end(CAPACITY + 3, 2 ** 32 + 9)
    expect(reader.pull()).toMatchObject({ reset: true, cursor: 3, seq: 2 ** 32 + 9 })
  })

  it('runs the compiled WASM with immutable committed states during same-bar edits', async () => {
    const source = readFileSync(resolve('public/realtime_core.wasm'))
    const module = await WebAssembly.compile(new Uint8Array(source).buffer)
    const instance = await WebAssembly.instantiate(module)
    const manifest = { indicator_id: 'talib_ema' } as IndicatorManifest
    const studies: Study[] = [{ id: 'fast', manifest, params: { timeperiod: 3 } }]
    const engine = new Kernel(instance.exports as unknown as ConstructorParameters<typeof Kernel>[0], studies, '5m')
    try {
      expect(engine.sample(bar(0, 100), true)[0]).toBeNaN()
      expect(engine.sample(bar(1, 104), true)[0]).toBeNaN()
      expect(engine.sample(bar(2, 108), false)[0]).toBe(104)
      expect(engine.sample(bar(2, 112), false)[0]).toBeCloseTo(105 + 1 / 3, 12)
      expect(engine.sample(bar(2, 108), true)[0]).toBe(104)
      expect(engine.sample(bar(3, 110), false)[0]).toBe(107)
      expect(() => engine.sample(bar(2, 108), false)).toThrow('stale')
    } finally {
      engine.destroy()
    }
  })
})
