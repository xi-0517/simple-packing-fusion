/**
 * Gate MANIP-1 · 越界精确诊断单测（纯函数）
 *
 * 覆盖任务书 §6 的错误分类要求：给出方向 + 毫米数，而不是笼统一句"越界"。
 * 口径必须与 insideInterior/checkPose 完全一致（AABB 最小角 + EPS=0.5）。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { boundsOverflowMm, EPS, type LabBox } from '../src/components/loading3d/lab/labMath.ts'

const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 } // 20GP
const box = (over: Partial<LabBox> & { id: string }): LabBox => ({
  x: 0, y: 0, z: 0, length_mm: 960, width_mm: 960, height_mm: 820, ...over,
})

test('箱内合法位姿：不报任何越界', () => {
  assert.deepEqual(boundsOverflowMm(box({ id: 'A', x: 4890, y: 1390, z: 1530 }), interior), [])
})

test('贴边 + EPS 容差内不算越界（与 insideInterior 同口径）', () => {
  assert.deepEqual(boundsOverflowMm(box({
    id: 'A', x: interior.length_mm - 960 + EPS, y: interior.width_mm - 960 + EPS,
  }), interior), [])
})

test('ZY-10 现场截图：X 起点 6461 → 终点侧超 1571mm', () => {
  // 截图目标 X=6461 是 Gizmo 候选的候选起点；按 AABB 口径 x+length 超终点
  const over = boundsOverflowMm(box({ id: 'ZY-10', x: 6461, y: 3584, z: 1697 }), interior)
  const xMax = over.find((o) => o.axis === 'x' && o.side === 'max')
  assert.ok(xMax, '必须报出 X 终点侧越界')
  assert.equal(xMax!.over_mm, Math.round(6461 + 960 - 5850)) // 1571
  assert.match(xMax!.text, /X（长） 终点侧越界 1571 mm/)
})

test('Y 负向越界与 Z 超高分别给出方向与毫米数', () => {
  const over = boundsOverflowMm(box({ id: 'A', x: 0, y: -120, z: 1600 }), interior)
  assert.ok(over.some((o) => o.axis === 'y' && o.side === 'min' && o.over_mm === 120))
  // z=1600 + 820 = 2420 > 2350 → 超 70
  assert.ok(over.some((o) => o.axis === 'z' && o.side === 'max' && o.over_mm === 70))
})

test('多轴同时越界时全部列出，不互相掩盖', () => {
  const over = boundsOverflowMm(box({ id: 'A', x: -50, y: 5000, z: 3000 }), interior)
  assert.ok(over.some((o) => o.axis === 'x' && o.side === 'min'))
  assert.ok(over.some((o) => o.axis === 'y' && o.side === 'max'))
  assert.ok(over.some((o) => o.axis === 'z' && o.side === 'max'))
})

test('只超 EPS 容差一半不报；超一个整毫米才报', () => {
  assert.deepEqual(boundsOverflowMm(box({
    id: 'A', x: interior.length_mm - 960 + 0.2,
  }), interior), [])
  const over = boundsOverflowMm(box({
    id: 'A', x: interior.length_mm - 960 + 1,
  }), interior)
  assert.equal(over.length, 1)
  assert.equal(over[0].over_mm, 1)
})
