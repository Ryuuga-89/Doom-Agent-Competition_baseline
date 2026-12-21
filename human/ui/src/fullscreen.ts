export function bindFullscreen(stage: HTMLElement, button: HTMLButtonElement, error: HTMLElement) {
  const page = stage.ownerDocument
  const isFullscreen = () => page.fullscreenElement === stage

  function sync() {
    button.textContent = isFullscreen() ? '全画面解除' : '全画面表示'
  }

  function showError(message: string) {
    error.textContent = message
    error.hidden = false
  }

  button.addEventListener('click', async () => {
    if (button.disabled) return
    error.hidden = true
    const exiting = isFullscreen()
    if (!exiting && (!page.fullscreenEnabled || typeof stage.requestFullscreen !== 'function')) {
      showError('このブラウザでは全画面表示を利用できません。')
      return
    }
    button.disabled = true
    try {
      if (exiting) await page.exitFullscreen()
      else await stage.requestFullscreen()
    } catch {
      showError(exiting ? '全画面表示を解除できませんでした。' : '全画面表示に切り替えられませんでした。')
    } finally {
      button.disabled = false
      sync()
    }
  })
  page.addEventListener('fullscreenchange', sync)
  sync()
}
