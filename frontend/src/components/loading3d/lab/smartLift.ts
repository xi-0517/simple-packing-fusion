/**
 * Smart Lift & Place · 智能提升搬运路径规划（纯函数，不依赖 Three.js/React）
 *
 * 目标：把单段 Swept 移动升级为**可解释、可复现的多段正交搬运**。
 *
 * 设计红线（V4.5-Z1）：
 *   1. 只编排现有 labMath 能力（moveWithConstraints / firstContactZ /
 *      supportBelow / seatOnSupportBelow），**不新建物理体系**；
 *   2. 几何路径合法 ≠ 业务合法。本模块只回答"路径是否全程无碰撞、落点是否有
 *      几何支撑"，客户 HARD / 承重 / G.W. 仍交 checkPose + 后端 Validator；
 *   3. 三态语义：PATH_FOUND / NO_PATH / BUDGET_EXHAUSTED——搜索预算用完绝不
 *      伪装成"无合法路径"；
 *   4. 确定性：候选路径固定顺序、固定步长，同样输入必得同样输出；
 *   5. 预览与提交分离：本模块只返回路径与落点数据，不写 session/Plan。
 */

import { checkPose } from '../poseCheck.ts'
import {
  moveWithConstraints, firstContactZ, supportBelow, seatOnSupportBelow,
  type LabBox, type LabInterior, type Blocked,
} from './labMath.ts'

export type PathKind = 'DIRECT' | 'LIFT_TRANSLATE_DROP' | 'LATERAL_LIFT_TRANSLATE_DROP'

export type PathSegment = {
  axis: 'x' | 'y' | 'z'
  dir: -1 | 1
  from: { x: number; y: number; z: number }
  to: { x: number; y: number; z: number }
  wantMm: number
  actualMm: number
  blocked: Blocked[]
}

export type LiftPlanStatus = 'PATH_FOUND' | 'NO_PATH' | 'BUDGET_EXHAUSTED'

export type LiftPlan = {
  status: LiftPlanStatus
  kind: PathKind | null
  segments: PathSegment[]
  /** 最终落点（含下降后的 z，几何接触高度）。 */
  finalPose: { x: number; y: number; z: number } | null
  /** 几何接触对象（firstContactZ 给出），不等于业务支撑合法。 */
  contactId: string | null
  supportRatio: number
  /** 是否经过 seatOnSupportBelow 做了确定性对齐（同规格叠放）。 */
  seated: boolean
  reason: string
  checked: number
  /** 分段评分（越小越好），仅用于候选排序，合法性是硬门槛。 */
  score: number
  /** Gate Z2-5：候选参数标签（提升高度/转移顺序/脱离距离），用于审计路径差异。 */
  variant?: string
}

type Opts = {
  /** 提升到的安全高度（相对当前箱底，mm）。默认 1200。 */
  liftMm?: number
  /** 水平目标容差（mm）：到位判定。默认 5。 */
  toleranceMm?: number
  /** 支撑率硬门槛（与 poseCheck/checkPose 的服务端口径一致）。默认 0.999。 */
  supportMin?: number
  /** 最多检查多少候选位姿（防卡死）。默认 400。 */
  budget?: number
  /** 落位后是否尝试 seatOnSupportBelow 做四边齐平对齐。默认 true。 */
  enableSeat?: boolean
}

const round = (v: number) => Math.round(v * 100) / 100

function poseOf(b: LabBox) { return { x: round(b.x), y: round(b.y), z: round(b.z) } }

/** 逐段执行一个轴向请求位移，返回实际可达位置与阻挡信息。 */
function step(
  box: LabBox, axis: 'x' | 'y' | 'z', wantMm: number,
  others: LabBox[], interior: LabInterior,
): { box: LabBox; seg: PathSegment } {
  const delta = { dx: 0, dy: 0, dz: 0 }
  delta[axis === 'x' ? 'dx' : axis === 'y' ? 'dy' : 'dz'] = wantMm
  const r = moveWithConstraints(box, delta, others, interior)
  const next = { ...box, x: r.x, y: r.y, z: r.z }
  const actual = next[axis] - box[axis]
  return {
    box: next,
    seg: {
      axis, dir: wantMm >= 0 ? 1 : -1,
      from: poseOf(box), to: poseOf(next),
      wantMm: round(wantMm), actualMm: round(actual),
      blocked: r.blocked,
    },
  }
}

/** 一段请求是否完全达成（无阻挡）。 */
function full(seg: PathSegment, tol: number): boolean {
  return Math.abs(Math.abs(seg.actualMm) - Math.abs(seg.wantMm)) <= tol
}

/**
 * 垂直下降：从 (x,y,当前z) 沿 -Z 到首次几何接触，返回落点高度与接触对象。
 * 注意：接触也可能是一个不允许承重的箱子——那也必须停在它顶上（不能穿过）。
 */
function drop(
  box: LabBox, others: LabBox[], interior: LabInterior,
): { box: LabBox; contactId: string | null; seg: PathSegment; under: ReturnType<typeof supportBelow> } {
  const want = -box.z // 降到柜底 z=0
  const r = step(box, 'z', want, others, interior)
  const under = supportBelow(r.box, others)
  return { box: r.box, contactId: under?.id ?? null, seg: r.seg, under }
}

