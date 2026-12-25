/**
 * 智能入柜落点 · 单测
 *
 * 这一层要证明的不是"能找到一个位置"，而是：
 *   1. 优先用指针位置（不是固定柜中心）；
 *   2. 指针位置被占时，给的是**最近**的合法点，并且明说调整过；
 *   3. 地坪满了还能往上叠（候选 z 必须含顶面）；
 *   4. 找不到时三态必须分清——扫完才叫 NO_FEASIBLE，预算用完只能叫 UNKNOWN。
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { candidateZs, resolveEntryPose } from '../src/components/loading3d/lab/labEntry.ts'
import type { LabBox, LabInterior } from '../src/components/loading3d/lab/labMath.ts'

const GP20: LabInterior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

function box(id: string, x: number, y: number, z: number,
  l = 1000, w = 800, h = 600): LabBox {
  return { id, x, y, z, length_mm: l, width_mm: w, height_mm: h }
}

test('空柜：直接用指针位置，不做无谓调整', () => {
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    others: [], interior: GP20, want: { x: 1200, y: 600, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.deepEqual(r.pose, { x: 1200, y: 600, z: 0 })
  assert.equal(r.adjusted, false)
})

test('指针位置被占且顶上放不下：就近让开，并标记 adjusted', () => {
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    // A 高 2000：顶上再放 600 会超柜高，所以只能从旁边让开
    others: [box('A', 1200, 600, 0, 1000, 800, 2000)],
    interior: GP20,
    want: { x: 1200, y: 600, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.adjusted, true)
  assert.ok(r.pose)
  assert.equal(r.pose.z, 0, '地坪可行时不应改高度')
  assert.ok(Math.abs(r.pose.x - 1200) > 1 || Math.abs(r.pose.y - 600) > 1)
  const dist = Math.hypot(r.pose.x - 1200, r.pose.y - 600)
  assert.ok(dist < 2000, `调整距离应在就近范围内，实际 ${dist}`)
})

test('指针指地坪、地坪被占但顶上可放：改到顶面也算调整过', () => {
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    others: [box('A', 1200, 600, 0, 1000, 800, 600)],
    interior: GP20,
    want: { x: 1200, y: 600, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.z, 600)
  assert.equal(r.adjusted, true, '高度变了必须让用户知道')
  assert.match(r.reason, /顶面/)
})

test('候选高度必须含柜底与顶面，且按升序', () => {
  const zs = candidateZs([box('A', 0, 0, 0, 1000, 800, 600)], GP20, 400)
  assert.deepEqual(zs, [0, 600])
  // 顶上放不下时不产生无效候选
  const zs2 = candidateZs([box('A', 0, 0, 2000, 1000, 800, 300)], GP20, 400)
  assert.deepEqual(zs2, [0], '2000+300+400 超高，不能成为候选')
})

test('地坪被占满时能叠到别人顶上', () => {
  // 柜子窄到只能放一件：放满地坪后唯一出路是叠上去
  const interior: LabInterior = { length_mm: 1000, width_mm: 800, height_mm: 2000 }
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    others: [box('A', 0, 0, 0, 1000, 800, 600)],
    interior,
    want: { x: 0, y: 0, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.z, 600, '必须落在 A 的顶面')
})

test('整个搜索空间扫完才判 NO_FEASIBLE', () => {
  const interior: LabInterior = { length_mm: 1000, width_mm: 1000, height_mm: 1000 }
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 600, width_mm: 1000, height_mm: 600 },
    // 两件并排占满 1000 长度，剩下的 200 放不下 600
    others: [box('A', 0, 0, 0, 400, 1000, 600), box('B', 400, 0, 0, 400, 1000, 600)],
    interior,
    want: { x: 0, y: 0, z: 0 },
    stepMm: 100,
    budget: 2000,
  })
  assert.equal(r.status, 'NO_FEASIBLE_POSITION')
  assert.equal(r.pose, null)
})

test('预算太小时只能给 UNKNOWN，不能声称"没有空间"', () => {
  const interior: LabInterior = { length_mm: 4000, width_mm: 2000, height_mm: 2000 }
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    others: [box('A', 0, 0, 0, 1000, 800, 600)],
    interior,
    want: { x: 0, y: 0, z: 0 },
    budget: 1,
  })
  assert.equal(r.status, 'UNKNOWN')
  assert.equal(r.pose, null)
  assert.match(r.reason, /预算/)
})

test('越界指针被夹进柜内，不产生负坐标', () => {
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    others: [], interior: GP20, want: { x: -5000, y: -5000, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.x, 0)
  assert.equal(r.pose?.y, 0)
  assert.equal(r.adjusted, true)
})

test('不自动改朝向：尺寸原样进入判定', () => {
  // 传入的是"已经按当前朝向换算好"的尺寸，函数不得二次交换
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 800, width_mm: 1000, height_mm: 600 },
    others: [], interior: GP20, want: { x: 100, y: 100, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.deepEqual(r.pose, { x: 100, y: 100, z: 0 })
})

test('每次调用都记录检查次数，便于判断预算是否够', () => {
  const r = resolveEntryPose({
    self: { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 },
    others: [box('A', 0, 0, 0)],
    interior: GP20, want: { x: 0, y: 0, z: 0 },
  })
  assert.ok(r.checked > 0)
  assert.ok(r.checked <= 240)
})
