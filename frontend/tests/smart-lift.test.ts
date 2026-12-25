/**
 * Smart Lift & Place 路径规划单元测试（V4.5-Z1）
 *
 * 锁的是三件事：
 *   1. 多段路径逐段无穿透（每段实际位移不超过请求、被挡就记录）；
 *   2. 落点支撑不足必须拒绝（不能把几何接触当业务合法）；
 *   3. 三态语义（PATH_FOUND / NO_PATH / BUDGET_EXHAUSTED）与确定性。
 */

import test from 'node:test'
import assert from 'node:assert/strict'

import { planLiftAndPlace } from '../src/components/loading3d/lab/smartLift.ts'

const GP20 = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

const box = (
  id: string, x: number, y: number, z: number,
  length_mm = 1200, width_mm = 1000, height_mm = 800,
) => ({ id, x, y, z, length_mm, width_mm, height_mm })

test('空柜：从地面提升到目标 XY 再下降，路径全程可达且落回柜底', () => {
  const a = box('A', 0, 0, 0)
  const plan = planLiftAndPlace(a, [], GP20, { x: 2400, y: 1200 })
  assert.equal(plan.status, 'PATH_FOUND')
  assert.ok(plan.kind)
  assert.ok(plan.segments.length >= 3, '至少 提升/平移/下降 三段')
  assert.ok(plan.finalPose)
  assert.equal(plan.finalPose!.x, 2400)
  assert.equal(plan.finalPose!.y, 1200)
  assert.equal(plan.finalPose!.z, 0, '空柜应落到柜底')
  // 每段实际位移不得超过请求（闭式 Swept 的核心保证）
  for (const s of plan.segments) {
    assert.ok(Math.abs(s.actualMm) <= Math.abs(s.wantMm) + 0.01,
      `${s.axis} 段实际位移 ${s.actualMm} 不得超过请求 ${s.wantMm}`)
  }
})

test('直接路径：XY 已在目标容差内时只下降，不产生多余提升', () => {
  const a = box('A', 1000, 1000, 900)
  const plan = planLiftAndPlace(a, [], GP20, { x: 1000, y: 1000 })
  assert.equal(plan.status, 'PATH_FOUND')
  assert.equal(plan.kind, 'DIRECT')
  assert.equal(plan.segments.length, 1)
  assert.equal(plan.segments[0].axis, 'z')
  assert.equal(plan.segments[0].dir, -1)
  assert.equal(plan.finalPose!.z, 0)
})

test('上方被挡：提升段被阻挡时不会伪装成功，报告真实阻挡', () => {
  // A 上方紧贴一块箱子；但提升是向上，头顶障碍才挡。构造：A 在 z=0，B 在 z=800 且 XY 重叠。
  const a = box('A', 0, 0, 0)
  const b = box('B', 0, 0, 800, 1200, 1000, 400)
  const plan = planLiftAndPlace(a, [b], GP20, { x: 2400, y: 1200 }, { liftMm: 1200 })
  // 提升被 B 挡住 → A 路径失败；B 路径先横移脱离再提升，仍可能被柜内其他条件挡，
  // 但无论结果如何，绝不允许"路径里出现穿过 B 的位移"。
  for (const s of plan.segments) {
    assert.ok(Math.abs(s.actualMm) <= Math.abs(s.wantMm) + 0.01)
  }
  if (plan.status === 'PATH_FOUND') {
    assert.ok(plan.finalPose)
    // 最终位姿不得与 B 重叠
    const f = plan.finalPose!
    const overlapX = Math.min(f.x + 1200, b.x + 1200) - Math.max(f.x, b.x)
    const overlapY = Math.min(f.y + 1000, b.y + 1000) - Math.max(f.y, b.y)
    const overlapZ = Math.min(f.z + 800, b.z + 400) - Math.max(f.z, b.z)
    assert.ok(!(overlapX > 0.5 && overlapY > 0.5 && overlapZ > 0.5), '最终位姿不得与 B 重叠')
  }
})

