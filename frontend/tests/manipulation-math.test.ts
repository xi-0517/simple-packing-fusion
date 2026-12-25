/**
 * Gate Z2 数学层单测：坐标映射、射线-平面求交、近平行退化、
 * 双轴平面联动、Screen Plane、统一操控状态机。
 */
import test from 'node:test'
import assert from 'node:assert/strict'

import {
  businessToWorld, worldToBusiness, worldDeltaToBusiness, businessDeltaToWorld,
  rayPlaneIntersect, screenPlaneDelta, screenGroundPlaneDelta, planeDelta, isFiniteDelta, type Vec3,
} from '../src/components/loading3d/lab/manipulationMath.ts'
import {
  lockedAxes, planeAxes, planeLockAxis, isPlane, canTransition, ALL_MODES,
} from '../src/components/loading3d/lab/manipulationModes.ts'

const near = (a: number, b: number, tol = 1e-6) => assert.ok(Math.abs(a - b) <= tol,
  `期望 ${a} ≈ ${b}`)

// ---------- 坐标映射 ----------
test('M1 业务↔世界坐标往返一致（业务 Z 是 world Y，业务 Y 是 world Z）', () => {
  const p = { x: 1200, y: 800, z: 300 }
  const w = businessToWorld(p)
  assert.deepEqual(w, { x: 1200, y: 300, z: 800 })
  assert.deepEqual(worldToBusiness(w), p)
})

test('M2 增量映射往返一致', () => {
  const d = { dx: 10, dy: -20, dz: 5 }
  assert.deepEqual(worldDeltaToBusiness(businessDeltaToWorld(d)), d)
})

// ---------- 射线-平面求交 ----------
test('M3 水平面求交：垂直向下射线命中正确点', () => {
  const origin = { x: 0, y: 1000, z: 0 } // world 坐标，Y 是垂直
  const dir = { x: 0, y: -1, z: 0 }
  const hit = rayPlaneIntersect(origin, dir, { x: 0, y: 0, z: 0 }, { x: 0, y: 1, z: 0 })
  assert.ok(hit)
  near(hit!.t, 1000)
  near(hit!.point.y, 0)
})

test('M4 近平行退化：射线几乎平行平面返回 null（不产生 NaN/Infinity）', () => {
  const hit = rayPlaneIntersect(
    { x: 0, y: 100, z: 0 }, { x: 1, y: 1e-9, z: 0 },
    { x: 0, y: 0, z: 0 }, { x: 0, y: 1, z: 0 },
  )
  assert.equal(hit, null)
})

test('M5 交点在射线背后返回 null', () => {
  const hit = rayPlaneIntersect(
    { x: 0, y: 100, z: 0 }, { x: 0, y: 1, z: 0 }, // 向上，平面在下方
    { x: 0, y: 0, z: 0 }, { x: 0, y: 1, z: 0 },
  )
  assert.equal(hit, null)
})

test('M6 非有限输入返回 null', () => {
  const hit = rayPlaneIntersect(
    { x: NaN, y: 100, z: 0 }, { x: 0, y: -1, z: 0 },
    { x: 0, y: 0, z: 0 }, { x: 0, y: 1, z: 0 },
  )
  assert.equal(hit, null)
})

// ---------- Screen Plane ----------
test('M7 Screen Plane：相机正对 XY 地面平面，屏幕水平拖 → 业务 X 增量', () => {
  // 相机在 +worldZ 看向原点：forward = (0,0,-1)，屏幕水平 = world X
  const origin = { x: 0, y: 0, z: 5000 }
  const planePoint = { x: 0, y: 0, z: 0 }
  const forward = { x: 0, y: 0, z: -1 }
  const dirFrom = { x: 0, y: 0, z: -1 }
  const dirTo = { x: 0.2, y: 0, z: -1 } // 向右偏
  const d = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  assert.ok(isFiniteDelta(d))
  assert.ok(d!.dx > 0, '水平向右拖应使业务 X 增大')
  near(d!.dy, 0, 1e-6)
})

