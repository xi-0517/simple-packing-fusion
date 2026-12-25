/**
 * 实验会话状态机测试：预留、重复取用拒绝、归还、重置、清空。
 *
 * 这些是"货物事务"的核心断言——重复取用会让同一件货出现两个活动对象，
 * 那是最容易被用户发现、也最伤数据可信度的错误。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  clearSession, commitPlacement, createLabSession, reserveCargo, resetSession, returnCargo,
  type LabPlacement,
} from '../src/components/loading3d/lab/labSession.ts'

const interior = { length_mm: 11800, width_mm: 2350, height_mm: 2350 }

const pkg = (id: string) => ({
  cargo_id: id, length_mm: 1000, width_mm: 1000, height_mm: 800, gross_weight_kg: 120,
})

const coord = (id: string, x = 0) => ({
  cargo_id: id, x, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 800, mass_kg: 120,
})

test('建会话：已有货物进 LAB_PLACED，其余进待装池', () => {
  const s = createLabSession({
    id: 'lab-1', slot: 0, code: '40GP', interior,
    coords: [coord('D1')],
    packages: [pkg('D1'), pkg('D2')],
  })
  assert.equal(s.placements.length, 1)
  assert.equal(s.states.D1, 'LAB_PLACED')
  assert.equal(s.states.D2, 'AVAILABLE')
  assert.equal(s.pool.length, 1)
})

test('预留后同一件货不能再取（不会生成第二个活动对象）', () => {
  const s = createLabSession({
    id: 'lab-1', slot: 0, code: '40GP', interior, coords: [], packages: [pkg('D1')],
  })
  const first = reserveCargo(s, 'D1')
  assert.ok(first.cargo)
  assert.equal(first.session.states.D1, 'RESERVED')
  const second = reserveCargo(first.session, 'D1')
  assert.equal(second.cargo, null)
  assert.match(second.error ?? '', /不能重复取用/)
})

test('归还：从布局移除并回到池里，ID 不变', () => {
  const s = createLabSession({
    id: 'lab-1', slot: 0, code: '40GP', interior, coords: [], packages: [pkg('D1')],
  })
  const placed: LabPlacement = {
    id: 'D1', x: 100, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 800,
  }
  const committed = commitPlacement(reserveCargo(s, 'D1').session, placed)
  assert.equal(committed.placements.length, 1)
  assert.equal(committed.pool.some((c) => c.id === 'D1'), false)

  const returned = returnCargo(committed, 'D1')
  assert.equal(returned.placements.length, 0)
  assert.equal(returned.states.D1, 'RETURNED')
  assert.equal(returned.pool.some((c) => c.id === 'D1'), true)
})

test('重置：回到进入实验那一刻的布局', () => {
  const s = createLabSession({
    id: 'lab-1', slot: 0, code: '40GP', interior,
    coords: [coord('D1')], packages: [pkg('D2')],
  })
  const moved = commitPlacement(s, {
    id: 'D2', x: 500, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 800,
  })
  const reset = resetSession(moved, 'lab-2')
  assert.equal(reset.placements.length, 1)
  assert.equal(reset.placements[0].id, 'D1')
  assert.equal(reset.pool.some((c) => c.id === 'D2'), true)
})

test('清空：布局清空，货物全部回池（不丢货）', () => {
  const s = createLabSession({
    id: 'lab-1', slot: 0, code: '40GP', interior,
    coords: [coord('D1')], packages: [pkg('D1'), pkg('D2')],
  })
  const cleared = clearSession(s, 'lab-3')
  assert.equal(cleared.placements.length, 0)
  const ids = cleared.pool.map((c) => c.id).sort()
  assert.deepEqual(ids, ['D1', 'D2'])
})
