/**
 * Gate AUTO-PLACE-1.1 · 真实货物候选 AABB 与智能就近落位纯函数测试
 *
 * 重点：手柄越界只作为展示/搜索触发，不能成为拒绝真实货物的依据。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { planAutoPlacement, type Pose3 } from '../src/components/loading3d/lab/autoPlacement.ts'
import type { LabBox } from '../src/components/loading3d/lab/labMath.ts'

const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }
const box = (id: string, over: Partial<LabBox> = {}): LabBox => ({
  id, x: 0, y: 0, z: 0, length_mm: 960, width_mm: 960, height_mm: 820, ...over,
})

function plan(over: {
  self?: LabBox; others?: LabBox[]; target?: Pose3; swept?: Pose3; from?: Pose3
  maxChecks?: number; isCancelled?: () => boolean
} = {}) {
  return planAutoPlacement({
    self: over.self ?? box('XY-13'),
    others: over.others ?? [],
    interior,
    target: over.target ?? { x: 3714.5, y: -2721.8, z: 0 },
    swept: over.swept ?? { x: 2150, y: 0, z: 0 },
    from: over.from ?? { x: 1700, y: 300, z: 0 },
    supportMin: 0.999,
    maxChecks: over.maxChecks ?? 600,
    timeBudgetMs: 1000,
    isCancelled: over.isCancelled,
  })
}

test('手柄/意图越界但真实货物候选 AABB 在箱内：直接沉降落位', () => {
  const r = plan()
  assert.equal(r.status, 'DIRECT_PLACEMENT')
  assert.equal(r.direct, true)
  assert.deepEqual(r.cargoBounds, [])
  assert.ok(r.handleBounds.some((t) => /Y（宽） 起点侧越界/.test(t)))
  assert.deepEqual(r.best?.pose, { x: 2150, y: 0, z: 0 })
})

test('真实货物候选被占：搜索附近合法位置并最多返回 3 个确定性候选', () => {
  const others = [box('ZY-BLOCK', { x: 100, y: 100, z: 0 })]
  const a = plan({ swept: { x: 100, y: 100, z: 0 }, others })
  const b = plan({ swept: { x: 100, y: 100, z: 0 }, others })
  assert.equal(a.status, 'RECOMMENDED_PLACEMENT')
  assert.equal(a.direct, false)
  assert.ok(a.candidates.length >= 1 && a.candidates.length <= 3)
  assert.deepEqual(a.candidates, b.candidates, '同样输入必须确定性排序')
  for (const c of a.candidates) {
    assert.ok(Math.hypot(c.pose.x - 100, c.pose.y - 100) > 0, '不能把重叠位当候选')
  }
})

test('货物本身超出柜内净尺寸：NO_VALID_PLACEMENT，不因手柄在箱内放行', () => {
  const tiny = { length_mm: 600, width_mm: 600, height_mm: 600 }
  const r = planAutoPlacement({
    self: box('BIG'), others: [], interior: tiny,
    target: { x: 0, y: 0, z: 0 }, swept: { x: 0, y: 0, z: 0 },
    from: { x: 0, y: 0, z: 0 }, supportMin: 0.999,
  })
  assert.equal(r.status, 'NO_VALID_PLACEMENT')
  assert.equal(r.best, null)
})

test('搜索预算耗尽：BUDGET_EXHAUSTED，不能谎报无位置', () => {
  const tiny = { length_mm: 600, width_mm: 600, height_mm: 600 }
  const r = planAutoPlacement({
    self: box('BIG'), others: [], interior: tiny,
    target: { x: 0, y: 0, z: 0 }, swept: { x: 0, y: 0, z: 0 },
    from: { x: 0, y: 0, z: 0 }, supportMin: 0.999, maxChecks: 1,
  })
  assert.equal(r.status, 'BUDGET_EXHAUSTED')
})

test('取消搜索：CANCELLED，不返回任何推荐位姿', () => {
  const r = plan({
    swept: { x: 100, y: 100, z: 0 },
    others: [box('ZY-BLOCK', { x: 100, y: 100, z: 0 })],
    isCancelled: () => true,
  })
  assert.equal(r.status, 'CANCELLED')
  assert.equal(r.best, null)
})
