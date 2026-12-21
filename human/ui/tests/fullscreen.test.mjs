import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { bindFullscreen } from '../src/fullscreen.ts'

function setup() {
  const page = Object.assign(new EventTarget(), { fullscreenEnabled: true, fullscreenElement: null })
  const button = Object.assign(new EventTarget(), { disabled: false })
  const error = { hidden: true, textContent: '' }
  const stage = { ownerDocument: page, requestFullscreen: async () => change(stage) }
  page.exitFullscreen = async () => change(null)
  function change(element) {
    page.fullscreenElement = element
    page.dispatchEvent(new Event('fullscreenchange'))
  }
  const click = async () => {
    button.dispatchEvent(new Event('click'))
    await settle()
  }
  bindFullscreen(stage, button, error)
  return { page, button, error, stage, change, click }
}

test('enters and exits using the same control', async () => {
  const { page, stage, button, click } = setup()
  assert.equal(button.textContent, '全画面表示')
  await click()
  assert.equal(page.fullscreenElement, stage)
  assert.equal(button.textContent, '全画面解除')
  await click()
  assert.equal(page.fullscreenElement, null)
  assert.equal(button.textContent, '全画面表示')
})

test('reflects browser-initiated exit and only treats its own stage as active', async () => {
  const { button, change, click } = setup()
  await click()
  change(null)
  assert.equal(button.textContent, '全画面表示')
  change({})
  assert.equal(button.textContent, '全画面表示')
})

test('reports an unavailable API or a denied entry without changing modes', async () => {
  const { page, stage, button, error, change, click } = setup()
  stage.requestFullscreen = undefined
  await click()
  assert.equal(error.hidden, false)
  assert.match(error.textContent, /利用できません/)
  stage.requestFullscreen = async () => { throw new TypeError('denied') }
  await click()
  assert.match(error.textContent, /切り替えられません/)
  assert.equal(page.fullscreenElement, null)
  assert.equal(button.textContent, '全画面表示')
  assert.equal(button.disabled, false)
  stage.requestFullscreen = async () => change(stage)
  await click()
  assert.equal(error.hidden, true)
  assert.equal(button.textContent, '全画面解除')
})

test('disables duplicate requests in flight and keeps the exit control after a failed exit', async () => {
  const { page, stage, button, error, change, click } = setup()
  let requests = 0
  let resolve
  stage.requestFullscreen = () => {
    requests++
    return new Promise(done => { resolve = done })
  }
  await click()
  assert.equal(button.disabled, true)
  await click()
  assert.equal(requests, 1)
  change(stage)
  resolve()
  await settle()
  page.exitFullscreen = async () => { throw new TypeError('denied') }
  await click()
  assert.equal(page.fullscreenElement, stage)
  assert.equal(button.textContent, '全画面解除')
  assert.equal(button.disabled, false)
  assert.match(error.textContent, /解除できません/)
})
