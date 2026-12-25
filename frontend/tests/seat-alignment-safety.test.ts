/**
 * 落位横向对齐的路径安全回归（Gate Z2 / Z2-4）
 *
 * 背景：V4.5-Z1 的 seatOnSupportBelow 只检查"对齐终点"是否重叠/越界，
 * 但双轴对齐的实际横向位移走的是 L 形（先 x 后 y），拐角 (best.x, box.y)
 * 从未被检查。存在"起点不重叠、终点不重叠、中途拐角穿透相邻货物"的漏洞。
 *
 * 本测试锁定修复：对齐横向位移必须经连续 Swept（moveWithConstraints），
 * 任一段被挡即放弃对齐（ok=false），绝不采纳穿透的对齐结果。
 */
import test from 'node:test'
import assert from 'node:assert/strict'

import { seatOnSupportBelow, type LabBox } from '../src/components/loading3d/lab/labMath.ts'
import { planLiftAndPlace } from '../src/components/loading3d/lab/smartLift.ts'

const GP20 = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }
const box = (
  id: string, x: number, y: number, z: number,
  length_mm = 1200, width_mm = 1000, height_mm = 800,
): LabBox => ({ id, x, y, z, length_mm, width_mm, height_mm })

const overlap = (a: LabBox, b: LabBox) => {
  const dx = Math.min(a.x + a.length_mm, b.x + b.length_mm) - Math.max(a.x, b.x)
  const dy = Math.min(a.y + a.width_mm, b.y + b.width_mm) - Math.max(a.y, b.y)
  const dz = Math.min(a.z + a.height_mm, b.z + b.height_mm) - Math.max(a.z, b.z)
  return dx > 0 && dy > 0 && dz > 0
}

test('Z2-4-A 双轴对齐拐角穿透：横向路径被相邻货物挡住时必须放弃对齐', () => {
  const base = box('BASE', 0, 0, 0)
  // A 落在 BASE 顶面，x/y 各错开 80mm（在 80mm 容差边界内）
  const a = box('A', 80, 80, 800)
  // B 恰好卡在 L 形拐角 (0, 80)：起点(80,80)与终点(0,0)都不碰它，但拐角碰它
  const b = box('B', 40, 1020, 800, 40, 40, 800)
  const seat = seatOnSupportBelow(a, [base, b], GP20, { toleranceMm: 80 })
  assert.equal(seat.ok, false,
    '对齐横向路径被 B 挡住，必须放弃对齐（不得返回 ok=true 采纳穿透结果）')
})

test('Z2-4-B 安全对齐仍生效：无阻挡时同规格错开应能贴齐到 100% 支撑', () => {
  const base = box('BASE', 0, 0, 0)
  const a = box('A', 15, 0, 800) // x 错开 15mm
  const seat = seatOnSupportBelow(a, [base], GP20, { toleranceMm: 80 })
  assert.equal(seat.ok, true)
  assert.equal(seat.x, 0)
  assert.equal(seat.y, 0)
  assert.equal(seat.z, 800)
})

test('Z2-4-C 单轴对齐不被误伤：仅 dx 位移且路径空旷应正常对齐', () => {
  const base = box('BASE', 0, 0, 0)
  const a = box('A', 20, 0, 800)
  const seat = seatOnSupportBelow(a, [base], GP20, { toleranceMm: 80 })
  assert.equal(seat.ok, true)
  assert.equal(seat.x, 0)
})

test('Z2-4-D Smart Lift 集成：对齐路径被挡时最终落点不得穿透相邻货物', () => {
  const base = box('BASE', 0, 0, 0)
  const a = box('A', 80, 80, 800)
  const b = box('B', 40, 1020, 800, 40, 40, 800)
  const plan = planLiftAndPlace(a, [base, b], GP20, { x: 0, y: 0 })
  if (plan.status === 'PATH_FOUND' && plan.finalPose) {
    const landed: LabBox = { ...a, ...plan.finalPose }
    assert.equal(overlap(landed, b), false,
      '若返回 PATH_FOUND，最终落点不得与 B 重叠')
    // 若仍声称 seated=true，则必须存在一条安全的横向对齐段记录
    if (plan.seated) {
      assert.ok(plan.segments.some((s) => s.axis === 'x' || s.axis === 'y'),
        'seated=true 必须有横向对齐段被记录')
    }
  } else {
    // 拒绝落位也是安全结果
    assert.ok(['NO_PATH', 'BUDGET_EXHAUSTED'].includes(plan.status))
  }
})
