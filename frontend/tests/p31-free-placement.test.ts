/**
 * P3.1 · 人工自由摆放：路径碰撞与最终位置校验解耦（P0 回归）
 *
 * 钉死四条边界：
 *   1. 直线路径被其他货物挡住时，物理搬运（moveWithConstraints）确实到不了目标；
 *      同一目标位姿用人工释放判定（manualReleaseDecision）必须被接受——
 *      因为拖动过程允许穿过既存货物，只在松手时校验最终位置；
 *   2. 最终位置与其他货物重叠 → 拒绝 OVERLAP（并给出重叠对象）；
 *   3. 最终位置超出集装箱边界 → 拒绝 OUT_OF_BOUNDS；
 *   4. 合法位置（含悬停未支撑）→ 接受，且 supportNote 如实标注悬空。
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { moveWithConstraints, type LabBox, type LabInterior } from '../src/components/loading3d/lab/labMath.ts'
import {
  manualGeometricVerdict, manualLanding, manualReleaseDecision,
} from '../src/components/loading3d/lab/manualFreePlacement.ts'

const INTERIOR: LabInterior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }
const box = (id: string, x: number, y: number, z: number,
  length_mm = 500, width_mm = 500, height_mm = 500): LabBox =>
  ({ id, x, y, z, length_mm, width_mm, height_mm })

test('P31-1 直线路径被遮挡：物理搬运被挡住，人工自由摆放最终位置合法则接受', () => {
  const blocker = box('BLOCK', 1000, 500, 0, 1000, 800, 600)
  const origin = box('TARGET', 0, 600, 0)
  const goal = { x: 3000, y: 600, z: 0 }
  const target: LabBox = { ...origin, ...goal }

  // 物理搬运：路径穿过 BLOCK 占据的空间 → 被挡，到不了目标。
  const swept = moveWithConstraints(origin, { dx: goal.x - origin.x, dy: 0, dz: 0 }, [blocker], INTERIOR)
  assert.ok(swept.blocked.length > 0, '直线路径应被 BLOCK 挡住')
  assert.ok(swept.x < goal.x - 1, '物理搬运不得穿透 BLOCK')
  const physical = manualGeometricVerdict({ ...origin, x: swept.x, y: swept.y, z: swept.z }, [blocker], INTERIOR)
  assert.equal(physical.ok, true, '物理搬运停在 BLOCK 之前，该停止位合法')

  // 人工自由摆放：同一起点、同一终点，最终位姿与 BLOCK 不重叠 → 接受。
  assert.equal(manualGeometricVerdict(target, [blocker], INTERIOR).ok, true)
  const decision = manualReleaseDecision(target, [blocker], INTERIOR)
  assert.equal(decision.accepted, true)
  assert.equal(decision.code, 'OK')
  assert.deepEqual(decision.overlapIds, [])
  assert.deepEqual(decision.outOfBounds, [])
  assert.equal(decision.message, '')
})

test('P31-2 最终位置与其他货物重叠 → 拒绝并给出重叠对象', () => {
  const blocker = box('BLOCK', 1000, 500, 0, 1000, 800, 600)
  const target = box('TARGET', 1500, 800, 200, 500, 500, 500)
  const decision = manualReleaseDecision(target, [blocker], INTERIOR)
  assert.equal(decision.accepted, false)
  assert.equal(decision.code, 'OVERLAP')
  assert.deepEqual(decision.overlapIds, ['BLOCK'])
  assert.equal(decision.outOfBounds.length, 0)
  assert.match(decision.message, /重叠/)
  assert.match(decision.message, /BLOCK/)
  assert.equal(manualLanding(decision.verdict).status, 'GEOMETRY_INVALID')
})

test('P31-3 最终位置超出集装箱边界 → 拒绝 OUT_OF_BOUNDS', () => {
  const target = box('TARGET', 5600, 600, 0, 500, 500, 500)
  const decision = manualReleaseDecision(target, [], INTERIOR)
  assert.equal(decision.accepted, false)
  assert.equal(decision.code, 'OUT_OF_BOUNDS')
  assert.deepEqual(decision.outOfBounds, ['x'])
  assert.match(decision.message, /超出柜内 X 边界/)
  // Z 越界同样拒绝
  const high = manualReleaseDecision(box('TARGET', 100, 100, 2100, 500, 500, 500), [], INTERIOR)
  assert.equal(high.code, 'OUT_OF_BOUNDS')
  assert.deepEqual(high.outOfBounds, ['z'])
})

test('P31-4 同时重叠且越界 → OVERLAP_OUT_OF_BOUNDS，两类原因都写明', () => {
  const blocker = box('BLOCK', 1000, 500, 0, 1000, 800, 600)
  const target = box('TARGET', 1500, 600, 0, 4500, 900, 500)
  const decision = manualReleaseDecision(target, [blocker], INTERIOR)
  assert.equal(decision.accepted, false)
  assert.equal(decision.code, 'OVERLAP_OUT_OF_BOUNDS')
  assert.deepEqual(decision.overlapIds, ['BLOCK'])
  assert.deepEqual(decision.outOfBounds, ['x'])
})

test('P31-5 合法悬停仍如实标注未支撑（不伪造落定）', () => {
  const hover = box('TARGET', 3000, 600, 900)
  const decision = manualReleaseDecision(hover, [], INTERIOR)
  assert.equal(decision.accepted, true)
  assert.equal(decision.verdict.unsupported, true)
  assert.equal(manualLanding(decision.verdict).status, 'NO_SUPPORT')
  assert.match(decision.verdict.supportNote, /悬空/)
})

test('P31-6 物理搬运在无遮挡路径上仍可正常到达目标（不受解耦影响）', () => {
  const origin = box('TARGET', 0, 600, 0)
  const goal = { x: 3000, y: 600, z: 0 }
  const swept = moveWithConstraints(origin, { dx: goal.x, dy: 0, dz: 0 }, [], INTERIOR)
  assert.equal(swept.blocked.length, 0)
  assert.equal(swept.x, goal.x)
})
