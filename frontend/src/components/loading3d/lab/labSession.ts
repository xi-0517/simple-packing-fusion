/**
 * 三维物理操控实验室 · 会话状态（纯函数）
 *
 * 实验室的核心承诺是**不污染正式方案**。做法不是"小心一点"，而是把实验
 * 数据装在一个独立对象里：`LabSession`。它初始化时从正式快照**拷贝**一份
 * 布局，之后所有移动/下落/放置都只写这份拷贝；退出即丢弃。
 *
 * 这里没有网络调用、没有 Plan、没有 `plan_hash`。实验室甚至不知道正式方案
 * 的版本号，因此不存在"误写正式库"的路径。
 */

import type { LabBox, LabInterior } from './labMath.ts'
import type { LabStaged } from './labStaging.ts'

export type LabCargoState =
  | 'AVAILABLE'   // 可取用
  | 'SELECTED'    // 仅被选中（看属性），没有生成任何三维活动对象
  | 'RESERVED'    // 已被抓起（预检通过，正在跟随鼠标）
  | 'HELD'        // 悬浮中
  | 'FALLING'     // 下落中
  | 'LAB_PLACED'  // 已放进实验布局
  /**
   * 已拖出柜体、放在**柜外操作暂存区**。
   *
   * 必须与 RETURNED 严格区分：RETURNED 是"回到待装栏清单行"，货在三维场景里
   * 不存在了；STAGED_OUTSIDE 是"货还在场景里、有真实尺寸和位置、可以再抓"。
   * 把两者合并会导致用户把货挪到一边后，货从场景里消失且计数错乱。
   */
  | 'STAGED_OUTSIDE'
  | 'RETURNED'    // 失败/取消，已归还

/**
 * 「选中」必须是一个独立状态，不能拿 focusId 代替。
 *
 * 单击货物池只表达"我要看这件"，如果把它做成 grab，就会走到自动寻位 →
 * 自动落位那条老路上去。SELECTED 不占用手上的名额、不参与空间预检、不进
 * placements，因此"选中"永远是零副作用。
 */

export type LabCargo = {
  id: string
  name: string
  length_mm: number
  width_mm: number
  height_mm: number
  mass_kg: number
  /**
   * 重量口径（weight_semantics 类）：gross / line_total_gross / net /
   * line_total_net / package_total_unlabelled / estimated / missing。
   * 缺省按未标注处理——绝不能因为字段缺失就想当然当成已确认毛重。
   */
  weight_semantics: string
  /** 允许水平旋转 90° 参与空间搜索。 */
  canRotate: boolean
}

export type LabPlacement = LabBox & {
  name?: string
  mass_kg?: number
  weight_semantics?: string
  rotated?: boolean
  /** 落地后的几何/业务结论，仅供实验展示，不代表正式方案。 */
  landing?: {
    contactIds: string[]
    onFloor: boolean
    supportRatio: number
    status: 'CANDIDATE' | 'NO_SUPPORT' | 'GEOMETRY_INVALID'
    note: string
  }
}

export type LabSession = {
  /** 实验会话号：每次进入/重置都换新的，用于丢弃过期的异步结果。 */
  id: string
  slot: number
  code: string
  interior: LabInterior
  /** 进入实验那一刻的布局（重置用），不可变。 */
  baseline: LabPlacement[]
  /** 当前实验布局。 */
  placements: LabPlacement[]
  /**
   * 柜外操作暂存区的货物（**不是**柜内 Placement，**不是**待装栏行）。
   *
   * 与 `placements` 分数组存放，是为了让"在柜内还是在柜外"由**数据归属**决定，
   * 而不是靠坐标数值是否越界判断——后者一旦相机或柜型变化就会误判。
   */
  staged: LabStaged[]
  /** 尚未放进实验布局的货物。 */
  pool: LabCargo[]
  states: Record<string, LabCargoState>
  log: Array<{ at: number; text: string }>
  /**
   * 快照栈（旧的在前）。
   *
   * 为什么必须存"整份布局"而不是"被抽走的那一件"：抽出会触发级联下落，别的
   * 货物高度也变了。撤销只把那件放回原位，剩下的货还停在落下的地方——那就不
   * 是撤销，是把布局改得更乱。所以每一步都存全量。
   */
  history: LabSnapshot[]
  /** 撤销后暂存的状态，供"恢复"使用。任何新操作都会清空它。 */
  future: LabSnapshot[]
}

