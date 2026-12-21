import { Control, HEARTBEAT_MS } from './control'
import { bindInput } from './input'
import type { InputState } from './input'
import { drawFrame, readFrame, Samples } from './media'
import type { MatchSummary } from './match'

const RECONNECT_MS = 250

export function playMatch(id: string, canvas: HTMLCanvasElement, context: CanvasRenderingContext2D,
                          connections: HTMLElement, metrics: HTMLElement) {
  const lifetime = new AbortController()
  const { signal } = lifetime
  let control: WebSocket | undefined
  let media: WebSocket | undefined
  let protocol: Control | undefined
  let captureError = false
  let active = false
  let lastSent = 0
  let lastTic = -1
  let firstDraw = 0
  let lastDraw = 0
  let drawn = 0
  let discarded = 0
  let bytes = 0
  const interval = new Samples()
  const receiveToDraw = new Samples()
  const rtt = new Samples()
  const sendInterval = new Samples()
  let serverMedia: MatchSummary['media'] = null

  const socket = (path: string) => {
    const url = new URL(`/ws/matches/${encodeURIComponent(id)}/${path}`, location.href)
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    return new WebSocket(url)
  }

  const ready = () => control?.readyState === WebSocket.OPEN && protocol?.ready === true

  function renderConnections() {
    if (signal.aborted) return
    const lock = document.pointerLockElement === canvas && document.hasFocus() && !document.hidden
    connections.textContent = [
      `Control ${ready() ? '接続済み' : '接続中'}`,
      `映像 ${media?.readyState === WebSocket.OPEN ? '接続済み' : '接続中'}`,
      `マウス ${lock && ready() ? '捕捉中' : '操作なし'}${captureError ? '（画面をクリックして再試行）' : ''}`,
    ].join(' ｜ ')
  }

  function renderMetrics() {
    const elapsed = (lastDraw - firstDraw) / 1000
    metrics.textContent = [
      `描画 ${drawn}枚 ｜ ${elapsed > 0 ? ((drawn - 1) / elapsed).toFixed(2) : '—'} fps ｜ tic ${lastTic >= 0 ? lastTic : '—'}`,
      `映像 ${bytes} B ｜ 平均 ${elapsed > 0 ? (bytes / elapsed / 1024).toFixed(2) : '—'} KiB/s`,
      `破棄 ブラウザ ${discarded} / Gateway ${serverMedia?.replaced_frames ?? '—'} / Agent側tic欠番 ${serverMedia?.agent_tic_gaps ?? '—'}`,
      `p50 / p95 (ms) ｜ 描画間隔 ${interval.summary()} ｜ JPEG受信→描画 ${receiveToDraw.summary()}`,
      `Control送信間隔 ${sendInterval.summary()} ｜ echo RTT ${rtt.summary()}`,
    ].join('\n')
  }

  function send(state: InputState) {
    if (control?.readyState !== WebSocket.OPEN || !protocol?.ready) return
    const now = performance.now()
    if (protocol.expired(now) || control.bufferedAmount > 1024) {
      control.close()
      return
    }
    // Once neutral input has been sent, the Gateway does not require a heartbeat.
    if (!state.active && !active && lastSent) return
    control.send(protocol.message(state, now))
    if (lastSent && active && state.active) sendInterval.add(now - lastSent)
    active = state.active
    lastSent = now
  }

  const input = bindInput(document, window, canvas, ready, send, renderConnections, signal)

  function connectControl() {
    if (signal.aborted) return
    const ws = control = socket('control')
    ws.addEventListener('open', () => { protocol = new Control() }, { signal })
    ws.addEventListener('message', event => {
      try {
        const response = protocol!.receive(event.data, performance.now())
        if (response) rtt.add(response.rtt)
        else {
          input.flush()
          renderConnections()
        }
      } catch {
        ws.close()
      }
    }, { signal })
    ws.addEventListener('close', () => {
      control = protocol = undefined
      active = false
      lastSent = 0
      input.reset()
      renderConnections()
      window.setTimeout(connectControl, RECONNECT_MS)
    }, { signal })
  }

  function connectMedia() {
    if (signal.aborted) return
    const ws = media = socket('frames')
    ws.binaryType = 'arraybuffer'
    let previous = -1
    let drawing = false
    ws.addEventListener('open', () => {
      ws.send('next -1')
      renderConnections()
    }, { signal })
    ws.addEventListener('message', async event => {
      if (drawing) { ws.close(); return }
      drawing = true
      const received = performance.now()
      const current = () => !signal.aborted && ws.readyState === WebSocket.OPEN
      try {
        const frame = readFrame(event.data, previous)
        bytes += event.data.byteLength
        previous = frame.tic
        if (previous <= lastTic || !await drawFrame(frame.jpeg, context, current)) {
          discarded++
        } else {
          const now = performance.now()
          if (drawn) interval.add(now - lastDraw)
          else firstDraw = now
          lastDraw = now
          receiveToDraw.add(now - received)
          lastTic = previous
          drawn++
        }
        if (current()) ws.send(`next ${previous}`)
      } catch {
        discarded++
        ws.close()
      } finally {
        drawing = false
      }
    }, { signal })
    ws.addEventListener('close', () => {
      media = undefined
      renderConnections()
      window.setTimeout(connectMedia, RECONNECT_MS)
    }, { signal })
  }

  function captureFailed() {
    captureError = true
    renderConnections()
  }

  document.addEventListener('pointerlockerror', captureFailed, { signal })
  canvas.addEventListener('click', () => {
    if (!ready() || document.pointerLockElement === canvas) return
    captureError = false
    try {
      void canvas.requestPointerLock()?.catch(captureFailed)
    } catch {
      captureFailed()
    }
  }, { signal })

  const heartbeat = window.setInterval(() => {
    if (protocol?.expired(performance.now())) control?.close()
    else input.flush()
  }, HEARTBEAT_MS)
  const updateMetrics = window.setInterval(renderMetrics, 1000)
  connectControl()
  connectMedia()
  renderConnections()
  renderMetrics()

  return {
    update(summary: MatchSummary) {
      serverMedia = summary.media
      renderMetrics()
    },
    close() {
      if (signal.aborted) return
      input.reset()
      lifetime.abort()
      window.clearInterval(heartbeat)
      window.clearInterval(updateMetrics)
      control?.close()
      media?.close()
      if (document.pointerLockElement === canvas) document.exitPointerLock()
      connections.textContent = 'Control — ｜ 映像 — ｜ マウス —'
      renderMetrics()
    },
  }
}