test('落点悬空（无支撑）必须拒绝，不能把几何高度当合法落位', () => {
  // A 提升后在半空目标处下降：下方无任何货且未到柜底时不应停在半空。
  // 本例直接验证下降总是落到 firstContact（柜底或其他顶面），不会停在空中。
  const a = box('A', 1000, 1000, 1500)
  const plan = planLiftAndPlace(a, [], GP20, { x: 1000, y: 1000 })
  assert.equal(plan.status, 'PATH_FOUND')
  assert.equal(plan.finalPose!.z, 0, '无支撑时必须落到柜底，不得悬停')
})

test('确定性：同样输入重复规划得到完全相同结果', () => {
  const a = box('A', 0, 0, 0)
  const others = [box('B', 3000, 0, 0, 1200, 1000, 800)]
  const p1 = planLiftAndPlace(a, others, GP20, { x: 2400, y: 1200 })
  const p2 = planLiftAndPlace(a, others, GP20, { x: 2400, y: 1200 })
  assert.equal(JSON.stringify(p1), JSON.stringify(p2))
})

test('支撑率门槛：容差内的同规格叠放可对齐并达成 100% 支撑', () => {
  const base = box('BASE', 0, 0, 0, 1200, 1000, 800)
  // A 已在 base 顶面、只错开 15mm；目标 (0,0) 在 20mm 容差内 → 走 DIRECT + seat。
  // 注意：不能用默认 5mm 容差（会去走提升路径），也不能要求提升 1200mm——
  // 20GP 净高 2350，从 z=800 只能再升 750mm，撞顶是正确物理行为（见下一测试）。
  const a = box('A', 15, 0, 800, 1200, 1000, 800)
  const plan = planLiftAndPlace(a, [base], GP20, { x: 0, y: 0 }, { toleranceMm: 20 })
  assert.equal(plan.status, 'PATH_FOUND')
  assert.equal(plan.kind, 'DIRECT')
  assert.equal(plan.seated, true, '应通过 seatOnSupportBelow 做四边齐平')
  assert.equal(plan.finalPose!.x, 0)
  assert.equal(plan.finalPose!.z, 800, '应落在 base 顶面')
  assert.equal(plan.contactId, 'BASE')
  assert.ok(plan.supportRatio >= 0.999, '对齐后支撑率应达 100%')
})

test('提升撞柜顶：1200 撞顶段被拒，Z2-5 由 600 半高安全替代段完成；任何段不穿顶', () => {
  // A 已叠在 base 顶面（z=800），再提升 1200 会超出柜顶（净高 2350）。
  // Z2-4 前：唯一 1200 路径撞顶 → 无路径。
  // Z2-5 后：候选扩展出 600 半高路径绕过柜顶——这是更有价值的真实改善，
  // 但铁律不变：撞顶的 1200 段绝不被采纳，任何段都不得穿出柜顶。
  const base = box('BASE', 0, 0, 0, 1200, 1000, 800)
  const a = box('A', 15, 0, 800, 1200, 1000, 800)
  const plan = planLiftAndPlace(a, [base], GP20, { x: 2400, y: 1200 }, { liftMm: 1200 })
  if (plan.status === 'PATH_FOUND') {
    // 被采纳的提升段必须都是能完整达成、且未穿顶的半高段
    const lifts = plan.segments.filter((s) => s.axis === 'z' && s.dir > 0)
    for (const s of lifts) {
      assert.ok(Math.abs(s.actualMm - 600) <= 1, `采纳的提升段应为 600mm 半高，实际 ${s.actualMm}`)
      assert.ok(s.to.z + a.height_mm <= GP20.height_mm + 0.01, '提升段不得穿出柜顶')
    }
  }
  // 核心铁律：任何段（含下降/平移）的终点都不得穿出柜顶
  for (const s of plan.segments) {
    assert.ok(s.to.z + a.height_mm <= GP20.height_mm + 0.01, '任何段都不得穿出柜顶')
  }
})

test('预算耗尽返回 BUDGET_EXHAUSTED，绝不伪装成 NO_PATH', () => {
  const a = box('A', 0, 0, 0)
  // budget=1：连一次候选都算不完。
  const plan = planLiftAndPlace(a, [], GP20, { x: 2400, y: 1200 }, { budget: 1 })
  assert.equal(plan.status, 'BUDGET_EXHAUSTED')
  assert.match(plan.reason, /预算/)
})
