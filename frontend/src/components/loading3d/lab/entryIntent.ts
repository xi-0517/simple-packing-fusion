/**
 * UI V3.2 P0-04 · 尊重用户目标位置的入柜落点策略（纯函数）
 *
 * 要解决的问题：V3.1 的 entryDropPose 无条件 `sameZ:true` 锁死地坪层，
 * 用户把货拖到已有货顶部（希望叠放）时，系统优先找柜底空位、把货移到
 * 旁边——几何上没碰撞，但完全违背了用户的空间意图。
 *
 * 本模块只回答一个问题：**在用户指的位置/高度附近，最近的一个几何上
 * 站得住的地方在哪**。它不改朝向、不做业务判定（客户层数/承重/配垛）、
 * 不写库、不改 Plan；落位后的服务端 Validator 仍是唯一权威。
 *
 * 四级候选策略（任务书 §6 Phase 2）：
 *   ① 目标位置：用户指针所指的水平位置 + 目标高度（若明确指向某货顶面）。
 *      先用 `sameZ:true` 锁在该高度层搜索——尊重「放到货顶上」的意图。
 *   ② 目标附近：目标水平位置附近环形外扩（resolveEntryPose 默认行为）。
 *   ③ 其他就近：目标层确实无位时才放开换层（含柜底、其他顶面）。
 *   ④ 无合法位置：返回 status=NO_FEASIBLE_POSITION，调用方保留待放置态、
 *      由几何预检如实标红，绝不伪造合法落点。
 *
 * 与既有 `resolveEntryPose` 的关系：本函数是它的**薄策略封装**，所有几何
 * 可行性判定（越界/重叠/支撑率）都委托给它的 `makeFits`/`checkPose`，口径
 * 完全一致。唯一新增的是「目标高度优先」的层选择顺序。
 */

import { resolveEntryPose } from './labEntry.ts'
import type { EntryResult, EntryStatus } from './labEntry.ts'
import type { LabBox, LabInterior } from './labMath.ts'

export type EntryIntentInput = {
  self: { id: string; length_mm: number; width_mm: number; height_mm: number }
  others: LabBox[]
  interior: LabInterior
  /** 用户指针换算出的期望箱底 XY（可为越界值，内部夹紧）。 */
  want: { x: number; y: number }
  /**
   * 用户明确指向的目标高度层（mm）：指针射线命中某件已有货时，取该货顶面 z。
   * - 传入有效值（>0 且能容纳本箱）：先锁该层找，尊重「放货顶上」意图。
   * - null / undefined：用户指向空地，直接从柜底开始（尊重原始落点）。
   */
  targetTopZ?: number | null
  stepMm?: number
  budget?: number
}

export type EntryIntentResult = {
  status: EntryStatus
  pose: { x: number; y: number; z: number } | null
  adjusted: boolean
  checked: number
  reason: string
  /** 落点来自哪一级策略，供 UI 明示「已就近调整」与诊断。 */
  tier: 'TARGET' | 'TARGET_LAYER' | 'NEARBY' | 'OTHER_LAYER' | 'NONE'
}

function normalise(r: EntryResult, tier: EntryIntentResult['tier']): EntryIntentResult {
  return {
    status: r.status,
    pose: r.pose,
    adjusted: r.adjusted,
    checked: r.checked,
    reason: r.reason,
    tier,
  }
}

/**
 * 目标位置优先的入柜落点。
 *
 * 关键：先用 `sameZ:true` 把搜索锁在目标高度层（用户指货顶 → 就试货顶），
 * 找到才算尊重意图；找不到再放开换层。全程几何判定委托 resolveEntryPose，
 * 因此支撑率、越界、重叠口径与实验室/几何预检完全一致。
 */
export function resolveEntryIntent(input: EntryIntentInput): EntryIntentResult {
  const { self, others, interior, want } = input
  const targetZ = input.targetTopZ
  const hasTarget = typeof targetZ === 'number'
    && targetZ > 0
    && targetZ + self.height_mm <= interior.height_mm + 0.5

  // ① 目标位置 + 目标高度层：锁层搜索，最尊重用户意图。
  if (hasTarget) {
    const atTarget = resolveEntryPose({
      self, others, interior,
      want: { x: want.x, y: want.y, z: targetZ! },
      sameZ: true,
      stepMm: input.stepMm,
      budget: input.budget,
    })
    if (atTarget.status === 'FEASIBLE_POSITION_FOUND') {
      // 指针 XY 没变、只落在目标层：这是「用户想要的那个位置」，不算被挪动。
      return normalise(atTarget, (atTarget.pose && Math.abs(atTarget.pose.z - targetZ!) <= 1)
        ? 'TARGET' : 'TARGET_LAYER')
    }
  }

  // ② 目标附近（同层环形外扩，含柜底）：若用户指空地（无目标层），这是首选；
  //    若用户指货顶但该层无位，这是「保留水平意图」的就近退让。
  const near = resolveEntryPose({
    self, others, interior,
    want: { x: want.x, y: want.y, z: hasTarget ? targetZ! : 0 },
    sameZ: true,
    stepMm: input.stepMm,
    budget: input.budget,
  })
  if (near.status === 'FEASIBLE_POSITION_FOUND') {
    return normalise(near, 'NEARBY')
  }

  // ③ 其他就近：目标层及其附近确实无位，才放开换层（柜底/其他顶面）。
  const any = resolveEntryPose({
    self, others, interior,
    want: { x: want.x, y: want.y },
    sameZ: false,
    stepMm: input.stepMm,
    budget: input.budget,
  })
  if (any.status === 'FEASIBLE_POSITION_FOUND') {
    return normalise(any, 'OTHER_LAYER')
  }

  // ④ 无合法位置：如实返回失败，调用方保留待放置态、几何预检标红。
  return normalise(any, 'NONE')
}
