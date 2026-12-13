import assert from 'node:assert/strict'
import test from 'node:test'

import {
  aggregateAsyncProbes,
  promisifyCallback,
  readSensorCallback,
  readSensorPromise,
  runWithCallback,
} from '../src/utils/asyncPatterns.js'
import { deferToMacrotask, runEventLoopOrderDiagnostic } from '../src/utils/eventLoopDemo.js'
import { evaluateHoistingRules } from '../src/utils/hoistingDemo.js'
import {
  validateAiQuestion,
  validateAuthForm,
  validateUploadFile,
  validateZoneForm,
} from '../src/utils/validation.js'

test('JavaScript event loop orders sync -> microtasks -> macrotasks', async () => {
  const trace = await runEventLoopOrderDiagnostic()
  assert.deepEqual(trace, [
    '1:sync-start',
    '2:sync-end',
    '3:microtask-promise',
    '3b:microtask-queueMicrotask',
    '4:macrotask-timeout',
  ])

  let fired = false
  const cancel = deferToMacrotask(() => {
    fired = true
  }, 10)
  cancel()
  await new Promise((r) => setTimeout(r, 25))
  assert.equal(fired, false)
})

test('JavaScript hoisting rules verified at runtime', () => {
  const res = evaluateHoistingRules()
  assert.equal(res.functionDeclarationHoisted, true)
  assert.equal(res.varBeforeAssignmentIsUndefined, true)
  assert.equal(res.varAfterAssignmentValue, 'assigned-after')
  assert.equal(res.letConstTdzThrowsReferenceError, true)
  assert.equal(res.functionExpressionTdzThrowsReferenceError, true)
})

test('Promises vs callbacks interoperability and Promise.allSettled aggregation', async () => {
  const cbResult = await new Promise((resolve, reject) => {
    readSensorCallback('DHT22', (err, data) => {
      if (err) reject(err)
      else resolve(data)
    })
  })
  assert.equal(cbResult.sensor, 'DHT22')

  const promResult = await readSensorPromise('VL53L0X')
  assert.equal(promResult.sensor, 'VL53L0X')

  const wrappedCb = await new Promise((resolve, reject) => {
    runWithCallback(() => Promise.resolve(42), (err, val) => (err ? reject(err) : resolve(val)))
  })
  assert.equal(wrappedCb, 42)

  const customPromisified = promisifyCallback((x, cb) => cb(null, x * 2))
  assert.equal(await customPromisified(21), 42)

  const probes = await aggregateAsyncProbes({
    okProbe: () => Promise.resolve('healthy'),
    failingProbe: () => Promise.reject(new Error('offline')),
  })
  assert.deepEqual(probes.okProbe, { ok: true, data: 'healthy' })
  assert.deepEqual(probes.failingProbe, { ok: false, error: 'offline' })
})

test('Form validation rules enforce auth, zone, upload, and AI prompt constraints', () => {
  const badAuth = validateAuthForm({
    mode: 'register',
    username: 'ab',
    email: 'invalid',
    password: 'short',
  })
  assert.equal(badAuth.valid, false)
  assert.ok(badAuth.errors.username)
  assert.ok(badAuth.errors.email)
  assert.ok(badAuth.errors.password)

  const goodAuth = validateAuthForm({
    mode: 'register',
    username: 'operator_1',
    email: 'op1@sentra.local',
    password: 'Password123',
  })
  assert.equal(goodAuth.valid, true)

  assert.equal(
    validateZoneForm({ zoneCode: 'D', name: 'Lab', floor: '2', capacity: 15 }).valid,
    true
  )
  assert.equal(
    validateZoneForm({ zoneCode: 'bad code!', name: 'A', floor: '', capacity: 0 }).valid,
    false
  )

  assert.equal(
    validateUploadFile({ type: 'image/png', size: 1024 }).valid,
    true
  )
  assert.equal(
    validateUploadFile({ type: 'application/x-msdownload', size: 100 }).valid,
    false
  )
  assert.equal(
    validateUploadFile({ type: 'image/jpeg', size: 10 * 1024 * 1024 }).valid,
    false
  )

  assert.equal(validateAiQuestion('   ').valid, false)
  assert.equal(validateAiQuestion('Who entered Zone A?').valid, true)
})
