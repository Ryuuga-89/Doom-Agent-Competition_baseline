const KEYS = new Map([
  ['KeyW', 'w'], ['KeyS', 's'], ['KeyA', 'a'], ['KeyD', 'd'],
  ['Space', 'space'], ['ShiftLeft', 'lshift'], ['ShiftRight', 'rshift'], ['KeyE', 'e'],
])

export interface InputState {
  active: boolean
  keys: string[]
  attack: boolean
  dx: number
  weapon: number
}

export function bindInput(
  page: Document,
  view: Window,
  canvas: HTMLCanvasElement,
  ready: () => boolean,
  send: (state: InputState) => void,
  onChange: () => void,
  signal: AbortSignal,
) {
  const keys = new Set<string>()
  let attack = false
  let dx = 0
  let weapon = 0

  const allowed = () => !signal.aborted && ready() &&
    page.pointerLockElement === canvas && page.hasFocus() && !page.hidden

  function reset() {
    keys.clear()
    attack = false
    dx = weapon = 0
    if (!signal.aborted) send({ active: false, keys: [], attack, dx, weapon })
  }

  function flush() {
    if (signal.aborted) return
    if (!allowed()) {
      reset()
      return
    }
    const state = { active: true, keys: [...keys].map(code => KEYS.get(code))
      .filter(key => key !== undefined), attack, dx: Math.max(-2048, Math.min(2048, dx)), weapon }
    dx = weapon = 0
    send(state)
  }

  function key(event: KeyboardEvent) {
    const code = event.code
    const digit = /^Digit[1-7]$/.test(code)
    if (!KEYS.has(code) && !digit) return
    if (event.type === 'keyup') {
      if (keys.delete(code) && allowed()) event.preventDefault()
      return
    }
    if (!allowed() || event.metaKey || event.ctrlKey || event.altKey) return
    event.preventDefault()
    if (event.repeat || keys.has(code)) return
    keys.add(code)
    if (digit) weapon = Number(code.at(-1))
  }

  function button(event: MouseEvent) {
    if (!allowed() || event.button !== 0) return
    event.preventDefault()
    attack = event.type === 'mousedown'
  }

  function changed() {
    if (!allowed()) reset()
    onChange()
  }

  page.addEventListener('keydown', key, { signal })
  page.addEventListener('keyup', key, { signal })
  page.addEventListener('mousedown', button, { signal })
  page.addEventListener('mouseup', button, { signal })
  page.addEventListener('mousemove', event => {
    if (allowed() && Number.isFinite(event.movementX)) dx += event.movementX
  }, { signal })
  page.addEventListener('pointerlockchange', changed, { signal })
  page.addEventListener('visibilitychange', changed, { signal })
  view.addEventListener('blur', () => { reset(); onChange() }, { signal })
  view.addEventListener('focus', changed, { signal })

  return { reset, flush }
}