/**
 * 落位前的确定性对齐：把箱底贴到下方支撑顶面（左/右/居中取最小位移）。
 * 任务书 Z1-4：几何接触后必须再检查支撑，不能把"搭住 98%"当成合法落位。
 * 只对 SeatOutcome.ok=true 采纳坐标——ok=false 时它原样返回，误采纳会把
 * "未对齐"标成"已对齐"。
 */
function seatIfPossible(
  box: LabBox, others: LabBox[], interior: LabInterior, opts: Required<Opts>,
): { box: LabBox; seated: boolean } {
  if (!opts.enableSeat || box.z <= 0.5) return { box, seated: false }
  const seat = seatOnSupportBelow(box, others, interior, { toleranceMm: 80 })
  if (seat.ok) return { box: { ...box, x: seat.x, y: seat.y, z: seat.z }, seated: true }
  return { box, seated: false }
}

function evaluateFinal(
  box: LabBox, others: LabBox[], interior: LabInterior, opts: Required<Opts>,
  segments: PathSegment[], kind: PathKind, checked: number,
): LiftPlan {
  const contact = firstContactZ(box, others, 0)
  const under = supportBelow(box, others)
  const ratio = under?.overlapRatio ?? (box.z <= 0.5 ? 1 : 0)
  // 几何支撑不足 → 不做业务落位，直接判失败（诚实，不伪造）。
  if (ratio + 1e-9 < opts.supportMin) {
    return {
      status: 'NO_PATH', kind, segments, finalPose: poseOf(box),
      contactId: contact.byId, supportRatio: round(ratio), seated: false,
      reason: `落点支撑不足 ${(ratio * 100).toFixed(0)}% < ${(opts.supportMin * 100).toFixed(0)}%`,
      checked, score: Infinity,
    }
  }
  // 业务层复检（几何+支撑比例；承重/HARD 仍由后端 Validator 最终裁决）。
  const verdict = checkPose(
    { cargo_id: box.id, ...poseOf(box), length_mm: box.length_mm, width_mm: box.width_mm, height_mm: box.height_mm },
    others.map((o) => ({ cargo_id: o.id, x: o.x, y: o.y, z: o.z,
      length_mm: o.length_mm, width_mm: o.width_mm, height_mm: o.height_mm })),
    interior,
  )
  if (!verdict.ok) {
    return {
      status: 'NO_PATH', kind, segments, finalPose: poseOf(box),
      contactId: contact.byId, supportRatio: round(ratio), seated: false,
      reason: `落点几何裁决失败：${verdict.message || '重叠/越界'}`,
      checked, score: Infinity,
    }
  }
  const turns = segments.filter((s, i) => i > 0 && s.axis !== segments[i - 1].axis).length
  const lift = segments.filter((s) => s.axis === 'z' && s.dir > 0)
    .reduce((m, s) => Math.max(m, s.actualMm), 0)
  const len = segments.reduce((m, s) => m + Math.abs(s.actualMm), 0)
  return {
    status: 'PATH_FOUND', kind, segments, finalPose: poseOf(box),
    contactId: contact.byId, supportRatio: round(ratio), seated: false,
    reason: '路径全程无穿透，落点几何与支撑成立（业务合法性待 Validator）',
    checked, score: round(len + turns * 100 + lift * 0.1),
  }
}

/**
 * 规划一次智能提升搬运。
 *
 * 候选顺序（确定性）：
 *   D 直接路径：当前 XY 若已接近目标，只做垂直下降。
 *   A 提升→平移→下降：垂直通道可行时（最常见）。
 *   B 先横移脱离→提升→平移→下降：垂直上方被挡时的替代。
 *
 * 每条路径逐段用 moveWithConstraints（闭式 Swept）检查——任一段被挡即整体失败，
 * 不做"偷偷挪别的货"。预算耗尽返回 BUDGET_EXHAUSTED（不是 NO_PATH）。
 */
