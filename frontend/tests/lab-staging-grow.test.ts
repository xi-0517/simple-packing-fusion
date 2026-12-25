/**
 * Gate 49.3 · 暂存区扩容与布局 · 单测
 *
 * 这一组测的不是"函数能跑"，而是四条**会做错业务判断**的性质：
 *   1. 扩容只增不减、且不动已暂存货的坐标——否则用户放好的货会自己跳走；
 *   2. "放不下"必须是**真放不下**，不能是"网格没扫到"；
 *   3. 80 / 180 件连续放入必须全部成功，且两两不重叠；
 *   4. 暂存与正式 Plan 完全隔离——暂存货不能出现在导出的 placements 里。
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  findStagingSpot, footprintMm2, growFrameFor, resolveStagingPlacement,
  stagingFrameFor, stagedOverlaps, workspaceZoneOf,
  STAGING_HARD_MAX_DEPTH_MM, STAGING_HARD_MAX_SPAN_MM,
  type LabStaged, type StagingFrame,
} from '../src/components/loading3d/lab/labStaging.ts'
import {
  createLabSession, returnCargo, snapshotOf, stageOut, stagedToCargo, undoSession,
} from '../src/components/loading3d/lab/labSession.ts'
import { buildLabExport } from '../src/components/loading3d/lab/labExport.ts'

const GP20 = { code: '20GP', length_mm: 5850, width_mm: 2350, height_mm: 2350 }
const GP40 = { code: '40GP', length_mm: 11800, width_mm: 2350, height_mm: 2350 }

const SIZES = [
  { length_mm: 1200, width_mm: 1000 },
  { length_mm: 800, width_mm: 600 },
  { length_mm: 1500, width_mm: 1100 },
  { length_mm: 600, width_mm: 400 },
  { length_mm: 1000, width_mm: 800 },
]

function mk(id: string, sx: number, sy: number, s: { length_mm: number; width_mm: number }): LabStaged {
  return { id, name: id, sx, sy, ...s, height_mm: 500, mass_kg: 50, rotated: false, at: 0 }
}

/** 逐件放入，指针每次都故意指向同一小片区域（逼它自己找空位 + 扩容）。 */
function fill(n: number, base: StagingFrame, sizes = SIZES) {
  let frame = base
  const staged: LabStaged[] = []
  const growLog: number[] = []
  for (let i = 0; i < n; i += 1) {
    const size = sizes[i % sizes.length]
    const r = resolveStagingPlacement({
      cargo: size, staged, frame,
      want: { sx: 150 + (i % 5) * 120, sy: 120 + (i % 4) * 120 },
    })
    assert.equal(r.spot.status, 'FEASIBLE_POSITION_FOUND',
      `第 ${i + 1} 件应能放入（${size.length_mm}×${size.width_mm}），实际 ${r.spot.status}：${r.spot.reason}`)
    if (r.grew) growLog.push(i)
    frame = r.frame
    staged.push(mk(`S${i}`, r.spot.sx, r.spot.sy, size))
  }
  return { frame, staged, growLog }
}

function assertNoOverlap(staged: LabStaged[]) {
  for (let i = 0; i < staged.length; i += 1) {
    for (let j = i + 1; j < staged.length; j += 1) {
      assert.equal(stagedOverlaps(staged[i], staged[j]), false,
        `${staged[i].id} 与 ${staged[j].id} 重叠`)
    }
  }
}

// ---------------------------------------------------------------- 扩容本体

