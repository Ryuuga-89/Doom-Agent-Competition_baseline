export const RETRY_DELAY_MS = 250
export const RECONNECT_TIMEOUT_MS = 4000
const STATUS_TIMEOUT_MS = 750

export type EndReason = 'ended' | 'expired' | 'unreachable'
type MatchStatus = { code: number; phase?: unknown }

export function terminalStatus(status: number): EndReason | undefined {
  if (status === 401 || status === 403) return 'expired'
  if (status === 404 || status === 410) return 'ended'
}

export function createReconnect(
  status: (signal: AbortSignal) => Promise<MatchStatus>,
  connect: () => void,
  end: (reason: EndReason) => void,
) {
  let cycle: AbortController | undefined
  let deadline: ReturnType<typeof setTimeout> | undefined
  let timer: ReturnType<typeof setTimeout> | undefined
  let preparationCheck: AbortController | undefined
  let preparationRetry: ReturnType<typeof setTimeout> | undefined
  let videoRequired = false
  let awaitingFrame = false

  function start() {
    if (cycle) return
    awaitingFrame = true
    cycle = new AbortController()
    deadline = setTimeout(() => finish('unreachable'), RECONNECT_TIMEOUT_MS)
  }

  function schedule() {
    awaitingFrame = true
    cancelPreparationCheck()
    start()
    const signal = cycle!.signal
    timer ??= setTimeout(() => void attempt(signal), RETRY_DELAY_MS)
  }

  function clear() {
    clearTimeout(timer)
    clearTimeout(deadline)
    cycle?.abort()
    cancelPreparationCheck()
    cycle = timer = deadline = undefined
  }

  function cancelPreparationCheck() {
    clearTimeout(preparationRetry)
    preparationCheck?.abort()
    preparationCheck = preparationRetry = undefined
  }

  function finish(reason: EndReason) {
    clear()
    end(reason)
  }

  async function attempt(signal: AbortSignal) {
    const result = await probe(signal)
    if (signal.aborted) return
    timer = undefined
    if (observe(result)) connect()
  }

  async function probe(signal: AbortSignal) {
    const bounded = AbortSignal.any([signal, AbortSignal.timeout(STATUS_TIMEOUT_MS)])
    try {
      const result = await status(bounded)
      if (!bounded.aborted) return result
    } catch {
      // An unavailable status keeps the recovery deadline and the frame requirement in place.
    }
  }

  function observe(result: MatchStatus | undefined) {
    if (!result) return true
    const reason = terminalStatus(result.code)
    if (reason) {
      finish(reason)
      return false
    }
    if (result.code === 200 && (result.phase === 'ready' || result.phase === 'starting' || result.phase === 'running')) {
      videoRequired = true
      cancelPreparationCheck()
    }
    return true
  }

  function connected(current: () => boolean, resume: () => void) {
    if (!awaitingFrame) {
      clear()
      resume()
    } else if (!videoRequired && !preparationCheck) {
      preparationCheck = new AbortController()
      void confirmPreparation(preparationCheck.signal, current, resume)
    }
  }

  async function confirmPreparation(signal: AbortSignal, current: () => boolean, resume: () => void) {
    // A pre-dial snapshot can precede READY/RESET. Check after this pair is usable.
    if (signal.aborted || !current()) return
    const result = await probe(signal)
    if (signal.aborted || !current() || !observe(result) || videoRequired) return
    // Only a service still waiting for its first READY can prepare on replacement sockets.
    if (result?.code === 200 && result.phase === 'web_listening') {
      awaitingFrame = false
      clear()
      resume()
    } else {
      preparationRetry = setTimeout(() => void confirmPreparation(signal, current, resume), RETRY_DELAY_MS)
    }
  }

  function frameDrawn() {
    videoRequired = true
    if (!awaitingFrame) return false
    awaitingFrame = false
    cancelPreparationCheck()
    return true
  }

  return { start, schedule, clear, connected, frameDrawn, get awaitingFrame() { return awaitingFrame } }
}
