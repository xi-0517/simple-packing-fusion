/**
 * 智能装箱工作站 · 四模式共享工作区会话上下文。
 *
 * 这里只做“从权威 Plan / 求解结果提取物理实验室所需上下文”的纯函数。
 * 它不持有状态、不重算坐标、不改客户规则，也不把预览写成正式方案。
 */
import { createLabSession, type LabSession } from '../loading3d/lab/labSession.ts'
import type { SimpleContainer, SimplePackage, SimpleSolveResult, V351PlanRecord } from '../../api/simplePacking'

export type WorkstationMode = 'A' | 'B' | 'B+' | 'M'

export type SharedLabContext = {
  /** 同一方案同一柜位的稳定 key；key 不变就不重建 LabSession。 */
  key: string
  sourceMode: WorkstationMode
  planId: string
  planHash: string
  planRevision: number | null
  /** 方案建立时锚定的货物 digest；与当前 parse digest 不等即为候选失效。 */
  planDigest: string | null
  /** 稳定的柜实例 ID（plan.id + slot）与显示箱号。 */
  containerId: string
  containerLabel: string
  slot: number
  code: string
  interior: { length_mm: number; width_mm: number; height_mm: number; door_height_mm?: number }
  /** 来自正式 Plan 快照或 A 模式求解结果的真实坐标。 */
  coords: Array<Record<string, unknown>>
  /** 来自 Plan 快照的 cargo_packages；缺失时回落到页面解析结果并显式提醒。 */
  packages: Array<Record<string, unknown>>
  cargoSourceNote: string | null
}

type ContainerLike = Pick<SimpleContainer,
  'code' | 'internal_length_mm' | 'internal_width_mm' | 'internal_height_mm' | 'door_height_mm'>

function interiorOf(containers: ContainerLike[], code: string) {
  const spec = containers.find((c) => c.code === code)
  return {
    length_mm: Number(spec?.internal_length_mm ?? 0),
    width_mm: Number(spec?.internal_width_mm ?? 0),
    height_mm: Number(spec?.internal_height_mm ?? 0),
    door_height_mm: spec?.door_height_mm,
  }
}

function records(value: unknown): Array<Record<string, unknown>> {
  return Array.isArray(value) ? value as Array<Record<string, unknown>> : []
}

function anchorDigestOf(snapshot: Record<string, unknown>): string | null {
  const anchor = snapshot.solve_anchor as Record<string, unknown> | undefined
  const digest = anchor?.client_digest ?? anchor?.resulting_digest
  return digest ? String(digest) : null
}

/** B / B+ / M：从 V351 正式 Plan 快照提取当前柜位的完整摆放状态。 */
export function contextFromV351Plan(input: {
  plan: V351PlanRecord
  slot: number
  mode: WorkstationMode
  containers: ContainerLike[]
  fallbackPackages: Array<Record<string, unknown>>
}): SharedLabContext {
  const { plan, slot, mode, containers, fallbackPackages } = input
  const perBin = records(plan.snapshot?.per_bin)
  const bin = perBin.find((b) => Number(b.slot) === slot) ?? perBin[slot] ?? {}
  const coords = records(bin.coords)
  const code = String(bin.code ?? plan.snapshot?.container_code ?? '20GP')
  const planCargo = records(plan.snapshot?.cargo_packages)
  const sameSource = planCargo.length > 0
  return {
    key: `${plan.id}:${slot}`,
    sourceMode: mode,
    planId: plan.id,
    planHash: plan.plan_hash,
    planRevision: plan.revision ?? null,
    planDigest: anchorDigestOf(plan.snapshot ?? {}),
    containerId: `${plan.id}:${slot}`,
    containerLabel: `C${slot + 1}`,
    slot,
    code,
    interior: interiorOf(containers, code),
    coords,
    packages: sameSource ? planCargo : fallbackPackages,
    cargoSourceNote: sameSource
      ? null
      : '该 Plan 快照没有货物明细，工作区暂用页面当前解析结果；提交前服务端仍会按正式快照裁决。',
  }
}

/** A：把服务端基础求解结果按柜位整理成与其他模式相同的上下文。 */
export function contextFromBasicResult(input: {
  plan: V351PlanRecord
  result: SimpleSolveResult
  slot: number
  code: string
  containers: ContainerLike[]
  parsedPackages: SimplePackage[]
}): SharedLabContext {
  const { plan, result, slot, code, containers, parsedPackages } = input
  const coords: Array<Record<string, unknown>> = result.placements
    .filter((p) => p.container_index === slot)
    .map((p) => ({
      cargo_id: p.cargo_id,
      x: p.x, y: p.y, z: p.z,
      length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
      rotated: p.rotated, tier: p.tier,
      mass_basis: p.mass_basis,
      gross_weight_kg: p.gross_weight_kg,
      planning_mass_kg: p.planning_mass_kg,
      support_below: p.support_below,
    }))
  return {
    key: `${plan.id}:${slot}`,
    sourceMode: 'A',
    planId: plan.id,
    planHash: plan.plan_hash,
    planRevision: plan.revision ?? null,
    planDigest: anchorDigestOf(plan.snapshot ?? {}),
    containerId: `${plan.id}:${slot}`,
    containerLabel: `C${slot + 1}`,
    slot,
    code,
    interior: interiorOf(containers, code),
    coords,
    packages: parsedPackages as unknown as Array<Record<string, unknown>>,
    cargoSourceNote: 'A 模式基础结果已锚定为独立人工草稿；服务端原始求解结果不被改写。',
  }
}

/** 只有上下文 key 变化时才重建 LabSession；模式切换不重建。 */
/** 工作区草稿版本：历史步数 + 最近一次快照时间，供四模式显示/比对同一份草稿。 */
export function draftVersionOf(session: LabSession): number {
  const last = session.history.length ? session.history[session.history.length - 1].at : 0
  return session.history.length * 1_000_000 + Math.min(999_999, last % 1_000_000)
}

export function sessionForContext(
  context: SharedLabContext,
  existing: { key: string; session: LabSession } | null,
): { key: string; session: LabSession } {
  if (existing && existing.key === context.key) return existing
  return {
    key: context.key,
    session: createLabSession({
      id: `workstation-${context.key}-${Date.now()}`,
      slot: context.slot,
      code: context.code,
      interior: {
        length_mm: context.interior.length_mm,
        width_mm: context.interior.width_mm,
        height_mm: context.interior.height_mm,
      },
      coords: context.coords,
      packages: context.packages,
    }),
  }
}
