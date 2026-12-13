/**
 * Promises vs Callbacks module for SENTRA async orchestration.
 * Provides error-first callback execution, callback-to-Promise conversion (`promisify`),
 * and concurrent `Promise.allSettled` aggregation.
 */

/**
 * Legacy error-first callback wrapper around a Promise-returning operation.
 */
export function runWithCallback(asyncOp, callback) {
  Promise.resolve()
    .then(() => asyncOp())
    .then(
      (result) => callback(null, result),
      (err) => callback(err instanceof Error ? err : new Error(String(err)), null)
    )
}

/**
 * Converts an error-first `(arg, (err, res) => void)` callback function into a Promise.
 */
export function promisifyCallback(fn) {
  return (...args) =>
    new Promise((resolve, reject) => {
      fn(...args, (err, result) => {
        if (err) {
          reject(err)
          return
        }
        resolve(result)
      })
    })
}

/**
 * Demonstrates error-first callback sensor simulation vs Promise conversion.
 */
export function readSensorCallback(sensorName, callback) {
  setTimeout(() => {
    if (!sensorName) {
      callback(new Error('Sensor name is required'), null)
      return
    }
    callback(null, { sensor: sensorName, status: 'ok', mode: 'callback' })
  }, 5)
}

export const readSensorPromise = promisifyCallback(readSensorCallback)

/**
 * Runs multiple independent telemetry probes concurrently using Promise.allSettled.
 */
export async function aggregateAsyncProbes(probes) {
  const entries = Object.entries(probes)
  const settled = await Promise.allSettled(entries.map(([, fn]) => fn()))
  return entries.reduce((acc, [key], idx) => {
    const item = settled[idx]
    acc[key] =
      item.status === 'fulfilled'
        ? { ok: true, data: item.value }
        : { ok: false, error: item.reason?.message || 'Failed' }
    return acc
  }, {})
}