test('M8 Screen Plane：射线与屏幕平面近平行 → null（不产生 NaN/不提交）', () => {
  // 屏幕平面法线 = 相机 forward = world -Z；射线方向近 world +X ⇒ dir·n≈0，近平行
  const origin = { x: 0, y: 0, z: 5000 }
  const planePoint = { x: 0, y: 0, z: 0 }
  const forward = { x: 0, y: 0, z: -1 }
  const dirFrom = { x: 1, y: 0, z: 1e-9 }
  const dirTo = { x: 1, y: 0, z: -1e-9 }
  const d = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  assert.equal(d, null, '近平行必须返回 null，不提交')
})

test('M8b Screen Plane：顶视角（forward=-worldY）水平拖动稳定，业务 Z 不变', () => {
  // 顶视角相机在 +worldY 俯视，屏幕平面就是水平面，射线垂直命中 ⇒ 稳定可用
  const origin = { x: 0, y: 5000, z: 0 }
  const planePoint = { x: 0, y: 0, z: 0 }
  const forward = { x: 0, y: -1, z: 0 }
  const dirFrom = { x: 0, y: -1, z: 0 }
  const dirTo = { x: 0.1, y: -1, z: 0 }
  const d = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  assert.ok(isFiniteDelta(d))
  assert.ok(d!.dx > 0)
  near(d!.dz, 0, 1e-6, '水平屏幕平面内拖动不改变业务 Z（高度）')
})

// ---------- VIS-1.1 SCREEN 水平支撑面投影 ----------
test('M15 SCREEN 水平面：斜视角竖向指针位移不再变成业务 Z', () => {
  // 斜俯视相机射线带 world Y 分量；旧相机朝向平面会把 dy 读成高度。
  const origin = { x: 0, y: 3000, z: 5000 }
  const dirFrom = { x: 0, y: -0.6, z: -0.8 }
  const dirTo = { x: 0.08, y: -0.6, z: -0.8 }
  const planePoint = { x: 1200, y: 400, z: 750 }
  const d = screenGroundPlaneDelta(origin, dirFrom, dirTo, planePoint)
  assert.ok(isFiniteDelta(d))
  assert.ok(Math.abs(d!.dx) > 1, '屏幕位移应产生业务 X 变化')
  near(d!.dz, 0, 1e-9)
})

test('M16 SCREEN 水平面：平面高度来自按下快照，改高度只改交点不改 Z', () => {
  const origin = { x: 0, y: 2500, z: 4000 }
  const dirFrom = { x: 0.1, y: -0.5, z: -0.86 }
  const dirTo = { x: 0.12, y: -0.5, z: -0.86 }
  const d0 = screenGroundPlaneDelta(origin, dirFrom, dirTo, { x: 0, y: 400, z: 0 })
  const d1 = screenGroundPlaneDelta(origin, dirFrom, dirTo, { x: 0, y: 800, z: 0 })
  assert.ok(d0 && d1)
  near(d0.dz, 0, 1e-9)
  near(d1.dz, 0, 1e-9)
  assert.ok(Math.abs(d0.dx - d1.dx) > 1, '不同高度平面的交点位移不同')
})

test('M17 SCREEN 水平面：近水平射线退化返回 null（交给上层显式回退）', () => {
  const d = screenGroundPlaneDelta(
    { x: 0, y: 100, z: 0 }, { x: 1, y: 0, z: 0 },
    { x: 1, y: 1e-9, z: 0 }, { x: 0, y: 0, z: 0 })
  assert.equal(d, null)
})

// ---------- VIS-1.2 SCREEN 相机平面三维自由拖拽 ----------
test('M18 VIS-1.2 相机平面竖向指针位移产生真实业务 Z（不再恒为 0）', () => {
  // 斜俯视：forward=(0,-1,-1)/√2；平面过原点，射线从 (0,5000,5000) 出发。
  const origin = { x: 0, y: 5000, z: 5000 }
  const planePoint = { x: 0, y: 0, z: 0 }
  const forward = { x: 0, y: -1 / Math.SQRT2, z: -1 / Math.SQRT2 }
  const dirFrom = { x: 0, y: -1 / Math.SQRT2, z: -1 / Math.SQRT2 }
  const dirTo = { x: 0, y: -0.6, z: -0.8 }
  const d = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  assert.ok(isFiniteDelta(d))
  assert.ok(d!.dz > 100, '竖向屏幕位移必须产生非零业务 Z')
  assert.ok(d!.dy < -100, '同一位移同时产生水平业务 Y')
})

