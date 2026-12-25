/**
 * 三维物理操控实验室 · 抓取前空间准入（纯函数）
 *
 * 只回答一个问题：**这只货，在当前这柜子里，还有没有一个能放的位置。**
 *
 * 三态，缺一不可：
 *   · FEASIBLE   —— 找到一个几何上站得住的位姿（不越界、不与任何货重叠）。
 *                   注意：找到位置 ≠ 业务合法。支撑/承重/层数仍要落地后再判。
 *   · NO_FEASIBLE—— 能证明放不下。只有两种情形敢这么报：尺寸在所有允许朝向下
 *                   都超柜，或**穷举完整个极值点候选集**仍无一可行。
 *   · UNKNOWN    —— 没算完（预算/时间耗尽），或者数据不足以判断。
 *                   UNKNOWN 绝不等于"没空间"，也绝不等于"可以放"。
 *
 * 候选集为什么是"极值点"而不是网格：
 *   轴对齐箱体有一个性质——任何可行的位姿都可以沿 −x/−y/−z 平移，直到抵住
 *   柜壁或别的箱子，而平移不会让它从可行变成不可行。所以任何一个可行解，
 *   都存在一个"贴着某个面"的等价解。候选集取 {0} ∪ {别人的远侧面} ∪
 *   {别人的近侧面 − 自身尺寸}，就能覆盖这些等价解。这是穷举可证明的，
 *   比网格扫描的"没扫到就当没有"可靠得多。
 *
 * 代价是候选量随货量立方增长（180 件约 3.6e2³）。所以必须有预算：超了
 * 就老实报 UNKNOWN，不猜。
 */

import { EPS, type LabBox, type LabInterior } from './labMath.ts'

export type PrecheckStatus = 'FEASIBLE' | 'NO_FEASIBLE' | 'UNKNOWN'

export type Orientation = {
  length_mm: number
  width_mm: number
  height_mm: number
  rotated: boolean
}

export type PrecheckResult = {
  status: PrecheckStatus
  /** 机器可读的原因码，界面按它决定措辞与颜色。 */
  reason: string
  /** 给人看的一句话。 */
  detail: string
  position?: { x: number; y: number; z: number; rotated: boolean }
  checked: number
  elapsedMs: number
  /** 判据说明，报告里要能复述"凭什么这么说"。 */
  method: string
}

const METHOD = '极值点穷举（柜壁 + 各箱六个表面），允许朝向逐一枚举'

function overlapsPositive(a: LabBox, b: LabBox): boolean {
  const dx = Math.min(a.x + a.length_mm, b.x + b.length_mm) - Math.max(a.x, b.x)
  const dy = Math.min(a.y + a.width_mm, b.y + b.width_mm) - Math.max(a.y, b.y)
  const dz = Math.min(a.z + a.height_mm, b.z + b.height_mm) - Math.max(a.z, b.z)
  return dx > EPS && dy > EPS && dz > EPS
}

function inBounds(box: LabBox, interior: LabInterior): boolean {
  return box.x >= -EPS && box.y >= -EPS && box.z >= -EPS
    && box.x + box.length_mm <= interior.length_mm + EPS
    && box.y + box.width_mm <= interior.width_mm + EPS
    && box.z + box.height_mm <= interior.height_mm + EPS
}

/**
 * 去重 + 夹到合法区间；保留 1e-6 精度避免浮点重复。
 *
 * Gate AUTO-PLACE-1.1：导出给智能就近落位复用同一套极值点口径（柜壁 + 已装
 * 货物表面）。这不新建装箱算法：候选来源、去重和 EPS 仍是本函数。
 */
export function extremeAxisCandidates(values: number[], limit: number): number[] {
  const seen = new Set<number>()
  const out: number[] = []
  for (const raw of values) {
    if (!Number.isFinite(raw)) continue
    if (raw < -EPS || raw > limit + EPS) continue
    const v = Math.min(Math.max(0, raw), limit)
    const key = Math.round(v * 1000) / 1000
    if (seen.has(key)) continue
    seen.add(key)
    out.push(v)
  }
  return out.sort((a, b) => a - b)
}

