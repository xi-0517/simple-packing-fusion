/**
 * Gate AUTO-PLACE-1.1 · 真实货物候选落位与智能就近搜索（纯函数）
 *
 * 三条红线：
 *   1. Handle Position 只表达操作意图，**绝不**进入货物 AABB 边界/碰撞/支撑判断；
 *   2. 唯一判定对象是「真实货物候选 AABB」= 货物原点 + 真实尺寸，且使用业务
 *      XYZ / AABB 最小角语义；
 *   3. 不新建物理引擎：边界用 labMath 的 EPS 口径，沉降用 firstContactZ /
 *      simulateFall，位姿用 checkPose，路径用 planLiftAndPlace。
 *
 * 优先级：原 Swept 候选直接落位 → 同 X/Y 调整高度 → 极值点附近候选。
 * 搜索只针对当前单件货物，有候选数/时间/取消预算；超预算返回 BUDGET_EXHAUSTED，
 * 绝不把"没搜完"说成"没有位置"。
 */
import { checkPose } from '../poseCheck.ts'
import {
  EPS, boundsOverflowMm, firstContactZ, moveWithConstraints, simulateFall,
  type LabBox, type LabInterior,
} from './labMath.ts'
import { candidateZs } from './labEntry.ts'
import { extremeAxisCandidates } from './spacePrecheck.ts'
import { planLiftAndPlace, type PathKind } from './smartLift.ts'

export type AutoPlacementStatus =
  | 'DIRECT_PLACEMENT'
  | 'AUTO_SEARCH'
  | 'RECOMMENDED_PLACEMENT'
  | 'NO_VALID_PLACEMENT'
  | 'BUDGET_EXHAUSTED'
  | 'PATH_BLOCKED'
  | 'CANCELLED'

export type Pose3 = { x: number; y: number; z: number }

export type AutoCandidate = {
  pose: Pose3
  /** 未沉降前意图位姿（用于解释"改了多少"）。 */
  intent: Pose3
  /** 到用户目标的水平距离 mm。 */
  distanceMm: number
  /** 到用户目标的垂直偏移 mm。 */
  verticalMm: number
  supportRatio: number
  reason: string
  needsSmartLift: boolean
  pathKind: PathKind | null
  pathScore: number
  checked: number
}

export type AutoPlacementPlan = {
  status: AutoPlacementStatus
  /** 原始拖拽意图（手柄位移换算的货物原点），仅展示，不参与越界判定。 */
  target: Pose3
  /** Swept 后的真实货物候选原点：边界/碰撞/物理唯一依据。 */
  swept: Pose3
  /** 真实货物候选 AABB 是否越界（与 boundsOverflowMm 同源）。 */
  cargoBounds: string[]
  handleBounds: string[]
  /** 原候选是否可直接落位；false 时才进入搜索。 */
  direct: boolean
  best: AutoCandidate | null
  candidates: AutoCandidate[]
  checked: number
  elapsedMs: number
  reason: string
  method: 'CARGO_CANDIDATE_AABB' | 'EXTREME_POINT_NEAR_SEARCH'
}

type EvaluateInput = {
  self: LabBox
  others: LabBox[]
  interior: LabInterior
  supportMin: number
}

const r1 = (v: number) => Math.round(v * 10) / 10

function inBounds(box: LabBox, interior: LabInterior): boolean {
  return boundsOverflowMm(box, interior).length === 0
}

/**
 * 从候选 X/Y/Z 沉降并跑完整 checkPose。返回 null 表示该候选连硬约束都没过。
 *
 * 支撑口径与现有一致：只把 checkPose 的 `unsupported`（底面完全没有支撑）
 * 当硬失败；supportRatio 只用于排序和展示。绝不在这里私自收紧或放宽阈值——
 * 那会改变已有物理标准。
 */
export function evaluatePose(
  intent: Pose3,
  target: Pose3,
  ctx: EvaluateInput,
  stepMs = 100,
): { candidate: AutoCandidate; finalPose: Pose3 } | null {
  const { self, others, interior } = ctx
  const at = { ...self, ...intent }
  if (!inBounds(at, interior)) return null
  const contact = firstContactZ(at, others, 0)
  const fall = simulateFall(at, others, { stepMs })
  const finalPose: Pose3 = { x: at.x, y: at.y, z: fall.z }
  const verdict = checkPose(
    { cargo_id: self.id, ...finalPose,
      length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm },
    others.map((b) => ({ cargo_id: b.id, x: b.x, y: b.y, z: b.z,
      length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm })),
    interior,
  )
  if (!verdict.ok || verdict.outOfBounds.length || verdict.overlaps.length) return null
  const supportRatio = finalPose.z <= EPS ? 1 : verdict.supportRatio
  const distanceMm = Math.hypot(finalPose.x - target.x, finalPose.y - target.y)
  return {
    finalPose,
    candidate: {
      pose: finalPose, intent: { ...intent },
      distanceMm: r1(distanceMm),
      verticalMm: r1(finalPose.z - target.z),
      supportRatio: r1(supportRatio * 1000) / 1000,
      reason: finalPose.z <= EPS ? '柜底支撑，几何与硬约束通过'
        : `由 ${contact.byId ?? '下方货物'} 支撑 ${(supportRatio * 100).toFixed(0)}%，硬约束通过`,
      needsSmartLift: false, pathKind: null, pathScore: 0, checked: 0,
    },
  }
}

