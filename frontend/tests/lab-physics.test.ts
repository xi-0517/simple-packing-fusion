/**
 * 三维物理操控实验室 · 几何内核测试
 *
 * 这里的每一条都对应任务书里一条硬要求：不穿透、不越界、快速拖动不穿模、
 * 沿表面滑动、首次接触才停、吸附有迟滞、空间准入三态不能互相冒充。
 *
 * 只测纯函数，不代表"交互已完成"——真机链路另有 E2E。纯函数全绿只能说明
 * 几何判断本身站得住。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  contactsOf, firstContactZ, moveWithConstraints, resolveSnap, simulateFall, snapCandidates,
  type LabBox,
} from '../src/components/loading3d/lab/labMath.ts'
import { precheckSpace } from '../src/components/loading3d/lab/spacePrecheck.ts'

const interior = { length_mm: 11800, width_mm: 2350, height_mm: 2350 }

const box = (over: Partial<LabBox> & { id: string }): LabBox => ({
  x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 1000, ...over,
})

test('自由移动：没有障碍时完整走完三轴分量', () => {
  const r = moveWithConstraints(box({ id: 'A' }), { dx: 100, dy: 200, dz: 50 }, [], interior)
  assert.deepEqual([r.x, r.y, r.z], [100, 200, 50])
  assert.equal(r.blocked.length, 0)
})

test('X 方向撞到货物：停在接触面，不产生负体积重叠', () => {
  const a = box({ id: 'A' })
  const b = box({ id: 'B', x: 2000 })
  const r = moveWithConstraints(a, { dx: 1500, dy: 0, dz: 0 }, [b], interior)
  assert.equal(r.x, 1000, '应停在 B 的左侧面 x=1000')
  assert.equal(r.blocked[0]?.axis, 'x')
  assert.equal(r.blocked[0]?.byId, 'B')
})

test('表面滑动：X 被挡住时，Y 与 Z 的分量仍然走完', () => {
  const a = box({ id: 'A' })
  const b = box({ id: 'B', x: 1200 })
  const r = moveWithConstraints(a, { dx: 800, dy: 300, dz: 120 }, [b], interior)
  assert.equal(r.x, 200, 'X 停在接触处 1200-1000=200')
  assert.equal(r.y, 300, 'Y 不受影响')
  assert.equal(r.z, 120, 'Z 不受影响')
  assert.equal(r.slid, true)
})

test('快速拖动不穿模：一步 5 米仍在障碍前停下（Swept，不是终点判定）', () => {
  const a = box({ id: 'A' })
  const b = box({ id: 'B', x: 3000 })
  const r = moveWithConstraints(a, { dx: 5000, dy: 0, dz: 0 }, [b], interior)
  assert.equal(r.x, 2000, '必须停在 B 左侧，不能出现在 B 的另一侧')
})

test('柜壁约束：X/Y/Z 都不会飞出柜体', () => {
  const a = box({ id: 'A' })
  const r1 = moveWithConstraints(a, { dx: 99999, dy: 0, dz: 0 }, [], interior)
  assert.equal(r1.x, interior.length_mm - 1000)
  const r2 = moveWithConstraints(a, { dx: -500, dy: 0, dz: 0 }, [], interior)
  assert.equal(r2.x, 0)
  const r3 = moveWithConstraints(a, { dx: 0, dy: 0, dz: 99999 }, [], interior)
  assert.equal(r3.z, interior.height_mm - 1000)
})

test('Z 方向下落被下方货物挡住：X/Y 平移仍可进行', () => {
  const top = box({ id: 'T', z: 1000 })
  const below = box({ id: 'U', z: 0 })
  const r = moveWithConstraints(top, { dx: 200, dy: 0, dz: -600 }, [below], interior)
  assert.equal(r.z, 1000, '不能沉进下方货物')
  assert.equal(r.x, 200, '水平分量不受垂直阻挡影响')
})

test('首次接触：空柜落到柜底', () => {
  const c = firstContactZ(box({ id: 'A', z: 1200 }), [])
  assert.equal(c.z, 0)
  assert.equal(c.byId, null)
})

test('首次接触：落在下方货物顶面', () => {
  const b = box({ id: 'B', x: 100, y: 100, z: 0, height_mm: 800 })
  const c = firstContactZ(box({ id: 'A', x: 100, y: 100, z: 1500 }), [b])
  assert.equal(c.z, 800)
  assert.equal(c.byId, 'B')
})

test('首次接触：头顶上的货物不参与（下落只能往下撞）', () => {
  const above = box({ id: 'ABOVE', x: 100, y: 100, z: 2000 })
  const c = firstContactZ(box({ id: 'A', x: 100, y: 100, z: 1200 }), [above])
  assert.equal(c.z, 0)
})

test('首次接触：XY 不重叠的货物不算阻挡', () => {
  const aside = box({ id: 'S', x: 5000, y: 0, z: 0, height_mm: 1500 })
  const c = firstContactZ(box({ id: 'A', z: 1600 }), [aside])
  assert.equal(c.z, 0)
})

test('自由落体不是瞬移：有步数、有耗时，终点等于首次接触面', () => {
  const b = box({ id: 'B', x: 0, y: 0, z: 0, height_mm: 700 })
  const f = simulateFall(box({ id: 'A', z: 2000 }), [b], { stepMs: 8 })
  assert.equal(f.z, 700)
  assert.equal(f.byId, 'B')
  assert.ok(f.steps > 1, '至少两步，否则就是瞬移')
  assert.ok(f.durationMs > 0)
  assert.equal(f.landed, true)
})

test('自由落体：不允许穿过不许承重的上层货物', () => {
  // 中间有一层 1 米高的箱子；下面才是柜底。必须停在中间那层顶上。
  const mid = box({ id: 'MID', x: 0, y: 0, z: 0, height_mm: 1000 })
  const f = simulateFall(box({ id: 'A', z: 2350 }), [mid], { stepMs: 8 })
  assert.equal(f.z, 1000, '停在 MID 顶面，不能穿到柜底')
})

test('接触判定：贴面算接触，离开不算', () => {
  const a = box({ id: 'A', z: 1000 })
  const b = box({ id: 'B', z: 0 })
  assert.deepEqual(contactsOf(a, [b]).ids, ['B'])
  const moved = box({ id: 'A', x: 3000, z: 1000 })
  assert.deepEqual(contactsOf(moved, [b]).ids, [])
  assert.equal(contactsOf(b, []).onFloor, true)
})

test('吸附候选包含六面柜壁与货物六个表面', () => {
  const b = box({ id: 'B', x: 3000, y: 200, z: 0 })
  const cands = snapCandidates(box({ id: 'A', x: 100, y: 100, z: 1000 }), [b], interior)
  const faces = cands.map((c) => c.face)
  for (const f of ['柜体·箱头侧壁', '柜体·柜门侧壁', '柜体·左侧壁', '柜体·右侧壁',
    '柜体·柜底', '柜体·柜顶', 'B·右侧面', 'B·左侧面', 'B·顶面']) {
    assert.ok(faces.includes(f), `缺少吸附面 ${f}`)
  }
  // 柜体只有 2350 宽、货宽 1000：贴 B 的"后侧面"要落在 y=1500，货尾会到 2500，
  // 超出柜壁——这种目标本来就不该出现。前后两面至少有一面合法即可。
  assert.ok(faces.includes('B·后侧面') || faces.includes('B·前侧面'), '至少一个侧向面可吸附')
  assert.ok(!faces.includes('B·底面'), '落在柜底以下的面不应出现在候选里')
})

test('吸附迟滞：进入阈值内吸上，退出阈值内保持，超出才松开', () => {
  const b = box({ id: 'B', x: 2000 })
  const opts = { enterMm: 10, exitMm: 24 }
  // 离 B 左面 8mm → 吸上
  const near = box({ id: 'A', x: 2000 - 1000 - 8 })
  const c1 = snapCandidates(near, [b], interior)
  const s1 = resolveSnap(near, c1, {}, opts)
  assert.equal(s1.pose.x, 1000, '应吸到 x=1000')
  // 漂到 18mm（小于退出阈值）→ 保持吸附
  const drift = box({ id: 'A', x: 2000 - 1000 - 18 })
  const s2 = resolveSnap(drift, snapCandidates(drift, [b], interior), s1.active, opts)
  assert.equal(s2.pose.x, 1000, '18mm 仍在退出阈值内，不该松开')
  // 漂到 40mm → 松开
  const away = box({ id: 'A', x: 2000 - 1000 - 40 })
  const s3 = resolveSnap(away, snapCandidates(away, [b], interior), s2.active, opts)
  assert.notEqual(s3.pose.x, 1000, '40mm 超出退出阈值，应松开')
})

// ---------------------------------------------------------------------------
// 空间准入三态
// ---------------------------------------------------------------------------

const cargo = (l: number, w: number, h: number) => [{
  length_mm: l, width_mm: w, height_mm: h, rotated: false,
}]

test('空间准入：空柜一定找得到位置（落在柜底角落）', () => {
  const r = precheckSpace({ cargoId: 'A', orientations: cargo(1000, 1000, 800),
    others: [], interior })
  assert.equal(r.status, 'FEASIBLE')
  assert.deepEqual(r.position, { x: 0, y: 0, z: 0, rotated: false })
})

test('空间准入：尺寸超柜直接判无空间（可证明，不靠搜索）', () => {
  const r = precheckSpace({ cargoId: 'A', orientations: cargo(20000, 1000, 1000),
    others: [], interior })
  assert.equal(r.status, 'NO_FEASIBLE')
  assert.equal(r.reason, 'DIMENSION_EXCEEDS_INTERIOR')
})

test('空间准入：柜子被占满时穷举后判无空间', () => {
  const filler: LabBox[] = [{
    id: 'F', x: 0, y: 0, z: 0,
    length_mm: interior.length_mm, width_mm: interior.width_mm, height_mm: interior.height_mm,
  }]
  const r = precheckSpace({ cargoId: 'A', orientations: cargo(500, 500, 500),
    others: filler, interior })
  assert.equal(r.status, 'NO_FEASIBLE')
  assert.equal(r.reason, 'NO_EXTREME_POINT_POSITION')
})

test('空间准入：剩余体积够但形状放不进 —— 不许按体积放行', () => {
  // 5000 长的柜子被两堵「墙」切成 1000 / 2000 / 1600 三段，目标货长 3000。
  // 总体积远远够（5000×2350×2350 里只占很小一块），但没有一段能放下。
  const small = { length_mm: 5000, width_mm: 2350, height_mm: 2350 }
  const walls: LabBox[] = [
    { id: 'W1', x: 1000, y: 0, z: 0, length_mm: 200, width_mm: 2350, height_mm: 2350 },
    { id: 'W2', x: 3200, y: 0, z: 0, length_mm: 200, width_mm: 2350, height_mm: 2350 },
  ]
  const r = precheckSpace({ cargoId: 'A', orientations: cargo(3000, 1000, 1000),
    others: walls, interior: small })
  assert.equal(r.status, 'NO_FEASIBLE')
})

test('空间准入：刚好贴合的空位必须判可行（不能把面接触当碰撞）', () => {
  const walls: LabBox[] = [
    { id: 'L', x: 0, y: 0, z: 0, length_mm: 1000, width_mm: interior.width_mm, height_mm: interior.height_mm },
    { id: 'R', x: 2000, y: 0, z: 0, length_mm: 1000, width_mm: interior.width_mm, height_mm: interior.height_mm },
  ]
  // 中间恰好 1000 宽的空档
  const r = precheckSpace({ cargoId: 'A', orientations: cargo(1000, 800, 800),
    others: walls, interior })
  assert.equal(r.status, 'FEASIBLE')
  assert.equal(r.position?.x, 1000)
})

test('空间准入：预算耗尽只能报 UNKNOWN，不能冒充「没有空间」', () => {
  const others: LabBox[] = Array.from({ length: 40 }, (_, i) => ({
    id: `B${i}`, x: (i % 8) * 1400, y: Math.floor(i / 8) * 400, z: 0,
    length_mm: 1000, width_mm: 300, height_mm: 300,
  }))
  const r = precheckSpace({ cargoId: 'A', orientations: cargo(900, 900, 900),
    others, interior, maxChecks: 5 })
  assert.equal(r.status, 'UNKNOWN')
  assert.equal(r.reason, 'SEARCH_BUDGET_EXHAUSTED')
})
