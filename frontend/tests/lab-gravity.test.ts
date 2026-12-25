/**
 * 重力级联下落 · 纯函数验收（对应任务书 §4.7 的 G1–G10）
 *
 * 这一组只测几何与支撑判定：不给"看起来整齐"的结果打分，只回答
 * "抽走这件以后，谁真的失去了支撑、落到了哪里、还有谁站不稳"。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  affectedRegion, applyCascade, cascadeAfterRemoval, supportOf,
  type CascadeBox,
} from '../src/components/loading3d/lab/labGravity.ts'

const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

const box = (over: Partial<CascadeBox> & { id: string }): CascadeBox => ({
  x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 700, ...over,
})

test('G1 单层：抽走下方货物，上方失去支撑的那件落到柜底', () => {
  const a = box({ id: 'A', height_mm: 800 })
  const b = box({ id: 'B', z: 800 })
  const r = cascadeAfterRemoval([b], interior, { need: 1, removed: a })
  assert.deepEqual(r.region, ['B'])
  assert.equal(r.moves.length, 1)
  assert.equal(r.moves[0].id, 'B')
  assert.equal(r.moves[0].fromZ, 800)
  assert.equal(r.moves[0].toZ, 0)
  assert.equal(r.moves[0].status, 'SETTLED')
  assert.equal(r.moves[0].note, '落至柜底')
  assert.equal(r.collisions.length, 0)
  // 只改 z：X/Y 与尺寸必须原样
  const merged = applyCascade([b], r)
  assert.deepEqual([merged[0].x, merged[0].y, merged[0].length_mm], [b.x, b.y, b.length_mm])
})

test('G2/G8 多层：抽走底层，上方两层逐级下落且不悬空', () => {
  const a = box({ id: 'A', z: 0, height_mm: 700 })
  const b = box({ id: 'B', z: 700, height_mm: 700 })
  const c = box({ id: 'C', z: 1400, height_mm: 700 })
  const r = cascadeAfterRemoval([b, c], interior, { need: 1, removed: a })
  assert.deepEqual(r.region, ['B', 'C'])
  assert.equal(r.moves.length, 2, `两件都该落：${JSON.stringify(r.moves)}`)
  const byId = new Map(r.moves.map((m) => [m.id, m]))
  assert.equal(byId.get('B')?.toZ, 0)
  assert.equal(byId.get('C')?.toZ, 700, 'C 必须落在下移后的 B 顶上，不能停在 1400')
  assert.equal(r.unresolved.length, 0)
  assert.equal(r.collisions.length, 0)
  assert.ok(r.iterations >= 1)
})

test('G3 双支撑：剩余支撑仍达标就不动（不因为"少了一件"就下落）', () => {
  // A 横跨 B、C 各 50%
  const b = box({ id: 'B', x: 0, y: 0, length_mm: 1000, height_mm: 800 })
  const c = box({ id: 'C', x: 1000, y: 0, length_mm: 1000, height_mm: 800 })
  const a = box({ id: 'A', x: 500, y: 0, z: 800, length_mm: 1000, height_mm: 800 })
  const r = cascadeAfterRemoval([a, c], interior, { need: 0.5, removed: b })
  assert.deepEqual(r.region, ['A'])
  assert.equal(r.moves.length, 0, '剩余 50% 满足 50% 口径，不该下落')
  assert.equal(r.unresolved.length, 0)
})

test('G4 支撑不足：剩余支撑不达标时落向更低的支撑，并标记待确认', () => {
  const b = box({ id: 'B', x: 0, y: 0, length_mm: 1000, height_mm: 800 })
  const c = box({ id: 'C', x: 500, y: 0, length_mm: 1000, height_mm: 600 })
  const a = box({ id: 'A', x: 0, y: 0, z: 800, length_mm: 1000, height_mm: 800 })
  const r = cascadeAfterRemoval([a, c], interior, { need: 1, removed: b })
  assert.equal(r.moves.length, 1)
  assert.equal(r.moves[0].toZ, 600, '只能落到 C 顶面')
  assert.equal(r.moves[0].status, 'SUPPORT_INSUFFICIENT')
  assert.equal(r.moves[0].supportRatio, 0.5)
  assert.equal(r.unresolved.length, 1)
  assert.equal(r.unresolved[0].cause, 'SUPPORT_INSUFFICIENT')
  assert.match(r.note, /待确认/)
})

test('G5 柜底：直接落到柜底，不穿到负 Z', () => {
  const a = box({ id: 'A', height_mm: 1200 })
  const b = box({ id: 'B', z: 1200, height_mm: 900 })
  const r = cascadeAfterRemoval([b], interior, { need: 1, removed: a })
  assert.equal(r.moves[0].toZ, 0)
  assert.ok(r.moves[0].toZ >= 0)
})

test('G6 其他货物：下落中途遇到别的货，停在它的顶面而不是穿过', () => {
  // A（被抽走）只占 B 底面左侧 40%；D 在右侧、顶面 600 —— B 落下时必须停在 D 上。
  const a = box({ id: 'A', x: 0, y: 0, length_mm: 400, height_mm: 800 })
  const d = box({ id: 'D', x: 400, y: 0, length_mm: 600, height_mm: 600 })
  const b = box({ id: 'B', x: 0, y: 0, z: 800, length_mm: 1000, height_mm: 700 })
  const r = cascadeAfterRemoval([b, d], interior, { need: 1, removed: a })
  assert.equal(r.moves.length, 1)
  assert.equal(r.moves[0].toZ, 600, 'B 落到 D 顶面 600，不能落到柜底')
  assert.deepEqual(r.moves[0].supportIds, ['D'])
  assert.equal(r.collisions.length, 0)
  assert.equal(r.moves[0].status, 'SUPPORT_INSUFFICIENT', '只压在 60% 上，必须标待确认')
})

test('G7 侧向错位：没有投影交叠的高处货物不进入受影响区域', () => {
  const a = box({ id: 'A', x: 0, height_mm: 800 })
  const side = box({ id: 'S', x: 3000, z: 800 })
  const r = cascadeAfterRemoval([side], interior, { need: 1, removed: a })
  assert.deepEqual(r.region, [], '并排的货不算压在上面')
  assert.equal(r.moves.length, 0)
  assert.match(r.note, /没有货物失去支撑/)
})

test('G7b 部分覆盖仍算支撑：抽走后按真实几何落到柜底', () => {
  const b = box({ id: 'B', x: 0, y: 0, length_mm: 1000, height_mm: 800 })
  const a = box({ id: 'A', x: 600, y: 0, z: 800, length_mm: 1000, height_mm: 800 })
  // A 与 B 重叠 400 mm（40%），仍是"压在 B 上"
  assert.deepEqual(affectedRegion([a], b), ['A'])
  const r = cascadeAfterRemoval([a], interior, { need: 1, removed: b })
  assert.equal(r.moves.length, 1)
  assert.equal(r.moves[0].toZ, 0)
  assert.equal(r.moves[0].status, 'SETTLED')
})

test('G10 异常：迭代预算不足时明确报 truncated，不给出半套结果', () => {
  const b = box({ id: 'B', z: 700, height_mm: 700 })
  const c = box({ id: 'C', z: 1400, height_mm: 700 })
  const r = cascadeAfterRemoval([b, c], interior, { need: 1, removed: box({ id: 'A' }), maxIterations: 0 })
  assert.equal(r.truncated, true)
  assert.equal(r.moves.length, 0, '预算不足时不得返回"只落了一半"的布局')
  assert.match(r.note, /迭代上限/)
})

test('区域上限：超出预算直接 truncated，不猜结果', () => {
  const many = Array.from({ length: 6 }, (_, i) => box({ id: `X${i}`, z: (i + 1) * 700, height_mm: 700 }))
  const r = cascadeAfterRemoval(many, interior, { need: 1, removed: null, maxRegion: 3 })
  assert.equal(r.truncated, true)
  assert.equal(r.moves.length, 0)
  assert.match(r.note, /超过预算/)
})

test('支撑判定：贴合顶面才算支撑，差 2 mm 就是悬空', () => {
  const under = box({ id: 'U', height_mm: 800 })
  assert.equal(supportOf(box({ id: 'T', z: 800 }), [under]).ratio, 1)
  assert.equal(supportOf(box({ id: 'T', z: 802 }), [under]).ratio, 0)
  assert.equal(supportOf(box({ id: 'T', z: 0 }), []).onFloor, true)
})

test('级联不改变 X/Y 与朝向字段（只动 Z）', () => {
  const a = box({ id: 'A', height_mm: 800 })
  const b = { ...box({ id: 'B', z: 800 }), rotated: true }
  const r = cascadeAfterRemoval([b], interior, { need: 1, removed: a })
  const merged = applyCascade([b], r)
  assert.equal(merged[0].z, 0)
  assert.equal(merged[0].x, b.x)
  assert.equal(merged[0].y, b.y)
  assert.equal(merged[0].rotated, true)
})
