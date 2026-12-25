/**
 * UI V3.3 · 工作台左右栏拖拽宽度。
 *
 * 只改产品外壳的 CSS 变量，不碰任何业务数据、求解、Validator 或操纵逻辑。
 * 宽度记在 localStorage；沉浸式模式恢复 CSS 预设宽度，退出后恢复用户尺寸。
 */
import type { MouseEvent as ReactMouseEvent, PointerEvent as ReactPointerEvent } from 'react'

export type RailKey = 'left' | 'right'

const DEFAULT: Record<RailKey, number> = { left: 280, right: 320 }
// UI V1 1100 视口右栏默认 240px，故下限同步为 240；拖拽仍受 220–420 / 240–480 约束。
const MIN: Record<RailKey, number> = { left: 220, right: 240 }
const MAX: Record<RailKey, number> = { left: 420, right: 480 }
const STORAGE_KEY: Record<RailKey, string> = {
  left: 'wb3.railLeft',
  right: 'wb3.railRight',
}
const VAR_NAME: Record<RailKey, string> = {
  left: '--wb3-rail-left',
  right: '--wb3-rail-right',
}

function clamp(value: number, key: RailKey): number {
  return Math.max(MIN[key], Math.min(MAX[key], Math.round(value)))
}

function shellOf(target: HTMLElement): HTMLElement | null {
  return target.closest<HTMLElement>('.wb3')
}

/** 退出沉浸式时恢复用户保存的宽度；进入沉浸式时移除覆盖，让 CSS 预设生效。 */
export function applySavedRails(enabled: boolean): void {
  const root = shellOf(document.body) ?? document.querySelector<HTMLElement>('.wb3')
  if (!root) return
  if (!enabled) {
    root.style.removeProperty(VAR_NAME.left)
    root.style.removeProperty(VAR_NAME.right)
    return
  }
  ;(['left', 'right'] as const).forEach((key) => {
    const saved = Number(window.localStorage.getItem(STORAGE_KEY[key]))
    if (Number.isFinite(saved) && saved > 0) {
      root.style.setProperty(VAR_NAME[key], `${clamp(saved, key)}px`)
    }
  })
}

/** 开始拖拽分隔条：左栏向右拖变宽，右栏向左拖变宽。 */
export function startRailResize(event: ReactPointerEvent<HTMLDivElement>, key: RailKey): void {
  event.preventDefault()
  const handle = event.currentTarget
  const root = shellOf(handle)
  if (!root) return

  const startX = event.clientX
  const startWidth = Number.parseFloat(getComputedStyle(root).getPropertyValue(VAR_NAME[key])) || DEFAULT[key]
  const previousCursor = document.body.style.cursor
  const previousSelect = document.body.style.userSelect

  handle.setPointerCapture?.(event.pointerId)
  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'

  const onMove = (move: PointerEvent): void => {
    const delta = key === 'left' ? move.clientX - startX : startX - move.clientX
    const next = clamp(startWidth + delta, key)
    root.style.setProperty(VAR_NAME[key], `${next}px`)
  }

  const finish = (): void => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', finish)
    window.removeEventListener('pointercancel', finish)
    handle.releasePointerCapture?.(event.pointerId)
    document.body.style.cursor = previousCursor
    document.body.style.userSelect = previousSelect
    const finalWidth = Number.parseFloat(getComputedStyle(root).getPropertyValue(VAR_NAME[key])) || startWidth
    window.localStorage.setItem(STORAGE_KEY[key], String(clamp(finalWidth, key)))
  }

  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', finish)
  window.addEventListener('pointercancel', finish)
}

/** 双击分隔条复位：移除用户覆盖，回到当前视口的响应式默认宽度。 */
export function resetRail(event: ReactMouseEvent<HTMLDivElement>, key: RailKey): void {
  event.preventDefault()
  const root = shellOf(event.currentTarget)
  if (!root) return
  root.style.removeProperty(VAR_NAME[key])
  window.localStorage.removeItem(STORAGE_KEY[key])
}
