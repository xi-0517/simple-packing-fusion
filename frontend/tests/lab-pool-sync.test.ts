/**
 * 会话池与箱单的同步（`refreshPool`）。
 *
 * 这条测试对应一个真实故障：实验室的待装池只在挂载时读一次箱单，而页面上的
 * 解析结果可能晚到、也可能被"更新箱单列"重新解析（`package_id` 重新编号）。
 * 不同步时，池子按新箱单列出 30 行，会话池里还是旧 id —— 点哪件都提示
 * 「当前不可取用」，用户看到的就是"很多货物不可取用"，其实一件都不缺。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { createLabSession, refreshPool, selectCargo } from '../src/components/loading3d/lab/labSession.ts'

const pkg = (id: string, over: Record<string, unknown> = {}) => ({
  package_id: id,
  cargo_name: '木箱',
  length_mm: 1200,
  width_mm: 1000,
  height_mm: 800,
  weight_kg: 300,
  weight_known: true,
  has_geometry: true,
  can_rotate_90: true,
  issues: [],
  ...over,
})

const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

function sessionFrom(packages: Array<Record<string, unknown>>,
  coords: Array<Record<string, unknown>> = []) {
  return createLabSession({ id: 'lab', slot: 0, code: '20GP', interior, coords, packages })
}

test('箱单晚到：挂载时只有 1 件，到齐后池子跟着变 29 件', () => {
  const coords = [{ cargo_id: 'A-1', x: 0, y: 0, z: 0, length_mm: 1200, width_mm: 1000, height_mm: 800, mass_kg: 300 }]
  // 挂载时箱单还没到齐：只有一件，而且这件已经在布局里 → 池子是空的。
  const early = sessionFrom([pkg('A-1')], coords)
  assert.equal(early.pool.length, 0)

  const full = Array.from({ length: 30 }, (_, i) => pkg(`A-${i + 1}`))
  const synced = refreshPool(early, full)

  // 30 件里 1 件已放置 → 待装 29 件；A-1 已进布局，不能再出现在池子里。
  assert.equal(synced.pool.length, 29)
  assert.equal(synced.pool.some((c) => c.id === 'A-1'), false)
  assert.equal(synced.states['A-1'], 'LAB_PLACED')
  assert.equal(synced.states['A-30'], 'AVAILABLE')
})

test('重新解析换了 package_id：旧 id 清掉，新 id 进池', () => {
  const before = sessionFrom([pkg('XY-15'), pkg('XY-16')])
  const after = refreshPool(before, [pkg('XY-115'), pkg('XY-116'), pkg('XY-117')])

  assert.deepEqual(after.pool.map((c) => c.id), ['XY-115', 'XY-116', 'XY-117'])
  // 旧 id 不能留成幽灵状态，否则界面会显示"操作中"却找不到行。
  assert.equal(after.states['XY-15'], undefined)
  assert.equal(after.states['XY-16'], undefined)
  assert.equal(after.states['XY-117'], 'AVAILABLE')
})

test('保留进行中的状态：手里的那件不能被同步"放回"池子', () => {
  const before = sessionFrom([pkg('A-1'), pkg('A-2')])
  const held = sessionFrom([pkg('A-1'), pkg('A-2')])
  // 模拟 A-1 被抓起（RESERVED），A-2 被选中。
  held.states['A-1'] = 'RESERVED'
  const selected = selectCargo(held, 'A-2')

  const after = refreshPool(selected, [pkg('A-1'), pkg('A-2'), pkg('A-3')])
  assert.equal(after.states['A-1'], 'RESERVED')
  assert.equal(after.states['A-2'], 'SELECTED')
  assert.equal(after.states['A-3'], 'AVAILABLE')
  assert.equal(before.pool.length, 2) // 入参没被改
})

test('已放置的件不再进池，状态恒为 LAB_PLACED', () => {
  const coords = [{ cargo_id: 'A-2', x: 0, y: 0, z: 0, length_mm: 1200, width_mm: 1000, height_mm: 800, mass_kg: 300 }]
  const s = sessionFrom([pkg('A-1')], coords)
  const after = refreshPool(s, [pkg('A-1'), pkg('A-2')])
  assert.deepEqual(after.pool.map((c) => c.id), ['A-1'])
  assert.equal(after.states['A-2'], 'LAB_PLACED')
})

test('缺尺寸的件仍然进不了池（模型不能凭空长出来）', () => {
  const s = sessionFrom([])
  const after = refreshPool(s, [pkg('A-1', { has_geometry: false, height_mm: null })])
  assert.equal(after.pool.length, 0)
})

test('重复的 package_id 只保留一条', () => {
  const s = sessionFrom([])
  const after = refreshPool(s, [pkg('A-1'), pkg('A-1'), pkg('A-2')])
  assert.deepEqual(after.pool.map((c) => c.id), ['A-1', 'A-2'])
})
