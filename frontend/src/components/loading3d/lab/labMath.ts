/**
 * 三维物理操控实验室 · 几何内核（纯函数，不依赖 Three.js 与 React）
 *
 * 这里只做四件事，而且全部是确定性的：
 *   1. `moveWithConstraints`  —— 带碰撞与边界约束的移动（分轴 Swept，防穿透）
 *   2. `firstContactZ`        —— 沿 Z 负方向第一次几何接触面的高度
 *   3. `resolveSnap`          —— 六面吸附（进入/退出双阈值迟滞）
 *   4. `simulateFall`         —— 固定步长的自由落体，落到首次接触为止
 *
 * 为什么不自己写一套尺寸/包围盒：所有尺寸都来自 `coords.occupancy()` 的
 * 占位口径（length_mm/width_mm 已是旋转后的值），这里只消费，不解释。
 *
 * 一个必须说清的边界：**几何接触不等于业务支撑**。本模块只回答"会不会撞、
 * 会不会穿、碰在哪"，承重/层数/客户 HARD 一律交给 `poseCheck.checkPose`
 * 做支撑比例参考、再由后端 Validator 定性。绝不让几何结果冒充装载合法。
 */

import { HEIGHT_EPS } from '../poseCheck.ts'

export type LabBox = {
  id: string
  x: number
  y: number
  z: number
  /** 当前朝向下的占位尺寸（旋转后的值，不再二次交换）。 */
  length_mm: number
  width_mm: number
  height_mm: number
}

export type LabInterior = {
  length_mm: number
  width_mm: number
  height_mm: number
}

/** 共面/共边不算重叠的容差（mm）。与 poseCheck 的 EPS 同一口径。 */
export const EPS = 0.5

export type Axis = 'x' | 'y' | 'z'
export type Blocked = { axis: Axis; dir: -1 | 1; byId: string | null }

export type MoveResult = {
  x: number
  y: number
  z: number
  blocked: Blocked[]
  /** 至少有一个轴被阻挡后仍保留了其余轴的分量（= 发生了表面滑动）。 */
  slid: boolean
}

function span(box: LabBox, axis: Axis): [number, number] {
  if (axis === 'x') return [box.x, box.x + box.length_mm]
  if (axis === 'y') return [box.y, box.y + box.width_mm]
  return [box.z, box.z + box.height_mm]
}

function size(box: LabBox, axis: Axis): number {
  return axis === 'x' ? box.length_mm : axis === 'y' ? box.width_mm : box.height_mm
}

function limitOf(interior: LabInterior, axis: Axis): number {
  return axis === 'x' ? interior.length_mm
    : axis === 'y' ? interior.width_mm : interior.height_mm
}

function overlaps1d(a0: number, a1: number, b0: number, b1: number): number {
  return Math.min(a1, b1) - Math.max(a0, b0)
}

/** 另外两个轴上是否有正面积交叠——只有这两轴都相交，才可能在这个轴上挡住。 */
function crossOverlap(a: LabBox, b: LabBox, axis: Axis): boolean {
  for (const other of (['x', 'y', 'z'] as Axis[])) {
    if (other === axis) continue
    const [a0, a1] = span(a, other)
    const [b0, b1] = span(b, other)
    if (overlaps1d(a0, a1, b0, b1) <= EPS) return false
  }
  return true
}

/**
 * 单轴连续位移：给定起点与期望位移，返回**不穿模**的最大可行位移。
 *
 * 不是"先走再看撞没撞"，而是直接算到首次接触位置——这就是 Swept AABB 在
 * 单轴上的闭式解：只需要看那些在本轴方向上挡在去路上的面。
 */