test('M19 VIS-1.2 近水平视角相机平面仍保留完整 Z 分量（不静默退化）', () => {
  const origin = { x: 0, y: 250, z: 5000 }
  const planePoint = { x: 0, y: 0, z: 0 }
  const forward = { x: 0, y: -0.05, z: -1 }
  const dirFrom = { x: 0, y: -0.05, z: -1 }
  const dirTo = { x: 0, y: -0.2, z: -0.98 }
  const d = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  assert.ok(isFiniteDelta(d))
  assert.ok(Math.abs(d!.dz) > 100, '近水平视角下屏幕竖向位移应显著改变业务 Z')
})

test('M20 VIS-1.2 相机平面快照：同一 planePoint/forward 得同一增量', () => {
  const origin = { x: 0, y: 5000, z: 5000 }
  const dirFrom = { x: 0, y: -1 / Math.SQRT2, z: -1 / Math.SQRT2 }
  const dirTo = { x: 0.15, y: -0.6, z: -0.8 }
  const planePoint = { x: 1200, y: 400, z: 750 }
  const forward = { x: 0, y: -1 / Math.SQRT2, z: -1 / Math.SQRT2 }
  const a = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  const b = screenPlaneDelta(origin, dirFrom, dirTo, planePoint, forward)
  assert.deepEqual(a, b, '参考平面固定时，同一指针位移必须给出完全相同的三维增量')
})

// ---------- 双轴联动 ----------
test('M9 XY 平面联动：Z 锁定为 0，X/Y 同时变化', () => {
  const d = planeDelta(['x', 'y'], { x: 30, y: -20, z: 999 })
  assert.deepEqual(d, { dx: 30, dy: -20, dz: 0 })
})

test('M10 XZ 平面联动：Y 锁定', () => {
  const d = planeDelta(['x', 'z'], { x: 30, y: 999, z: 15 })
  assert.deepEqual(d, { dx: 30, dy: 0, dz: 15 })
})

test('M11 YZ 平面联动：X 锁定', () => {
  const d = planeDelta(['y', 'z'], { x: 999, y: 30, z: 15 })
  assert.deepEqual(d, { dx: 0, dy: 30, dz: 15 })
})

test('M12 平面联动退化：任一轴退化返回 null（不半轴跳变）', () => {
  assert.equal(planeDelta(['x', 'y'], { x: null, y: 20, z: 0 }), null)
  assert.equal(planeDelta(['x', 'z'], { x: 10, y: 0, z: null }), null)
})

// ---------- 统一状态机 ----------
test('M13 九种模式 + V5.6.2 XYZ 三轴同屏模式齐全，平面轴与锁定轴正确', () => {
  assert.equal(ALL_MODES.length, 10)
  assert.equal(ALL_MODES.includes('xyz'), true)
  assert.deepEqual(lockedAxes('xyz'), ['x', 'y', 'z'])
  assert.deepEqual(lockedAxes('x'), ['x'])
  assert.deepEqual(lockedAxes('xy'), ['x', 'y'])
  assert.deepEqual(lockedAxes('z'), ['z'])
  assert.equal(isPlane('yz'), true)
  assert.equal(isPlane('smart'), false)
  assert.deepEqual(planeAxes('xz'), ['x', 'z'])
  assert.equal(planeLockAxis('xz'), 'y')
})

test('M14 状态迁移：路径三态只能从 PREVIEWING 进入；COMMITTED 回到 SELECTED', () => {
  assert.equal(canTransition('PREVIEWING', 'PATH_FOUND'), true)
  assert.equal(canTransition('PREVIEWING', 'NO_PATH'), true)
  assert.equal(canTransition('PREVIEWING', 'BUDGET_EXHAUSTED'), true)
  assert.equal(canTransition('IDLE', 'PATH_FOUND'), false)
  assert.equal(canTransition('CONFIRMING', 'COMMITTED'), true)
  assert.equal(canTransition('COMMITTED', 'SELECTED'), true)
  assert.equal(canTransition('DRAGGING', 'CANCELLED'), true)
})
