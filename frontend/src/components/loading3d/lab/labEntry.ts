/**
 * 智能入柜落点 · 纯函数
 *
 * 要解决的问题（任务书 §7.1）：从待装栏把货拖进柜子，箱子**固定出现在柜子
 * 正中央、z=0**。如果那儿已经有货，一进去就是红的；而 `moveWithConstraints`
 * 的分轴 Swept 从"已经重叠"的起点出发会算出 allowed=0，于是拖不动——用户看到
 * 的就是"红住、卡死、只能重来"。
 *
 * 这一层只回答一个问题：**在用户指的位置附近，最近的一个几何上站得住的地方
 * 在哪**。它不做业务判定（客户层数、承重、配垛），那些交给落位后的服务端
 * 复核与 `labBusiness`；也不改朝向——朝向是用户的决定。
 *
 * 三态语义（任务书 §7.6）：
 *   · FEASIBLE_POSITION_FOUND —— 找到了，可以直接用；
 *   · NO_FEASIBLE_POSITION    —— 整个搜索空间都扫完了，确实没有；
 *   · UNKNOWN                 —— 预算用完，**不能**说"没有"。
 */

import { checkPose } from '../poseCheck.ts'
import type { LabBox, LabInterior } from './labMath.ts'
import { EPS } from './labMath.ts'

export type EntryStatus =
  | 'FEASIBLE_POSITION_FOUND'
  | 'NO_FEASIBLE_POSITION'
  | 'UNKNOWN'

export type EntryPose = { x: number; y: number; z: number }

export type EntryResult = {
  status: EntryStatus
  pose: EntryPose | null
  /** 是否偏离用户指的位置（需要 UI 明确提示"已就近调整"）。 */
  adjusted: boolean
  checked: number
  /** 人类可读的原因，直接进状态栏。 */
  reason: string
}

const DEFAULT_STEP_MM = 150
const DEFAULT_BUDGET = 240

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(Math.max(lo, v), Math.max(lo, hi))
}

/**
 * 候选高度：柜底优先，然后所有**顶面**（升序）。
 *
 * 为什么必须带顶面：地坪装满后，唯一还能放的地方就是别人的顶上。只试 z=0 的
 * 实现会把"其实可以叠上去"误报成"没位置"。
 */
export function candidateZs(others: LabBox[], interior: LabInterior, selfH: number): number[] {
  const zs = new Set<number>()
  zs.add(0)
  for (const o of others) {
    const top = o.z + o.height_mm
    if (top + selfH <= interior.height_mm + EPS) zs.add(Math.round(top))
  }
  return [...zs].sort((a, b) => a - b)
}

/**
 * 在指针位置附近找一个几何可行的入柜落点。
 *
 * @param want 用户指针换算出的**期望箱底坐标**（可为越界值，内部夹紧）
 * @param budget 最多检查多少个候选（默认 240）。每个候选一次 `checkPose`，
 *        O(others)；180 件时约 43k 次矩形比较，实测 < 8ms，可放在抓取瞬间，
 *        **不可**放在每次 pointermove。
 */
