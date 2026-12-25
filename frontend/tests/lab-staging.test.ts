/**
 * 柜外操作暂存区 · 单测
 *
 * 重点不是"函数能跑"，而是四条不能破的性质：
 *   1. 暂存坐标与柜内坐标是**两套**，换算必须可逆且不越界；
 *   2. 暂存区在柜门外侧，不压门、不进柜；
 *   3. 平铺不重叠，贴边不算重叠；
 *   4. 找不到位置时**不能**报"成功"，也不能悄悄丢货。
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  clampToStaging, countZones, findStagingSpot, insideStaging, stagingAreaM2,
  stagingFrameFor, stagedOverlaps, stagedWorldPose, stagingLocalFromWorld,
  STAGING_DOOR_GAP_MM, type LabStaged, type StagingFrame,
} from '../src/components/loading3d/lab/labStaging.ts'

const GP20 = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

function staged(id: string, sx: number, sy: number, l = 1000, w = 800): LabStaged {
  return { id, name: id, sx, sy, length_mm: l, width_mm: w, height_mm: 600, mass_kg: 100, rotated: false, at: 0 }
}

test('暂存区在柜门外侧，且与柜门留出净空', () => {
  const f = stagingFrameFor(GP20)
  assert.ok(f.originX >= GP20.length_mm + STAGING_DOOR_GAP_MM, '暂存区起点必须在柜门之外')
  // 初始尺寸的演进：0.55×柜长（7.5 m²）→ 0.8×柜长（11.0 m²）→ 0.95×柜长 +
  // 跨度 1.6×柜宽（20.9 m²）。最后这次是用户实测反馈"还是很小"之后加的：
  // 跨度等于柜宽时是一条 2350 宽的窄带，二十件就排满，用户以为台面就这么大
  // （扩容是隐式的，放不下才触发，第一眼看不出来）。断言跟着产品口径走。
  assert.ok(f.depthMm >= 3600 && f.depthMm <= 7200, '初始进深必须在可用范围内')
  assert.ok(f.depthMm * f.spanMm >= 18_000_000, '初始面积至少 18 m²，不能一进来就显小')
  assert.ok(f.spanMm >= GP20.width_mm, '跨度不小于柜宽，横向能摆开两排')
  // 柜内任意一点都不在暂存区里
  assert.equal(insideStaging(f, GP20.length_mm - 1, 100), false)
})

test('局部坐标与世界坐标互为逆运算', () => {
  const f: StagingFrame = { originX: 7000, originY: 100, depthMm: 3000, spanMm: 2000 }
  const w = stagedWorldPose(f, { sx: 1200, sy: 400 })
  assert.deepEqual(w, { x: 8200, y: 500 })
  assert.deepEqual(stagingLocalFromWorld(f, w.x, w.y), { sx: 1200, sy: 400 })
})

test('暂存区外返回 null（不夹紧，交给调用方判断）', () => {
  const f = stagingFrameFor(GP20)
  assert.equal(stagingLocalFromWorld(f, f.originX - 1, 0), null)
  assert.equal(stagingLocalFromWorld(f, f.originX + f.depthMm + 1, 0), null)
  assert.equal(stagingLocalFromWorld(f, f.originX, f.spanMm + 1), null)
})

test('夹紧后货物整体不越界', () => {
  const f = stagingFrameFor(GP20)
  const c = clampToStaging(f, { length_mm: 1200, width_mm: 800 }, -500, 99999)
  assert.equal(c.sx, 0)
  assert.equal(c.sy, f.spanMm - 800)
  assert.ok(c.sx + 1200 <= f.depthMm + 0.5)
})

test('贴边不算重叠，压 1mm 才算', () => {
  const a = { sx: 0, sy: 0, length_mm: 1000, width_mm: 800, id: 'A' }
  const b = { sx: 1000, sy: 0, length_mm: 1000, width_mm: 800, id: 'B' }
  assert.equal(stagedOverlaps(a, b), false, '严丝合缝并排不重叠')
  assert.equal(stagedOverlaps(a, { ...b, sx: 999 }), true, '压 1mm 就是重叠')
  assert.equal(stagedOverlaps(a, { ...a, id: 'A' }), false, '同一件不算与自己重叠')
})

test('指针位置可用时不调整', () => {
  const f = stagingFrameFor(GP20)
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 800 }, staged: [], frame: f,
    want: { sx: 300, sy: 200 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sx, 300)
  assert.equal(spot.sy, 200)
  assert.equal(spot.adjusted, false)
})

test('指针位置被占时就近调整，并标记 adjusted', () => {
  const f = stagingFrameFor(GP20)
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 800 },
    staged: [staged('S1', 300, 200, 1000, 800)],
    frame: f,
    want: { sx: 320, sy: 210 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.adjusted, true)
  assert.ok(Math.abs(spot.sx - 320) > 1 || Math.abs(spot.sy - 210) > 1)
  // 返回的位置必须真的不重叠
  assert.equal(stagedOverlaps(
    { sx: spot.sx, sy: spot.sy, length_mm: 1000, width_mm: 800 },
    staged('S1', 300, 200, 1000, 800),
  ), false)
})

test('暂存区铺满后返回 NO_FEASIBLE，不返回假位置', () => {
  const f: StagingFrame = { originX: 7000, originY: 0, depthMm: 2000, spanMm: 1600 }
  const filled = [
    staged('A', 0, 0, 1000, 800),
    staged('B', 1000, 0, 1000, 800),
    staged('C', 0, 800, 1000, 800),
    staged('D', 1000, 800, 1000, 800),
  ]
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 800 }, staged: filled, frame: f,
    want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'NO_FEASIBLE_POSITION')
  assert.match(spot.reason, /暂存区已无足够空地/)
})

test('预算耗尽时是 UNKNOWN，不能声称"没有位置"', () => {
  const f = stagingFrameFor(GP20)
  const filled = [staged('A', 0, 0, 4000, 2000)]
  const spot = findStagingSpot({
    cargo: { length_mm: 300, width_mm: 300 }, staged: filled, frame: f,
    want: { sx: 0, sy: 0 }, stepMm: 100, maxChecks: 3,
  })
  assert.equal(spot.status, 'UNKNOWN')
  assert.match(spot.reason, /预算/)
})

test('面积按 m² 给出，用于容量提示', () => {
  const f = stagingFrameFor(GP20)
  assert.ok(Math.abs(stagingAreaM2(f) - (f.depthMm * f.spanMm) / 1e6) < 1e-9)
})

test('三区计数能查出重复 id', () => {
  const ok = countZones({
    placements: [{ id: 'A' }, { id: 'B' }],
    staged: [{ id: 'C' }],
    pool: [{ id: 'D' }],
  })
  assert.deepEqual(ok, { container: 2, staging: 1, pool: 1, total: 4, unique: 4 })

  const dup = countZones({
    placements: [{ id: 'A' }],
    staged: [{ id: 'A' }],
    pool: [],
  })
  assert.equal(dup.total, 2)
  assert.equal(dup.unique, 1, '同一 id 同时出现在两区必须能被发现')
})
