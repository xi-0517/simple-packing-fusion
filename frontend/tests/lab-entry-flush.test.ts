/**
 * 入柜落点 · 贴面（`resolveFlushPose`）与锁层（`sameZ`）
 *
 * 这两个能力都是 Gate 49.3 在回归排查里加的，各解决一个**已实测**的问题：
 *
 *   1. 贴面：松手兜底若只找"能放的点"，落点与障碍物之间会留几十到上千毫米的缝。
 *      用户推着货靠上去，期待的是"贴住"；留缝会让后续方向键微调先走完这段缝，
 *      量出来的间隙也不是 0（`v42` C3 就是这么红的）。
 *   2. 锁层：入柜起始位姿若允许换层，指针压在某件货上方时，货会被直接抬到
 *      别人顶上（z=800/900）进柜——用户手里是刚从清单拿出来的一件货，屏幕上
 *      却是悬空的，而且那个位姿常常只与下方那件货擦一个角，一松手就判支撑不足。
 *
 * 这里只测纯函数。判定口径必须与 `resolveEntryPose` 完全一致（共用 `makeFits`），
 * 所以用例里同时断言"几何不重叠"与"支撑达标"两类拒绝。
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import { resolveEntryPose, resolveFlushPose } from '../src/components/loading3d/lab/labEntry.ts'
import type { LabBox, LabInterior } from '../src/components/loading3d/lab/labMath.ts'

const GP20: LabInterior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

function box(id: string, x: number, y: number, z: number,
  l = 1000, w = 800, h = 600): LabBox {
  return { id, x, y, z, length_mm: l, width_mm: w, height_mm: h }
}

const SELF = { id: 'NEW', length_mm: 1000, width_mm: 800, height_mm: 600 }

test('贴面：地坪上的货被占，贴到它的侧面，间隙恰好为 0', () => {
  const a = box('A', 1200, 600, 0)
  const r = resolveFlushPose({
    self: SELF, others: [a], interior: GP20, want: { x: 1200, y: 600, z: 0 },
  })
  assert.equal(r.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(r.pose?.z, 0, '贴面不得改高度')
  assert.equal(r.adjusted, true)
  // 最近的贴面方向是 A 的前/后侧面（800 mm），前侧被柜壁夹回后重叠，只剩后侧。
  assert.equal(r.pose?.y, 1400, `应贴 A 后侧面，实际 y=${r.pose?.y}`)
  assert.equal(r.pose?.x, 1200, '另一个坐标保持用户指的位置')
  assert.match(r.reason, /A·后侧面/)
  // 贴住 = 沿该轴零间隙，且不重叠。
  assert.equal(r.pose!.y - (a.y + a.width_mm), 0)
})

test('贴面：同尺寸货叠在头顶不产生贴面候选（只贴同一高度层）', () => {
  // A 悬在 z=600（叠在别的东西上），用户要把新货放在 z=0 这一层。
  const a = box('A', 1200, 600, 600)
  const r = resolveFlushPose({
    self: SELF, others: [a], interior: GP20, want: { x: 1200, y: 600, z: 0 },
  })
  assert.equal(r.status, 'NO_FEASIBLE_POSITION', '头顶上的货不该把地坪上的货往旁边推')
  assert.equal(r.pose, null)
})

test('贴面：两个方向都被挡住且都放不下时，明确说没有', () => {
  // 柜子只有 1000 长，A 占满整条，任何贴面位姿都会越界或重叠。
  const interior: LabInterior = { length_mm: 1000, width_mm: 800, height_mm: 2000 }
  const r = resolveFlushPose({
    self: SELF, others: [box('A', 0, 0, 0, 1000, 800, 600)],
    interior, want: { x: 0, y: 0, z: 0 },
  })
  assert.equal(r.status, 'NO_FEASIBLE_POSITION')
})

test('锁层：地坪被占但顶上可放，锁层后不得抬到顶面', () => {
  const a = box('A', 1200, 600, 0)
  const locked = resolveEntryPose({
    self: SELF, others: [a], interior: GP20, want: { x: 1200, y: 600, z: 0 }, sameZ: true,
  })
  assert.equal(locked.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(locked.pose?.z, 0, `锁层后必须仍在地坪，实际 z=${locked.pose?.z}`)
  assert.ok(
    Math.abs(locked.pose!.x - 1200) > 1 || Math.abs(locked.pose!.y - 600) > 1,
    '既然地坪被占，就必须在同一层挪开',
  )

  // 对照组：不锁层时，同一个 want 会被抬到 A 的顶面。
  const free = resolveEntryPose({
    self: SELF, others: [a], interior: GP20, want: { x: 1200, y: 600, z: 0 },
  })
  assert.equal(free.pose?.z, 600, '不锁层时应换层到顶面（既有口径，未改）')
})

test('锁层：地坪彻底没有空位时如实报 NO_FEASIBLE，交给调用方决定是否放开换层', () => {
  const interior: LabInterior = { length_mm: 1000, width_mm: 800, height_mm: 2000 }
  const a = box('A', 0, 0, 0, 1000, 800, 600)
  const locked = resolveEntryPose({
    self: SELF, others: [a], interior, want: { x: 0, y: 0, z: 0 }, sameZ: true,
  })
  assert.equal(locked.status, 'NO_FEASIBLE_POSITION')
  // 放开换层后，唯一出路是叠上去。
  const free = resolveEntryPose({
    self: SELF, others: [a], interior, want: { x: 0, y: 0, z: 0 },
  })
  assert.equal(free.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(free.pose?.z, 600)
})