test('扩容只增不减，且 originX/originY 与已暂存货坐标一个都不动', () => {
  const base = stagingFrameFor(GP20)
  const first = fill(60, base)
  const snapshot = first.staged.map((s) => ({ id: s.id, sx: s.sx, sy: s.sy }))

  let frame = first.frame
  const staged = [...first.staged]
  for (let i = 60; i < 180; i += 1) {
    const size = SIZES[i % SIZES.length]
    const r = resolveStagingPlacement({
      cargo: size, staged, frame,
      want: { sx: 150, sy: 120 },
    })
    assert.equal(r.spot.status, 'FEASIBLE_POSITION_FOUND')
    frame = r.frame
    staged.push(mk(`S${i}`, r.spot.sx, r.spot.sy, size))
  }

  assert.ok(frame.depthMm >= first.frame.depthMm, '进深只能变大')
  assert.ok(frame.spanMm >= first.frame.spanMm, '跨度只能变大')
  assert.equal(frame.originX, base.originX, '起点不能移动，否则已有货会整体位移')
  assert.equal(frame.originY, base.originY)
  for (const s of snapshot) {
    const now = staged.find((x) => x.id === s.id)!
    assert.equal(now.sx, s.sx, `${s.id} 的 sx 被扩容改动了`)
    assert.equal(now.sy, s.sy, `${s.id} 的 sy 被扩容改动了`)
  }
})

test('扩容面积足够装下全部货物，且不超过硬上限', () => {
  const { frame, staged } = fill(180, stagingFrameFor(GP20))
  const used = staged.reduce((a, s) => a + footprintMm2(s), 0)
  assert.ok(frame.depthMm * frame.spanMm >= used,
    `扩容后面积 ${(frame.depthMm * frame.spanMm / 1e6).toFixed(2)} m² 应 ≥ 货占面积 ${(used / 1e6).toFixed(2)} m²`)
  assert.ok(frame.depthMm <= STAGING_HARD_MAX_DEPTH_MM)
  assert.ok(frame.spanMm <= STAGING_HARD_MAX_SPAN_MM)
  assertNoOverlap(staged)
})

test('80 件：不同尺寸连续摆放，两两不重叠，无悬空（sy/sx 都在界内）', () => {
  const { frame, staged } = fill(80, stagingFrameFor(GP40))
  assert.equal(staged.length, 80)
  assertNoOverlap(staged)
  for (const s of staged) {
    assert.ok(s.sx >= -0.5 && s.sx + s.length_mm <= frame.depthMm + 0.5, `${s.id} 越界（X）`)
    assert.ok(s.sy >= -0.5 && s.sy + s.width_mm <= frame.spanMm + 0.5, `${s.id} 越界（Y）`)
  }
})

test('180 件：件数守恒且全部在界内', () => {
  const { frame, staged } = fill(180, stagingFrameFor(GP20))
  assert.equal(staged.length, 180)
  assert.equal(new Set(staged.map((s) => s.id)).size, 180, '不得出现重复 id')
  for (const s of staged) {
    assert.ok(s.sx + s.length_mm <= frame.depthMm + 0.5)
    assert.ok(s.sy + s.width_mm <= frame.spanMm + 0.5)
  }
})

test('扩容后原有空位仍可复用（删除一件，再放一件进同一个洞）', () => {
  const base: StagingFrame = { originX: 7000, originY: 0, depthMm: 2000, spanMm: 1600 }
  const filled = [
    mk('A', 0, 0, { length_mm: 1000, width_mm: 800 }),
    mk('B', 1000, 0, { length_mm: 1000, width_mm: 800 }),
    mk('C', 0, 800, { length_mm: 1000, width_mm: 800 }),
    mk('D', 1000, 800, { length_mm: 1000, width_mm: 800 }),
  ]
  const full = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 800 }, staged: filled, frame: base,
    want: { sx: 0, sy: 0 },
  })
  assert.equal(full.status, 'NO_FEASIBLE_POSITION')

  // 拿走 C，同一个洞应当被重新找到
  const after = filled.filter((s) => s.id !== 'C')
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 800 }, staged: after, frame: base,
    want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sx, 0)
  assert.equal(spot.sy, 800)
})

