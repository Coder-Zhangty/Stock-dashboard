// Runs in Node/Electron worker_threads, never load a renderer-supplied addon path.
const { parentPort } = require('node:worker_threads')
const native = require('./build/Release/realtime_node.node')

let engine
let values

parentPort.on('message', (message) => {
  const { type, id } = message
  try {
    if (type === 'configure') {
      if (engine) native.destroy(engine)
      engine = undefined
      if (!Array.isArray(message.studies) || message.studies.length > 60) throw new Error('Invalid study configuration')
      engine = native.create(Boolean(message.intraday))
      for (const operator of message.studies) {
        if (native.configure(engine, ...operator) < 0) throw new Error('Invalid native study')
      }
      values = new Float64Array(message.studies.length * 3)
      parentPort.postMessage({ id, configured: true })
    } else if (type === 'bars' && engine) {
      const { rows, closed, output } = message
      if (!(rows instanceof Float64Array) || !(closed instanceof Uint8Array) || !(output instanceof Float64Array)
        || rows.length !== closed.length * 6 || output.length !== closed.length * values.length || closed.length > 10_000) {
        throw new Error('Invalid native bar batch')
      }
      for (let i = 0; i < closed.length; i++) {
        if (native.update(engine, rows.subarray(6 * i, 6 * i + 6), Boolean(closed[i]), values)) {
          throw new Error('Stale or invalid bar')
        }
        output.set(values, i * values.length)
      }
      parentPort.postMessage({ id, updated: closed.length })
    } else {
      throw new Error('Unknown native worker operation')
    }
  } catch (error) {
    if (engine && type === 'configure') {
      native.destroy(engine)
      engine = undefined
    }
    parentPort.postMessage({ id, error: error.message })
  }
})