export function resolveEntryPose(input: {
  self: { id: string; length_mm: number; width_mm: number; height_mm: number }
  others: LabBox[]
  interior: LabInterior
  want: { x: number; y: number; z?: number }
  stepMm?: number
  budget?: number
  /**
   * `z > 0` 的候选落点要求的最低支撑率（默认 0.999 ≈ 必须完全被托住）。
   *
   * 为什么必须有这一条：只判"体积不重叠"会把"只搭住 4% 底面积"当成可行落点。
   * 抓取时接受了这种位姿，整个拖拽就发生在 z=900 的平面上（射线按箱底求交，
   * 高度一变，指针到 XY 的映射也跟着变），松手时必然落成"仅 4% 被支撑"而被拒。
   * 用户看到的是"货自己跑歪了，还说压不住"。
   */
  supportMin?: number
  /**
   * 只在 `want.z` 那一层里找，**不换层**（默认 false：找不到就往上叠）。
   *
   * 从待装栏把一件新货拖进柜子时必须打开它。否则指针正好压在已有货物上方时，
   * 地坪被占 → 换层 → 货直接被抬到别人顶上（z=800/900）进柜。用户看到的是
   * "我刚从清单里拿出来，它怎么悬在半空"；更糟的是这个位姿的 XY 往往只与
   * 下方那件货擦一个角（实测 1% 底面积），一松手就判支撑不足退回池子。
   * 地坪真的满了再退回不锁层的搜索，那时叠上去才是唯一出路。
   */
  sameZ?: boolean
}): EntryResult {
  const { self, others, interior } = input
  const step = input.stepMm ?? DEFAULT_STEP_MM
  const budget = input.budget ?? DEFAULT_BUDGET
  const supportMin = input.supportMin ?? 0.999
  const maxX = Math.max(0, interior.length_mm - self.length_mm)
  const maxY = Math.max(0, interior.width_mm - self.width_mm)

  const fits = makeFits(self, others, interior, supportMin)

  let checked = 0
  const startX = clamp(input.want.x, 0, maxX)
  const startY = clamp(input.want.y, 0, maxY)
  const zs = candidateZs(others, interior, self.height_mm)
  const wantZ = input.want.z
  const zAnchor = Math.round(clamp(wantZ ?? 0, 0,
    Math.max(0, interior.height_mm - self.height_mm)))
  const sameZ = input.sameZ === true

  // 1. 用户指的位置：先试他指的高度，再试柜底，再试顶面。
  const zOrder = sameZ
    ? [zAnchor]
    : wantZ === undefined
      ? zs
      : [zAnchor, ...zs.filter((z) => Math.abs(z - zAnchor) > 1)]
  // 2、3 段（环形外扩 / 网格）用的高度集合：`sameZ` 时锁死在用户指的那一层。
  const zTry = sameZ ? [zAnchor] : zs
  for (const z of zOrder) {
    if (checked >= budget) break
    checked += 1
    if (fits(startX, startY, z)) {
      // 高度变了也算"调整过"：用户把货压在 z=0，系统却放到 600 高的顶上，
      // 不提示的话用户会以为货物穿进了下面那件里。
      const movedXY = Math.abs(startX - input.want.x) > 1 || Math.abs(startY - input.want.y) > 1
      const movedZ = wantZ !== undefined && Math.abs(z - wantZ) > 1
      return {
        status: 'FEASIBLE_POSITION_FOUND', pose: { x: startX, y: startY, z },
        adjusted: movedXY || movedZ,
        checked, reason: movedZ && !movedXY
          ? `指针位置的地坪已被占用，已改放到 Z${Math.round(z)} 的顶面`
          : '指针位置可用',
      }
    }
  }

  // 2. 环形外扩：由近到远，用户的心理预期是"就在旁边"。
  const dirs = [
    [0, 1], [1, 1], [1, 0], [1, -1], [0, -1], [-1, -1], [-1, 0], [-1, 1],
  ]
  for (let ring = 1; ring <= 8; ring += 1) {
    let any = false
    for (const [dx, dy] of dirs) {
      const x = clamp(startX + dx * step * ring, 0, maxX)
      const y = clamp(startY + dy * step * ring, 0, maxY)
      if (Math.abs(x - startX) < 1 && Math.abs(y - startY) < 1) continue
      any = true
      for (const z of zTry) {
        if (checked >= budget) break
        checked += 1
        if (fits(x, y, z)) {
          return {
            status: 'FEASIBLE_POSITION_FOUND', pose: { x, y, z }, adjusted: true, checked,
            reason: `指针位置被占用，已就近调整到 X${Math.round(x)} / Y${Math.round(y)} / Z${Math.round(z)}`,
          }
        }
      }
      if (checked >= budget) break
    }
    if (checked >= budget) break
    if (!any) break
  }

  // 3. 网格扫描：按 y 从柜门侧向箱头推进，同一行内 x 从小到大（与装箱习惯一致）。
  let complete = true
  outer: for (let y = 0; y <= maxY + EPS; y += step) {
    for (let x = 0; x <= maxX + EPS; x += step) {
      if (checked >= budget) { complete = false; break outer }
      for (const z of zTry) {
        if (checked >= budget) { complete = false; break outer }
        checked += 1
        if (fits(x, y, z)) {
          return {
            status: 'FEASIBLE_POSITION_FOUND', pose: { x, y, z }, adjusted: true, checked,
            reason: `已调整到最近可用位置 X${Math.round(x)} / Y${Math.round(y)} / Z${Math.round(z)}`,
          }
        }
      }
    }
  }

  return {
    status: complete ? 'NO_FEASIBLE_POSITION' : 'UNKNOWN',
    pose: null, adjusted: false, checked,
    reason: complete
      ? '当前柜内已无几何上可放的位置'
      : `搜索预算用尽（已检查 ${checked} 个候选），尚不能确认是否还有空位`,
  }
}

/**
 * 生成"这个位姿站不站得住"的判定函数（几何 + 支撑）。
 *
 * 抽出来是因为两处都要用：`resolveEntryPose`（由近到远搜索）与
 * `resolveFlushPose`（贴面）。两边口径必须完全一致，否则会出现"搜索说能放、
 * 贴面说不能放"这种自相矛盾。
 */