export type LabSnapshot = {
  label: string
  at: number
  placements: LabPlacement[]
  staged: LabStaged[]
  pool: LabCargo[]
  states: Record<string, LabCargoState>
}

/** 快照深度上限：够覆盖一轮操作，又不至于把内存吃满。 */
export const MAX_HISTORY = 30

function num(value: unknown, fallback = 0): number {
  const n = Number(value)
  return Number.isFinite(n) ? n : fallback
}

/** 从快照 coords 读出一件实验货物（尺寸取占位口径，已是旋转后的值）。 */
export function placementFromCoord(raw: Record<string, unknown>): LabPlacement | null {
  const id = String(raw.cargo_id ?? raw.package_id ?? '')
  if (!id) return null
  const length = num(raw.length_mm)
  const width = num(raw.width_mm)
  const height = num(raw.height_mm)
  if (length <= 0 || width <= 0 || height <= 0) return null
  return {
    id,
    name: raw.cargo_name ? String(raw.cargo_name) : undefined,
    x: num(raw.x), y: num(raw.y), z: num(raw.z),
    length_mm: length, width_mm: width, height_mm: height,
    mass_kg: num(raw.mass_kg ?? raw.gross_weight_kg),
    weight_semantics: String(
      raw.mass_basis ?? raw.weight_semantics
      ?? (raw.gross_weight_kg != null ? 'gross' : 'package_total_unlabelled'),
    ),
    rotated: Boolean(raw.rotated),
  }
}

/** 从解析结果读出一件待装货物。字段名在不同来源里不完全一致，逐个兜。 */
export function cargoFromPackage(raw: Record<string, unknown>): LabCargo | null {
  const id = String(raw.cargo_id ?? raw.package_id ?? '')
  if (!id) return null
  const length = num(raw.length_mm ?? raw.length)
  const width = num(raw.width_mm ?? raw.width)
  const height = num(raw.height_mm ?? raw.height)
  if (length <= 0 || width <= 0 || height <= 0) return null
  return {
    id,
    name: String(raw.cargo_name ?? raw.name ?? raw.package_name ?? id),
    length_mm: length, width_mm: width, height_mm: height,
    mass_kg: num(raw.gross_weight_kg ?? raw.mass_kg ?? raw.weight_kg),
    weight_semantics: String(
      raw.weight_semantics ?? raw.mass_basis
      ?? (raw.gross_weight_kg != null ? 'gross' : 'package_total_unlabelled'),
    ),
    canRotate: raw.can_rotate_90 !== false && raw.can_rotate !== false,
  }
}

export function createLabSession(input: {
  id: string
  slot: number
  code: string
  interior: LabInterior
  coords: Array<Record<string, unknown>>
  packages: Array<Record<string, unknown>>
}): LabSession {
  const baseline: LabPlacement[] = []
  for (const raw of input.coords) {
    const p = placementFromCoord(raw)
    if (p) baseline.push(p)
  }
  const taken = new Set(baseline.map((p) => p.id))
  const pool: LabCargo[] = []
  for (const raw of input.packages) {
    const c = cargoFromPackage(raw)
    if (!c || taken.has(c.id) || pool.some((p) => p.id === c.id)) continue
    pool.push(c)
  }
  const states: Record<string, LabCargoState> = {}
  for (const p of baseline) states[p.id] = 'LAB_PLACED'
  for (const c of pool) states[c.id] = 'AVAILABLE'

  return {
    id: input.id,
    slot: input.slot,
    code: input.code,
    interior: input.interior,
    baseline: baseline.map((p) => ({ ...p })),
    placements: baseline.map((p) => ({ ...p })),
    staged: [],
    pool,
    states,
    log: [{ at: Date.now(), text: `实验会话建立：${input.code} · 已有 ${baseline.length} 件 · 待装 ${pool.length} 件` }],
    history: [],
    future: [],
  }
}

/** 当前状态做成一份快照（不放进栈，供内部复用）。 */
function capture(session: LabSession, label: string): LabSnapshot {
  return {
    label,
    at: Date.now(),
    placements: session.placements.map((p) => ({ ...p, landing: p.landing ? { ...p.landing } : undefined })),
    staged: session.staged.map((s) => ({ ...s })),
    pool: session.pool.map((c) => ({ ...c })),
    states: { ...session.states },
  }
}

