const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { performance } = require('node:perf_hooks')
const assert = require('node:assert/strict')
const native = require('./build/Release/realtime_node.node')

const cases = [
  ...[5, 20, 50, 120].map((period) => [0, 0, period, 1, 1, 1]),
  ...[5, 25].map((period) => [0, 0, period, 1, 1, 2]),
  ...[7, 14, 28].map((period) => [1, 0, period, 1, 1, 1]),
  ...[10, 50].map((period) => [2, 0, period, 1, 1, 0]),
  ...[14, 21].map((period) => [5, 0, period, 1, 1, 1]),
  [3, 0, 12, 26, 9, 1], [4, 0, 20, 1, 1, 2],
]

async function test() {
  const path = join(__dirname, '../../../frontend/public/realtime_core.wasm')
  const { instance } = await WebAssembly.instantiate(readFileSync(path))
  const wasm = instance.exports
  const wasmHandle = wasm.rt_new(1)
  const host = native.create(true)
  const input = new Float64Array(6)
  const output = new Float64Array(cases.length * 3)
  try {
    for (const [slot, args] of cases.entries()) {
      assert.equal(wasm.rt_add(wasmHandle, ...args), slot)
      assert.equal(native.configure(host, ...args), slot)
    }
    const view = new Float64Array(wasm.memory.buffer, wasm.rt_values(wasmHandle), output.length)
    const times = []
    let maximum = 0
    for (let bar = 0; bar < 500; bar++) {
      const open = 120 + 5 * Math.sin(bar * .17) + bar * .01
      for (let tick = 0; tick < 11; tick++) {
        const close = open + Math.sin(tick * .33 + bar * .14)
        input.set([1_800_000_000_000 + bar * 300_000, open, Math.max(open, close) + 1.15, Math.min(open, close) - 1.3, close, tick + 1])
        const final = tick === 10
        const start = performance.now()
        assert.equal(wasm.rt_apply(wasmHandle, ...input, Number(final)), 0)
        times.push(performance.now() - start)
        assert.equal(native.update(host, input, final, output), 0)
        for (const [index, value] of output.entries()) {
          if (Number.isNaN(value)) assert(Number.isNaN(view[index]))
          else maximum = Math.max(maximum, Math.abs(value - view[index]))
        }
      }
    }
    times.sort((a, b) => a - b)
    const p95 = times[Math.ceil(times.length * .95) - 1]
    assert(maximum < 1e-9 && p95 < 1)
    console.log(`WASM: ${cases.length} instances, 5000 updates + 500 closes; maximum native delta ${maximum}, P95 ${p95.toFixed(4)} ms`)
  } finally {
    native.destroy(host)
    wasm.rt_free(wasmHandle)
  }
}
test().catch((error) => { console.error(error); process.exitCode = 1 })