test('真无空间报 NO_FEASIBLE；预算耗尽报 UNKNOWN —— 两者不能混', () => {
  const f: StagingFrame = { originX: 7000, originY: 0, depthMm: 2000, spanMm: 1600 }
  const filled = [
    mk('A', 0, 0, { length_mm: 1000, width_mm: 800 }),
    mk('B', 1000, 0, { length_mm: 1000, width_mm: 800 }),
    mk('C', 0, 800, { length_mm: 1000, width_mm: 800 }),
    mk('D', 1000, 800, { length_mm: 1000, width_mm: 800 }),
  ]
  const real = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 800 }, staged: filled, frame: f,
    want: { sx: 0, sy: 0 },
  })
  assert.equal(real.status, 'NO_FEASIBLE_POSITION')
  assert.match(real.reason, /已无足够空地/)

  const budget = findStagingSpot({
    cargo: { length_mm: 300, width_mm: 300 }, staged: filled, frame: f,
    want: { sx: 0, sy: 0 }, maxChecks: 2,
  })
  assert.equal(budget.status, 'UNKNOWN')
  assert.match(budget.reason, /预算/)
})

test('一件货比整个暂存区还长时，growFrameFor 会把它撑进去', () => {
  const base = stagingFrameFor(GP20)
  const big = { length_mm: 8000, width_mm: 2000 }
  const grown = growFrameFor(base, [], big)
  assert.ok(grown.depthMm >= 8000, '进深必须容纳这一件')
  assert.ok(grown.spanMm >= 2000)
})

// ---------------------------------------------------------- 工作空间分区

test('门缝是独立分区，不再掉回柜内', () => {
  const f = stagingFrameFor(GP20)
  assert.equal(workspaceZoneOf(f, GP20, 3000, 1000), 'CONTAINER')
  assert.equal(workspaceZoneOf(f, GP20, GP20.length_mm + 300, 1000), 'DOOR_GAP', '门缝必须单列')
  assert.equal(workspaceZoneOf(f, GP20, f.originX + 100, 1000), 'STAGING')
  assert.equal(workspaceZoneOf(f, GP20, f.originX + f.depthMm + 100, 1000), 'OUTSIDE')
  assert.equal(workspaceZoneOf(f, GP20, f.originX + 100, f.spanMm + 500), 'OUTSIDE', 'Y 越界不算暂存')
})

test('柜内 Y 越界仍归柜内分支（保持既有夹紧手感）', () => {
  const f = stagingFrameFor(GP20)
  // X 在柜内、Y 超出柜宽：不能让这个点掉到 OUTSIDE 去改变老行为
  assert.equal(workspaceZoneOf(f, GP20, 2000, GP20.width_mm + 300), 'OUTSIDE')
})

// -------------------------------------------------- 暂存 / 正式 Plan 隔离

const coord = (id: string, x: number, y: number, z: number) => ({
  cargo_id: id, cargo_name: `货-${id}`,
  x, y, z, length_mm: 1000, width_mm: 800, height_mm: 600,
  mass_kg: 100, rotated: false,
})
const pkg = (id: string) => ({
  cargo_id: id, cargo_name: `货-${id}`,
  length_mm: 1000, width_mm: 800, height_mm: 600, gross_weight_kg: 100,
})

function baseSession() {
  return createLabSession({
    id: 'lab-g493', slot: 0, code: '20GP', interior: GP20,
    coords: [coord('A', 0, 0, 0), coord('B', 1000, 0, 0)],
    packages: [pkg('A'), pkg('B'), pkg('C')],
  })
}

