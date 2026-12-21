import { bindInput } from './src/input'
import { bindFullscreen } from './src/fullscreen'
import { Control, HEARTBEAT_MS } from './src/control'
import { readFrame, drawFrame } from './src/media'
import { createReconnect, terminalStatus, type EndReason } from './src/reconnect'
import './style.css'

const base = location.pathname.replace(/\/$/, '')
const canvas = document.querySelector('canvas')!
const context = canvas.getContext('2d')!
const status = document.querySelector<HTMLElement>('#status')!
const form = document.querySelector<HTMLFormElement>('#join')!
const controls = document.querySelector<HTMLElement>('#game-controls')!
bindFullscreen(document.querySelector<HTMLElement>('#game-stage')!,
  document.querySelector<HTMLButtonElement>('#fullscreen')!,
  document.querySelector<HTMLElement>('#fullscreen-error')!)
let control: WebSocket | undefined
let media: WebSocket | undefined
let protocol: Control | undefined
let active = false
let joined = false
let stop = false
const lifetime = new AbortController()
const controlReady = () => control?.readyState === WebSocket.OPEN && protocol?.ready === true
const socketsReady = () => !stop && controlReady() && media?.readyState === WebSocket.OPEN
const ready = () => socketsReady() && !reconnect.awaitingFrame
const socket = (kind: string) => new WebSocket(`${location.origin.replace('https:', 'wss:')}${base}/ws/${kind}`)
const getStatus = (signal: AbortSignal) => fetch(`${base}/api/status`, { cache: 'no-store', signal })
const reconnect = createReconnect(async signal => {
  const res = await getStatus(signal)
  return { code: res.status, phase: res.ok ? (await res.json())?.phase : undefined }
}, connectMissing, close)
const input = bindInput(document, window, canvas, ready, state => {
  // The surviving control socket can still send the neutral state after a media disconnect.
  if (!controlReady()) return
  if (protocol!.expired(performance.now()) || control!.bufferedAmount > 1024) { control!.close(); return }
  if (!state.active && !active) return
  control!.send(protocol!.message(state, performance.now()))
  active = state.active
}, showOperationStatus, lifetime.signal)

function showOperationStatus() {
  if (ready()) {
    status.textContent = document.pointerLockElement === canvas ? '操作準備完了' : '画面をクリックして操作を準備してください。'
  }
}

function connected() {
  if (!socketsReady()) return
  const currentControl = control, currentMedia = media
  reconnect.connected(() => socketsReady() && control === currentControl && media === currentMedia, showOperationStatus)
}

function releaseInput() {
  input.reset()
  if (document.pointerLockElement === canvas) document.exitPointerLock()
}

function disconnected(code: number) {
  // Pointer Lock must be acquired again after every ownership change.
  releaseInput()
  if (code === 1001 || code === 1012) { close('ended'); return }
  status.textContent = '再接続しています。'
  reconnect.schedule()
}

function connectMissing() {
  if (stop) return
  if (!control) connectControl()
  if (!media) connectMedia()
}

function connectControl() {
  const ws = control = socket('control')
  const current = protocol = new Control()
  ws.onmessage = event => {
    if (stop || ws !== control) return
    const wasReady = current.ready
    try {
      current.receive(event.data, performance.now())
      if (!wasReady) connected()
    } catch { ws.close() }
  }
  ws.onclose = event => {
    if (stop || ws !== control) return
    control = protocol = undefined
    active = false
    disconnected(event.code)
  }
}

function connectMedia() {
  const ws = media = socket('frames')
  const current = () => !stop && ws === media && ws.readyState === WebSocket.OPEN
  ws.binaryType = 'arraybuffer'
  let previous = -1
  ws.onopen = () => {
    if (stop || ws !== media) return
    ws.send('next -1')
    connected()
  }
  ws.onmessage = async event => {
    if (!current()) return
    try {
      const frame = readFrame(event.data, previous)
      if (!await drawFrame(frame.jpeg, context, current)) return
      previous = frame.tic
      canvas.dataset.tic = String(previous)
      if (reconnect.frameDrawn()) connected()
      ws.send(`next ${previous}`)
    } catch { ws.close() }
  }
  ws.onclose = event => {
    if (stop || ws !== media) return
    media = undefined
    disconnected(event.code)
  }
}

async function begin() {
  const res = await getStatus(lifetime.signal)
  if (stop || joined) return joined
  if (terminalStatus(res.status) === 'ended') close('ended')
  if (!res.ok) return false
  joined = true
  form.hidden = true
  controls.hidden = false
  status.textContent = '接続しています。'
  reconnect.start()
  connectMissing()
  return true
}
form.onsubmit = async event => {
  event.preventDefault()
  const field = document.querySelector<HTMLInputElement>('#invite')!
  const invite = field.value
  field.value = ''
  try {
    const res = await fetch(`${base}/api/session`, {
      method: 'POST', headers: { Authorization: `Bearer ${invite}` }, signal: lifetime.signal,
    })
    if (terminalStatus(res.status) === 'ended') close('ended')
    if (!res.ok || !await begin()) throw new Error('join failed')
  } catch {
    if (!stop && !joined) status.textContent = '参加資格が無効か期限切れです。'
  }
}
canvas.onclick = () => {
  if (ready() && document.pointerLockElement !== canvas) {
    const currentControl = control, currentMedia = media
    void canvas.requestPointerLock()?.then(() => {
      if (!ready() || control !== currentControl || media !== currentMedia) releaseInput()
    }, () => {
      if (ready() && control === currentControl && media === currentMedia) {
        status.textContent = '画面をクリックして再試行してください。'
      }
    })
  }
}
const heartbeat = window.setInterval(() => {
  if (protocol?.expired(performance.now())) control?.close()
  else input.flush()
}, HEARTBEAT_MS)
const endStatus: Record<EndReason, string> = {
  ended: '接続を終了しました。',
  expired: '参加資格が失効したため、接続を終了しました。',
  unreachable: '再接続できなかったため、接続を終了しました。',
}
function close(reason: EndReason) {
  if (stop) return
  stop = true
  releaseInput()
  reconnect.clear()
  lifetime.abort()
  clearInterval(heartbeat)
  form.hidden = true
  canvas.onclick = null
  control?.close()
  media?.close()
  status.textContent = endStatus[reason]
}
window.addEventListener('pagehide', () => close('ended'), { once: true })
void begin().catch(() => { /* Leave the invitation form available. */ })