function sweepAxis(
  box: LabBox,
  axis: Axis,
  delta: number,
  others: LabBox[],
  interior: LabInterior,
): { allowed: number; hitId: string | null } {
  if (Math.abs(delta) < 1e-9) return { allowed: 0, hitId: null }
  const start = box[axis]
  const s = size(box, axis)
  const limit = limitOf(interior, axis)

  if (delta > 0) {
    let allowed = Math.min(delta, limit - (start + s))
    let hitId: string | null = null
    for (const o of others) {
      if (o.id === box.id) continue
      if (!crossOverlap(box, o, axis)) continue
      const gap = o[axis] - (start + s)
      if (gap >= -EPS && gap < allowed) {
        allowed = Math.max(0, gap)
        hitId = o.id
      }
    }
    if (allowed < delta && hitId === null) hitId = null // 撞的是柜壁
    return { allowed, hitId }
  }

  let allowed = Math.max(delta, -start)
  let hitId: string | null = null
  for (const o of others) {
    if (o.id === box.id) continue
    if (!crossOverlap(box, o, axis)) continue
    const gap = (o[axis] + size(o, axis)) - start // 负值：障碍在身后
    if (gap <= EPS && gap > allowed) {
      allowed = Math.min(0, gap)
      hitId = o.id
    }
  }
  return { allowed, hitId }
}

/**
 * 带约束的三轴移动。
 *
 * 逐轴推进（x → y → z），每轴都做 Sw ept：所以
 *   · 快速拖动不会一步跨过障碍（不存在"起点终点都合法、中间穿过"）；
 *   · 撞到东西只损失该轴的分量，其余轴照走 —— 这正是碰撞滑动；
 *   · 越界被夹在柜体内壁上，永远不会飞出去。
 *
 * 逐轴顺序是确定性的（x 先于 y），这比随机顺序更可复现；代价是在
 * 极端斜角下会略微偏向先走的那个轴，业务上可接受，测试里也按此断言。
 */
export function moveWithConstraints(
  box: LabBox,
  delta: { dx: number; dy: number; dz: number },
  others: LabBox[],
  interior: LabInterior,
): MoveResult {
  let current: LabBox = { ...box }
  const blocked: Blocked[] = []

  for (const axis of (['x', 'y', 'z'] as Axis[])) {
    const want = axis === 'x' ? delta.dx : axis === 'y' ? delta.dy : delta.dz
    if (Math.abs(want) < 1e-9) continue
    const { allowed, hitId } = sweepAxis(current, axis, want, others, interior)
    if (allowed !== 0) current = { ...current, [axis]: current[axis] + allowed }
    if (Math.abs(allowed - want) > 1e-6) {
      blocked.push({ axis, dir: want > 0 ? 1 : -1, byId: hitId })
    }
  }

  const movedOther = (['x', 'y', 'z'] as Axis[]).some((a) => {
    const want = a === 'x' ? delta.dx : a === 'y' ? delta.dy : delta.dz
    return Math.abs(current[a] - box[a]) > 1e-6 && Math.abs(current[a] - box[a] - want) > 1e-6
  })
  return { x: current.x, y: current.y, z: current.z, blocked, slid: blocked.length > 0 && movedOther }
}

/**
 * 从当前高度沿 Z 负方向下落，第一次碰到的东西。
 *
 * 只考虑 XY 投影真实重叠的对象，且只考虑顶面**不高于**当前箱底的对象（下落
 * 只能往下撞）。返回的是"箱底该停在哪"，不是业务允许的落点。
 *
 * 关键点：如果碰到的是一个不许承重的上层箱子，这里也必须停在它顶上。业务
 * 不允许 ≠ 可以穿过去继续掉。穿过去就成了"模型穿过阻挡物"，是本轮明令禁止
 * 的现象。
 */
export function firstContactZ(
  box: LabBox,
  others: LabBox[],
  floor = 0,
): { z: number; byId: string | null } {
  let z = Math.max(floor, Math.min(box.z, floor))
  let byId: string | null = null
  const bottom = box.z

  for (const o of others) {
    if (o.id === box.id) continue
    const dx = overlaps1d(box.x, box.x + box.length_mm, o.x, o.x + o.length_mm)
    const dy = overlaps1d(box.y, box.y + box.width_mm, o.y, o.y + o.width_mm)
    if (dx <= EPS || dy <= EPS) continue
    const top = o.z + o.height_mm
    if (top > bottom + EPS) continue // 在头顶，不挡下落
    if (top > z) { z = top; byId = o.id }
  }
  return { z, byId }
}

