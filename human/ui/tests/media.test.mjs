import assert from 'node:assert/strict'
import test, { mock } from 'node:test'
import { drawFrame, readFrame } from '../src/media.ts'

test('media parser reads tic zero and the JPEG at offset eight', async () => {
  const packet = Uint8Array.of(0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xd8)
  const { tic, jpeg } = readFrame(packet.buffer, -1)
  assert.equal(tic, 0)
  assert.deepEqual(new Uint8Array(await jpeg.arrayBuffer()), packet.subarray(8))
  assert.throws(() => readFrame(packet.buffer, tic), /Invalid frame/)
  new DataView(packet.buffer).setBigUint64(0, 2n ** 53n)
  assert.throws(() => readFrame(packet.buffer, -1), /Invalid frame/)
  assert.throws(() => readFrame(new ArrayBuffer(10), -1), /Invalid frame/)
  assert.throws(() => readFrame('not binary', -1), /Invalid media/)
  assert.throws(() => readFrame(new ArrayBuffer(300_000), -1), /Invalid media/)
})

test('a decode completed after disconnect is closed without drawing', async () => {
  let finish
  globalThis.createImageBitmap = () => new Promise(resolve => { finish = resolve })
  try {
    const bitmap = { width: 640, height: 480, close: mock.fn() }
    const context = { canvas: { width: 640, height: 480 }, drawImage: mock.fn() }
    let current = true
    const decoding = drawFrame(new Blob(), context, () => current)
    current = false
    finish(bitmap)
    assert.equal(await decoding, false)
    assert.equal(context.drawImage.mock.callCount(), 0)
    assert.equal(bitmap.close.mock.callCount(), 1)
  } finally {
    delete globalThis.createImageBitmap
  }
})
