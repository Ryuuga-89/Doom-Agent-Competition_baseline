import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { setTimeout as wait } from 'node:timers/promises'

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? 'playwright')
const [url, keyPath, mode, timing] = process.argv.slice(2)
const key = (await readFile(keyPath, 'utf8')).trim()
const browser = await chromium.launch({
  ...(process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {}),
})
const neutral = ({ keys, attack, dx, weapon }) => !keys.length && !attack && dx === 0 && weapon === 0

try {
  const page = await browser.newPage()
  // Playwright action logs include fill values on failure. Redact the ephemeral test key.
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.addInitScript(profile => {
    const probe = window.probe = {
      control: null, frames: null, inputs: [], mediaTics: [], mediaSamples: [], echoes: [],
      nextDelay: 0, decodeDelay: 0, controlEvents: [],
    }
    const trace = (kind, fields = {}) => {
      probe.controlEvents.push({ kind, at: performance.now(), tic: probe.mediaTics.at(-1),
        locked: Boolean(document.pointerLockElement), focused: document.hasFocus(),
        hidden: document.hidden, ...fields })
    }
    for (const kind of ['pointerlockchange', 'visibilitychange']) {
      document.addEventListener(kind, () => trace(kind))
    }
    for (const kind of ['focus', 'blur']) window.addEventListener(kind, () => trace(kind))
    for (const kind of ['keydown', 'keyup']) {
      document.addEventListener(kind, event => {
        if (document.pointerLockElement && event.code === 'KeyW') trace(kind, { code: 'KeyW' })
      })
    }
    let requestAt = 0
    let mediaSample
    const sent = new Map()
    if (profile) {
      const decode = window.createImageBitmap
      window.createImageBitmap = async (...args) => {
        const sample = mediaSample
        if (sample) sample.decodeBegin = performance.now()
        if (probe.decodeDelay) await new Promise(resolve => setTimeout(resolve, probe.decodeDelay))
        const bitmap = await decode(...args)
        if (sample) sample.decodeEnd = performance.now()
        return bitmap
      }
      const draw = CanvasRenderingContext2D.prototype.drawImage
      CanvasRenderingContext2D.prototype.drawImage = function (...args) {
        const result = draw.apply(this, args)
        if (mediaSample) mediaSample.drawEnd = performance.now()
        return result
      }
    }
    const NativeSocket = window.WebSocket
    window.WebSocket = class extends NativeSocket {
      constructor(url) {
        super(url)
        if (String(url).endsWith('/control')) {
          probe.control = this
          this.addEventListener('open', () => trace('control-open'))
          this.addEventListener('close', event => trace('control-close', { code: event.code }))
          this.addEventListener('message', ({ data }) => {
            const reply = JSON.parse(data)
            if (reply.generation) trace('control-generation', { generation: reply.generation })
          })
          if (profile) {
            sent.clear()
            this.addEventListener('message', ({ data }) => {
              const reply = JSON.parse(data)
              const before = sent.get(reply.seq)
              if (!before) return
              sent.delete(reply.seq)
              probe.echoes.push({ ...reply, sent: before, received: performance.now() })
            })
          }
        }
        else if (String(url).endsWith('/frames')) {
          probe.frames = this
          this.addEventListener('message', ({ data }) => {
            const tic = Number(new DataView(data).getBigUint64(0))
            probe.mediaTics.push(tic)
            mediaSample = undefined
            if (profile && tic % 7 === 0) {
              mediaSample = { tic, bytes: data.byteLength - 8, requestAt, received: performance.now() }
              probe.mediaSamples.push(mediaSample)
            }
          })
        }
      }

      close(...args) {
        if (this === probe.control) trace('control-local-close')
        super.close(...args)
      }

      send(data) {
        if (this === probe.control) {
          const message = JSON.parse(data)
          const previous = probe.inputs.at(-1)
          if (!previous || previous.generation !== message.generation ||
              previous.active !== message.active || previous.keys.join() !== message.keys.join()) {
            trace('control-state', { generation: message.generation, seq: message.seq,
              active: message.active, keys: message.keys })
          }
          probe.inputs.push(message)
          if (profile) sent.set(message.seq, performance.now())
        }
        if (this === probe.frames && profile) {
          const send = () => {
            if (this.readyState !== WebSocket.OPEN) return
            requestAt = performance.now()
            super.send(data)
          }
          if (probe.nextDelay) setTimeout(send, probe.nextDelay)
          else send()
          return
        }
        super.send(data)
      }
    }
  }, timing === 'profile' || mode === 'audit')
  const waitText = (id, pattern, timeout = 10_000) => page.waitForFunction(
    ([id, pattern]) => document.querySelector(id).textContent.includes(pattern), [id, pattern], { timeout })
  const waitInput = (kind, from) => page.waitForFunction(([kind, from]) =>
    window.probe.inputs.slice(from).some(input => {
      if (kind === 'movement') return input.keys.includes('w') && input.keys.includes('lshift')
      if (kind === 'positive') return input.dx === 21 && input.weapon === 3
      if (kind === 'attack') return input.attack
      if (kind === 'negative') return input.dx < 0 && input.keys.includes('space') && input.keys.includes('e')
      return !input.active && input.keys.length === 0 && !input.attack && input.dx === 0 && input.weapon === 0
    }), [kind, from], { timeout: 5000 })
  const count = () => page.evaluate(() => window.probe.inputs.length)
  await page.goto(url)
  await page.locator('#operator-key').fill('invalid-key')
  await page.locator('#authenticate').click()
  await waitText('#notice', 'オペレーター鍵を確認')
  assert.equal(await page.locator('#operator-key').inputValue(), '')
  await page.locator('#operator-key').fill(key)
  await page.locator('#authenticate').click()
  await page.locator('#agent').selectOption('opponent')
  assert.equal(await page.locator('#operator-key').inputValue(), '')
  assert.equal(await page.evaluate(() => document.cookie), '')

  async function start(seed) {
    await page.locator('#seed').fill(String(seed))
    const [response] = await Promise.all([
      page.waitForResponse(response => response.url().endsWith('/api/matches') && response.status() === 202),
      page.locator('#start').click(),
    ])
    assert.deepEqual(response.request().postDataJSON(), { agent_id: 'opponent', seed })
    const { id } = await response.json()
    const capture = async () => {
      await waitText('#connections', 'Control 接続済み')
      await page.locator('#video').click()
      await page.waitForFunction(() => document.pointerLockElement?.id === 'video')
    }
    await capture()
    await waitText('#status', 'running', 65_000)
    await page.waitForFunction(() => {
      const canvas = document.querySelector('#video')
      return canvas.width === 640 && canvas.height === 480 &&
        canvas.getContext('2d').getImageData(320, 240, 1, 1).data[3] === 255
    })
    assert.match(await page.locator('#status').textContent(), new RegExp(`running.*${id}.*opponent`))
    console.log(JSON.stringify({ running: id }))
    return { id, capture }
  }

  async function result(id, terminal) {
    await waitText('#status', terminal, 300_000)
    const api = await page.evaluate(async id => (await fetch(`/api/matches/${id}`)).json(), id)
    assert.equal(api.status, terminal)
    const text = await page.locator('#result').textContent()
    assert(text.includes(`終了理由 ${api.result.reason}`))
    assert(text.includes(`game_tics ${api.result.game_tics ?? '—'}`))
    assert(text.includes('cleanup 成功'))
    for (const score of api.result.stats) {
      assert(text.includes(`(${score.participant_id})  frag ${score.frags} / death ${score.deaths}`))
    }
    assert(text.includes({ aborted: '中断', draw: '引き分け',
      win: api.result.winner_slot ? '勝利（Human）' : '敗北（AIの勝利）' }[api.result.outcome]))
    return { api, text, metrics: await page.locator('#metrics').textContent() }
  }

  async function stop(id) {
    if (await page.evaluate(() => !!document.pointerLockElement)) {
      await page.evaluate(() => document.exitPointerLock())
      await page.waitForFunction(() => !document.pointerLockElement)
    }
    await page.locator('#stop').click()
    const stopped = await result(id, 'aborted')
    assert.equal(stopped.api.stop_reason, 'operator_stop')
    assert(stopped.text.includes('operator_stop'))
    return stopped
  }

  const first = await start(42)
  let from = await count()
  await page.keyboard.down('w')
  await page.keyboard.down('Shift')
  await waitInput('movement', from)
  await page.evaluate(() => document.dispatchEvent(new MouseEvent('mousedown', { button: 0 })))
  await waitInput('attack', from)
  await page.evaluate(() => {
    document.dispatchEvent(new KeyboardEvent('keydown', { code: 'Digit3' }))
    document.dispatchEvent(new KeyboardEvent('keyup', { code: 'Digit3' }))
    document.dispatchEvent(new MouseEvent('mousemove', { movementX: 21 }))
  })
  await waitInput('positive', from)
  await page.evaluate(() => document.dispatchEvent(new MouseEvent('mouseup', { button: 0 })))
  await page.keyboard.down('Space')
  await page.keyboard.down('e')
  await page.evaluate(() => document.dispatchEvent(new MouseEvent('mousemove', { movementX: -15 })))
  await waitInput('negative', from)
  await page.keyboard.up('Space')
  await page.keyboard.up('e')
  await page.keyboard.up('Shift')

  from = await count()
  await page.evaluate(() => document.exitPointerLock())
  await waitInput('neutral', from)
  await page.keyboard.up('w')
  await first.capture()

  // Close the real Control socket while a key is held, then inspect the browser's replacement.
  await page.keyboard.down('d')
  await page.waitForFunction(() => window.probe.inputs.at(-1)?.keys.includes('d'))
  const old = await page.evaluate(() => {
    window.probe.control.close()
    return window.probe.inputs.at(-1).generation
  })
  await page.waitForFunction(old => window.probe.inputs.some(input => input.generation > old), old)
  const fresh = await page.evaluate(old => window.probe.inputs.find(input => input.generation > old), old)
  assert.equal(fresh.generation, old + 1)
  assert.equal(fresh.seq, 1)
  assert(neutral(fresh))
  await page.keyboard.up('d')
  if (!await page.evaluate(() => !!document.pointerLockElement)) await first.capture()
  await page.keyboard.down('a')
  await page.waitForFunction(() => window.probe.inputs.at(-1)?.keys.includes('a'))
  await page.keyboard.up('a')
  await page.keyboard.down('w')
  let stress
  if (mode === 'audit') {
    const losses = []
    for (const kind of ['blur', 'hidden']) {
      await page.waitForFunction(() => window.probe.inputs.at(-1)?.keys.includes('w'))
      from = await page.evaluate(kind => {
        const before = window.probe.inputs.length
        if (kind === 'blur') window.dispatchEvent(new Event('blur'))
        else {
          Object.defineProperty(document, 'hidden', { configurable: true, value: true })
          document.dispatchEvent(new Event('visibilitychange'))
        }
        return before
      }, kind)
      await waitInput('neutral', from)
      await page.keyboard.up('w')
      await page.evaluate(() => {
        if (Object.hasOwn(document, 'hidden')) delete document.hidden
        document.dispatchEvent(new Event('visibilitychange'))
      })
      await page.waitForFunction(from => window.probe.inputs.slice(from).some(input => input.active), from)
      assert((await page.evaluate(from => window.probe.inputs.slice(from), from)).every(neutral))
      losses.push(kind)
      await page.keyboard.down('w')
    }

    const mediaLossGeneration = await page.evaluate(() => {
      window.probe.previousMedia = window.probe.frames
      window.probe.frames.close()
      return window.probe.inputs.at(-1).generation
    })
    await page.waitForFunction(() => window.probe.frames !== window.probe.previousMedia &&
      window.probe.frames.readyState === WebSocket.OPEN)
    assert.equal(await page.evaluate(() => window.probe.inputs.at(-1).generation), mediaLossGeneration)
    const phases = {}
    for (const [key, delay] of [['nextDelay', 150], ['decodeDelay', 200]]) {
      const before = await page.evaluate(([key, delay]) => {
        const { probe } = window
        probe[key] = delay
        return { echo: probe.echoes.length, media: probe.mediaTics.length, socket: probe.inputs.at(-1).generation }
      }, [key, delay])
      await page.waitForFunction(before => window.probe.echoes.length >= before + 120, before.echo, { timeout: 5000 })
      const phase = await page.evaluate(([key, before]) => {
        const { probe } = window
        probe[key] = 0
        return { echoed: probe.echoes.slice(before.echo, before.echo + 120),
          frames: probe.mediaTics.length - before.media, generation: probe.inputs.at(-1).generation,
          keys: probe.inputs.at(-1).keys }
      }, [key, before])
      assert.equal(phase.generation, before.socket)
      assert(phase.keys.includes('w'))
      assert(phase.frames > 2 && phase.frames < 30, phase.frames)
      assert(phase.echoed.every(echo => echo.forwarded))
      const sorted = phase.echoed.map(echo => echo.received - echo.sent).sort((a, b) => a - b)
      const maxSendGap = Math.max(...phase.echoed.slice(1).map((echo, i) => echo.sent - phase.echoed[i].sent))
      assert(sorted[113] <= 85.30 && sorted.at(-1) < 200 && maxSendGap < 200)
      phases[key] = { frames: phase.frames, echoes: sorted.length, p95_ms: sorted[113],
        max_ms: sorted.at(-1), max_send_gap_ms: maxSendGap }
    }
    stress = { losses, mediaReconnected: true, phases }
  }
  const outcome = mode === 'full' ? await result(first.id, 'completed') : await stop(first.id)
  await page.keyboard.up('w')
  const { mediaTics, inputs, mediaSamples, echoes, controlEvents } = await page.evaluate(() => {
    const { mediaTics, inputs, mediaSamples, echoes, controlEvents } = window.probe
    return { mediaTics, inputs, mediaSamples, echoes, controlEvents }
  })
  // Save the browser evidence and let the host verify cleanup even if a final assertion fails.
  console.log(JSON.stringify({ verified: outcome, browser: browser.version(), receivedFrames: mediaTics.length,
    inputCount: inputs.length, controlReconnect: { previousGeneration: old, nextGeneration: fresh.generation, seq: fresh.seq },
    controlEvents, mediaSamples, echoes, stress }))
  assert(mediaTics.length > 1 && mediaTics.every((tic, index) => !index || tic > mediaTics[index - 1]))
  assert.equal(inputs.filter(input => input.weapon === 3).length, 1)
  assert.equal(inputs.filter(input => input.dx === 21).length, 1)
  assert.equal(inputs.filter(input => input.dx === -15).length, 1)
  const telemetry = outcome.api.result.resources.human
  assert(telemetry.nonzero_actions > 0)
  if (mode === 'audit') {
    assert.equal(telemetry.frames_dropped, 0)
    assert.equal(outcome.api.media.agent_tic_gaps, 0)
    assert(telemetry.actions - outcome.api.media.raw_frames <= 1)
    assert(outcome.api.media.replaced_frames > 0)
  }
  if (mode === 'full') {
    assert.equal(outcome.api.result.game_tics, 8400)
    assert.equal(outcome.api.result.reason, 'time_limit')
    assert.deepEqual(outcome.api.result.invalid_actions, [0, 0])
    assert(outcome.api.result.pacing.game_tics_per_second >= 34)
    assert(outcome.api.result.pacing.game_tics_per_second <= 35.1)
    assert(telemetry.nonzero_actions > 8000)
  }

  const rematch = await start(43)
  assert.notEqual(rematch.id, first.id)
  if (mode === 'audit') {
    await page.keyboard.down('w')
    await page.waitForFunction(() => window.probe.inputs.at(-1)?.keys.includes('w'))
    const cdp = await page.context().newCDPSession(page)
    await cdp.send('Debugger.enable')
    const paused = new Promise(resolve => cdp.once('Debugger.paused', resolve))
    await cdp.send('Debugger.pause')
    await Promise.race([paused, wait(3000, undefined, { ref: false }).then(() => {
      throw new Error('Chromium did not pause the page script')
    })])
    const frozen = performance.now()
    try {
      const request = { headers: { Origin: new URL(url).origin }, timeout: 1000 }
      const path = `${url}api/matches/${rematch.id}`
      assert.equal((await (await page.request.get(path, request)).json()).status, 'running')
      for (;;) {
        const summary = await (await page.request.get(path, request)).json()
        if (summary.status === 'aborted') break
        assert(performance.now() - frozen < 10_000, summary.status)
        await wait(100)
      }
    } finally {
      await cdp.send('Debugger.resume')
    }
    const elapsed = performance.now() - frozen
    const stopped = await result(rematch.id, 'aborted')
    const human = stopped.api.result.resources.human
    assert.equal(human.reason, 'gateway_input_timeout')
    assert(human.nonzero_actions > 0 && human.nonzero_actions <= 12, human)
    assert(human.actions - human.nonzero_actions >= 140, human)
    console.log(JSON.stringify({ verified: stopped, browserFrozenToTerminalMs: elapsed }))
  } else {
    console.log(JSON.stringify({ verified: await stop(rematch.id) }))
  }
  assert.deepEqual(errors, [])
} catch (error) {
  throw new Error(String(error.stack).replaceAll(key, '[redacted]'))
} finally {
  await browser.close()
}