function makeFits(
  self: { id: string; length_mm: number; width_mm: number; height_mm: number },
  others: LabBox[],
  interior: LabInterior,
  supportMin: number,
): (x: number, y: number, z: number) => boolean {
  const boxes = others.map((o) => ({
    cargo_id: o.id, x: o.x, y: o.y, z: o.z,
    length_mm: o.length_mm, width_mm: o.width_mm, height_mm: o.height_mm,
  }))
  return (x, y, z) => {
    if (x < -EPS || y < -EPS || z < -EPS) return false
    if (x + self.length_mm > interior.length_mm + EPS) return false
    if (y + self.width_mm > interior.width_mm + EPS) return false
    if (z + self.height_mm > interior.height_mm + EPS) return false
    const v = checkPose(
      { cargo_id: self.id, x, y, z, length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm },
      boxes,
      interior,
    )
    return v.outOfBounds.length === 0 && v.overlaps.length === 0
      // 悬在半空 / 只搭住一条边都不算"站得住"：柜底（z≈0）恒为满支撑。
      && (z <= EPS || v.supportRatio >= supportMin - 1e-6)
  }
}

/**
 * 松手位置被占时：**贴着旁边那件货**放下，而不是退到 150 mm 网格上的某一点。
 *
 * 为什么需要单独一层：`resolveEntryPose` 的候选是"环形 150 mm 步长 + 网格"，
 * 它保证"一定找得到"，但落点与障碍物之间会留下几十到上千毫米的缝。用户的预期
 * 是"我把货推到这件货旁边、贴住它"；缝一出现，接下来按方向键微调就会先走完
 * 这段缝（看起来像"没贴上"），量出来的间隙也不是 0。
 *
 * 候选集：与落点**同一高度层**的每个障碍箱，其四个侧面（右/左/后/前）各一个
 * 贴面位姿，另一个水平坐标保持用户指的位置。按到指针的距离升序试，第一个
 * 几何成立的就是结果。
 *
 * 只在这一层找，不换层：换层是 `resolveEntryPose` 的事（它要回答"整柜还有没有
 * 地方"），而这里回答的是"就在这一层，贴哪儿"。
 */
export function resolveFlushPose(input: {
  self: { id: string; length_mm: number; width_mm: number; height_mm: number }
  others: LabBox[]
  interior: LabInterior
  want: { x: number; y: number; z?: number }
  supportMin?: number
}): EntryResult {
  const { self, others, interior } = input
  const supportMin = input.supportMin ?? 0.999
  const z = Math.round(clamp(input.want.z ?? 0, 0,
    Math.max(0, interior.height_mm - self.height_mm)))
  const fits = makeFits(self, others, interior, supportMin)
  const maxX = Math.max(0, interior.length_mm - self.length_mm)
  const maxY = Math.max(0, interior.width_mm - self.width_mm)

  const cands: Array<{ x: number; y: number; face: string; dist: number }> = []
  const push = (x: number, y: number, face: string) => {
    cands.push({ x, y, face, dist: Math.hypot(x - input.want.x, y - input.want.y) })
  }
  for (const o of others) {
    if (o.id === self.id) continue
    // 只有"与落点同一高度层"的障碍才挡得住这一层：叠在上面的那件不产生贴面候选，
    // 否则会把地坪上的货往旁边推，只因为头顶上有一件。
    const zOverlap = o.z < z + self.height_mm - EPS && o.z + o.height_mm > z + EPS
    if (!zOverlap) continue
    push(o.x + o.length_mm, input.want.y, `${o.id}·右侧面`)
    push(o.x - self.length_mm, input.want.y, `${o.id}·左侧面`)
    push(input.want.x, o.y + o.width_mm, `${o.id}·后侧面`)
    push(input.want.x, o.y - self.width_mm, `${o.id}·前侧面`)
  }
  cands.sort((a, b) => a.dist - b.dist)

  let checked = 0
  for (const c of cands) {
    checked += 1
    const x = clamp(c.x, 0, maxX)
    const y = clamp(c.y, 0, maxY)
    if (fits(x, y, z)) {
      return {
        status: 'FEASIBLE_POSITION_FOUND', pose: { x, y, z }, adjusted: true, checked,
        reason: `已贴到 ${c.face} 放下`,
      }
    }
  }
  return {
    status: 'NO_FEASIBLE_POSITION', pose: null, adjusted: false, checked,
    reason: '附近没有可贴面放下的位置',
  }
}
