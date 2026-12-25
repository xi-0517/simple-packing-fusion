/**
 * V5.6.1 · 版本化浏览器本地布局配置。
 * 仅保存布局结构（panel ID、分组、尺寸权重、隐藏状态、活动 Tab、版本），
 * 严禁写入箱单数据、客户信息或任何业务敏感内容。
 */
import type { SerializedDockview } from 'dockview-react'

export const LAYOUT_SCHEMA_VERSION = 1
export const WORKSPACE_VERSION = 'v5.6.1'
export const CORE_PANEL_ID = 'viewport-3d'
export const PANEL_IDS = ['cargo-dock', CORE_PANEL_ID, 'inspector', 'diagnostics'] as const
export type PanelId = (typeof PANEL_IDS)[number]

export type StoredLayout = {
  version: number
  app: 'simple-packing-fusion'
  workspace: 'simple-packing'
  workspaceVersion: string
  savedAt: string
  dockview: SerializedDockview
  hiddenPanels: PanelId[]
  activeTab?: string
}

export function layoutStorageKey(userIdentity: string): string {
  // 按应用、用户身份、工作区版本隔离；userIdentity 仅作哈希后的短标识，不含明文邮箱。
  let hash = 0
  for (let i = 0; i < userIdentity.length; i += 1) {
    hash = ((hash << 5) - hash + userIdentity.charCodeAt(i)) | 0
  }
  const uid = (hash >>> 0).toString(36)
  return `v561.workbench.layout.${WORKSPACE_VERSION}.${uid}`
}

/** 校验序列化布局是否包含核心面板、结构完整且版本兼容。 */
export function isLayoutValid(raw: unknown): raw is StoredLayout {
  if (!raw || typeof raw !== 'object') return false
  const obj = raw as Partial<StoredLayout>
  if (obj.version !== LAYOUT_SCHEMA_VERSION) return false
  if (obj.app !== 'simple-packing-fusion' || obj.workspace !== 'simple-packing') return false
  if (obj.workspaceVersion !== WORKSPACE_VERSION) return false
  if (!obj.dockview || typeof obj.dockview !== 'object' || !obj.dockview.grid) return false
  const json = JSON.stringify(obj.dockview)
  if (!json.includes(CORE_PANEL_ID)) return false
  // 拒绝含序列化 React 元素（_owner）的历史布局，避免 fromJSON 恢复时渲染崩溃。
  if (json.includes('"_owner"')) return false
  if (!Array.isArray(obj.hiddenPanels)) return false
  if (obj.hiddenPanels.includes(CORE_PANEL_ID)) return false
  if (obj.hiddenPanels.some((id) => !(PANEL_IDS as readonly string[]).includes(id))) return false
  try {
    JSON.parse(json)
  } catch {
    return false
  }
  return true
}

export function loadStoredLayout(key: string): { layout: StoredLayout | null; invalid: boolean } {
  try {
    const text = window.localStorage.getItem(key)
    if (!text) return { layout: null, invalid: false }
    const parsed = JSON.parse(text)
    if (isLayoutValid(parsed)) return { layout: parsed, invalid: false }
    return { layout: null, invalid: true }
  } catch {
    return { layout: null, invalid: true }
  }
}

export function saveStoredLayout(key: string, data: {
  dockview: SerializedDockview
  hiddenPanels: PanelId[]
  activeTab?: string
}): StoredLayout {
  const stored: StoredLayout = {
    version: LAYOUT_SCHEMA_VERSION,
    app: 'simple-packing-fusion',
    workspace: 'simple-packing',
    workspaceVersion: WORKSPACE_VERSION,
    savedAt: new Date().toISOString(),
    dockview: data.dockview,
    hiddenPanels: data.hiddenPanels.filter((id) => id !== CORE_PANEL_ID),
    activeTab: data.activeTab,
  }
  window.localStorage.setItem(key, JSON.stringify(stored))
  return stored
}

export function clearStoredLayout(key: string): void {
  try { window.localStorage.removeItem(key) } catch { /* ignore */ }
}
