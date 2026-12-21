import './style.css'
import { formatResult, inPlay } from './match'
import type { MatchSummary } from './match'
import { playMatch } from './play'

function element<T extends HTMLElement>(id: string) {
  return document.getElementById(id) as T
}

const login = element<HTMLFormElement>('login')
const key = element<HTMLInputElement>('operator-key')
const authenticate = element<HTMLButtonElement>('authenticate')
const setup = element<HTMLFormElement>('setup')
const agent = element<HTMLSelectElement>('agent')
const seed = element<HTMLInputElement>('seed')
const start = element<HTMLButtonElement>('start')
const stop = element<HTMLButtonElement>('stop')
const notice = element('notice')
const status = element('status')
const result = element('result')
const connections = element('connections')
const metrics = element('metrics')
const canvas = element<HTMLCanvasElement>('video')
const context = canvas.getContext('2d')!
let authenticated = false
let busy = false
let current: MatchSummary | undefined
let selected = ''
let play: ReturnType<typeof playMatch> | undefined
let pollTimer = 0

class RequestError extends Error {
  constructor(readonly status: number) {
    super(`HTTP ${status}`)
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, { ...init, credentials: 'same-origin', signal: AbortSignal.timeout(5000) })
  if (!response.ok) throw new RequestError(response.status)
  return response.json()
}

function renderControls() {
  login.hidden = authenticated
  authenticate.disabled = busy
  const occupied = current && (inPlay(current.status) || current.status === 'stopping')
  agent.disabled = seed.disabled = busy || !authenticated || !!occupied
  start.disabled = agent.disabled || agent.options.length === 0 || current?.status === 'cleanup_error'
  stop.disabled = busy || !authenticated || !current || !inPlay(current.status)
}

function show(summary: MatchSummary) {
  current = summary
  status.textContent = `${summary.status} ｜ 試合 ${summary.id} ｜ Agent ${selected}`
  result.textContent = formatResult(summary)
  play?.update(summary)
  if (!inPlay(summary.status)) play?.close()
  renderControls()
}

function showError(error: unknown, action: string) {
  if (error instanceof RequestError && error.status === 401) {
    authenticated = false
    play?.close()
    notice.textContent = action === '認証' ? 'オペレーター鍵を確認してください。' : 'セッションが失効しました。再認証してください。'
  } else {
    notice.textContent = `${action}に失敗しました（${error instanceof RequestError ? error.message : '通信エラー'}）。`
  }
  renderControls()
}

async function agents() {
  const response = await request<{ agents: { id: string }[] }>('/api/agents')
  agent.replaceChildren(...response.agents.map(({ id }) => new Option(id, id)))
  if (response.agents.some(({ id }) => id === selected)) agent.value = selected
  authenticated = true
}

function schedulePoll() {
  window.clearTimeout(pollTimer)
  if (authenticated && current && (inPlay(current.status) || current.status === 'stopping')) {
    pollTimer = window.setTimeout(poll, 500)
  }
}

async function poll() {
  const match = current!
  if (!busy) {
    try {
      const summary = await request<MatchSummary>(`/api/matches/${match.id}`)
      if (current === match && !busy) {
        notice.textContent = ''
        show(summary)
      }
    } catch (error) {
      if (current === match && !busy) showError(error, '状態取得')
    }
  }
  schedulePoll()
}

login.addEventListener('submit', async event => {
  event.preventDefault()
  if (busy || authenticated) return
  busy = true
  notice.textContent = ''
  renderControls()
  const headers = { Authorization: `Bearer ${key.value.trim()}` }
  key.value = ''
  try {
    await request('/api/session', { method: 'POST', headers })
    await agents()
  } catch (error) {
    showError(error, '認証')
  } finally {
    busy = false
    renderControls()
    schedulePoll()
  }
})

setup.addEventListener('submit', async event => {
  event.preventDefault()
  if (start.disabled) return
  busy = true
  notice.textContent = ''
  renderControls()
  const requestedAgent = agent.value
  try {
    const summary = await request<MatchSummary>('/api/matches', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_id: requestedAgent, seed: seed.valueAsNumber }),
    })
    selected = requestedAgent
    context.clearRect(0, 0, canvas.width, canvas.height)
    play = playMatch(summary.id, canvas, context, connections, metrics)
    show(summary)
  } catch (error) {
    showError(error, '試合開始')
  } finally {
    busy = false
    renderControls()
    schedulePoll()
  }
})

stop.addEventListener('click', async () => {
  if (stop.disabled || !current) return
  const match = current
  busy = true
  notice.textContent = ''
  renderControls()
  play?.close()
  try {
    show(await request<MatchSummary>(`/api/matches/${match.id}/stop`, { method: 'POST' }))
  } catch (error) {
    // A natural finish can race the stop request. Poll the official result.
    if (!(error instanceof RequestError && error.status === 409)) showError(error, '停止要求')
  } finally {
    busy = false
    renderControls()
    schedulePoll()
  }
})

canvas.addEventListener('contextmenu', event => event.preventDefault())
window.addEventListener('pagehide', () => play?.close())
document.addEventListener('pointerlockchange', () => {
  if (document.pointerLockElement === canvas && (!current || !inPlay(current.status) || busy)) {
    document.exitPointerLock()
  }
})

busy = true
renderControls()
void agents().catch(error => {
  if (!(error instanceof RequestError && error.status === 401)) showError(error, 'Agent取得')
}).finally(() => {
  busy = false
  renderControls()
})
