/**
 * JavaScript Event Loop utility & telemetry scheduler for SENTRA.
 * Demonstrates synchronous call stack -> microtask queue (Promise/queueMicrotask)
 * -> macrotask queue (setTimeout) execution ordering and non-blocking task deferral.
 */

export function runEventLoopOrderDiagnostic() {
  return new Promise((resolve) => {
    const trace = []

    trace.push('1:sync-start')

    setTimeout(() => {
      trace.push('4:macrotask-timeout')
      resolve(trace)
    }, 0)

    Promise.resolve().then(() => {
      trace.push('3:microtask-promise')
    })

    queueMicrotask(() => {
      trace.push('3b:microtask-queueMicrotask')
    })

    trace.push('2:sync-end')
  })
}

/**
 * Schedules a non-urgent UI/telemetry callback on a macrotask turn so urgent
 * microtasks and input handlers complete first.
 */
export function deferToMacrotask(fn, delayMs = 0) {
  let cancelled = false
  const id = setTimeout(() => {
    if (!cancelled) fn()
  }, delayMs)
  return () => {
    cancelled = true
    clearTimeout(id)
  }
}

export function scheduleMicrotask(fn) {
  queueMicrotask(fn)
}
