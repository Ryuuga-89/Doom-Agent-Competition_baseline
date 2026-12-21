import assert from 'node:assert/strict'
import test from 'node:test'
import { createReconnect, RECONNECT_TIMEOUT_MS, RETRY_DELAY_MS } from '../src/reconnect.ts'

function setup(t, status) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const events = []
  const reconnect = createReconnect(status, () => events.push('connect'), reason => events.push(reason))
  const advance = async ms => {
    t.mock.timers.tick(ms)
    await Promise.resolve()
  }
  const paired = (current = () => true) => reconnect.connected(current, () => events.push('ready'))
  return { reconnect, events, advance, paired }
}

for (const [status, reason] of [[401, 'expired'], [403, 'expired'], [404, 'ended'], [410, 'ended']]) {
  test(`status ${status} stops retries and clears the deadline`, async t => {
    let checks = 0
    const { reconnect, events, advance } = setup(t, async () => { checks++; return { code: status } })
    reconnect.schedule()
    reconnect.schedule()
    await advance(RETRY_DELAY_MS)
    await advance(RECONNECT_TIMEOUT_MS)
    assert.equal(checks, 1)
    assert.deepEqual(events, [reason])
  })
}

test('a transient network or upstream failure can recover before the deadline', async t => {
  let checks = 0
  const { reconnect, events, advance } = setup(t, async () => {
    if (++checks === 1) throw new TypeError('network unavailable')
    return { code: checks === 2 ? 502 : 200 }
  })
  for (let attempt = 0; attempt < 3; attempt++) {
    reconnect.schedule()
    await advance(RETRY_DELAY_MS)
  }
  reconnect.clear() // Both sockets became usable.
  await advance(RECONNECT_TIMEOUT_MS)
  assert.equal(checks, 3)
  assert.deepEqual(events, ['connect', 'connect', 'connect'])
})

test('repeated failures share one deadline and abort a pending status probe', async t => {
  let checks = 0
  let pending
  let respond
  const { reconnect, events, advance } = setup(t, signal => {
    if (++checks === 1) return Promise.resolve({ code: 503 })
    pending = signal
    return new Promise(resolve => { respond = resolve })
  })
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  await advance(RECONNECT_TIMEOUT_MS - 2 * RETRY_DELAY_MS - 1)
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  reconnect.schedule()
  assert.deepEqual(events, ['connect'])
  await advance(1)
  assert.equal(pending.aborted, true)
  respond({ code: 200 })
  await advance(RECONNECT_TIMEOUT_MS)
  assert.equal(checks, 2)
  assert.deepEqual(events, ['connect', 'unreachable'])
})

test('clearing recovery cancels a queued retry and its deadline', async t => {
  let checks = 0
  const { reconnect, events, advance } = setup(t, async () => { checks++; return { code: 200 } })
  reconnect.schedule()
  reconnect.clear()
  await advance(RECONNECT_TIMEOUT_MS)
  assert.equal(checks, 0)
  assert.deepEqual(events, [])
})

const preparing = { code: 200, phase: 'web_listening' }
const running = { code: 200, phase: 'running' }

test('initial participation prepares before drawing when the service is still awaiting READY', async t => {
  let checks = 0
  const { reconnect, events, advance, paired } = setup(t, async () => { checks++; return preparing })
  reconnect.start()
  paired()
  await advance(0)
  await advance(RECONNECT_TIMEOUT_MS)
  assert.equal(checks, 1)
  assert.deepEqual(events, ['ready'])
})

for (const [description, response] of [
  ['HTTP 502', { code: 502 }],
  ['HTTP 429', { code: 429 }],
  ['a missing phase', { code: 200 }],
  ['a network error', new TypeError('network unavailable')],
]) {
  test(`${description} is retried on the same preparation pair`, async t => {
    let checks = 0
    const { reconnect, events, advance, paired } = setup(t, async () => {
      if (++checks > 1) return preparing
      if (response instanceof Error) throw response
      return response
    })
    reconnect.start()
    paired()
    paired()
    await advance(0)
    assert.equal(checks, 1)
    assert.equal(reconnect.awaitingFrame, true)
    assert.deepEqual(events, [])
    paired()
    await advance(RETRY_DELAY_MS - 1)
    assert.equal(checks, 1)
    await advance(1)
    assert.equal(checks, 2)
    assert.equal(reconnect.awaitingFrame, false)
    await advance(RECONNECT_TIMEOUT_MS)
    assert.deepEqual(events, ['ready'])
  })
}

