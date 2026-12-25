/**
 * 三维物理操控实验室 · 抽出货物后的重力级联（纯函数）
 *
 * 职责只有一个：**被抽走一件货以后，让上方真正失去支撑的货沿 Z 轴落到新的
 * 稳定面上**。它不做重排、不做优化、不改变 X/Y，也不改任何正式方案。
 *
 * 三条不能含糊的原则：
 *
 * 1. **支撑关系是几何事实，不是"高度比它高"**。
 *    上方货物必须真正压在被抽走那件的顶面上（投影有正面积交叠、且底面与该
 *    顶面齐平）才进入受影响区域。只是"Z 更大"不算——两件并排的货，抽走其中
 *    一件，另一件不该动。
 *
 * 2. **剩余支撑仍然达标就不动**。
 *    A 同时压在 B、C 上，抽走 B；若 C 仍满足承载率要求，A 原地不动。这条
 *    直接对应任务书 G3 用例。
 *
 * 3. **算不出来就明说，不硬摆**。
 *    落下后支撑仍不足、或下落路径被挡，一律留在"首次几何接触"位置并标记
 *    原因，交给界面显示与后端 Validator 定性。绝不为了画面整齐编一个高度。
 *
 * 计算量与"受影响区域"：只对"被抽走那件的上方闭包"做落体迭代，其余货物只
 * 作为静态障碍参与首次接触计算。180 件货抽一件时，参与迭代的通常只有个位数。
 */

import { HEIGHT_EPS, supportInfo } from '../poseCheck.ts'
import { EPS, firstContactZ, type LabBox, type LabInterior } from './labMath.ts'

export type CascadeBox = LabBox

export type CascadeMove = {
  id: string
  /** 抽出前的原始高度（不是上一次迭代的高度）。 */
  fromZ: number
  /** 最终停下的高度。 */
  toZ: number
  dropMm: number
  /** 落定后真正托住它的货物 id（空 = 柜底）。 */
  supportIds: string[]
  /** 落定后底面被支撑的比例。 */
  supportRatio: number
  status: 'SETTLED' | 'SUPPORT_INSUFFICIENT'
  note: string
}

export type CascadeUnresolved = {
  id: string
  z: number
  supportRatio: number
  cause: 'NO_FURTHER_DROP' | 'SUPPORT_INSUFFICIENT' | 'BLOCKED_BY_OVERLAP'
}

export type CascadeResult = {
  removedId: string | null
  /** 参与落体计算的货物（受影响区域）。 */
  region: string[]
  moves: CascadeMove[]
  unresolved: CascadeUnresolved[]
  /** 最终仍存在的三维重叠（正常应为空；非空说明有 bug，必须显式上报）。 */
  collisions: string[]
  iterations: number
  truncated: boolean
  note: string
}

function overlaps1d(a0: number, a1: number, b0: number, b1: number): number {
  return Math.min(a1, b1) - Math.max(a0, b0)
}

function footprintOverlap(a: CascadeBox, b: CascadeBox): boolean {
  return overlaps1d(a.x, a.x + a.length_mm, b.x, b.x + b.length_mm) > EPS
    && overlaps1d(a.y, a.y + a.width_mm, b.y, b.y + b.width_mm) > EPS
}

function overlaps3d(a: CascadeBox, b: CascadeBox): boolean {
  return footprintOverlap(a, b)
    && overlaps1d(a.z, a.z + a.height_mm, b.z, b.z + b.height_mm) > EPS
}

/** 底面支撑情况：口径与后端 `support_geometry` / `poseCheck.supportInfo` 一致。 */
export function supportOf(box: CascadeBox, others: CascadeBox[]): {
  ratio: number; ids: string[]; onFloor: boolean
} {
  if (box.z <= EPS) return { ratio: 1, ids: [], onFloor: true }
  const info = supportInfo(
    { ...box, fpX: box.length_mm, fpY: box.width_mm },
    others.map((o) => ({
      cargo_id: o.id, x: o.x, y: o.y, z: o.z,
      length_mm: o.length_mm, width_mm: o.width_mm, height_mm: o.height_mm,
    })),
  )
  return { ratio: info.ratio, ids: info.supportIds, onFloor: false }
}

