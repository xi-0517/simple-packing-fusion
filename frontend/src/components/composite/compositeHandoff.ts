/**
 * P3.1 — 组合编辑器 → 主工作台「组合货物」交接清单。
 *
 * 仅接受 UNITIZED_LOAD（物理组合单元，单一实体）。VIRTUAL_GROUP 是虚拟分组，
 * 不是已经固定的实体货物，任何路径都不得把它写进交接清单；这里在读、写两个
 * 入口都做过滤，避免上游误传。
 *
 * 存储仅用于跨页面草稿提示，不是权威数据：真正提交仍走主工作台 V351
 * parse-session amendment 与 Validator/confirm。
 */
export type CompositeHandoffEntry = {
  id: string
  name: string
  composite_kind: 'UNITIZED_LOAD'
  member_count: number
  total_count: number
  /** 服务端组合视图字段可能为 null（如纯单件物理单元无成员/未称重）。 */
  total_weight_kg: number | null
  envelope: Record<string, unknown> | {
    outer_length_mm?: number | null
    outer_width_mm?: number | null
    outer_height_mm?: number | null
  } | null
  unitized_spec: Record<string, unknown> | null
  version?: number | null
  added_at: string
}

const KEY = 'spf.composite.handoff'
const EVENT = 'spf:composite-handoff'

type HandoffInput = Omit<CompositeHandoffEntry, 'added_at'>

function isUnitized(value: unknown): value is CompositeHandoffEntry {
  if (!value || typeof value !== 'object') return false
  const item = value as Record<string, unknown>
  return item.composite_kind === 'UNITIZED_LOAD'
    && typeof item.id === 'string' && item.id.length > 0
}

export function readHandoff(): CompositeHandoffEntry[] {
  try {
    const raw = window.localStorage.getItem(KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw) as unknown
    if (!Array.isArray(parsed)) return []
    return parsed.filter(isUnitized)
  } catch {
    return []
  }
}

function writeHandoff(list: CompositeHandoffEntry[]) {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(list))
  } catch { /* private mode */ }
  try {
    window.dispatchEvent(new CustomEvent(EVENT))
  } catch { /* non-browser */ }
}

/** 只有 UNITIZED_LOAD 才会进入清单；重复 id 覆盖为最新版本。 */
export function addHandoff(entry: HandoffInput): CompositeHandoffEntry[] {
  const next: CompositeHandoffEntry = { ...entry, added_at: new Date().toISOString() }
  const list = readHandoff().filter((item) => item.id !== next.id)
  const merged = [next, ...list]
  writeHandoff(merged)
  return merged
}

export function removeHandoff(id: string): CompositeHandoffEntry[] {
  const next = readHandoff().filter((item) => item.id !== id)
  writeHandoff(next)
  return next
}

export function clearHandoff(): void {
  writeHandoff([])
}

export function subscribeHandoff(listener: (list: CompositeHandoffEntry[]) => void): () => void {
  const emit = () => listener(readHandoff())
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === KEY) emit()
  }
  window.addEventListener(EVENT, emit)
  window.addEventListener('storage', onStorage)
  return () => {
    window.removeEventListener(EVENT, emit)
    window.removeEventListener('storage', onStorage)
  }
}