test('failed preparation probes keep the pair until the original deadline', async t => {
  let checks = 0
  const { reconnect, events, advance, paired } = setup(t, async () => ({ code: ++checks % 2 ? 502 : 200 }))
  reconnect.start()
  paired()
  await advance(0)
  for (let elapsed = RETRY_DELAY_MS; elapsed < RECONNECT_TIMEOUT_MS; elapsed += RETRY_DELAY_MS) {
    await advance(RETRY_DELAY_MS)
    assert.equal(reconnect.awaitingFrame, true)
    assert.deepEqual(events, [])
  }
  await advance(RETRY_DELAY_MS)
  assert.equal(checks, RECONNECT_TIMEOUT_MS / RETRY_DELAY_MS)
  assert.deepEqual(events, ['unreachable'])
  await advance(RECONNECT_TIMEOUT_MS)
  assert.equal(checks, RECONNECT_TIMEOUT_MS / RETRY_DELAY_MS)
})

for (const [response, event] of [[running, 'unreachable'], [{ code: 401 }, 'expired']]) {
  test(`preparation rechecks stop on ${response.phase ?? response.code}`, async t => {
    let checks = 0
    const { reconnect, events, advance, paired } = setup(t, async () =>
      ++checks === 1 ? { code: 200 } : response)
    reconnect.start()
    paired()
    await advance(0)
    await advance(RETRY_DELAY_MS)
    assert.equal(reconnect.awaitingFrame, true)
    await advance(RECONNECT_TIMEOUT_MS)
    assert.equal(checks, 2)
    assert.deepEqual(events, [event])
  })
}

for (const resolution of ['frame', 'page closed', 'pair changed']) {
  test(`${resolution} cancels a scheduled preparation recheck`, async t => {
    let checks = 0
    const { reconnect, events, advance, paired } = setup(t, async () => {
      checks++
      return { code: 200 }
    })
    reconnect.start()
    paired()
    await advance(0)
    if (resolution === 'frame') {
      assert.equal(reconnect.frameDrawn(), true)
      paired()
    } else if (resolution === 'pair changed') reconnect.schedule()
    else reconnect.clear()
    await advance(RETRY_DELAY_MS)
    assert.equal(checks, resolution === 'pair changed' ? 2 : 1)
    assert.deepEqual(events, resolution === 'frame' ? ['ready'] : resolution === 'pair changed' ? ['connect'] : [])
  })
}

test('a drawn frame aborts an in-flight phase check before the other socket is ready', async t => {
  const response = Promise.withResolvers()
  let pending
  const { reconnect, events, advance, paired } = setup(t, signal => {
    pending = signal
    return response.promise
  })
  reconnect.start()
  paired()
  assert.equal(reconnect.frameDrawn(), true)
  assert.equal(pending.aborted, true)
  response.resolve(preparing)
  await advance(0)
  assert.deepEqual(events, [])
  paired()
  await advance(RECONNECT_TIMEOUT_MS)
  assert.deepEqual(events, ['ready'])
})

test('a fresh page attaching after START requires a frame even on its first pair', async t => {
  const { reconnect, events, advance, paired } = setup(t, async () => running)
  reconnect.start()
  paired()
  await advance(0)
  assert.equal(reconnect.awaitingFrame, true)
  await advance(RECONNECT_TIMEOUT_MS)
  assert.deepEqual(events, ['unreachable'])
})

test('a current post-handshake preparation status can release recovery before the first frame', async t => {
  const response = Promise.withResolvers()
  let checks = 0
  const { reconnect, events, advance, paired } = setup(t, () =>
    ++checks === 1 ? Promise.resolve(preparing) : response.promise)
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  paired()
  assert.equal(reconnect.awaitingFrame, true)
  assert.deepEqual(events, ['connect'])
  response.resolve(preparing)
  await advance(0)
  assert.equal(reconnect.awaitingFrame, false)
  await advance(RECONNECT_TIMEOUT_MS)
  assert.deepEqual(events, ['connect', 'ready'])
})

for (const [description, response] of [
  ['running after a preparation snapshot', running],
  ['READY already sent for the old pair', { code: 200, phase: 'ready' }],
  ['RESET pending after START', { code: 200, phase: 'starting' }],
  ['a missing phase', { code: 200 }],
]) {
  test(`${description} requires a frame even if no frame has ever drawn`, async t => {
    let checks = 0
    const { reconnect, events, advance, paired } = setup(t, async () => ++checks === 1 ? preparing : response)
    reconnect.schedule()
    await advance(RETRY_DELAY_MS)
    paired()
    await advance(RECONNECT_TIMEOUT_MS - RETRY_DELAY_MS - 1)
    assert.equal(reconnect.awaitingFrame, true)
    assert.deepEqual(events, ['connect'])
    await advance(1)
    assert.deepEqual(events, ['connect', 'unreachable'])
  })
}