/**
 * 受影响区域：被抽走那件上方的"支撑闭包"。
 *
 * 注意入参是**被抽走那件的几何**，不是它的 id：它已经从布局里删掉了，只剩
 * 调用方手里那一份坐标。拿 id 去布局里找，永远找不到，区域就恒为空——那样
 * 级联会静默地什么都不做（最危险的一种"看起来正常"）。
 *
 * 先取直接压在它顶面上的件，再逐层向上扩展。这个集合就是可能要动的全部货物；
 * 集合之外的货无论多高都不参与落体（它们根本没压在被抽走的这件上）。
 */
export function affectedRegion(placements: CascadeBox[], removed: CascadeBox): string[] {
  const out = new Set<string>()
  const queue: CascadeBox[] = []

  const pushAbove = (base: CascadeBox) => {
    const top = base.z + base.height_mm
    for (const p of placements) {
      if (p.id === base.id || out.has(p.id)) continue
      if (Math.abs(p.z - top) > HEIGHT_EPS) continue
      if (!footprintOverlap(p, base)) continue
      out.add(p.id)
      queue.push(p)
    }
  }

  pushAbove(removed)
  while (queue.length) {
    const current = queue.shift() as CascadeBox
    pushAbove(current)
  }
  return [...out].sort()
}

/**
 * 抽出货物后执行级联下落。
 *
 * @param placements 抽出**之后**的布局（被抽走的件已经不在里面）。
 * @param need       本次判定的承载率要求（实验口径，可为人工值）。
 * @returns 只读结果；真正的布局由调用方用 `applyCascade` 合并，避免本函数
 *          有"顺手改入参"的副作用。
 */
