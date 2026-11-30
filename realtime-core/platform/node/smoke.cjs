const { Worker } = require('node:worker_threads')
const assert = require('node:assert/strict')
const { join } = require('node:path')
const { once } = require('node:events')

async function main() {
  const worker = new Worker(join(__dirname, 'realtime-thread.cjs'))
  async function request(message) {
    const reply = once(worker, 'message')
    worker.postMessage(message)
    const [data] = await reply
    if (data.error) throw new Error(data.error)
    return data
  }
  try {
    assert((await request({ type: 'configure', intraday: true,
      studies: [[0, 0, 3, 1, 1, 1], [2, 0, 3, 1, 1, 0]] })).configured)
    const sizes = [100, 104, 108, 110]
    const rows = new Float64Array(sizes.flatMap((price, i) => [1_800_000_000_000 + i * 300_000,
      price, price + 2, price - 2, price, 1]))
    const output = new Float64Array(new SharedArrayBuffer(sizes.length * 6 * 8))
    assert.equal((await request({ type: 'bars', rows, closed: new Uint8Array([1, 1, 1, 0]), output })).updated, 4)
    assert.equal(output.at(-6), 107)
    assert.equal(output.at(-3), 112)
    assert.equal(output.at(-2), 102)
    console.log('N-API worker with Rust and shared output: OK')
  } finally {
    await worker.terminate()
  }
}
main().catch((error) => { console.error(error); process.exitCode = 1 })