/** 用 Smart Lift 的既有路径裁决补上"需要跨越障碍"的解释，不跳过物理检查。 */
function annotatePath(
  candidate: AutoCandidate, ctx: EvaluateInput, tag: string, from: Pose3,
): void {
  const { self, others, interior, supportMin } = ctx
  // 必须从「货物当前真实位姿」出发评估路径，而不是从候选自身出发——
  // 后者永远得到 DIRECT，会把需要跨越障碍的搬运误报成一路畅通。
  const plan = planLiftAndPlace(
    { ...self, ...from },
    others, interior,
    { x: candidate.intent.x, y: candidate.intent.y },
    { supportMin, budget: 120 },
  )
  if (plan.status === 'PATH_FOUND' && plan.kind && plan.kind !== 'DIRECT') {
    candidate.needsSmartLift = true
    candidate.pathKind = plan.kind
    candidate.pathScore = plan.score
    candidate.reason += `；${tag}需 Smart Lift（${plan.kind}，${plan.variant ?? '正交路径'}）`
  } else if (plan.status === 'NO_PATH') {
    candidate.needsSmartLift = true
    candidate.pathKind = null
    candidate.pathScore = Number.POSITIVE_INFINITY
    candidate.reason += `；${tag}普通路径受阻（${plan.reason}），需 Smart Lift 复核`
  }
}

function deterministic(a: AutoCandidate, b: AutoCandidate): number {
  if (Math.abs(a.distanceMm - b.distanceMm) > 0.05) return a.distanceMm - b.distanceMm
  if (Math.abs(a.verticalMm - b.verticalMm) > 0.05) return Math.abs(a.verticalMm) - Math.abs(b.verticalMm)
  if (Math.abs(a.supportRatio - b.supportRatio) > 0.001) return b.supportRatio - a.supportRatio
  if (a.pathScore !== b.pathScore) return a.pathScore - b.pathScore
  return a.pose.x - b.pose.x || a.pose.y - b.pose.y || a.pose.z - b.pose.z
}

