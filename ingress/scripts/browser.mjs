import assert from 'node:assert/strict'
import { createInterface } from 'node:readline'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? 'playwright')
const input = createInterface({ input: process.stdin })
const lines = input[Symbol.asyncIterator]()
const read = async () => JSON.parse((await lines.next()).value)
const join = await read()
const browser = await chromium.launch({
  ...(process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {}),
})
const stage = async name => { process.stdout.write(JSON.stringify({ stage: name }) + '\n'); await read() }
try {
  const page = await browser.newPage({ ignoreHTTPSErrors: true })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.addInitScript(() => {
    window.probe = { control: null, inputs: [], generation: 0, frames: 0, tics: [], mediaDelay: 0 }
    const Native = WebSocket
    window.WebSocket = class extends Native {
      constructor(url) {
        super(url)
        if (String(url).endsWith('/control')) {
          window.probe.control = this
          this.addEventListener('message', ({ data }) => {
            const message = JSON.parse(data)
            if (message.generation) window.probe.generation = message.generation
          })
        } else this.addEventListener('message', ({ data }) => {
          window.probe.frames++
          window.probe.tics.push(Number(new DataView(data).getBigUint64(0)))
        })
      }
      send(data) {
        if (String(this.url).endsWith('/control')) window.probe.inputs.push(JSON.parse(data))
        else if (window.probe.mediaDelay) {
          setTimeout(() => { if (this.readyState === Native.OPEN) super.send(data) }, window.probe.mediaDelay)
          return
        }
        super.send(data)
      }
    }
  })
  await page.goto(join.url)
  assert.equal(await page.locator('canvas').count(), 1)
  await page.locator('#join button').click()  // Empty invitation cannot authenticate.
  await page.evaluate(value => { document.querySelector('#invite').value = value }, join.invite)
  await page.locator('#join button').click()
  await page.waitForFunction(() => window.probe.generation > 0)
  await page.waitForFunction(() => document.querySelector('#status').textContent === '画面をクリックして操作を準備してください。')
  const cookies = await page.context().cookies(join.url)
  assert.equal(cookies.length, 1)
  assert.equal(cookies[0].path, new URL(join.url).pathname)
  assert.ok(cookies[0].secure && cookies[0].httpOnly && cookies[0].sameSite === 'Strict')
  const otherStatus = await page.evaluate(async other => (await fetch(other + 'api/status')).status, join.other_url)
  assert.equal(otherStatus, 401)
  const crossed = await page.request.get(join.other_url + 'api/status', {
    headers: { Cookie: `${cookies[0].name}=${cookies[0].value}` },
  })
  assert.equal(crossed.status(), 401)
  await stage('connected_not_ready')
  await page.locator('canvas').click()
  await page.waitForFunction(() => Boolean(document.pointerLockElement))
  await stage('ready')
  await page.waitForFunction(() => window.probe.frames > 0)
  await page.waitForFunction(tint => {
    const pixel = document.querySelector('canvas').getContext('2d').getImageData(10, 10, 1, 1).data
    return [0, 1, 2].every(i => Math.abs(pixel[i] - tint) <= 2)
  }, join.tint)
  await stage('pixels_verified')
  for (const [key, name] of [['w','forward'], ['s','backward'], ['a','left'], ['d','right'], ['Shift','speed'], ['e','use'], ['Space','attack']]) {
    await page.keyboard.down(key)
    await stage(name)
    await page.keyboard.up(key)
  }
  await page.mouse.down()
  await stage('mouse_attack')
  await page.mouse.up()
  for (let weapon = 1; weapon <= 7; weapon++) {
    await page.keyboard.press(String(weapon))
    await stage(`weapon${weapon}`)
  }
  await page.mouse.move(400, 200)
  await stage('turn')
  await page.keyboard.down('w')
  await stage('before_blur')
  await page.evaluate(() => window.dispatchEvent(new Event('blur')))
  // Dispatch blur while suppressing subsequent focus/Pointer Lock active input.
  await page.evaluate(() => document.exitPointerLock())
  await page.keyboard.up('w')
  await stage('neutral_blur')
  await page.locator('canvas').click()
  await page.keyboard.down('w')
  await stage('before_reconnect')
  const generation = await page.evaluate(() => window.probe.generation)
  await page.evaluate(() => window.probe.control.close())
  await page.keyboard.up('w')
  await page.waitForFunction(before => window.probe.generation > before, generation)
  await stage('neutral_reconnect')
  await page.locator('canvas').click()
  await stage('resume_neutral')
  await page.evaluate(() => { window.probe.mediaDelay = 250; window.probe.tics = [] })
  await page.waitForFunction(() => window.probe.tics.length >= 4)
  assert.ok(await page.evaluate(() => window.probe.tics.some((tic, i, tics) => i > 0 && tic - tics[i - 1] >= 5)))
  await stage('slow_frames')
  await stage('finish')
  await page.waitForFunction(() => document.querySelector('#status').textContent === '接続を終了しました。')
  assert.deepEqual(errors, [])
  process.stdout.write(JSON.stringify({ status: 'PASS', frames: await page.evaluate(() => window.probe.frames),
    browser: browser.version(), cookie_path: new URL(join.url).pathname, tint: join.tint, cross_match_cookie_rejected: true, pointer_lock: true, reconnect: true, focus_reset: true }) + '\n')
} catch (error) {
  // Playwright errors may contain evaluated arguments. Never emit the invitation.
  process.stderr.write(String(error).split(join.invite).join('[REDACTED]') + '\n')
  process.exitCode = 1
} finally { await browser.close(); input.close(); process.stdin.destroy() }