export function precheckSpace(input: {
  cargoId: string
  orientations: Orientation[]
  others: LabBox[]
  interior: LabInterior
  /** 最多检查多少个位姿；默认 240 000（约 0.2s 量级）。 */
  maxChecks?: number
  /** 时间预算（ms）；默认 400。 */
  timeBudgetMs?: number
  now?: () => number
}): PrecheckResult {
  const now = input.now ?? (() => (typeof performance !== 'undefined' ? performance.now() : Date.now()))
  const started = now()
  const maxChecks = input.maxChecks ?? 240_000
  const timeBudget = input.timeBudgetMs ?? 400
  const { interior, others } = input

  // 1) 尺寸能不能塞进去——这是唯一可以"一眼证明"的不可行。
  const fits = input.orientations.filter((o) => o.length_mm <= interior.length_mm + EPS
    && o.width_mm <= interior.width_mm + EPS
    && o.height_mm <= interior.height_mm + EPS)
  if (!fits.length) {
    return {
      status: 'NO_FEASIBLE',
      reason: 'DIMENSION_EXCEEDS_INTERIOR',
      detail: `该货物在允许的 ${input.orientations.length} 个朝向下都超出柜内净尺寸`
        + `（柜内 ${interior.length_mm}×${interior.width_mm}×${interior.height_mm} mm）`,
      checked: 0,
      elapsedMs: Math.round(now() - started),
      method: '尺寸直接比较',
    }
  }

  // 2) 极值点枚举。Z 从小到大：先看能不能落地，再看要悬空的。
  let checked = 0
  let truncated = false

  for (const o of fits) {
    const limitX = interior.length_mm - o.length_mm
    const limitY = interior.width_mm - o.width_mm
    const limitZ = interior.height_mm - o.height_mm

    const xs = extremeAxisCandidates([0, limitX,
      ...others.flatMap((b) => [b.x + b.length_mm, b.x - o.length_mm])], limitX)
    const ys = extremeAxisCandidates([0, limitY,
      ...others.flatMap((b) => [b.y + b.width_mm, b.y - o.width_mm])], limitY)
    const zs = extremeAxisCandidates([0, limitZ,
      ...others.flatMap((b) => [b.z + b.height_mm, b.z - o.height_mm])], limitZ)

    for (const z of zs) {
      for (const x of xs) {
        for (const y of ys) {
          checked += 1
          if (checked > maxChecks || (checked % 256 === 0 && now() - started > timeBudget)) {
            truncated = true
            break
          }
          const probe: LabBox = {
            id: input.cargoId, x, y, z,
            length_mm: o.length_mm, width_mm: o.width_mm, height_mm: o.height_mm,
          }
          if (!inBounds(probe, interior)) continue
          let clash = false
          for (const b of others) {
            if (overlapsPositive(probe, b)) { clash = true; break }
          }
          if (clash) continue
          return {
            status: 'FEASIBLE',
            reason: 'POSITION_FOUND',
            detail: `找到候选位姿 X${Math.round(x)} / Y${Math.round(y)} / Z${Math.round(z)} mm`
              + (o.rotated ? '（水平旋转 90°）' : ''),
            position: { x, y, z, rotated: o.rotated },
            checked,
            elapsedMs: Math.round(now() - started),
            method: METHOD,
          }
        }
        if (truncated) break
      }
      if (truncated) break
    }
    if (truncated) break
  }

  if (truncated) {
    return {
      status: 'UNKNOWN',
      reason: 'SEARCH_BUDGET_EXHAUSTED',
      detail: `已检查 ${checked} 个候选位姿仍未找到位置，搜索预算耗尽——`
        + '不能据此断定没有空间，请缩小范围重试或调整布局',
      checked,
      elapsedMs: Math.round(now() - started),
      method: METHOD,
    }
  }

  return {
    status: 'NO_FEASIBLE',
    reason: 'NO_EXTREME_POINT_POSITION',
    detail: `在允许的 ${fits.length} 个朝向下穷举了 ${checked} 个极值点位姿，全部越界或与既有货物重叠`,
    checked,
    elapsedMs: Math.round(now() - started),
    method: METHOD,
  }
}

/** 界面用的短标签。 */
export function precheckLabel(status: PrecheckStatus): string {
  if (status === 'FEASIBLE') return '有空位'
  if (status === 'NO_FEASIBLE') return '无可用空间'
  return '无法确认'
}
