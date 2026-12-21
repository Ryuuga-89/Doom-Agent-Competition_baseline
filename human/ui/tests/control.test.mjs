import assert from 'node:assert/strict'
import test from 'node:test'
import { Control } from '../src/control.ts'

const neutral = { active: false, attack: false, keys: [], dx: 0, weapon: 0 }

test('each socket uses its assigned generation and starts seq at one', () => {
  const first = new Control()
  assert.equal(first.ready, false)
  assert.throws(() => first.receive('{"generation":0}', 0), /generation/)
  first.receive('{"generation":19}', 0)
  assert.deepEqual(JSON.parse(first.message(neutral, 10)), { generation: 19, seq: 1, ...neutral })
  assert.throws(() => first.receive('{"seq":2,"forwarded":true}', 30), /echo/)
  assert.deepEqual(first.receive('{"seq":1,"forwarded":false}', 35), { rtt: 25, forwarded: false })
  assert.equal(JSON.parse(first.message(neutral, 40)).seq, 2)
  assert.equal(first.expired(240), true)
  const next = new Control()
  next.receive('{"generation":20}', 250)
  assert.deepEqual(JSON.parse(next.message(neutral, 260)), { generation: 20, seq: 1, ...neutral })
})
