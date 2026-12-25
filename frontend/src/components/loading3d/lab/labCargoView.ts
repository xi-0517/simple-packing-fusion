/**
 * 实验室 · 货物明细池（纯函数）
 *
 * 数据来源只有一个：解析结果里的**逐包装**记录（`package_id` 唯一）。这里不
 * 重新计算件数，也不把商品数量（PCS）当包装数——箱单上 `包装件数` 已经在解析
 * 阶段展开成 N 条包装记录，池子里有几行就是几件货。
 *
 * 分组只用于"看"，拖动对象永远是具体包装。
 *
 * 缺数据一律显示"待确认"，不猜：
 *   · 没有三维尺寸 → 不可进入物理操作（模型不能凭空长出来）；
 *   · 没有重量 / 只有净重 → 显示待确认，不按毛重使用。
 */

import type { LabCargoState } from './labSession.ts'

export type PoolRow = {
  id: string
  name: string
  length_mm: number | null
  width_mm: number | null
  height_mm: number | null
  weight_kg: number | null
  /** 重量的口径说明（毛重/净重/未标），缺失时"待确认"。 */
  weight_label: string
  weight_known: boolean
  packaging_type: string | null
  state: LabCargoState
  /** 三维尺寸齐全才允许进入物理操作。 */
  has_geometry: boolean
  /** 解析阶段记录的疑点（缺尺寸、净重待确认等），原样展示。 */
  issues: Array<{ code: string; message: string }>
  can_rotate: boolean
  max_stack_layers: number | null
  spec: string
}

export type PoolGroup = {
  key: string
  name: string
  rows: PoolRow[]
  total: number
  placed: number
  available: number
  /** 组内规格一致时给一个规格串，不一致标"多规格"。 */
  spec: string
}

const STATUS_LABEL: Record<LabCargoState, string> = {
  AVAILABLE: '待装',
  SELECTED: '已选中',
  RESERVED: '操作中',
  HELD: '操作中',
  FALLING: '落体中',
  LAB_PLACED: '已放置',
  STAGED_OUTSIDE: '柜外暂存',
  RETURNED: '待装',
}

/** "还没进布局"的状态：选中只代表看属性，仍然算待装。 */
export function isPendingState(state: LabCargoState): boolean {
  return state === 'AVAILABLE' || state === 'SELECTED' || state === 'RETURNED'
}

export function statusLabel(state: LabCargoState): string {
  return STATUS_LABEL[state] ?? state
}

export function isBusyState(state: LabCargoState): boolean {
  return state === 'RESERVED' || state === 'HELD' || state === 'FALLING'
}

function num(value: unknown): number | null {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? n : null
}

/** 一条解析包装记录 → 货物池行。字段名以解析输出为准（不是另造一套）。 */
export function packageRow(raw: Record<string, unknown>,
  state: LabCargoState = 'AVAILABLE'): PoolRow | null {
  const id = String(raw.package_id ?? raw.cargo_id ?? '')
  if (!id) return null
  const length = num(raw.length_mm)
  const width = num(raw.width_mm)
  const height = num(raw.height_mm)
  const hasGeometry = length !== null && width !== null && height !== null
    && raw.has_geometry !== false
  const name = String(raw.cargo_name ?? raw.description ?? id)
  const issues = Array.isArray(raw.issues)
    ? (raw.issues as Array<Record<string, unknown>>)
      .map((i) => ({ code: String(i.code ?? ''), message: String(i.message ?? '') }))
      .filter((i) => i.code || i.message)
    : []
  const weightKnown = raw.weight_known !== false && raw.weight_kg != null
  const weightLabel = raw.weight_semantics_label
    ? String(raw.weight_semantics_label)
    : weightKnown ? '重量已给' : '待确认'
  const spec = hasGeometry ? `${length}×${width}×${height}` : '尺寸待确认'
  return {
    id,
    name,
    length_mm: length,
    width_mm: width,
    height_mm: height,
    weight_kg: raw.weight_kg != null ? Number(raw.weight_kg) : null,
    weight_label: weightLabel,
    weight_known: Boolean(weightKnown),
    packaging_type: raw.package_type ? String(raw.package_type) : null,
    state,
    has_geometry: hasGeometry,
    issues,
    can_rotate: raw.can_rotate_90 !== false,
    max_stack_layers: raw.max_stack_layers != null ? Number(raw.max_stack_layers) : null,
    spec,
  }
}

/** 同一货名下规格是否完全一致（用于分组标题）。 */
function groupSpec(rows: PoolRow[]): string {
  const specs = new Set(rows.map((r) => r.spec))
  return specs.size === 1 ? [...specs][0] : '多规格'
}

export function buildPool(rawPackages: Array<Record<string, unknown>>,
  states: Record<string, LabCargoState>): PoolGroup[] {
  const groups = new Map<string, PoolGroup>()
  for (const raw of rawPackages) {
    const row = packageRow(raw, states[String(raw.package_id ?? raw.cargo_id ?? '')] ?? 'AVAILABLE')
    if (!row) continue
    const key = row.name
    let group = groups.get(key)
    if (!group) {
      group = { key, name: row.name, rows: [], total: 0, placed: 0, available: 0, spec: '' }
      groups.set(key, group)
    }
    group.rows.push(row)
  }
  for (const group of groups.values()) {
    group.total = group.rows.length
    group.placed = group.rows.filter((r) => r.state === 'LAB_PLACED').length
    group.available = group.rows.filter((r) => isPendingState(r.state)).length
    group.spec = groupSpec(group.rows)
  }
  return [...groups.values()]
}

export type PoolFilter = 'all' | 'available' | 'busy' | 'placed'

export function filterPool(groups: PoolGroup[], query: string,
  filter: PoolFilter): PoolGroup[] {
  const q = query.trim().toLowerCase()
  return groups
    .map((g) => {
      const rows = g.rows.filter((r) => {
        if (filter === 'available' && !isPendingState(r.state)) return false
        if (filter === 'busy' && !isBusyState(r.state)) return false
        if (filter === 'placed' && r.state !== 'LAB_PLACED') return false
        if (!q) return true
        return r.name.toLowerCase().includes(q)
          || r.id.toLowerCase().includes(q)
          || r.spec.toLowerCase().includes(q)
          || (r.packaging_type ?? '').toLowerCase().includes(q)
      })
      if (!rows.length) return null
      const placed = rows.filter((r) => r.state === 'LAB_PLACED').length
      const available = rows.filter((r) => isPendingState(r.state)).length
      return { ...g, rows, total: rows.length, placed, available }
    })
    .filter((g): g is PoolGroup => g !== null)
}

/** 池子总计（界面顶部读数）。 */
export function poolTotals(groups: PoolGroup[]): {
  total: number; placed: number; available: number; busy: number
} {
  let total = 0
  let placed = 0
  let available = 0
  let busy = 0
  for (const g of groups) {
    for (const r of g.rows) {
      total += 1
      if (r.state === 'LAB_PLACED') placed += 1
      else if (isBusyState(r.state)) busy += 1
      // 缺尺寸的包装进不了物理操作，不能算进"可取用"里误导用户。
      else if (r.has_geometry) available += 1
    }
  }
  return { total, placed, available, busy }
}
