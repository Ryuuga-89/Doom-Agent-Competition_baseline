// Actual Human UI; commands/results cross private stdin/stdout, never URLs/arguments with secrets.
import assert from 'node:assert/strict'
import { createInterface } from 'node:readline'
import { checkFullscreen } from './fullscreen_browser.mjs'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? 'playwright')
const input = createInterface({ input: process.stdin })
const lines = input[Symbol.asyncIterator]()
const read = async () => JSON.parse((await lines.next()).value)
const join = await read()
const browser = await chromium.launch({
  ...(process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {}),
})
const emit = value => process.stdout.write(JSON.stringify(value) + '\n')
try {
  const context = await browser.newContext({ ignoreHTTPSErrors: true })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.addInitScript(({ holdFirst, preparationStatus }) => {
    const probe = window.probe = { sockets: [], opens: 0, closes: 0, generation: 0, acks: 0, frames: 0,
      frameBytes: 0, rtts: [], firstActive: new Map(), holdDecode: holdFirst, preparationChecks: [] }
    if (preparationStatus) {
      const fetch = window.fetch.bind(window)
      window.fetch = async (resource, options) => {
        if (options?.cache !== 'no-store' || !String(resource).endsWith('/api/status') || !probe.generation) {
          return fetch(resource, options)
        }
        const check = { at_ms: performance.now() - probe.firstSocketAt }
        probe.preparationChecks.push(check)
        if (preparationStatus === 'retry' && probe.preparationChecks.length === 1) {
          check.code = 502
          return new Response(null, { status: 502 })
        }
        const response = await fetch(resource, options)
        check.code = response.status
        if (!response.ok) return response
        const { phase } = await response.clone().json()
        if (preparationStatus !== 'missing') {
          check.phase = phase
          return response
        }
        check.upstream_phase = phase
        return Response.json({})
      }
    }
    const decode = window.createImageBitmap.bind(window)
    window.createImageBitmap = async (...args) => {
      const hold = probe.holdDecode
      probe.holdDecode = false
      const bitmap = await decode(...args)
      if (!hold) return bitmap
      return new Promise(resolve => { probe.releaseDecode = () => resolve(bitmap) })
    }
    const Native = WebSocket
    window.WebSocket = class extends Native {
      constructor(url) {
        super(url)
        this.control = String(url).endsWith('/control')
        this.sent = new Map()
        probe.firstSocketAt ??= performance.now()
        window.probe.sockets.push(this)
        this.addEventListener('open', () => {
          probe.opens++
          const fault = probe.fault
          if (!this.control && fault && this !== fault.original) {
            fault.opens++
            if (fault.mode === 'flap') setTimeout(() => this.close(), 80)
          }
        })
        this.addEventListener('close', event => {
          this.closeCode = event.code
          window.probe.closes++
        })
        this.addEventListener('message', event => {
          const { data } = event
          if (this.control) {
            const reply = JSON.parse(data)
            if (reply.generation) window.probe.generation = reply.generation
            if (reply.seq) {
              window.probe.acks++
              if (this.sent.has(reply.seq)) window.probe.rtts.push(performance.now() - this.sent.get(reply.seq))
              this.sent.delete(reply.seq)
            }
          } else {
            window.probe.frames++
            window.probe.frameBytes += data.byteLength ?? data.size
            const fault = probe.fault
            if (fault && this !== fault.original) {
              fault.frames++
              if (fault.mode === 'invalid') {
                // Keep the protocol header and JPEG marker, but remove the actual image.
                Object.defineProperty(event, 'data', { value: data.slice(0, 10) })
              } else event.stopImmediatePropagation()
            }
          }
        })
      }
      send(data) {
        super.send(data)
        if (this.control) {
          const { seq, ...state } = JSON.parse(data)
          if (Number.isInteger(seq)) this.sent.set(seq, performance.now())
          if (state.active) {
            if (!probe.firstActive.has(state.generation)) probe.firstActive.set(state.generation, state)
            if (state.keys.includes('w') && state.attack) probe.heldGeneration = state.generation
          }
        }
      }
    }
  }, { holdFirst: Boolean(join.holdFirst), preparationStatus: join.preparationStatus })
  await page.goto(join.url)
  assert.equal(await page.locator('canvas').count(), 1)
  await page.evaluate(invite => { document.querySelector('#invite').value = invite }, join.invite)
  await page.locator('#join button').click()
  await page.waitForFunction(() => window.probe.generation > 0 && window.probe.opens === 2)
  const sample = async () => await page.evaluate(async () => {
    const probe = window.probe
    const response = await fetch(location.pathname + 'api/status')
    const rtts = probe.rtts.toSorted((a, b) => a - b)
    return { created: probe.sockets.length, opens: probe.opens, closes: probe.closes,
      states: probe.sockets.slice(0, 2).map(ws => ws.readyState),
      generation: probe.generation, acks: probe.acks, frames: probe.frames, frame_bytes: probe.frameBytes,
      control_rtt_ms: { samples: rtts.length, p50: rtts[Math.floor(rtts.length * .5)] ?? null,
        p95: rtts[Math.floor(rtts.length * .95)] ?? null },
      tic: Number(document.querySelector('canvas').dataset.tic ?? -1),
      status: response.ok ? await response.json() : { http_status: response.status } }
  })
  const socketCounts = () => page.evaluate(() => {
    const sockets = window.probe.sockets
    return { control: sockets.filter(ws => ws.control).length, frames: sockets.filter(ws => !ws.control).length }
  })
  const terminal = async () => {
    const terminalStatus = await page.locator('#status').textContent()
    const atTerminal = await socketCounts()
    const checks = await page.evaluate(() => window.probe.preparationChecks.length)
    await page.waitForTimeout(1250)
    const after = await socketCounts()
    assert.deepEqual(after, atTerminal)
    assert.equal(await page.locator('#status').textContent(), terminalStatus)
    assert.equal(await page.evaluate(() => document.pointerLockElement === null &&
      window.probe.sockets.every(ws => ws.readyState === WebSocket.CLOSED)), true)
    assert.equal(await page.evaluate(() => window.probe.preparationChecks.length), checks)
    return { terminal_status: terminalStatus, attempts_at_terminal: atTerminal, attempts_after: after,
      quiet_ms: 1250, pointer_unlocked: true, preparation_checks: checks }
  }
  const preparationEvidence = () => page.evaluate(() => {
    const { sockets, opens, closes, preparationChecks, firstSocketAt } = window.probe
    return { elapsed_ms: performance.now() - firstSocketAt, sockets: sockets.length, opens, closes,
      checks: preparationChecks }
  })
  let recoveredPair, initialStatus, initialPhase
  if (join.preparationStatus === 'missing') {
    await page.waitForFunction(() => document.querySelector('#status').textContent ===
      '再接続できなかったため、接続を終了しました。', undefined, { timeout: 5000 })
    const evidence = await preparationEvidence()
    assert.ok(evidence.elapsed_ms >= 3900 && evidence.elapsed_ms < 4700, JSON.stringify(evidence))
    assert.equal(evidence.sockets, 2)
    assert.ok(evidence.checks.length >= 2)
    assert.ok(evidence.checks.slice(0, -1).every(check => check.code === 200 && check.upstream_phase === 'web_listening'))
    assert.ok(evidence.checks.slice(1).every((check, index) => check.at_ms - evidence.checks[index].at_ms >= 245))
    emit({ event: 'preparation-timeout', browser: browser.version(), ...evidence })
  } else {
    await page.waitForFunction(() => document.querySelector('#status').textContent === '画面をクリックして操作を準備してください。')
    initialStatus = await page.locator('#status').textContent()
    const offeredBeforeFrame = await page.evaluate(() => document.querySelector('canvas').dataset.tic === undefined)
    initialPhase = join.holdFirst ? await page.evaluate(async () =>
      (await (await fetch(location.pathname + 'api/status')).json()).phase) : undefined
    const preparation = join.preparationStatus === 'retry' ? await preparationEvidence() : undefined
    if (preparation) {
      assert.equal(preparation.sockets, 2)
      assert.equal(preparation.closes, 0)
      assert.deepEqual(preparation.checks.map(check => check.code), [502, 200])
      assert.equal(preparation.checks[1].phase, 'web_listening')
      assert.ok(preparation.checks[1].at_ms - preparation.checks[0].at_ms >= 245)
    }
    await page.locator('canvas').click()
    await page.waitForFunction(() => Boolean(document.pointerLockElement) && window.probe.acks > 2)
    const ready = await sample()
    if (preparation) {
      assert.equal(ready.created, 2)
      assert.equal(ready.generation, 1)
      assert.equal(ready.status.operation_ready, true)
    }
    emit({ event: 'ready', ...ready, browser: browser.version(), preparation,
      operation_offered_before_frame: offeredBeforeFrame && initialStatus === '画面をクリックして操作を準備してください。' })
  }
  for (;;) {
    const line = await lines.next()
    if (line.done) break
    const command = JSON.parse(line.value)
    if (command.op === 'sample') emit({ event: 'sample', ...(await sample()) })
    else if (command.op === 'fullscreen') emit({ event: 'fullscreen', ...(await checkFullscreen(page, sample)) })
    else if (command.op === 'frame') {
      await page.waitForFunction(tint => {
        if (!document.querySelector('canvas').dataset.tic) return false
        const canvas = document.querySelector('canvas')
        if (tint === undefined) return canvas.width === 640 && canvas.height === 480
        const pixel = canvas.getContext('2d').getImageData(10, 10, 1, 1).data
        return [0, 1, 2].every(i => Math.abs(pixel[i] - tint) <= 2)
      }, join.tint)
      emit({ event: 'frame', ...(await sample()), canvas_verified: true })
    } else if (command.op === 'move') {
      assert.ok(['w', 'd'].includes(command.key))
      await page.keyboard.press(command.key, { delay: 400 })
      emit({ event: 'move' })
    } else if (command.op === 'input') {
      await page.keyboard.down('w')
      await page.mouse.down()
      await page.mouse.move(430, 230)
      emit({ event: 'input' })
    } else if (command.op === 'exercise') {
      let step = 'input'
      try {
        for (const key of ['w', 'a', 's', 'd', '2']) await page.keyboard.press(key, { delay: 140 })
        await page.mouse.move(380, 200)
        await page.mouse.down()
        await page.waitForTimeout(180)
        await page.mouse.up()
        const cdp = await context.newCDPSession(page)
        await cdp.send('Emulation.setFocusEmulationEnabled', { enabled: false })
        await page.keyboard.down('w')
        await page.waitForTimeout(100)
        const tab = await page.context().newPage()
        await tab.bringToFront()
        step = 'blur'
        await page.waitForFunction(() => !document.hasFocus(), undefined, { timeout: 1500 })
        const blurred = await sample()
        await page.waitForTimeout(350)
        await tab.close()
        await page.bringToFront()
        await page.keyboard.up('w')
        await page.evaluate(() => { if (document.pointerLockElement) document.exitPointerLock() })
        await page.waitForFunction(() => !document.pointerLockElement)
        step = 'focus restored'
        await page.waitForFunction(() => window.probe.sockets.some(ws => ws.url.endsWith('/control') &&
          ws.readyState === WebSocket.OPEN), undefined, { timeout: 1500 })
        const generation = (await sample()).generation
        await page.evaluate(() => window.probe.sockets.find(ws => ws.url.endsWith('/control') &&
          ws.readyState === WebSocket.OPEN)?.close())
        step = 'control reconnect'
        await page.waitForFunction(previous => window.probe.generation > previous, generation, { timeout: 1500 })
        await page.waitForTimeout(350)
        const disconnected = await sample()
        await page.locator('canvas').click()
        await page.waitForFunction(acks => Boolean(document.pointerLockElement) && window.probe.acks >= acks + 3,
          disconnected.acks)
        emit({ event: 'exercise', blurred_tic: blurred.tic, disconnected_tic: disconnected.tic,
          previous_generation: generation, ...(await sample()) })
      } catch (error) {
        throw new Error(step + ': ' + String(error) + ': ' + JSON.stringify(await sample()))
      }
    } else if (command.op === 'reconnect') {
      await page.keyboard.down('w')
      await page.mouse.down()
      await page.waitForFunction(() => window.probe.heldGeneration === window.probe.generation)
      await page.waitForTimeout(150)
      const before = await sample()
      const lostAt = await page.evaluate(() => {
        window.probe.sockets.find(ws => !ws.control && ws.readyState === WebSocket.OPEN).close()
        return performance.now()
      })
      await page.waitForFunction(() => !document.pointerLockElement, undefined, { timeout: 2500 })
      await page.waitForFunction(({ generation, tic }) => window.probe.generation > generation &&
        Number(document.querySelector('canvas').dataset.tic) > tic && document.querySelector('#status').textContent ===
          '画面をクリックして操作を準備してください。', before, { timeout: 3000 })
      const recovered = await sample()
      assert.equal(await page.evaluate(() => Boolean(document.pointerLockElement)), false)
      await page.mouse.up()
      await page.locator('canvas').click()
      await page.waitForFunction(generation => document.pointerLockElement && window.probe.firstActive.has(generation),
        recovered.generation, { timeout: 1500 })
      const reclaimed = await page.evaluate(({ lostAt, generation }) => ({ elapsed_ms: performance.now() - lostAt,
        input: window.probe.firstActive.get(generation) }), { lostAt, generation: recovered.generation })
      assert.ok(reclaimed.elapsed_ms < 4000)
      assert.deepEqual(reclaimed.input, { generation: recovered.generation, active: true,
        keys: [], attack: false, dx: 0, weapon: 0 })
      await page.keyboard.up('w')
      const socketsAfterRecovery = await socketCounts()
      await page.waitForTimeout(4500)
      const later = await sample()
      assert.deepEqual(await socketCounts(), socketsAfterRecovery)
      assert.equal(later.generation, recovered.generation)
      assert.ok(later.acks > recovered.acks && later.frames > recovered.frames)
      assert.equal(await page.locator('#status').textContent(), '操作準備完了')
      recoveredPair = await page.evaluate(() => window.probe.sockets.flatMap((ws, index) =>
        ws.readyState === WebSocket.OPEN ? [index] : []))
      assert.equal(recoveredPair.length, 2)
      emit({ event: 'reconnect', first_generation: before.generation, generation: later.generation,
        loss_tic: before.tic, recovered_tic: recovered.tic, recovery_ms: reclaimed.elapsed_ms,
        first_active_input: reclaimed.input, sockets: socketsAfterRecovery, sustained_ms: 4500,
        later_tic: later.tic, later_status: await page.locator('#status').textContent() })
    } else if (command.op === 'reconnect-fault') {
      let phaseAtLoss
      if (command.fault === 'first') {
        assert.equal(initialPhase, 'web_listening')
        await page.waitForFunction(() => typeof window.probe.releaseDecode === 'function', undefined, { timeout: 4000 })
        let beforeFirst = await sample()
        for (let check = 0; beforeFirst.status.phase !== 'running' && check < 20; check++) {
          await page.waitForTimeout(50)
          beforeFirst = await sample()
        }
        assert.equal(beforeFirst.tic, -1)
        assert.equal(beforeFirst.status.phase, 'running')
        phaseAtLoss = beforeFirst.status.phase
      }
      if (command.fault === 'late') {
        await page.evaluate(() => { window.probe.holdDecode = true })
        await page.waitForFunction(() => window.probe.releaseDecode)
      }
      const before = await page.evaluate(mode => {
        const probe = window.probe
        const status = document.querySelector('#status')
        const original = probe.sockets.find(ws => !ws.control && ws.readyState === WebSocket.OPEN)
        const fault = probe.fault = { mode, original, opens: 0, frames: 0, statuses: [] }
        new MutationObserver(() => fault.statuses.push(status.textContent)).observe(status, { childList: true })
        const snapshot = { at: performance.now(), generation: probe.generation,
          tic: document.querySelector('canvas').dataset.tic ?? null }
        original.close()
        return snapshot
      }, command.fault)
      await page.waitForFunction(() => !document.pointerLockElement)
      if (['silent', 'late', 'first'].includes(command.fault)) {
        await page.waitForFunction(generation => window.probe.generation > generation &&
          window.probe.fault.frames > 0 && window.probe.sockets.some(ws => !ws.control && ws.readyState === WebSocket.OPEN),
        before.generation, { timeout: 2500 })
        if (command.fault !== 'silent') await page.evaluate(() => window.probe.releaseDecode())
        await page.locator('canvas').click()
        assert.equal(await page.evaluate(() => Boolean(document.pointerLockElement)), false)
        assert.equal(await page.locator('#status').textContent(), '再接続しています。')
      }
      await page.waitForFunction(() => document.querySelector('#status').textContent ===
        '再接続できなかったため、接続を終了しました。', undefined, { timeout: 4800 })
      const failed = await page.evaluate(before => {
        const { opens, frames, statuses } = window.probe.fault
        return { elapsed_ms: performance.now() - before.at, replacement_opens: opens, affected_frames: frames,
          statuses, tic: document.querySelector('canvas').dataset.tic ?? null }
      }, before)
      assert.ok(failed.elapsed_ms >= 3900 && failed.elapsed_ms < 4700, JSON.stringify(failed))
      assert.equal(failed.tic, before.tic)
      assert.ok(failed.replacement_opens >= (['invalid', 'flap'].includes(command.fault) ? 2 : 1))
      assert.ok(failed.affected_frames > 0)
      assert.ok(failed.statuses.every(status => status === '再接続しています。' ||
        status === '再接続できなかったため、接続を終了しました。'), JSON.stringify(failed.statuses))
      emit({ event: 'reconnect-fault', fault: command.fault, ...failed, initial_phase: initialPhase,
        phase_at_loss: phaseAtLoss, tic_at_loss: before.tic, attempts_at_timeout: await socketCounts() })
    } else if (command.op === 'quiet') {
      emit({ event: 'quiet', ...(await terminal()) })
    } else if (command.op === 'disconnect') {
      await page.close()
      emit({ event: 'disconnect' })
    } else if (command.op === 'closed') {
      await page.waitForFunction(() => window.probe.sockets.slice(0, 2).every(ws => ws.readyState === WebSocket.CLOSED)
        && window.probe.sockets.every(ws => ws.readyState !== WebSocket.OPEN))
      emit({ event: 'closed', initial_states: await page.evaluate(() => window.probe.sockets.slice(0, 2).map(ws => ws.readyState)),
        open: await page.evaluate(() => window.probe.sockets.filter(ws => ws.readyState === WebSocket.OPEN).length) })
    } else if (command.op === 'settled') {
      await page.waitForFunction(pair => pair.every(index => window.probe.sockets[index].readyState === WebSocket.CLOSED),
        recoveredPair)
      const closed = await page.evaluate(pair => pair.map(index => {
        const ws = window.probe.sockets[index]
        return { channel: ws.control ? 'control' : 'frames', state: ws.readyState, code: ws.closeCode }
      }), recoveredPair)
      await page.waitForFunction(() => document.querySelector('#status').textContent.endsWith('接続を終了しました。'),
        undefined, { timeout: 6000 })
      assert.equal(initialStatus, '画面をクリックして操作を準備してください。')
      emit({ event: 'settled', recovered_pair_closed: closed, initial_status: initialStatus,
        ...(await terminal()) })
    } else if (command.op === 'finish') {
      assert.deepEqual(errors, [])
      emit({ event: 'done', status: 'PASS' })
      break
    } else throw new Error('invalid test command')
  }
} catch (error) {
  process.stderr.write(String(error).split(join.invite).join('[REDACTED]') + '\n')
  process.exitCode = 1
} finally { await browser.close(); input.close(); process.stdin.destroy() }
