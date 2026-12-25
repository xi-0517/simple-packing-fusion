/** PC 与小程序共用的共享草稿差异 → 服务端顺序批次转换（纯函数，可独立单测）。 */
import type { DraftBatchOperation } from '../api/simplePacking'
import type { LabPlacement } from '../components/loading3d/lab/labSession'

export type SharedFormalDiff = {
  removals: string[]
  adds: LabPlacement[]
  moves: LabPlacement[]
  count: number
  blockedReason: string | null
}

/** 将共享草稿差异转换为 PC/小程序统一的服务端顺序操作批次。 */
export function buildDraftBatchOps(diff: SharedFormalDiff, slot: number): DraftBatchOperation[] {
  const ops: DraftBatchOperation[] = []
  for (const id of diff.removals) {
    ops.push({ op_id: `unplace-${id}`, type: 'UNPLACE', cargo_id: id })
  }
  const addIds = new Set(diff.adds.map((p) => p.id))
  const ordered = [...diff.adds, ...diff.moves].sort((a, b) => {
    if (Math.abs(a.z - b.z) > 0.01) return a.z - b.z
    return (b.length_mm * b.width_mm) - (a.length_mm * a.width_mm)
  })
  for (const p of ordered) {
    const isAdd = addIds.has(p.id)
    ops.push({
      op_id: `${isAdd ? 'place' : 'move'}-${p.id}`,
      type: isAdd ? 'PLACE' : 'MOVE',
      cargo_id: p.id,
      slot,
      from_slot: isAdd ? undefined : slot,
      x: p.x, y: p.y, z: p.z, rotated: Boolean(p.rotated),
    })
  }
  return ops
}

/** 由方案哈希与操作内容派生稳定 operation_id，保证相同草稿重复提交走幂等重放。 */
export function stableDraftOperationId(planId: string, planHash: string, ops: DraftBatchOperation[]): string {
  const text = JSON.stringify({ planId, planHash, ops })
  let h = 2166136261
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return `p31-batch-${(h >>> 0).toString(16).padStart(8, '0')}`
}