export function planLiftAndPlace(
  box: LabBox,
  others: LabBox[],
  interior: LabInterior,
  target: { x: number; y: number },
  options: Opts = {},
): LiftPlan {
  const opts: Required<Opts> = {
    liftMm: options.liftMm ?? 1200,
    toleranceMm: options.toleranceMm ?? 5,
    supportMin: options.supportMin ?? 0.999,
    budget: options.budget ?? 400,
    enableSeat: options.enableSeat ?? true,
  }
  const cands: LiftPlan[] = []
  let checked = 0
  let exhausted = false

  /** 每走一段都计一次预算；达到上限立即置标志，绝不继续搜索后再报 NO_PATH。 */
  const advance = <T,>(action: () => T): T | null => {
    if (checked >= opts.budget) { exhausted = true; return null }
    checked += 1
    return action()
  }

  /** 下降 → 确定性对齐 → 落位裁决（所有路径共用，避免漏掉对齐）。 */
  const commit = (cur: LabBox, segs: PathSegment[], kind: PathKind, variant: string): LiftPlan | null => {
    const d = advance(() => drop(cur, others, interior))
    if (!d) return null
    segs.push(d.seg)
    const aligned = seatIfPossible(d.box, others, interior, opts)
    const plan = evaluateFinal(aligned.box, others, interior, opts, segs, kind, checked)
    return { ...plan, seated: aligned.seated, variant }
  }

  // ---- 路径 D：直接（XY 已在目标容差内，只下降）----
  if (!exhausted && Math.abs(box.x - target.x) <= opts.toleranceMm
      && Math.abs(box.y - target.y) <= opts.toleranceMm) {
    const p = commit(box, [], 'DIRECT', 'direct')
    if (p) cands.push(p)
  }

  /**
   * Gate Z2-5：有限、确定性候选扩展。
   * 在原三类正交路径基础上增加：两种提升高度、两种水平转移顺序（X→Y / Y→X）、
   * 两种横向脱离距离。全部走同一套逐段 Swept + 落位复检——候选变多只为找到
   * 原本被单一高度/顺序挡住的可行路径，绝不因"路径短"放松安全门槛。
   *
   * 候选集固定且有序，搜索预算 advance 统一计数；预算耗尽立即置 exhausted，
   * 最终仍按 PATH_FOUND / NO_PATH / BUDGET_EXHAUSTED 三态返回。
   */
  const lifts = Array.from(new Set([opts.liftMm, Math.round(opts.liftMm / 2)]))
  const orders: Array<['x', 'y'] | ['y', 'x']> = [['x', 'y'], ['y', 'x']]
  const detaches = Array.from(new Set([Math.min(600, box.length_mm), Math.min(300, box.length_mm)]))

  /** 提升 → 按 order 顺序平移 → 下降（路径 A 的参数化族）。 */
  const tryLiftTranslate = (liftMm: number, order: ['x', 'y'] | ['y', 'x']) => {
    if (exhausted) return
    const segs: PathSegment[] = []
    let cur = box
    const up = advance(() => step(cur, 'z', liftMm, others, interior))
    if (!up) return
    cur = up.box; segs.push(up.seg)
    if (!full(up.seg, opts.toleranceMm)) return
    let okXY = true
    for (const axis of order) {
      const mv = advance(() => step(cur, axis,
        (axis === 'x' ? target.x : target.y) - cur[axis], others, interior))
      if (!mv) return
      cur = mv.box; segs.push(mv.seg)
      if (!full(mv.seg, opts.toleranceMm)) { okXY = false; break }
    }
    if (!okXY) return
    const p = commit(cur, segs, 'LIFT_TRANSLATE_DROP', `lift${liftMm}/${order.join('→')}`)
    if (p) cands.push(p)
  }

  /** 先横移脱离 → 提升 → 平移 → 下降（路径 B 的参数化族）。 */
  const tryLateral = (detachMm: number, liftMm: number, order: ['x', 'y'] | ['y', 'x']) => {
    if (exhausted) return
    const segs: PathSegment[] = []
    let cur = box
    const away = target.x >= box.x ? -1 : 1
    const det = advance(() => step(cur, 'x', away * detachMm, others, interior))
    if (!det) return
    cur = det.box; segs.push(det.seg)
    const up = advance(() => step(cur, 'z', liftMm, others, interior))
    if (!up) return
    cur = up.box; segs.push(up.seg)
    if (!full(up.seg, opts.toleranceMm)) return
    let okXY = true
    for (const axis of order) {
      const mv = advance(() => step(cur, axis,
        (axis === 'x' ? target.x : target.y) - cur[axis], others, interior))
      if (!mv) return
      cur = mv.box; segs.push(mv.seg)
      if (!full(mv.seg, opts.toleranceMm)) { okXY = false; break }
    }
    if (!okXY) return
    const p = commit(cur, segs, 'LATERAL_LIFT_TRANSLATE_DROP',
      `detach${detachMm}/lift${liftMm}/${order.join('→')}`)
    if (p) cands.push(p)
  }

  for (const lift of lifts) {
    for (const order of orders) {
      tryLiftTranslate(lift, order)
      if (exhausted) break
    }
    if (exhausted) break
  }
  if (!exhausted) {
    for (const detach of detaches) {
      for (const lift of lifts) {
        for (const order of orders) {
          tryLateral(detach, lift, order)
          if (exhausted) break
        }
        if (exhausted) break
      }
      if (exhausted) break
    }
  }

  const ok = cands.filter((c) => c.status === 'PATH_FOUND').sort((a, b) => a.score - b.score)
  if (ok.length) return ok[0]
  if (exhausted || checked >= opts.budget) {
    return {
      status: 'BUDGET_EXHAUSTED', kind: null, segments: [], finalPose: null,
      contactId: null, supportRatio: 0, seated: false,
      reason: `候选检查达预算 ${opts.budget}，不能判定为无路径`, checked, score: Infinity,
    }
  }
  return {
    status: 'NO_PATH', kind: null, segments: [], finalPose: null,
    contactId: null, supportRatio: 0, seated: false,
    reason: cands[0]?.reason || '所有候选路径均被阻挡或落点无支撑', checked, score: Infinity,
  }
}