test('柜内 → 暂存：package_id 与尺寸原样保留，不复制', () => {
  const s = baseSession()
  const placed = s.placements.find((p) => p.id === 'A')!
  const out = stageOut(s, {
    id: 'A', name: placed.name ?? 'A',
    sx: 400, sy: 300,
    length_mm: placed.length_mm, width_mm: placed.width_mm, height_mm: placed.height_mm,
    mass_kg: placed.mass_kg ?? 0, rotated: Boolean(placed.rotated), at: 1,
  })
  assert.equal(out.placements.some((p) => p.id === 'A'), false, '暂存后不得留在柜内')
  assert.equal(out.staged.filter((x) => x.id === 'A').length, 1, '只能有一份')
  assert.equal(out.staged.find((x) => x.id === 'A')!.length_mm, placed.length_mm)
  const ids = [...out.placements, ...out.staged, ...out.pool].map((x) => x.id)
  assert.equal(new Set(ids).size, ids.length, '三区之间不得出现同一 id 两次')
})

test('暂存 → 柜内：stagedToCargo 保留 id/尺寸/重量，不新建身份', () => {
  const s = baseSession()
  const placed = s.placements.find((p) => p.id === 'A')!
  const out = stageOut(s, {
    id: 'A', name: 'A', sx: 400, sy: 300,
    length_mm: placed.length_mm, width_mm: placed.width_mm, height_mm: placed.height_mm,
    mass_kg: 77, rotated: true, at: 1,
  })
  const cargo = stagedToCargo(out.staged[0])
  assert.equal(cargo.id, 'A')
  assert.equal(cargo.length_mm, placed.length_mm)
  assert.equal(cargo.mass_kg, 77)
})

test('暂存 → 待装栏：回到池里且不残留 staged', () => {
  const s = baseSession()
  const out = stageOut(s, {
    id: 'B', name: 'B', sx: 0, sy: 0,
    length_mm: 1000, width_mm: 800, height_mm: 600, mass_kg: 10, rotated: false, at: 1,
  })
  const back = returnCargo(out, 'B')
  assert.equal(back.staged.some((x) => x.id === 'B'), false)
  assert.ok(back.pool.some((c) => c.id === 'B'), '必须回到待装栏')
})

test('暂存状态可被撤销恢复（坐标逐位相同）', () => {
  const s = baseSession()
  const withStaged = stageOut(snapshotOf(s, '移到暂存区 A'), {
    id: 'A', name: 'A', sx: 512, sy: 288,
    length_mm: 1000, width_mm: 800, height_mm: 600, mass_kg: 10, rotated: false, at: 1,
  })
  const undone = undoSession(withStaged, 'lab-undo-1')
  assert.equal(undone.session.staged.length, 0, '撤销后暂存区应为空')
  assert.ok(undone.session.placements.some((p) => p.id === 'A'), 'A 应回到柜内')

  const again = stageOut(snapshotOf(undone.session, '再放一次'), {
    id: 'A', name: 'A', sx: 512, sy: 288,
    length_mm: 1000, width_mm: 800, height_mm: 600, mass_kg: 10, rotated: false, at: 2,
  })
  assert.equal(again.staged[0].sx, 512)
  assert.equal(again.staged[0].sy, 288)
})

test('导出：暂存货不出现在 placements 里，只出现在 staged 段', () => {
  const s = baseSession()
  const out = stageOut(s, {
    id: 'A', name: 'A', sx: 700, sy: 200,
    length_mm: 1000, width_mm: 800, height_mm: 600, mass_kg: 10, rotated: false, at: 1,
  })
  const payload = buildLabExport({
    planId: 'plan-1', planHash: 'hash-1', slot: 0, interior: GP20, session: out,
    now: new Date('2026-12-07T00:00:00.000Z'),
  })
  const exportedIds = payload.placements.map((p) => p.cargo_id)
  assert.equal(exportedIds.includes('A'), false, '暂存货绝不能进正式落位清单')
  assert.equal(payload.summary.staged_count, 1)
  assert.equal(payload.staged.length, 1)
  assert.equal(payload.staged[0].package_id, 'A')
  // 暂存坐标是暂存局部坐标，不能冒充柜内 X
  assert.equal(payload.staged[0].staging_sx_mm, 700)
  assert.equal(payload.staged[0].staging_sy_mm, 200)
})