/**
 * 在某次操作**之前**调用：把"现在"压进 history。
 *
 * 只压状态，不改 placements——调用方拿到返回值后再做真正的修改。
 * 任何新操作都会清空 future（标准的撤销/恢复语义）。
 */
export function snapshotOf(session: LabSession, label: string): LabSession {
  const history = [...session.history, capture(session, label)].slice(-MAX_HISTORY)
  return { ...session, history, future: [] }
}

/** 撤销：恢复到上一个快照，并把当前状态推到 future。 */
export function undoSession(session: LabSession, newId: string): {
  session: LabSession; label: string | null
} {
  const last = session.history[session.history.length - 1]
  if (!last) return { session, label: null }
  const future = [...session.future, capture(session, last.label)].slice(-MAX_HISTORY)
  return {
    label: last.label,
    session: {
      ...session,
      id: newId,
      placements: last.placements.map((p) => ({ ...p })),
      staged: (last.staged ?? []).map((s) => ({ ...s })),
      pool: last.pool.map((c) => ({ ...c })),
      states: { ...last.states },
      history: session.history.slice(0, -1),
      future,
      log: [...session.log, { at: Date.now(), text: `已撤销：${last.label}` }].slice(-50),
    },
  }
}

/** 恢复：把最近一次撤销掉的状态再拿回来。 */
export function redoSession(session: LabSession, newId: string): {
  session: LabSession; label: string | null
} {
  const next = session.future[session.future.length - 1]
  if (!next) return { session, label: null }
  return {
    label: next.label,
    session: {
      ...session,
      id: newId,
      placements: next.placements.map((p) => ({ ...p })),
      staged: (next.staged ?? []).map((s) => ({ ...s })),
      pool: next.pool.map((c) => ({ ...c })),
      states: { ...next.states },
      history: [...session.history, capture(session, next.label)].slice(-MAX_HISTORY),
      future: session.future.slice(0, -1),
      log: [...session.log, { at: Date.now(), text: `已恢复：${next.label}` }].slice(-50),
    },
  }
}

export function canUndo(session: LabSession): boolean {
  return session.history.length > 0
}

export function canRedo(session: LabSession): boolean {
  return session.future.length > 0
}

/**
 * 箱单（packages）变化后，把会话里的待装池同步过来。
 *
 * 为什么必须有这个：`createLabSession` 用 `useState` 的惰性初始化，**只在挂载
 * 那一次**读 packages。而页面上的解析结果可能晚到，也可能被重新解析（重新解析
 * 后 `package_id` 会重新编号）。不同步的结果是：池子按新箱单列出 30 行，会话池
 * 里还是旧 id —— 于是点哪件都提示「当前不可取用」，用户看到的就是"很多货物不
 * 可取用"，其实一件都不缺，只是两边不是同一份清单。
 *
 * 同步规则（不能用 createLabSession 重建，那会丢掉已放置的布局）：
 *   · 已进入实验布局的件不进池，状态恒为 LAB_PLACED；
 *   · 新出现的件进池，默认 AVAILABLE；
 *   · 已经在池里的件保留原状态（SELECTED / RESERVED / HELD / RETURNED），
 *     否则用户手里的那件会在同步瞬间被"放回"池子；
 *   · 新箱单里已经不存在的件从 states 里删掉，不留幽灵条目。
 */
export function refreshPool(session: LabSession,
  packages: Array<Record<string, unknown>>): LabSession {
  const placedIds = new Set(session.placements.map((p) => p.id))
  // 暂存货物也算"已经离开待装栏"，否则重新解析箱单后它会同时出现在池里和暂存区，
  // 变成两件同 id 的货。
  const stagedIds = new Set((session.staged ?? []).map((s) => s.id))
  const pool: LabCargo[] = []
  const seen = new Set<string>()
  for (const raw of packages) {
    const c = cargoFromPackage(raw)
    if (!c || placedIds.has(c.id) || stagedIds.has(c.id) || seen.has(c.id)) continue
    seen.add(c.id)
    pool.push(c)
  }
  const states: Record<string, LabCargoState> = {}
  for (const id of placedIds) states[id] = 'LAB_PLACED'
  for (const id of stagedIds) states[id] = 'STAGED_OUTSIDE'
  for (const c of pool) {
    const prev = session.states[c.id]
    states[c.id] = prev && prev !== 'LAB_PLACED' && prev !== 'STAGED_OUTSIDE' ? prev : 'AVAILABLE'
  }
  return { ...session, pool, states }
}