/** 当前位姿下与哪些箱子真实接触（面/边/角），以及是否落在柜底。 */
export function contactsOf(box: LabBox, others: LabBox[], floor = 0): {
  ids: string[]; onFloor: boolean
} {
  const ids: string[] = []
  for (const o of others) {
    if (o.id === box.id) continue
    const dx = overlaps1d(box.x, box.x + box.length_mm, o.x, o.x + o.length_mm)
    const dy = overlaps1d(box.y, box.y + box.width_mm, o.y, o.y + o.width_mm)
    const dz = overlaps1d(box.z, box.z + box.height_mm, o.z, o.z + o.height_mm)
    // 三个轴都"不脱离"才算贴着；有一个轴明显分开就不算接触。
    if (dx >= -EPS && dy >= -EPS && dz >= -EPS) ids.push(o.id)
  }
  return { ids, onFloor: Math.abs(box.z - floor) <= EPS }
}

// ---------------------------------------------------------------------------
// 六面吸附
// ---------------------------------------------------------------------------

export type SnapAxis = { axis: Axis; target: number; delta: number; face: string }
export type SnapActive = Partial<Record<Axis, { target: number; face: string }>>

/**
 * 六个自由度上所有可吸附的面：两侧柜壁 + 箱头/柜门 + 柜底/柜顶，
 * 以及每个障碍箱的左右/前后/上下表面。
 *
 * 只产出"贴上去"的目标坐标，不判断业务合法性——吸附完还要过碰撞与边界，
 * 这是本模块的调用者（控制器）的责任。
 */
export function snapCandidates(
  box: LabBox,
  others: LabBox[],
  interior: LabInterior,
): SnapAxis[] {
  const out: SnapAxis[] = []
  const push = (axis: Axis, target: number, face: string) => {
    const limit = limitOf(interior, axis) - size(box, axis)
    if (target < -EPS || target > limit + EPS) return
    const delta = target - box[axis]
    out.push({ axis, target, delta, face })
  }

  push('x', 0, '柜体·箱头侧壁')
  push('x', interior.length_mm - box.length_mm, '柜体·柜门侧壁')
  push('y', 0, '柜体·左侧壁')
  push('y', interior.width_mm - box.width_mm, '柜体·右侧壁')
  push('z', 0, '柜体·柜底')
  push('z', interior.height_mm - box.height_mm, '柜体·柜顶')

  for (const o of others) {
    if (o.id === box.id) continue
    push('x', o.x + o.length_mm, `${o.id}·右侧面`)
    push('x', o.x - box.length_mm, `${o.id}·左侧面`)
    push('y', o.y + o.width_mm, `${o.id}·后侧面`)
    push('y', o.y - box.width_mm, `${o.id}·前侧面`)
    push('z', o.z + o.height_mm, `${o.id}·顶面`)
    push('z', o.z - box.height_mm, `${o.id}·底面`)
  }
  return out
}

/**
 * 吸附迟滞。
 *
 * 进入阈值（ENTER）比退出阈值（EXIT）小，两个阈值之间保持"已吸附"状态。
 * 只有一个阈值时，箱子停在阈值边缘会因为一两毫米的抖动反复吸上/松开，
 * 手感是"发麻"，视觉上是闪烁。
 *
 * `active` 是上一帧的吸附状态，返回的新状态由调用方保存。
 */
export function resolveSnap(
  box: LabBox,
  candidates: SnapAxis[],
  active: SnapActive,
  opts: { enterMm: number; exitMm: number },
): { pose: { x: number; y: number; z: number }; active: SnapActive; faces: string[] } {
  const next: SnapActive = {}
  const pose = { x: box.x, y: box.y, z: box.z }
  const faces: string[] = []

  for (const axis of (['x', 'y', 'z'] as Axis[])) {
    const here = active[axis]
    const onAxis = candidates.filter((c) => c.axis === axis)
    if (!onAxis.length) continue

    if (here) {
      // 已吸附：只要还没拖出退出阈值，就一直贴着同一个面，不换目标。
      const still = onAxis.find((c) => c.face === here.face)
      const drift = still ? Math.abs(still.delta) : Infinity
      if (still && drift <= opts.exitMm) {
        next[axis] = { target: here.target, face: here.face }
        pose[axis] = here.target
        faces.push(here.face)
        continue
      }
    }
    const near = onAxis
      .filter((c) => Math.abs(c.delta) <= opts.enterMm)
      .sort((a, b) => Math.abs(a.delta) - Math.abs(b.delta))[0]
    if (near) {
      next[axis] = { target: near.target, face: near.face }
      pose[axis] = near.target
      faces.push(near.face)
    }
  }
  return { pose, active: next, faces }
}

