/**
 * Gate V4.1-D · 实验室草稿快照（纯函数，可单测）
 *
 * 草稿 ≠ 正式 Plan：这里只序列化实验室会话的可恢复状态（柜内落位 / 暂存 /
 * 待装 / 状态 / 基准布局）。保存与恢复都不触碰服务端正式方案，正式应用仍走
 * preview → 生产 Validator → confirm。
 *
 * 服务端只在 plan 身份 CLEAN 时才回传 snapshot；冲突时前端保留当前 session，
 * 只用返回的 identity 提示，绝不覆盖用户正在做的操作。
 */
import type { LabCargo, LabPlacement, LabSession } from './labSession.ts'
import type { LabStaged } from './labStaging.ts'

export type LabDraftSnapshot = {
  version: 1
  id: string
  slot: number
  code: string
  interior: LabSession['interior']
  baseline: LabPlacement[]
  placements: LabPlacement[]
  staged: LabStaged[]
  pool: LabCargo[]
  states: LabSession['states']
  log: LabSession['log']
}

/** 把当前会话序列化为草稿快照；undo/redo 历史不进草稿（恢复后从干净历史开始）。 */
export function toDraftSnapshot(session: LabSession): LabDraftSnapshot {
  return {
    version: 1,
    id: session.id,
    slot: session.slot,
    code: session.code,
    interior: { ...session.interior },
    baseline: session.baseline.map((p) => ({ ...p })),
    placements: session.placements.map((p) => ({ ...p })),
    staged: (session.staged ?? []).map((s) => ({ ...s })),
    pool: session.pool.map((c) => ({ ...c })),
    states: { ...session.states },
    log: session.log.map((e) => ({ ...e })),
  }
}

/** 从草稿快照恢复会话。历史清空 = 恢复点即新的起点，不继承旧 undo 栈。 */
export function fromDraftSnapshot(snapshot: Record<string, unknown>): LabSession | null {
  if (!snapshot || snapshot.version !== 1) return null
  if (!Array.isArray(snapshot.placements) || !Array.isArray(snapshot.pool)) return null
  return {
    id: String(snapshot.id ?? `lab-restored-${Date.now()}`),
    slot: Number(snapshot.slot ?? 0),
    code: String(snapshot.code ?? ''),
    interior: snapshot.interior as LabSession['interior'],
    baseline: (snapshot.baseline as LabPlacement[]) ?? [],
    placements: snapshot.placements as LabPlacement[],
    staged: (snapshot.staged as LabStaged[]) ?? [],
    pool: snapshot.pool as LabCargo[],
    states: (snapshot.states as LabSession['states']) ?? {},
    log: (snapshot.log as LabSession['log']) ?? [],
    history: [],
    future: [],
  }
}

/** 草稿身份冲突文案：区分 CONFLICT（源 Plan 已变）与 UNKNOWN（无 Plan 可校验）。 */
export function draftConflictMessage(identity: {
  status?: string
  reasons?: string[]
} | null): string {
  if (!identity) return '草稿身份未知，禁止恢复。'
  if (identity.status === 'CONFLICT') {
    return `源方案已变更或 Hash/revision 不一致，禁止静默覆盖当前操作。${
      (identity.reasons ?? []).join('；')}`
  }
  if (identity.status === 'UNKNOWN') {
    return '无法校验草稿对应的源方案（方案缺失或身份不明），禁止恢复。'
  }
  return ''
}
