/** W2/B-06 · PC 与小程序共享草稿批次转换与稳定 operation_id 纯函数测试。 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildDraftBatchOps, stableDraftOperationId, type SharedFormalDiff } from '../src/pages/draftBatchOps.ts'
import type { LabPlacement } from '../src/components/loading3d/lab/labSession.ts'

const box = (id: string, x: number, y: number, z: number, l: number, w: number): LabPlacement => ({
  id, x, y, z, length_mm: l, width_mm: w, height_mm: 600,
})

const diff: SharedFormalDiff = {
  removals: ['R1', 'R2'],
  adds: [box('A1', 100, 0, 900, 800, 600), box('A2', 0, 0, 0, 1200, 800)],
  moves: [box('M1', 1500, 0, 600, 900, 700)],
  count: 5,
  blockedReason: null,
}

test('buildDraftBatchOps: 先移出再按 z 升序落位，op_id 唯一', () => {
  const ops = buildDraftBatchOps(diff, 2)
  assert.equal(ops.length, 5)
  assert.deepEqual(ops.map((o) => o.type), ['UNPLACE', 'UNPLACE', 'PLACE', 'MOVE', 'PLACE'])
  assert.deepEqual(ops.map((o) => o.cargo_id), ['R1', 'R2', 'A2', 'M1', 'A1'])
  assert.equal(new Set(ops.map((o) => o.op_id)).size, ops.length)
  assert.equal(ops[2].slot, 2)
  assert.equal(ops[2].from_slot, undefined)
  assert.equal(ops[3].from_slot, 2)
  assert.equal(ops[3].x, 1500)
})

test('stableDraftOperationId: 相同草稿稳定，任一操作变化即变化', () => {
  const ops = buildDraftBatchOps(diff, 2)
  const id1 = stableDraftOperationId('plan-1', 'hash-abc', ops)
  const id2 = stableDraftOperationId('plan-1', 'hash-abc', buildDraftBatchOps(diff, 2))
  assert.equal(id1, id2)
  assert.match(id1, /^p31-batch-[0-9a-f]{8}$/)
  assert.notEqual(id1, stableDraftOperationId('plan-1', 'hash-def', ops))
  assert.notEqual(id1, stableDraftOperationId('plan-1', 'hash-abc', buildDraftBatchOps(diff, 3)))
  const changed = { ...diff, adds: [box('A1', 100, 0, 900, 800, 600)] }
  assert.notEqual(id1, stableDraftOperationId('plan-1', 'hash-abc', buildDraftBatchOps(changed, 2)))
})

test('buildDraftBatchOps: 空差异返回空批次', () => {
  assert.deepEqual(buildDraftBatchOps({ removals: [], adds: [], moves: [], count: 0, blockedReason: null }, 0), [])
})