// ---------------------------------------------------------------------------
// 自由落体
// ---------------------------------------------------------------------------

export type FallResult = {
  z: number
  landed: boolean
  byId: string | null
  steps: number
  /** 落地耗时（ms），用于动画时长与"是不是一瞬间"的断言。 */
  durationMs: number
}

/**
 * 固定步长的自由落体。
 *
 * 为什么不用 `z = dropZ(...)` 一步到位：那样下落是瞬移，看不到过程，也无法
 * 保证"落点就是首次接触面"。这里按固定步长积分，每步都用 `firstContactZ`
 * 夹一次，落到首次接触就停。
 *
 * 固定步长（默认 8ms）不随帧率变化，所以同样高度在 30fps 与 120fps 下落的
 * 轨迹一致——这是可复现的前提。
 */
export function simulateFall(
  box: LabBox,
  others: LabBox[],
  opts: {
    gravityMmS2?: number
    stepMs?: number
    maxMs?: number
    initialSpeedMmS?: number
    floor?: number
  } = {},
): FallResult {
  const g = opts.gravityMmS2 ?? 9800
  const stepMs = opts.stepMs ?? 8
  const maxMs = opts.maxMs ?? 10_000
  const floor = opts.floor ?? 0
  let vz = -(opts.initialSpeedMmS ?? 0) // mm/s，向下为负
  let z = box.z
  let steps = 0
  let landed = false
  let byId: string | null = null
  let elapsed = 0

  // 一步最多走 stepMs；落地的那一步可能不足一个步长。
  while (elapsed < maxMs) {
    const dt = stepMs / 1000
    vz -= g * dt
    const dz = vz * dt
    const target = z + dz
    const contact = firstContactZ({ ...box, z }, others, floor)
    if (target <= contact.z + 1e-6) {
      z = contact.z
      byId = contact.byId
      landed = true
      steps += 1
      elapsed += stepMs
      break
    }
    z = target
    steps += 1
    elapsed += stepMs
  }
  return { z, landed, byId, steps, durationMs: elapsed }
}

// ---------------------------------------------------------------------------
// 叠放：落位时对齐下方顶面
// ---------------------------------------------------------------------------
//
// 为什么需要这一段（而不是"挪准一点"就够）
// ----------------------------------------
// 客户口径要求支撑率 100%。两件**同规格**的货叠二层时，只要横向错开 20 mm，
// 底面就有 20 mm 悬空 → 支撑率 98.3% → 判定"支撑不足"，落位失败。
// 而屏幕上用鼠标对同一尺寸的两个箱子，错开几十毫米是常态，从斜视角看还
// 完全"像是对齐的"——这就是"明明放上去了却说承载不足"的真正来源。
//
// 所以把这一步做成**确定性几何求解**，不再依赖人眼与屏幕投影：
//   1. 找出箱底正下方最近的支撑面（同高组里最高的那一层）；
//   2. 在「左齐 / 右齐 / 居中」三种对齐里取位移最小的组合；
//   3. 位移在容差内、且对齐后不越界不撞别的货，才采纳。
// 容差内 → 四边齐平 → 支撑率 100%；超出容差 → 明确拒绝并说明，不做暗改。

/** 一件下方支撑的候选（只描述几何事实，不含"能不能承压"的结论）。 */
export type SupportUnder = {
  id: string
  /** 支撑顶面高度（= 上位箱底应停的高度）。 */
  top: number
  /** 当前投影重叠面积（mm²）。 */
  overlapArea: number
  /** 当前投影重叠面积 ÷ 本箱底面积。 */
  overlapRatio: number
}

function overlapRect(
  a: LabBox, b: LabBox,
): { dx: number; dy: number } {
  return {
    dx: overlaps1d(a.x, a.x + a.length_mm, b.x, b.x + b.length_mm),
    dy: overlaps1d(a.y, a.y + a.width_mm, b.y, b.y + b.width_mm),
  }
}

