import assert from 'node:assert/strict'

export async function checkFullscreen(page, sample) {
  const toggle = page.locator('#fullscreen')
  const canvas = page.locator('canvas')
  const error = page.locator('#fullscreen-error')
  const waitMode = async fullscreen => {
    await page.waitForFunction(active =>
      (document.fullscreenElement === document.querySelector('#game-stage')) === active &&
      document.querySelector('#fullscreen').textContent === (active ? '全画面解除' : '全画面表示'),
    fullscreen, { timeout: 3000 })
  }
  const releasePointer = async () => {
    await page.evaluate(() => { if (document.pointerLockElement) document.exitPointerLock() })
    await page.waitForFunction(() => !document.pointerLockElement, undefined, { timeout: 3000 })
  }
  const capturePointer = async () => {
    await canvas.click()
    await page.waitForFunction(() => document.pointerLockElement === document.querySelector('canvas'),
      undefined, { timeout: 3000 })
  }
  const geometry = () => canvas.evaluate(element => {
    const box = element.getBoundingClientRect()
    const stage = document.querySelector('#game-stage').getBoundingClientRect()
    return { width: box.width, height: box.height, x: box.x, y: box.y, source: [element.width, element.height],
      stageWidth: stage.width, stageHeight: stage.height, stageX: stage.x, stageY: stage.y }
  })
  function assertFit(box) {
    assert.deepEqual(box.source, [640, 480])
    assert(Math.abs(box.width / box.height - 4 / 3) < .005)
    assert(Math.abs(box.width - Math.min(box.stageWidth, box.stageHeight * 4 / 3)) <= 1)
    assert(Math.abs(box.x - (box.stageX + (box.stageWidth - box.width) / 2)) <= 1)
    assert(Math.abs(box.y - (box.stageY + (box.stageHeight - box.height) / 2)) <= 1)
  }

  await releasePointer()
  const normalSize = await geometry()
  assert.deepEqual(normalSize.source, [640, 480])
  await page.evaluate(() => {
    document.querySelector('#game-stage').requestFullscreen = () => Promise.reject(new TypeError('test rejection'))
  })
  await toggle.click()
  await error.waitFor({ state: 'visible', timeout: 3000 })
  assert.match(await error.textContent(), /切り替えられません/)
  await waitMode(false)
  await page.evaluate(() => { delete document.querySelector('#game-stage').requestFullscreen })

  await toggle.click()
  await waitMode(true)
  assert.equal(await error.isVisible(), false)
  const landscape = await geometry()
  assertFit(landscape)
  await capturePointer()
  const before = await sample()
  for (const key of ['w', 'a', 's', 'd', '2']) await page.keyboard.press(key, { delay: 160 })
  await page.mouse.move(680, 340)
  await page.mouse.down()
  await page.waitForTimeout(160)
  await page.mouse.up()
  const playing = await sample()
  assert(playing.frames > before.frames && playing.acks > before.acks)
  assert.equal(playing.generation, before.generation)
  assert.equal(playing.closes, 0)

  await page.keyboard.press('Escape')
  await page.waitForTimeout(100)
  const headlessEscape = await page.evaluate(() => ({
    fullscreen: Boolean(document.fullscreenElement), pointerLock: Boolean(document.pointerLockElement),
  }))
  await releasePointer()
  if (!headlessEscape.fullscreen) {
    await toggle.click()
    await waitMode(true)
  }
  await toggle.click()
  await waitMode(false)

  await page.setViewportSize({ width: 720, height: 960 })
  await toggle.click()
  await waitMode(true)
  const portrait = await geometry()
  assert(portrait.stageHeight > portrait.stageWidth)
  assertFit(portrait)
  await page.evaluate(() => document.exitFullscreen())
  await waitMode(false)
  await capturePointer()
  const normal = await sample()
  assert.equal(normal.generation, playing.generation)
  assert.equal(normal.closes, 0)
  return { landscape, portrait, normalSize, headlessEscape,
    firstTic: before.tic, lastTic: playing.tic, fullscreenFrames: playing.frames - before.frames,
    fullscreenAcks: playing.acks - before.acks, normalTic: normal.tic,
    rejectedRequestStayedWindowed: true, buttonExit: true, externalExit: true }
}
