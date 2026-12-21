import assert from 'node:assert/strict'
import test from 'node:test'
import { bindInput } from '../src/input.ts'

const NEUTRAL = { active: false, keys: [], attack: false, dx: 0, weapon: 0 }

function setup() {
  const canvas = {}
  const page = Object.assign(new EventTarget(), {
    pointerLockElement: canvas,
    hidden: false,
    hasFocus: () => true,
  })
  const view = new EventTarget()
  const states = []
  const abort = new AbortController()
  const connection = { ready: true }
  const control = bindInput(page, view, canvas, () => connection.ready,
    state => states.push(state), () => {}, abort.signal)
  function event(type, fields = {}) {
    const input = Object.assign(new Event(type, { cancelable: true }), fields)
    page.dispatchEvent(input)
    return input
  }
  return { page, view, canvas, states, abort, control, event, connection }
}

test('converts concurrent keys, ignores repeated/modified shortcuts, and maps only left click', () => {
  const { event, states, control } = setup()
  for (const code of ['KeyW', 'KeyA', 'ShiftLeft', 'ShiftRight', 'Space', 'KeyE', 'KeyD']) {
    assert(event('keydown', { code }).defaultPrevented)
  }
  assert(!event('keydown', { code: 'Escape' }).defaultPrevented)
  assert(!event('keydown', { code: 'KeyS', metaKey: true }).defaultPrevented)
  event('mousedown', { button: 1 })
  control.flush()
  assert.deepEqual(states.at(-1), {
    ...NEUTRAL, active: true, keys: ['w', 'a', 'lshift', 'rshift', 'space', 'e', 'd'],
  })
  event('keyup', { code: 'KeyW' })
  event('keydown', { code: 'KeyW', repeat: true })
  event('mousedown', { button: 0 })
  control.flush()
  assert.equal(states.at(-1).attack, true)
  assert(!states.at(-1).keys.includes('w'))
  event('mouseup', { button: 0 })
  control.flush()
  assert.equal(states.at(-1).attack, false)
})

test('mouse movement is signed and bounded; weapon edges are consumed exactly once', () => {
  const { event, states, control } = setup()
  event('mousemove', { movementX: 9, clientX: 1000 })
  event('mousemove', { movementX: 15, clientX: 0 })
  event('keydown', { code: 'Digit3' })
  event('keydown', { code: 'Digit7' })
  control.flush()
  event('keydown', { code: 'Digit7', repeat: true })
  event('keydown', { code: 'Digit7' })
  event('mousemove', { movementX: -5000 })
  control.flush()
  event('keyup', { code: 'Digit7' })
  event('keydown', { code: 'Digit7' })
  control.flush()
  assert.deepEqual(states.map(({ dx, weapon }) => [dx, weapon]), [[24, 7], [-2048, 0], [0, 7]])
  assert(states.every(({ keys }) => keys.length === 0))
})

for (const loss of ['blur', 'visibilitychange', 'pointerlockchange', 'connection']) {
  test(`${loss} neutralizes held keys, buttons, and pending edges`, () => {
    const { page, view, canvas, event, states, control, connection } = setup()
    event('keydown', { code: 'KeyD' })
    event('mousedown', { button: 0 })
    event('keydown', { code: 'Digit2' })
    event('mousemove', { movementX: 14 })
    if (loss === 'blur') {
      page.hasFocus = () => false
      view.dispatchEvent(new Event('blur'))
    } else if (loss === 'connection') {
      connection.ready = false
      control.reset()
    } else {
      if (loss === 'visibilitychange') page.hidden = true
      if (loss === 'pointerlockchange') page.pointerLockElement = null
      event(loss)
    }
    assert.deepEqual(states.at(-1), NEUTRAL)
    assert(!event('keydown', { code: 'KeyW' }).defaultPrevented)
    page.hidden = false
    page.pointerLockElement = canvas
    page.hasFocus = () => true
    connection.ready = true
    event('keydown', { code: 'KeyD', repeat: true })
    event('keydown', { code: 'KeyS' })
    control.flush()
    assert.deepEqual(states.at(-1), { ...NEUTRAL, active: true, keys: ['s'] })
  })
}

test('stopped session detaches input listeners', () => {
  const { abort, event, states, control } = setup()
  event('mousemove', { movementX: 5 })
  abort.abort()
  event('keydown', { code: 'KeyA' })
  control.flush()
  control.reset()
  assert.deepEqual(states, [])
})