export function cascadeAfterRemoval(
  placements: CascadeBox[],
  interior: LabInterior,
  opts: {
    need: number
    /** 被抽走那件的几何（已不在 placements 里）。 */
    removed?: CascadeBox | null
    maxIterations?: number
    /** 受影响区域上限：超过就不算，直接报 truncated（不猜）。 */
    maxRegion?: number
  },
): CascadeResult {
  const need = Math.min(1, Math.max(0, Number.isFinite(opts.need) ? opts.need : 1))
  const removed = opts.removed ?? null
  const removedId = removed?.id ?? null
  const maxIterations = opts.maxIterations ?? 12
  const maxRegion = opts.maxRegion ?? 400

  const work: CascadeBox[] = placements.map((p) => ({ ...p }))
  const region = removed
    ? affectedRegion(work, removed)
    : work.map((p) => p.id).sort()

  if (region.length > maxRegion) {
    return {
      removedId, region: region.slice(0, maxRegion), moves: [], unresolved: [], collisions: [],
      iterations: 0, truncated: true,
      note: `受影响区域 ${region.length} 件超过预算 ${maxRegion} 件，未执行级联（不猜结果）`,
    }
  }

  const candidates = new Set(region)
  /** 同一件货可能分几轮下落，只保留"最初 → 最终"，便于界面读。 */
  const firstFrom = new Map<string, number>()
  const finalZ = new Map<string, number>()
  const blocked: CascadeUnresolved[] = []

  let iterations = 0
  let changed = true
  let truncated = false

  while (changed) {
    if (iterations >= maxIterations) { truncated = true; break }
    changed = false
    iterations += 1
    // 从低到高处理：下层先落定，上层的首次接触才有正确基准。
    const ordered = work
      .filter((p) => candidates.has(p.id))
      .sort((a, b) => (a.z - b.z) || (a.id < b.id ? -1 : 1))

    for (const box of ordered) {
      if (box.z <= EPS) continue
      const others = work.filter((p) => p.id !== box.id)
      if (supportOf(box, others).ratio >= need - 1e-6) continue

      const contact = firstContactZ(box, others, 0)
      // 已经在某个面上"贴着"，但那个面的支撑率不达标：落不下去，交给最后统一上报。
      if (contact.z >= box.z - EPS) continue

      const fromZ = box.z
      box.z = contact.z
      const clash = others.filter((o) => overlaps3d(box, o))
      if (clash.length) {
        // 理论上不该发生（firstContactZ 已保证停在接触面）；真发生了就退回原高度，
        // 绝不保留一个穿模的位置。
        box.z = fromZ
        blocked.push({
          id: box.id, z: fromZ,
          supportRatio: supportOf(box, others).ratio,
          cause: 'BLOCKED_BY_OVERLAP',
        })
        continue
      }
      if (!firstFrom.has(box.id)) firstFrom.set(box.id, fromZ)
      finalZ.set(box.id, box.z)
      changed = true
    }
  }

  // 落定后的支撑复核（只报区域内；区域外的既有悬空不属于本次操作造成）。
  const moves: CascadeMove[] = []
  const unresolved: CascadeUnresolved[] = []
  for (const box of work) {
    if (!finalZ.has(box.id)) continue
    const others = work.filter((p) => p.id !== box.id)
    const sup = supportOf(box, others)
    const ok = sup.ratio >= need - 1e-6
    const fromZ = firstFrom.get(box.id) ?? box.z
    moves.push({
      id: box.id,
      fromZ,
      toZ: box.z,
      dropMm: Math.max(0, fromZ - box.z),
      supportIds: sup.ids,
      supportRatio: sup.ratio,
      status: ok ? 'SETTLED' : 'SUPPORT_INSUFFICIENT',
      note: ok
        ? (sup.onFloor ? '落至柜底' : `由 ${sup.ids.join('、') || '下方货物'} 支撑 ${(sup.ratio * 100).toFixed(0)}%`)
        : `仅 ${(sup.ratio * 100).toFixed(0)}% 底面积被支撑（要求 ${(need * 100).toFixed(0)}%），需人工确认`,
    })
    if (!ok) {
      unresolved.push({
        id: box.id, z: box.z, supportRatio: sup.ratio, cause: 'SUPPORT_INSUFFICIENT',
      })
    }
  }
  moves.sort((a, b) => a.fromZ - b.fromZ || (a.id < b.id ? -1 : 1))

  // 兜底：区域内仍悬空、但一次都没落下的货物（例如下方被别的货挡住）。
  for (const box of work) {
    if (!candidates.has(box.id) || finalZ.has(box.id) || box.z <= EPS) continue
    const sup = supportOf(box, work.filter((p) => p.id !== box.id))
    if (sup.ratio >= need - 1e-6) continue
    unresolved.push({
      id: box.id, z: box.z, supportRatio: sup.ratio, cause: 'NO_FURTHER_DROP',
    })
  }
  for (const b of blocked) {
    if (!unresolved.some((u) => u.id === b.id)) unresolved.push(b)
  }

  const collisions: string[] = []
  for (let i = 0; i < work.length; i += 1) {
    for (let j = i + 1; j < work.length; j += 1) {
      if (overlaps3d(work[i], work[j])) collisions.push(`${work[i].id}×${work[j].id}`)
    }
  }

  const body = moves.length
    ? `自动下落 ${moves.length} 件${unresolved.length ? `，其中 ${unresolved.length} 件支撑不足待确认` : '，全部落定'}`
    : (unresolved.length ? `${unresolved.length} 件支撑不足但无法继续下落（需人工确认）` : '没有货物失去支撑，布局保持不变')
  const note = truncated
    ? `已达迭代上限 ${maxIterations} 轮，结果不完整（需人工复核）；${body}`
    : body

  return {
    removedId,
    region,
    moves,
    unresolved,
    collisions,
    iterations,
    truncated,
    note,
  }
}

/** 把级联结果合并回布局（只改 z；X/Y/朝向一律不动）。 */
export function applyCascade<T extends { id: string; z: number }>(
  placements: T[], result: CascadeResult,
): T[] {
  if (!result.moves.length) return placements
  const byId = new Map(result.moves.map((m) => [m.id, m]))
  return placements.map((p) => {
    const move = byId.get(p.id)
    return move ? { ...p, z: move.toZ } : p
  })
}

export type { LabInterior }
