/**
 * V5.6.2 · 人工自由摆放纯函数层回归
 *
 * 钉死四条边界：
 *   1. 夹紧绝不把 Z 归零（不吸附地坪）；
 *   2. 悬停位姿几何合法但如实标注 unsupported=true / NO_SUPPORT（不伪造支撑）；
 *   3. 最终目标越界/重叠一律拒绝（不关闭最终碰撞检查）；
 *   4. 只有显式调用 gravitySettlePose 才按现有 simulateFall 下降。
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  clampManualPose, gravitySettlePose, manualGeometricVerdict, manualLanding, settledLanding,
} from '../src/components/loading3d/lab/manualFreePlacement.ts'
import type { LabBox, LabInterior } from '../src/components/loading3d/lab/labMath.ts'

const INTERIOR: LabInterior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }
const box = (id: string, x: number, y: number, z: number,
  length_mm = 1000, width_mm = 800, height_mm = 600): LabBox =>
  ({ id, x, y, z, length_mm, width_mm, height_mm })

test('V562-1 clampManualPose 只夹紧边界，绝不把 Z 归零', () => {
  const p = clampManualPose(box('A', -100, 2000, 900, 1200, 800, 600), INTERIOR)
  assert.equal(p.x, 0)
  assert.equal(p.y, 1550)
  assert.equal(p.z, 900, 'Z 必须保留用户拖入时确定的高度')
  const high = clampManualPose(box('A', 100, 100, 9999), INTERIOR)
  assert.equal(high.z, 1750, 'Z 只允许夹到柜顶净空，不允许改写成地坪')
})

test('V562-2 悬停位姿几何合法但如实标注 NO_SUPPORT / unsupported=true', () => {
  const self = box('A', 500, 500, 900)
  const v = manualGeometricVerdict(self, [], INTERIOR)
  assert.equal(v.ok, true)
  assert.equal(v.unsupported, true)
  assert.equal(v.supportRatio, 0)
  assert.equal(v.overlaps.length, 0)
  assert.equal(v.outOfBounds.length, 0)
  const landing = manualLanding(v)
  assert.equal(landing.status, 'NO_SUPPORT')
  assert.match(landing.note, /人工摆放/)
  assert.match(landing.note, /悬空/)
})

test('V562-3 最终目标越界/重叠一律拒绝，保持碰撞检查开启', () => {
  const other = box('B', 1000, 500, 0)
  const overlap = manualGeometricVerdict(box('A', 1200, 600, 300), [other], INTERIOR)
  assert.equal(overlap.ok, false)
  assert.deepEqual(overlap.overlaps, ['B'])
  assert.equal(manualLanding(overlap).status, 'GEOMETRY_INVALID')
  const out = manualGeometricVerdict(box('A', 5500, 500, 900), [other], INTERIOR)
  assert.equal(out.ok, false)
  assert.deepEqual(out.outOfBounds, ['x'])
})

test('V562-4 只有显式调用 gravitySettlePose 才执行重力下降与支撑结算', () => {
  const below = box('B', 500, 500, 0, 1000, 800, 600)
  const hover = box('A', 500, 500, 900, 1000, 800, 600)
  const settled = gravitySettlePose(hover, [below])
  assert.equal(settled.moved, true)
  assert.equal(settled.z, 600, '按现有 simulateFall 落到下方货物顶面')
  assert.equal(settled.byId, 'B')
  assert.equal(settled.x, hover.x)
  assert.equal(settled.y, hover.y)
  const v = manualGeometricVerdict({ ...hover, z: settled.z }, [below], INTERIOR)
  assert.equal(v.ok, true)
  assert.equal(v.unsupported, false)
  assert.equal(v.supportRatio, 1)
  assert.match(settledLanding({ ...hover, z: settled.z }, v.supportRatio, settled.byId).note,
    /显式重力落位/)
})