/**
 * 箱底正下方最近的支撑。
 *
 * 「最近」= 顶面最高且不高于本箱底面（含 HEIGHT_EPS 容差，与支撑率判定同一口径）。
 * 同高时取投影重叠面积大的——两件同规格的货并排贴着，压在哪一件上更多，
 * 对齐就该跟着哪一件走。
 */
export function supportBelow(box: LabBox, others: LabBox[]): SupportUnder | null {
  const area = box.length_mm * box.width_mm
  let best: SupportUnder | null = null
  for (const o of others) {
    if (o.id === box.id) continue
    const { dx, dy } = overlapRect(box, o)
    if (dx <= EPS || dy <= EPS) continue
    const top = o.z + o.height_mm
    if (top > box.z + HEIGHT_EPS) continue // 在头顶，不是下方支撑
    const cand: SupportUnder = {
      id: o.id, top,
      overlapArea: dx * dy,
      overlapRatio: area > 0 ? (dx * dy) / area : 0,
    }
    if (!best) { best = cand; continue }
    if (cand.top > best.top + HEIGHT_EPS) { best = cand; continue }
    if (Math.abs(cand.top - best.top) <= HEIGHT_EPS && cand.overlapArea > best.overlapArea) {
      best = cand
    }
  }
  return best
}

/** 一个轴上「左齐 / 右齐 / 居中」三种对齐位置（去重、保持确定性顺序）。 */
function alignPositions(start: number, outer: number, inner: number): number[] {
  const raw = [start, start + outer - inner, start + (outer - inner) / 2]
  const out: number[] = []
  for (const v of raw) {
    if (!out.some((u) => Math.abs(u - v) <= EPS)) out.push(v)
  }
  return out
}

function intersects(a: LabBox, b: LabBox): boolean {
  const { dx, dy } = overlapRect(a, b)
  const dz = overlaps1d(a.z, a.z + a.height_mm, b.z, b.z + b.height_mm)
  return dx > EPS && dy > EPS && dz > EPS
}

function insideInterior(box: LabBox, interior: LabInterior): boolean {
  return box.x >= -EPS && box.y >= -EPS && box.z >= -EPS
    && box.x + box.length_mm <= interior.length_mm + EPS
    && box.y + box.width_mm <= interior.width_mm + EPS
    && box.z + box.height_mm <= interior.height_mm + EPS
}

/**
 * Gate MANIP-1 · 越界精确诊断（纯几何，只读，不参与判定）。
 *
 * 任务书 §6 要求错误提示说明「究竟是哪个约束、超了多少」。这里用与
 * `insideInterior` 完全相同的 AABB 最小角口径和 EPS 容差，逐轴算出原始目标
 * （未经 Swept 夹紧）相对箱体的超出/不足毫米数：
 *   · 负向超出：min 角 < 0 → 记为「起点侧超 X mm」；
 *   · 正向超出：max 角 > 内尺寸 → 记为「终点侧超 Y mm」。
 * 只有超过 EPS 才报告，避免把贴边浮点残差说成越界。
 *
 * 注意：合法 AABB = [x, x+length] × [y, y+width] × [z, z+height]；
 * 不是只看中心点，也不是包围球。返回空数组表示在箱内（含 EPS 容差）。
 */
export type BoundsOverflow = { axis: Axis; side: 'min' | 'max'; over_mm: number; text: string }
export function boundsOverflowMm(box: LabBox, interior: LabInterior): BoundsOverflow[] {
  const axes: Array<{ axis: Axis; min: number; max: number; limit: number; name: string }> = [
    { axis: 'x', min: box.x, max: box.x + box.length_mm, limit: interior.length_mm, name: 'X（长）' },
    { axis: 'y', min: box.y, max: box.y + box.width_mm, limit: interior.width_mm, name: 'Y（宽）' },
    { axis: 'z', min: box.z, max: box.z + box.height_mm, limit: interior.height_mm, name: 'Z（高）' },
  ]
  const out: BoundsOverflow[] = []
  for (const a of axes) {
    if (a.min < -EPS) {
      const over = Math.round(-a.min)
      out.push({ axis: a.axis, side: 'min', over_mm: over,
        text: `${a.name} 起点侧越界 ${over} mm` })
    }
    if (a.max > a.limit + EPS) {
      const over = Math.round(a.max - a.limit)
      out.push({ axis: a.axis, side: 'max', over_mm: over,
        text: `${a.name} 终点侧越界 ${over} mm` })
    }
  }
  return out
}

