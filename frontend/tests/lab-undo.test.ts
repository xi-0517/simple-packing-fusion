/**
 * 实验快照 / 撤销 / 恢复 · 纯函数测试
 *
 * 现场语义要求（任务书 §六）：撤销必须恢复**完整**状态。抽出货物会触发级联
 * 下落，如果撤销只把被抽出的那件放回去，其他货物还停在落下的地方 —— 那不是
 * 撤销，是把布局改得更乱。所以这里重点验"整份布局一起回来"。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  MAX_HISTORY, canRedo, canUndo, clearSession, commitPlacement, createLabSession,
  redoSession, reserveCargo, resetSession, returnCargo, snapshotOf, undoSession,
  type LabPlacement, type LabSession,
} from '../src/components/loading3d/lab/labSession.ts'
import { applyCascade, cascadeAfterRemoval } from '../src/components/loading3d/lab/labGravity.ts'

const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

const pkg = (id: string, z = 0) => ({
  cargo_id: id, length_mm: 1000, width_mm: 1000, height_mm: 700,
  gross_weight_kg: 100, z,
})

const coord = (id: string, z = 0): Record<string, unknown> => ({
  cargo_id: id, x: 0, y: 0, z, length_mm: 1000, width_mm: 1000, height_mm: 700, mass_kg: 100,
})

function sessionWithStack(): LabSession {
  return createLabSession({
    id: 'lab-1', slot: 0, code: '20GP', interior,
    coords: [coord('A', 0), coord('B', 700)],
    packages: [pkg('A'), pkg('B')],
  })
}

test('建会话时快照栈为空，撤销/恢复都不可用', () => {
  const s = sessionWithStack()
  assert.deepEqual(s.history, [])
  assert.deepEqual(s.future, [])
  assert.equal(canUndo(s), false)
  assert.equal(canRedo(s), false)
})

test('抽出 + 级联后撤销：被抽出的货回到原位，被带动的货也回到原高度', () => {
  const s = sessionWithStack()
  // 抽出 A → B 从 700 落到 0
  const base = snapshotOf(s, '抽出 A')
  const removed = returnCargo(base, 'A')
  assert.equal(removed.placements.length, 1)
  const result = cascadeAfterRemoval(removed.placements, interior, { need: 1, removed: { ...s.placements.find((p) => p.id === 'A')! } })
  const cascaded: LabSession = { ...removed, placements: applyCascade(removed.placements, result) }
  assert.equal(cascaded.placements[0].z, 0, 'B 必须已经落到柜底')

  const { session: back, label } = undoSession(cascaded, 'lab-2')
  assert.equal(label, '抽出 A')
  assert.equal(back.placements.length, 2, 'A 必须回来')
  assert.equal(back.placements.find((p) => p.id === 'A')?.z, 0)
  assert.equal(back.placements.find((p) => p.id === 'B')?.z, 700,
    'B 必须回到 700，而不是留在落下来的位置')
  assert.equal(back.pool.some((c) => c.id === 'A'), false, 'A 不能再同时出现在待装池')
  assert.equal(back.states.A, 'LAB_PLACED', '状态也要一起恢复')
  assert.equal(back.states.B, 'LAB_PLACED')
})

test('恢复（redo）：撤销掉的状态可以再拿回来', () => {
  const s = sessionWithStack()
  const base = snapshotOf(s, '抽出 A')
  const removed = returnCargo(base, 'A')
  const { session: back } = undoSession(removed, 'lab-2')
  assert.equal(back.placements.length, 2)

  const { session: again, label } = redoSession(back, 'lab-3')
  assert.equal(label, '抽出 A')
  assert.equal(again.placements.length, 1)
  assert.equal(again.pool.some((c) => c.id === 'A'), true)
  assert.equal(canRedo(again), false)
})

test('新操作会清空"恢复"栈（标准撤销语义）', () => {
  const s = sessionWithStack()
  const base = snapshotOf(s, '抽出 A')
  const removed = returnCargo(base, 'A')
  const { session: back } = undoSession(removed, 'lab-2')
  assert.equal(canRedo(back), true)
  const afterNewOp = snapshotOf(back, '放置 A')
  assert.equal(canRedo(afterNewOp), false, '做了新操作以后不能再 redo 到分叉前')
})

test('快照深度有上限，不会无限增长', () => {
  let s = sessionWithStack()
  for (let i = 0; i < MAX_HISTORY + 5; i += 1) s = snapshotOf(s, `操作 ${i}`)
  assert.equal(s.history.length, MAX_HISTORY)
  assert.equal(s.history[s.history.length - 1].label, `操作 ${MAX_HISTORY + 4}`)
})

test('落位/清空也进快照：清空之后可以撤销回清空前', () => {
  let s = sessionWithStack()
  s = snapshotOf(s, '放置 C')
  s = commitPlacement(reserveCargo(s, 'C').session ?? s, {
    id: 'C', x: 2000, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 700,
  } as LabPlacement)
  const cleared = clearSession(snapshotOf(s, '清空实验布局'), 'lab-3')
  assert.equal(cleared.placements.length, 0)
  const { session: back } = undoSession(cleared, 'lab-4')
  assert.ok(back.placements.length >= 2, '清空前的布局必须完整回来')
})

test('重置也在快照链里：重置后可撤销回重置前', () => {
  let s = sessionWithStack()
  s = snapshotOf(s, '移动 B')
  const moved: LabSession = {
    ...s,
    placements: s.placements.map((p) => (p.id === 'B' ? { ...p, x: 3000 } : p)),
  }
  const reset = resetSession(snapshotOf(moved, '重置实验'), 'lab-5')
  assert.equal(reset.placements.find((p) => p.id === 'B')?.x, 0, '重置回到基线')
  const { session: back } = undoSession(reset, 'lab-6')
  assert.equal(back.placements.find((p) => p.id === 'B')?.x, 3000, '撤销后回到重置前的位置')
})

test('撤销栈为空时不做任何事（不抛异常、不丢状态）', () => {
  const s = sessionWithStack()
  const { session: same, label } = undoSession(s, 'lab-9')
  assert.equal(label, null)
  assert.equal(same.placements.length, s.placements.length)
  const { session: same2, label: label2 } = redoSession(s, 'lab-10')
  assert.equal(label2, null)
  assert.equal(same2.placements.length, s.placements.length)
})

test('快照是深拷贝：改当前布局不会篡改历史快照', () => {
  const s = sessionWithStack()
  const withSnap = snapshotOf(s, '抽出 A')
  const mutated: LabSession = {
    ...withSnap,
    placements: withSnap.placements.map((p) => ({ ...p, z: 1234 })),
  }
  assert.equal(withSnap.history[0].placements.find((p) => p.id === 'B')?.z, 700)
  assert.equal(mutated.history[0].placements.find((p) => p.id === 'B')?.z, 700,
    '历史里那份不能被后来的修改带走')
})
