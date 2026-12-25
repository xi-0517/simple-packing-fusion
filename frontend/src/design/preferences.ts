/**
 * Design System 2.0 — 用户工作偏好（Stage 0.5）
 *
 * 仅保存"视觉/交互偏好"，不保存任何业务状态；与 lab/ 的会话态（刷新即丢、零 localStorage）
 * 完全隔离。偏好存 localStorage，冷启动时同步注入 <html> data 属性，避免首帧闪烁。
 */

export type V3Theme = 'light' | 'dark'

export interface ViewPreferences {
  theme: V3Theme
  reduceMotion: boolean
  grid: boolean
  highlightStrength: number // 0..1，辅助高亮强度
}

const STORAGE_KEY = 'v3.view_preferences'

const DEFAULT_PREFS: ViewPreferences = {
  theme: 'light',
  reduceMotion: false,
  grid: false,
  highlightStrength: 0.16,
}

function clamp01(n: number): number {
  if (!Number.isFinite(n)) return DEFAULT_PREFS.highlightStrength
  return Math.min(1, Math.max(0, n))
}

export function loadPreferences(): ViewPreferences {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return { ...DEFAULT_PREFS }
    const obj = JSON.parse(raw) as Partial<ViewPreferences>
    return {
      theme: obj.theme === 'dark' ? 'dark' : 'light',
      reduceMotion: obj.reduceMotion === true,
      grid: obj.grid === true,
      highlightStrength: clamp01(
        typeof obj.highlightStrength === 'number' ? obj.highlightStrength : DEFAULT_PREFS.highlightStrength,
      ),
    }
  } catch {
    return { ...DEFAULT_PREFS }
  }
}

export function savePreferences(prefs: ViewPreferences): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs))
  } catch {
    // 存储不可用时静默降级：偏好仅作用于当前会话，不影响业务功能。
  }
}

/** 把偏好写入 <html> 属性与 CSS 变量；Token 与三维场景共用同一来源。 */
export function applyPreferences(prefs: ViewPreferences): void {
  const root = document.documentElement
  root.setAttribute('data-v3-theme', prefs.theme)
  root.setAttribute('data-v3-reduce-motion', prefs.reduceMotion ? '1' : '0')
  root.setAttribute('data-v3-grid', prefs.grid ? 'on' : 'off')
  root.style.setProperty('--ds-highlight-strength', String(prefs.highlightStrength))
  // 通知 antd ConfigProvider 切换算法；Token 与组件库共用同一偏好来源，避免两套主题。
  root.dispatchEvent(new CustomEvent<ViewPreferences>('v3:prefschange', { detail: prefs }))
}