/** 抓起一件货：从池里挪到 RESERVED，返回新的池（不修改入参）。 */
export function reserveCargo(session: LabSession, cargoId: string): {
  session: LabSession; cargo: LabCargo | null; error?: string
} {
  const state = session.states[cargoId]
  const cargo = session.pool.find((c) => c.id === cargoId) ?? null
  if (!cargo) {
    return { session, cargo: null, error: `${cargoId} 已经不在待装池里` }
  }
  if (state === 'RESERVED' || state === 'HELD' || state === 'FALLING') {
    return { session, cargo: null, error: `${cargoId} 已被抓起，不能重复取用` }
  }
  return {
    session: {
      ...session,
      states: { ...session.states, [cargoId]: 'RESERVED' },
      log: [...session.log, { at: Date.now(), text: `${cargoId} 已预留（RESERVED）` }].slice(-50),
    },
    cargo,
  }
}

export function setCargoState(session: LabSession, cargoId: string, state: LabCargoState): LabSession {
  return { ...session, states: { ...session.states, [cargoId]: state } }
}

/**
 * 选中一件货物：只改状态标签，不搬动任何东西。
 *
 * 同时把"上一件被选中的"退回 AVAILABLE，保证任何时候最多一个 SELECTED——
 * 否则点过十行就有十行亮着，用户分不清系统到底认的是哪一件。
 */
export function selectCargo(session: LabSession, cargoId: string): LabSession {
  const states: Record<string, LabCargoState> = { ...session.states }
  for (const [id, st] of Object.entries(states)) {
    if (id !== cargoId && st === 'SELECTED') states[id] = 'AVAILABLE'
  }
  if (!(cargoId in states)) return session
  states[cargoId] = 'SELECTED'
  return { ...session, states }
}

/** 取消选中：SELECTED → AVAILABLE，其它状态原样不动。 */
export function clearSelection(session: LabSession): LabSession {
  const states: Record<string, LabCargoState> = { ...session.states }
  let changed = false
  for (const [id, st] of Object.entries(states)) {
    if (st === 'SELECTED') { states[id] = 'AVAILABLE'; changed = true }
  }
  return changed ? { ...session, states } : session
}

/** 取消/失败：把货还回池里，ID 与尺寸原样保留。 */
export function returnCargo(session: LabSession, cargoId: string): LabSession {
  const cargo = session.pool.find((c) => c.id === cargoId)
  const staged = (session.staged ?? []).find((s) => s.id === cargoId)
  const fromPlacement = session.placements.filter((p) => p.id === cargoId).map(toPoolCargo)
  // 暂存货也要能直接移回待装栏（不必先进柜再拖出来）。
  const fromStaged = staged ? [stagedToCargo(staged)] : []
  return {
    ...session,
    placements: session.placements.filter((p) => p.id !== cargoId),
    staged: (session.staged ?? []).filter((s) => s.id !== cargoId),
    pool: cargo ? session.pool : [...session.pool, ...fromPlacement, ...fromStaged],
    states: { ...session.states, [cargoId]: 'RETURNED' },
    log: [...session.log, { at: Date.now(), text: `${cargoId} 已归还实验货物栏` }].slice(-50),
  }
}

function toPoolCargo(p: LabPlacement): LabCargo {
  return {
    id: p.id, name: p.name ?? p.id,
    length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
    mass_kg: p.mass_kg ?? 0,
    weight_semantics: p.weight_semantics ?? 'package_total_unlabelled',
    canRotate: true,
  }
}

/** 落地成功：写进实验布局，并从待装池与暂存区移除。 */
export function commitPlacement(session: LabSession, placed: LabPlacement): LabSession {
  const exists = session.placements.some((p) => p.id === placed.id)
  return {
    ...session,
    placements: exists
      ? session.placements.map((p) => (p.id === placed.id ? placed : p))
      : [...session.placements, placed],
    staged: (session.staged ?? []).filter((s) => s.id !== placed.id),
    pool: session.pool.filter((c) => c.id !== placed.id),
    states: { ...session.states, [placed.id]: 'LAB_PLACED' },
    log: [...session.log, {
      at: Date.now(),
      text: `${placed.id} 实验落位 X${Math.round(placed.x)} / Y${Math.round(placed.y)} / Z${Math.round(placed.z)}`,
    }].slice(-50),
  }
}

