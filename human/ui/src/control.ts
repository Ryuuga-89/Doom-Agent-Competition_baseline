import type { InputState } from './input'

export const HEARTBEAT_MS = 20
const ACK_DEADLINE_MS = 200

export class Control {
  private generation = 0
  private seq = 0
  private pending = new Map<number, number>()
  private opened = performance.now()

  get ready() { return this.generation > 0 }

  receive(raw: unknown, now: number) {
    if (typeof raw !== 'string') throw new Error('Invalid control response')
    const reply = JSON.parse(raw)
    if (!this.ready) {
      if (!Number.isSafeInteger(reply.generation) || reply.generation < 1) {
        throw new Error('Invalid control generation')
      }
      this.generation = reply.generation
      return
    }
    const first = this.pending.entries().next().value
    if (!first || reply.seq !== first[0] || typeof reply.forwarded !== 'boolean') {
      throw new Error('Invalid control echo')
    }
    this.pending.delete(reply.seq)
    return { rtt: now - first[1], forwarded: reply.forwarded }
  }

  expired(now: number) {
    const oldest = this.ready ? this.pending.values().next().value : this.opened
    return oldest !== undefined && now - oldest >= ACK_DEADLINE_MS
  }

  message(state: InputState, now: number) {
    const seq = ++this.seq
    this.pending.set(seq, now)
    return JSON.stringify({ generation: this.generation, seq, ...state })
  }
}