export type SeatOutcome = {
  /** 是否真的采纳了对齐（采纳后 x/y/z 才是有效值）。 */
  ok: boolean
  x: number
  y: number
  z: number
  supportId: string | null
  dx: number
  dy: number
  reason: string
}

/**
 * 松手前的对齐求解：把箱底贴到下方支撑的顶面上。
 *
 * 只做几何，不做业务判断。返回 `ok=false` 时坐标原样返回，调用方照常下落，
 * 结论仍是"没对齐"，绝不假装对齐过。
 *
 * @param toleranceMm 允许的最大对齐位移（每轴）。默认 80 mm：约等于一件
 *        1200 mm 货的 6.7%，仍属"手放歪了"的范围；再大就不是对齐而是挪货了。
 */
export function seatOnSupportBelow(
  box: LabBox,
  others: LabBox[],
  interior: LabInterior,
  opts: { toleranceMm?: number } = {},
): SeatOutcome {
  const tol = opts.toleranceMm ?? 80
  const miss: SeatOutcome = {
    ok: false, x: box.x, y: box.y, z: box.z,
    supportId: null, dx: 0, dy: 0, reason: '下方没有可对齐的支撑货物',
  }
  const support = supportBelow(box, others)
  if (!support) return miss
  const target = others.find((o) => o.id === support.id)
  if (!target) return miss

  let best: { x: number; y: number; d: number } | null = null
  for (const x of alignPositions(target.x, target.length_mm, box.length_mm)) {
    for (const y of alignPositions(target.y, target.width_mm, box.width_mm)) {
      const dx = x - box.x
      const dy = y - box.y
      if (Math.abs(dx) > tol || Math.abs(dy) > tol) continue
      const d = Math.hypot(dx, dy)
      if (!best || d < best.d) best = { x, y, d }
    }
  }
  if (!best) {
    return { ...miss, supportId: support.id,
      reason: `与 ${support.id} 顶面错开超过 ${tol} mm，不做自动对齐` }
  }

  // ── Gate Z2-4 路径安全加固 ──────────────────────────────────────────────
  // 对齐带来的横向位移是**真实移动**，不是坐标重写：双轴同时对齐走 L 形
  // （moveWithConstraints 逐轴 x→y），拐角 (best.x, box.y) 不会被终点检查覆盖。
  // 曾存在"起点/终点都不重叠、拐角穿透相邻货物"的漏洞。这里统一走闭式 Swept
  // 验证横向全程可达；任一段被挡导致实际落点偏离，就放弃对齐（不假装对齐）。
  const swept = moveWithConstraints(
    box, { dx: best.x - box.x, dy: best.y - box.y, dz: 0 }, others, interior,
  )
  if (Math.abs(swept.x - best.x) > EPS || Math.abs(swept.y - best.y) > EPS) {
    const by = swept.blocked[0]?.byId
    return { ...miss, supportId: support.id,
      reason: `对齐 ${support.id} 的横向路径被${by ? ` ${by} ` : '相邻货物'}阻挡，放弃自动对齐` }
  }

  const probe: LabBox = { ...box, x: best.x, y: best.y }
  // 对齐后重新问一次落点：横向一挪，可能正好压到另一件更高的货上。
  const contact = firstContactZ(probe, others)
  const landed: LabBox = { ...probe, z: contact.z }
  const clash = others.some((o) => o.id !== box.id && intersects(landed, o))
  if (clash) {
    return { ...miss, supportId: support.id,
      reason: `对齐到 ${support.id} 顶面会与其他货物重叠，已放弃自动对齐` }
  }
  if (!insideInterior(landed, interior)) {
    return { ...miss, supportId: support.id,
      reason: `对齐到 ${support.id} 顶面会超出柜内净空，已放弃自动对齐` }
  }
  return {
    ok: true, x: best.x, y: best.y, z: contact.z,
    supportId: support.id, dx: best.x - box.x, dy: best.y - box.y,
    reason: `已对齐 ${support.id} 顶面`,
  }
}