/** 只更新位姿，不入池不出池（拖动已放置货物时用）。 */
export function movePlacement(session: LabSession, placed: LabPlacement): LabSession {
  return {
    ...session,
    placements: session.placements.map((p) => (p.id === placed.id ? placed : p)),
  }
}

/**
 * 柜内 → 柜外暂存区。
 *
 * 语义要点：**这是"移出柜内"，不是"归还待装栏"**。柜内 Placement 消失，
 * 但货物仍以真实尺寸存在于三维场景里（staged），可以再抓回来。
 *
 * 这里**不**做级联：级联由调用方在提交后统一跑（`labGravity`），因为一次
 * 拖出可能同时改变支撑链，必须在一个事务里算完再落快照。
 */
export function stageOut(session: LabSession,
  staged: LabStaged): LabSession {
  return {
    ...session,
    placements: session.placements.filter((p) => p.id !== staged.id),
    staged: [...(session.staged ?? []).filter((s) => s.id !== staged.id), staged],
    pool: session.pool.filter((c) => c.id !== staged.id),
    states: { ...session.states, [staged.id]: 'STAGED_OUTSIDE' },
    log: [...session.log, {
      at: Date.now(),
      text: `${staged.id} 已移到柜外暂存区（${Math.round(staged.sx)}, ${Math.round(staged.sy)} mm）`,
    }].slice(-50),
  }
}

/** 只更新暂存位置（在暂存区内挪动，或抓起来又放回）。 */
export function moveStaged(session: LabSession, staged: LabStaged): LabSession {
  return {
    ...session,
    staged: (session.staged ?? []).map((s) => (s.id === staged.id ? staged : s)),
  }
}

/** 暂存货物转成可渲染/可提交的占位（世界坐标由调用方补）。 */
export function stagedToCargo(s: LabStaged): LabCargo {
  return {
    id: s.id, name: s.name,
    length_mm: s.length_mm, width_mm: s.width_mm, height_mm: s.height_mm,
    mass_kg: s.mass_kg,
    weight_semantics: s.weight_semantics ?? 'package_total_unlabelled',
    canRotate: true,
  }
}

/** 重置到进入实验那一刻的布局。 */
export function resetSession(session: LabSession, newId: string): LabSession {
  const states: Record<string, LabCargoState> = {}
  for (const p of session.baseline) states[p.id] = 'LAB_PLACED'
  // 重置要把"实验期间放进来的、基线里没有的货"收回池里，否则它会随着布局
  // 一起消失——货不能凭空少一件。暂存区的货同理，必须一起回收。
  const baseIds = new Set(session.baseline.map((p) => p.id))
  const extras = session.placements.filter((p) => !baseIds.has(p.id)).map(toPoolCargo)
  const pool = [...session.pool]
  for (const c of extras) if (!pool.some((p) => p.id === c.id)) pool.push(c)
  for (const s of session.staged ?? []) {
    if (!pool.some((p) => p.id === s.id)) pool.push(stagedToCargo(s))
  }
  for (const c of pool) states[c.id] = 'AVAILABLE'
  return {
    ...session,
    id: newId,
    placements: session.baseline.map((p) => ({ ...p })),
    staged: [],
    pool,
    states,
    log: [{ at: Date.now(), text: '实验已重置到初始布局' }],
  }
}

/** 清空实验布局：全部货物回到待装池。正式方案不受影响。 */
export function clearSession(session: LabSession, newId: string): LabSession {
  const all = [
    ...session.placements.map(toPoolCargo),
    ...(session.staged ?? []).map(stagedToCargo),
    ...session.pool,
  ]
  const uniq: LabCargo[] = []
  for (const c of all) if (!uniq.some((u) => u.id === c.id)) uniq.push(c)
  const states: Record<string, LabCargoState> = {}
  for (const c of uniq) states[c.id] = 'AVAILABLE'
  return {
    ...session,
    id: newId,
    placements: [],
    staged: [],
    pool: uniq,
    states,
    log: [{ at: Date.now(), text: '实验布局已清空，货物全部回到待装池' }],
  }
}