export function planAutoPlacement(input: {
  self: LabBox
  others: LabBox[]
  interior: LabInterior
  /** 拖拽意图换算出的货物候选原点（不是手柄坐标）。 */
  target: Pose3
  /** Swept 夹紧后的真实货物候选原点。 */
  swept: Pose3
  /** 货物当前真实位姿：Smart Lift 路径规划必须从这里出发。 */
  from: Pose3
  supportMin: number
  maxCandidates?: number
  maxChecks?: number
  timeBudgetMs?: number
  isCancelled?: () => boolean
  now?: () => number
}): AutoPlacementPlan {
  const now = input.now ?? (() => (typeof performance !== 'undefined' ? performance.now() : Date.now()))
  const started = now()
  const maxChecks = input.maxChecks ?? 600
  const maxCandidates = input.maxCandidates ?? 3
  const timeBudget = input.timeBudgetMs ?? 80
  const { self, others, interior, supportMin } = input
  const handleBox: LabBox = { ...self, ...input.target }
  const cargoBox: LabBox = { ...self, ...input.swept }
  const handleBounds = boundsOverflowMm(handleBox, interior).map((o) => o.text)
  const cargoBounds = boundsOverflowMm(cargoBox, interior).map((o) => o.text)

  let checked = 0
  let exhausted = false
  const cancelled = () => input.isCancelled?.() === true
  const budgetLeft = () => {
    if (cancelled()) return false
    if (checked >= maxChecks || (checked % 16 === 0 && now() - started > timeBudget)) {
      exhausted = true
      return false
    }
    return true
  }

  // 第一优先：Swept 后的真实货物候选直接沉降落位。手柄越界不在这里参与判定。
  const directCtx: EvaluateInput = { self, others, interior, supportMin }
  if (!cargoBounds.length && budgetLeft()) {
    checked += 1
    const direct = evaluatePose(input.swept, input.target, directCtx)
    if (direct) {
      annotatePath(direct.candidate, directCtx, '直接落位', input.from)
      const blocked = direct.candidate.needsSmartLift
      return {
        status: 'DIRECT_PLACEMENT', target: input.target, swept: input.swept,
        cargoBounds, handleBounds, direct: true,
        best: direct.candidate, candidates: [direct.candidate],
        checked, elapsedMs: r1(now() - started),
        reason: blocked
          ? '真实货物候选可直接落位，但普通路径受阻，请按 Smart Lift 提示提交'
          : '真实货物候选 AABB 在箱内，已直接沉降并通过 checkPose',
        method: 'CARGO_CANDIDATE_AABB',
      }
    }
  }

  if (cancelled()) {
    return { status: 'CANCELLED', target: input.target, swept: input.swept,
      cargoBounds, handleBounds, direct: false, best: null, candidates: [],
      checked, elapsedMs: r1(now() - started), reason: '搜索已取消，正式布局未改变',
      method: 'EXTREME_POINT_NEAR_SEARCH' }
  }

  const found = new Map<string, AutoCandidate>()
  const push = (intent: Pose3) => {
    if (!budgetLeft()) return
    checked += 1
    const got = evaluatePose(intent, input.target, directCtx)
    if (!got) return
    const key = `${Math.round(got.finalPose.x)}:${Math.round(got.finalPose.y)}:${Math.round(got.finalPose.z)}`
    if (!found.has(key)) found.set(key, got.candidate)
  }

  // 第二优先：同一 X/Y 调整高度（不改变用户水平意图）。
  const sameXY = { x: input.swept.x, y: input.swept.y }
  for (const z of candidateZs(others, interior, self.height_mm)) {
    push({ ...sameXY, z })
  }
  // 用户候选高度也试一次（SCREEN 可能指向半空，下沉后自然得到最终 z）。
  push({ ...sameXY, z: input.swept.z })

  // 第三优先：极值点候选（柜壁 + 已装货物的六个表面），按水平距离由近到远。
  const maxX = Math.max(0, interior.length_mm - self.length_mm)
  const maxY = Math.max(0, interior.width_mm - self.width_mm)
  const maxZ = Math.max(0, interior.height_mm - self.height_mm)
  const xs = extremeAxisCandidates([
    0, maxX, input.target.x, input.swept.x,
    ...others.flatMap((b) => [b.x + b.length_mm, b.x - self.length_mm]),
  ], maxX)
  const ys = extremeAxisCandidates([
    0, maxY, input.target.y, input.swept.y,
    ...others.flatMap((b) => [b.y + b.width_mm, b.y - self.width_mm]),
  ], maxY)
  const zs = Array.from(new Set([
    0, maxZ, r1(input.swept.z), ...candidateZs(others, interior, self.height_mm),
  ].filter((z) => Number.isFinite(z) && z >= -EPS && z <= maxZ + EPS).map(r1)))
    .sort((a, b) => Math.abs(a - input.swept.z) - Math.abs(b - input.swept.z) || a - b)

  const pairs: Array<{ x: number; y: number; d: number }> = []
  for (const x of xs) for (const y of ys) {
    pairs.push({ x, y, d: Math.hypot(x - input.target.x, y - input.target.y) })
  }
  pairs.sort((a, b) => a.d - b.d || a.x - b.x || a.y - b.y)
  for (const p of pairs) {
    if (exhausted || cancelled()) break
    // 先试用户高度/柜底，再试其它顶面；同一 X/Y 的合法高度优先。
    for (const z of zs) {
      push({ x: p.x, y: p.y, z })
      if (exhausted || cancelled()) break
    }
  }

  if (cancelled()) {
    return { status: 'CANCELLED', target: input.target, swept: input.swept,
      cargoBounds, handleBounds, direct: false, best: null, candidates: [],
      checked, elapsedMs: r1(now() - started), reason: '搜索已取消，正式布局未改变',
      method: 'EXTREME_POINT_NEAR_SEARCH' }
  }
  if (!found.size) {
    return {
      status: exhausted ? 'BUDGET_EXHAUSTED' : 'NO_VALID_PLACEMENT',
      target: input.target, swept: input.swept, cargoBounds, handleBounds,
      direct: false, best: null, candidates: [],
      checked, elapsedMs: r1(now() - started),
      reason: exhausted
        ? `搜索预算用尽（${checked} 个候选），不能判定为没有位置`
        : `已检查 ${checked} 个极值点/同层候选，全部不满足硬约束`,
      method: 'EXTREME_POINT_NEAR_SEARCH',
    }
  }

  const ranked = [...found.values()].sort(deterministic)
  // 只给排序靠前的候选跑路径复核，避免搜索阶段变成完整搬运规划。
  for (const c of ranked.slice(0, Math.max(maxCandidates, 5))) {
    if (cancelled()) break
    annotatePath(c, directCtx, '邻近候选', input.from)
    if (c.pathScore === Number.POSITIVE_INFINITY) continue
  }
  ranked.sort(deterministic)
  const candidates = ranked.slice(0, maxCandidates)
  return {
    status: 'RECOMMENDED_PLACEMENT', target: input.target, swept: input.swept,
    cargoBounds, handleBounds, direct: false,
    best: candidates[0], candidates, checked, elapsedMs: r1(now() - started),
    reason: exhausted
      ? `预算内找到 ${found.size} 个合法位置（已检查 ${checked} 个），仅展示最近 ${candidates.length} 个`
      : `找到 ${found.size} 个合法位置，按距离/高度/支撑/路径确定性排序`,
    method: 'EXTREME_POINT_NEAR_SEARCH',
  }
}