test('an unanswered phase check cannot outlive the original deadline', async t => {
  const response = Promise.withResolvers()
  let checks = 0
  let pending
  const { reconnect, events, advance, paired } = setup(t, signal => {
    if (++checks === 1) return Promise.resolve(preparing)
    pending = signal
    return response.promise
  })
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  paired()
  await advance(RECONNECT_TIMEOUT_MS - RETRY_DELAY_MS)
  assert.equal(pending.aborted, true)
  response.resolve(preparing)
  await advance(0)
  assert.deepEqual(events, ['connect', 'unreachable'])
})

test('a late preparation response is ignored and a fresh probe can succeed after timeout', async t => {
  t.mock.method(AbortSignal, 'timeout', ms => {
    const controller = new AbortController()
    setTimeout(() => controller.abort(), ms)
    return controller.signal
  })
  const late = Promise.withResolvers()
  let checks = 0
  let pending
  const { reconnect, events, advance, paired } = setup(t, signal => {
    if (++checks === 1) return Promise.resolve(preparing)
    if (checks > 2) return Promise.resolve(preparing)
    pending = signal
    return Promise.race([late.promise, new Promise((_, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true })
    })])
  })
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  paired()
  await advance(750)
  assert.equal(pending.aborted, true)
  late.resolve(preparing)
  await advance(0)
  assert.deepEqual(events, ['connect'])
  await advance(RETRY_DELAY_MS)
  assert.equal(checks, 3)
  await advance(RECONNECT_TIMEOUT_MS)
  assert.deepEqual(events, ['connect', 'ready'])
})

test('a delayed preparation response from a superseded pair cannot clear the deadline', async t => {
  const old = Promise.withResolvers()
  let checks = 0
  let oldSignal
  const { reconnect, events, advance, paired } = setup(t, signal => {
    if (++checks === 2) {
      oldSignal = signal
      return old.promise
    }
    return Promise.resolve(checks === 1 ? preparing : running)
  })
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  paired()
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  assert.equal(oldSignal.aborted, true)
  paired()
  old.resolve(preparing)
  await advance(0)
  assert.equal(checks, 3)
  assert.deepEqual(events, ['connect', 'connect'])
  await advance(RECONNECT_TIMEOUT_MS - 2 * RETRY_DELAY_MS)
  assert.deepEqual(events, ['connect', 'connect', 'unreachable'])
})

test('preparation is accepted only while the verified transports are still current', async t => {
  const { reconnect, events, advance, paired } = setup(t, async () => preparing)
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  let current = true
  paired(() => current)
  current = false
  await advance(RECONNECT_TIMEOUT_MS - RETRY_DELAY_MS)
  assert.deepEqual(events, ['connect', 'unreachable'])
})

test('repeated transport openings without a drawn frame retain the original deadline', async t => {
  const { reconnect, events, advance, paired } = setup(t, async () => running)
  assert.equal(reconnect.frameDrawn(), false)
  for (let attempt = 0; attempt < 3; attempt++) {
    reconnect.schedule()
    await advance(RETRY_DELAY_MS)
    paired()
    assert.equal(reconnect.awaitingFrame, true)
  }
  await advance(RECONNECT_TIMEOUT_MS - 3 * RETRY_DELAY_MS - 1)
  assert.deepEqual(events, ['connect', 'connect', 'connect'])
  await advance(1)
  assert.deepEqual(events, ['connect', 'connect', 'connect', 'unreachable'])
})

test('a drawn frame releases the video requirement for this recovery only', async t => {
  const { reconnect, events, advance, paired } = setup(t, async () => running)
  reconnect.schedule()
  await advance(RETRY_DELAY_MS)
  assert.equal(reconnect.awaitingFrame, true)
  assert.equal(reconnect.frameDrawn(), true)
  assert.equal(reconnect.awaitingFrame, false)
  paired()
  await advance(RECONNECT_TIMEOUT_MS)
  assert.deepEqual(events, ['connect', 'ready'])
  reconnect.schedule()
  assert.equal(reconnect.awaitingFrame, true)
})
