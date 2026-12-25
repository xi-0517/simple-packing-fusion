/**
 * UI V3.2 P0-04 · 目标位置优先落点策略单测
 *
 * 证明的不是"能找到位置"，而是：
 *   1. 用户指空地（无目标层）→ 尊重原始落点（柜底）；
 *   2. 用户指已有货顶面（targetTopZ）→ 优先放到该层，不挪到旁边柜底；
 *   3. 目标层放不下 → 就近退让，仍保留水平意图；
 *   4. 目标层与附近都无位 → 才放开换层；
 *   5. 整柜无位 → 如实 NO_FEASIBLE，不伪造合法；
 *   6. 越界指针夹紧、朝向尺寸原样，几何口径与 resolveEntryPose 一致。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { resolveEntryIntent } from '../src/components/loading3d/lab/entryIntent.ts'
import type { LabBox, LabInterior } from '../src/components/loading3d/lab/labMath.ts'

const GP20: LabInterior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }
const self = { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 }
function box(id: string, x: number, y: number, z: number,
  l = 1000, w = 800, h = 600): LabBox {
  return { id, x, y, z, length_mm: l, width_mm: w, height_mm: h }
}

test('A 空柜空地：尊重原始落点，直接落在指针柜底', () => {
  const r = resolveEntryIntent({ self, others: [], interior: GP20, want: { x: 1200, y: 600 } })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.deepEqual(r.pose, { x: 1200, y: 600, z: 0 })
  assert.equal(r.adjusted, false)
  assert.equal(r.tier, 'NEARBY')
})

test('B 拖到已有货顶面：优先放到目标层，不挪到旁边柜底', () => {
  // A 在 (1200,600) 顶面 z=600；用户明确指向它，self 1000x800 顶面完全托住
  const r = resolveEntryIntent({
    self, others: [box('A', 1200, 600, 0, 1000, 800, 600)],
    interior: GP20, want: { x: 1200, y: 600 }, targetTopZ: 600,
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.z, 600, '必须落在目标顶面，不能退到柜底空位')
  assert.equal(r.pose?.x, 1200)
  assert.equal(r.pose?.y, 600)
  assert.equal(r.tier, 'TARGET')
})

test('B2 目标顶面超出柜高：忽略非法目标层，走柜底就近（不悬空）', () => {
  const r = resolveEntryIntent({
    self, others: [box('A', 1200, 600, 0, 1000, 800, 2000)],
    interior: GP20, want: { x: 1200, y: 600 }, targetTopZ: 2000,
  })
  // 2000+600=2600 > 2350，目标层非法 → 不叠，地坪就近让开
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.z, 0, '目标层超高时不得悬空叠放')
  assert.notEqual(r.tier, 'TARGET')
})

test('C 目标层被占：就近退让，仍保留水平意图', () => {
  // A 顶面 z=600 上已有一件 B 占住目标 XY；目标层该点不可放
  const others = [box('A', 1200, 600, 0, 1000, 800, 600),
    box('B', 1200, 600, 600, 1000, 800, 600)]
  const r = resolveEntryIntent({
    self, others, interior: GP20, want: { x: 1200, y: 600 }, targetTopZ: 600,
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.ok(r.pose)
  const dist = Math.hypot(r.pose.x - 1200, r.pose.y - 600)
  assert.ok(dist < 1800, `应在目标附近让开，实际距离 ${dist}`)
})

test('D 边界：指针越界被夹紧进柜内，坐标非负', () => {
  const r = resolveEntryIntent({
    self, others: [], interior: GP20, want: { x: -5000, y: 99999 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.ok(r.pose!.x >= 0 && r.pose!.y >= 0)
  assert.ok(r.pose!.x + self.length_mm <= GP20.length_mm + 0.5)
  assert.ok(r.pose!.y + self.width_mm <= GP20.width_mm + 0.5)
})

test('E 拥挤但仍有位：放开换层（OTHER_LAYER）', () => {
  // 柜窄到地坪只能放一件，目标层无位，需叠到顶面
  const narrow: LabInterior = { length_mm: 1000, width_mm: 800, height_mm: 2000 }
  const r = resolveEntryIntent({
    self, others: [box('A', 0, 0, 0, 1000, 800, 600)],
    interior: narrow, want: { x: 0, y: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.z, 600, '地坪满时叠到顶面')
  assert.equal(r.tier, 'OTHER_LAYER')
})

test('F 整柜无位：如实 NO_FEASIBLE，不伪造合法', () => {
  const tiny: LabInterior = { length_mm: 1000, width_mm: 1000, height_mm: 1000 }
  const r = resolveEntryIntent({
    self: { id: 'NEW', length_mm: 600, width_mm: 1000, height_mm: 600 },
    others: [box('A', 0, 0, 0, 400, 1000, 600), box('B', 400, 0, 0, 400, 1000, 600)],
    interior: tiny, want: { x: 0, y: 0 }, budget: 2000,
  })
  assert.equal(r.status, 'NO_FEASIBLE_POSITION')
  assert.equal(r.pose, null)
  assert.equal(r.tier, 'NONE')
})

test('G 旋转后尺寸原样：不二次交换长宽', () => {
  const rotated = { ...self, length_mm: 800, width_mm: 1000 }
  const r = resolveEntryIntent({ self: rotated, others: [], interior: GP20, want: { x: 100, y: 100 } })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.deepEqual(r.pose, { x: 100, y: 100, z: 0 })
})

test('H 每级都记录 tier 与 reason，供 UI 明示自动调整', () => {
  const r = resolveEntryIntent({
    self, others: [box('A', 1200, 600, 0, 1000, 800, 600)],
    interior: GP20, want: { x: 1200, y: 600 },
  })
  assert.ok(r.tier)
  assert.ok(r.reason.length > 0)
  assert.ok(r.checked > 0)
})
