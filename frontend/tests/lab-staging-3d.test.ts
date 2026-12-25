/**
 * 暂存区 3D 化：叠放、按层调整、无实际上限。
 *
 * 这组用例锁的是"用户能不能在柜外像柜内一样把货摞起来"这条能力。每一条都
 * 对应一个**改造前会失败**的行为，不是补覆盖率：
 *
 *   · 改造前 `stagedOverlaps` 只看 XY，叠上去会被判重叠、一路标红；
 *   · 改造前 `LabStaged` 没有 `sz`，货只能贴地；
 *   · 改造前上限 24 m，用户"放不下"时会真的被拒；
 *   · 改造前 `growFrameFor` 只判面积，单件比台面长时不扩（这条被初始面积
 *     变大后暴露出来，已一并修掉）。
 */
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  STAGING_HARD_MAX_DEPTH_MM, STAGING_HARD_MAX_SPAN_MM,
  findStagingSpot, growFrameFor, resolveStagingPlacement,
  stagedFitsAt, stagedLayerStep, stagedOverlaps, stagedSupportRatio,
  stagingFrameFor, stagingAreaM2,
  type LabStaged, type StagingFrame,
} from '../src/components/loading3d/lab/labStaging.ts'
import type { LabInterior } from '../src/components/loading3d/lab/labMath.ts'

const GP20: LabInterior = {
  length_mm: 5850, width_mm: 2350, height_mm: 2350,
  door_width_mm: 2250, door_height_mm: 2250,
} as LabInterior

let seq = 0
function staged(
  id: string, sx: number, sy: number, sz: number,
  length_mm: number, width_mm: number, height_mm: number,
): LabStaged {
  seq += 1
  return {
    id, name: id, sx, sy, sz, length_mm, width_mm, height_mm,
    mass_kg: 100, rotated: false, at: seq, origin_slot_id: 0,
  }
}

/** 1 m × 1 m 的台面，方便把"平铺真的满了"造出来。 */
const TINY: StagingFrame = { originX: 10000, originY: 0, depthMm: 1000, spanMm: 1000 }

// ---------------------------------------------------------- 3D 重叠

test('同一 XY、不同高度：不算重叠（改造前会被判重叠）', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const b = staged('B', 0, 0, 800, 1000, 1000, 600)
  assert.equal(stagedOverlaps(a, b), false, '上下叠放必须成立')

  // 对照：同一高度就必须算重叠，否则叠放会把"真撞"也放过。
  const c = staged('C', 0, 0, 0, 1000, 1000, 800)
  assert.equal(stagedOverlaps(a, c), true)
})

test('高度只搭一半也算重叠（不能靠错开 1 mm 蹭过去）', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const b = staged('B', 0, 0, 400, 1000, 1000, 800)
  assert.equal(stagedOverlaps(a, b), true)
})

test('不传 sz 的老调用方行为不变：都按贴地算', () => {
  const a = { sx: 0, sy: 0, length_mm: 1000, width_mm: 1000 }
  const b = { sx: 500, sy: 500, length_mm: 1000, width_mm: 1000 }
  assert.equal(stagedOverlaps(a, b), true)
  const c = { sx: 1000, sy: 0, length_mm: 1000, width_mm: 1000 }
  assert.equal(stagedOverlaps(a, c), false)
})

// ---------------------------------------------------------- 支撑

test('支撑率：完全压在顶面 = 1，只搭一角 = 那个角的比例', () => {
  const base = staged('BASE', 0, 0, 0, 1000, 1000, 800)
  const full = { sx: 0, sy: 0, sz: 800, length_mm: 1000, width_mm: 1000 }
  assert.equal(stagedSupportRatio(full, [base]), 1)

  // 只搭住右半边：500 × 1000 / (1000 × 1000) = 0.5
  const half = { sx: 500, sy: 0, sz: 800, length_mm: 1000, width_mm: 1000 }
  assert.ok(Math.abs(stagedSupportRatio(half, [base]) - 0.5) < 1e-6)

  // 完全悬空
  const none = { sx: 2000, sy: 0, sz: 800, length_mm: 1000, width_mm: 1000 }
  assert.equal(stagedSupportRatio(none, [base]), 0)
})

test('贴地恒为满支撑（台面本身就是支撑）', () => {
  assert.equal(stagedSupportRatio({ sx: 0, sy: 0, sz: 0, length_mm: 1000, width_mm: 1000 }, []), 1)
})

// ---------------------------------------------------------- 落位：平铺优先、满了叠层

test('平铺优先：台面还有空位时不会叠到别人头上', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const frame: StagingFrame = { originX: 0, originY: 0, depthMm: 4000, spanMm: 2000 }
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 800 },
    staged: [a], frame, want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sz, 0, '还有空地就必须放地上')
})

test('平铺真的满了：自动叠到顶面，而不是报"暂存区已满"', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND', '平铺满不等于暂存区满')
  assert.equal(spot.sz, 800, '应当叠到 A 的顶面')
  assert.match(spot.reason, /叠放|Z800/)
})

test('叠两层之后还能叠第三层', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const b = staged('B', 0, 0, 800, 1000, 1000, 600)
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 500 },
    staged: [a, b], frame: TINY, want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sz, 1400, '第三层应当落在 800 + 600')
})

test('顶面只托住一半时，不算可放（不许悬空）', () => {
  // A 只有 500 宽，B 是 1000 宽：搭上去只有 50% 底面积有支撑。
  const a = staged('A', 0, 0, 0, 1000, 500, 800)
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'NO_FEASIBLE_POSITION', '一半支撑不算站得住')
})

test('用户手动抬到 800 再松手：优先留在 800，不自己掉回地面', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const frame: StagingFrame = { originX: 0, originY: 0, depthMm: 4000, spanMm: 2000 }
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame, want: { sx: 0, sy: 0, sz: 800 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sz, 800, '抬升动作不能被"平铺优先"抹掉')
  assert.equal(spot.adjusted, false, '位置和高度都是用户指的那个，不该报"已调整"')
})

test('用户指的层放不下时，退回台面（而不是整件被拒）', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const frame: StagingFrame = { originX: 0, originY: 0, depthMm: 4000, spanMm: 2000 }
  // 指在 A 的顶面之上，但那儿有另一件货占着
  const b = staged('B', 0, 0, 800, 1000, 1000, 600)
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a, b], frame, want: { sx: 0, sy: 0, sz: 800 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.ok(spot.sz !== 800, '800 层被 B 占着，必须换层')
  assert.equal(spot.sz, 0, '旁边有地就落地')
})

// ---------------------------------------------------------- 按层调整

test('按层抬升：从台面跳到第一层顶面', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const step = stagedLayerStep({
    cargo: { id: 'B', length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, at: { sx: 0, sy: 0, sz: 0 }, dir: 1,
  })
  assert.ok(step, '上方有可放的层')
  assert.equal(step.sz, 800)
  assert.match(step.reason, /顶面/)
})

test('按层下降：下面空了就能回到台面', () => {
  // A 已被移走（staged 为空），B 还停在 800 —— 这时下降应当落到台面。
  const step = stagedLayerStep({
    cargo: { id: 'B', length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [], frame: TINY, at: { sx: 0, sy: 0, sz: 800 }, dir: -1,
  })
  assert.ok(step)
  assert.equal(step.sz, 0)
  assert.match(step.reason, /台面/)
})

test('按层下降：下面还压着货时不能降（不许穿模）', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const step = stagedLayerStep({
    cargo: { id: 'B', length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, at: { sx: 0, sy: 0, sz: 800 }, dir: -1,
  })
  assert.equal(step, null, 'A 就在下面，降下去会穿进 A')
})

test('已经是最下层：下降返回 null，不返回一个"凑合"的高度', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const step = stagedLayerStep({
    cargo: { id: 'B', length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, at: { sx: 0, sy: 0, sz: 0 }, dir: -1,
  })
  assert.equal(step, null)
})

test('按层调整不会停在悬空高度：每一步都必须被托住', () => {
  // A 只托住 500 宽，B 想上 800 层 → 支撑 50%，不成立
  const a = staged('A', 0, 0, 0, 1000, 500, 800)
  const step = stagedLayerStep({
    cargo: { id: 'B', length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, at: { sx: 0, sy: 0, sz: 0 }, dir: 1,
  })
  assert.equal(step, null)
})

// ---------------------------------------------------------- 无限大

test('台面上限是"够不着的有限值"：10 000 m²，按 1.2 m²/件可放 8000 件', () => {
  assert.equal(STAGING_HARD_MAX_DEPTH_MM, 100000)
  assert.equal(STAGING_HARD_MAX_SPAN_MM, 100000)
  const cap = (STAGING_HARD_MAX_DEPTH_MM * STAGING_HARD_MAX_SPAN_MM) / 1e6
  assert.ok(cap >= 9000, `实际上限至少 9000 m²，实际 ${cap}`)
})

test('初始台面不再"一进来就显小"：20GP 至少 32 m²，40GP 按柜底放大', () => {
  const a = stagingAreaM2(stagingFrameFor(GP20))
  assert.ok(a >= 32, `20GP 初始 ${a.toFixed(2)} m²，应 ≥ 32`)

  const GP40: LabInterior = {
    length_mm: 11800, width_mm: 2350, height_mm: 2350,
    door_width_mm: 2250, door_height_mm: 2250,
  } as LabInterior
  const b = stagingAreaM2(stagingFrameFor(GP40))
  assert.ok(b > a, '大柜的台面应当更大')
  assert.ok(b >= 40, `40GP 初始 ${b.toFixed(2)} m²，应 ≥ 40`)
})

test('180 件连续放入：不出现假满，最终尺寸仍在上限之内', () => {
  let frame = stagingFrameFor(GP20)
  const list: LabStaged[] = []
  for (let i = 0; i < 180; i += 1) {
    const cargo = { length_mm: 1200, width_mm: 1000, height_mm: 900 }
    const r = resolveStagingPlacement({
      cargo, staged: list, frame,
      want: { sx: 0, sy: 0, sz: 0 },
    })
    assert.equal(r.spot.status, 'FEASIBLE_POSITION_FOUND', `第 ${i + 1} 件放不下`)
    frame = r.frame
    list.push(staged(`P${i}`, r.spot.sx, r.spot.sy, r.spot.sz, 1200, 1000, 900))
  }
  assert.equal(list.length, 180)
  assert.ok(frame.depthMm <= STAGING_HARD_MAX_DEPTH_MM)
  assert.ok(frame.spanMm <= STAGING_HARD_MAX_SPAN_MM)
})

test('单件比整块台面还长时，扩容必须撑到放得下（面积够也不行）', () => {
  const base = stagingFrameFor(GP20)
  const big = { length_mm: 8000, width_mm: 2000 }
  const grown = growFrameFor(base, [], big)
  assert.ok(grown.depthMm >= 8000)
  assert.ok(grown.spanMm >= 2000)
})

test('stagedFitsAt 与 findStagingSpot 口径一致（同一位置两边都说不成立）', () => {
  const a = staged('A', 0, 0, 0, 1000, 1000, 800)
  const at = { sx: 0, sy: 0, sz: 0 }
  assert.equal(
    stagedFitsAt({
      cargo: { id: 'B', length_mm: 1000, width_mm: 1000, height_mm: 600 },
      staged: [a], frame: TINY, at,
    }),
    false,
  )
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 600 },
    staged: [a], frame: TINY, want: { sx: 0, sy: 0 },
  })
  assert.notEqual(spot.sz, 0, '两边都不能认为 z=0 可放')
})

// ---------------------------------------------------------- 逐层推进与叠层上限

test('旁边第一层还有空位时，不会把货叠到高塔顶上', () => {
  // 造一座两层的塔，旁边留一块空地。早先的实现会在同一个 XY 上依次试
  // 800/1600/…，第一个能放的就返回，于是货被叠到塔顶而不是放到空地。
  const frame: StagingFrame = { originX: 10000, originY: 0, depthMm: 6000, spanMm: 4000 }
  const tower = [
    staged('T1', 0, 0, 0, 1000, 1000, 800),
    staged('T2', 0, 0, 800, 1000, 1000, 800),
    staged('T3', 0, 0, 1600, 1000, 1000, 800),
  ]
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 800 },
    staged: tower, frame,
    want: { sx: 0, sy: 0 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sz, 0, '旁边有地面空地时不得叠到塔上')
})

test('自动找位最多到第 3 层，再往上就扩容而不是继续摞', () => {
  // 80 件 1.2 m² 的货：3 层 × 32 m² ≈ 96 m² 装得下，第 4 层就不该再叠。
  // 改造前实测能叠到 8.8 m 且一次都不扩容——台面"永远够用"是假象。
  let frame = stagingFrameFor(GP20)
  const stagedItems: LabStaged[] = []
  let growCount = 0
  for (let i = 0; i < 80; i += 1) {
    const r = resolveStagingPlacement({
      cargo: { length_mm: 1200, width_mm: 1000, height_mm: 800 },
      staged: stagedItems, frame,
      want: { sx: frame.depthMm * 0.25, sy: frame.spanMm * 0.3 },
    })
    assert.equal(r.spot.status, 'FEASIBLE_POSITION_FOUND', `第 ${i + 1} 件放不下`)
    frame = r.frame
    if (r.grew) growCount += 1
    stagedItems.push(staged(`P${i}`, r.spot.sx, r.spot.sy, r.spot.sz ?? 0, 1200, 1000, 800))
  }
  assert.ok(growCount > 0, '80 件 1.2 m² 的货必须触发扩容')
  const maxZ = Math.max(...stagedItems.map((s) => s.sz ?? 0))
  assert.ok(maxZ <= 1600, `最高层不该超过第 3 层（z=1600），实测 ${maxZ}`)
  assert.ok(stagingAreaM2(frame) > 32, '扩容后面积必须变大')
})

test('用户手动抬到第 4 层时，自动上限不得把他按回第 3 层', () => {
  // 自动找位最多到第 3 层；但用户明确抬到 z=2400（第 4 层）时，只要下方
  // 有满支撑就必须照办——上限是系统的默认，不是用户的限制。
  const frame: StagingFrame = { originX: 10000, originY: 0, depthMm: 6000, spanMm: 4000 }
  const tower = [
    staged('T1', 0, 0, 0, 1000, 1000, 800),
    staged('T2', 0, 0, 800, 1000, 1000, 800),
    staged('T3', 0, 0, 1600, 1000, 1000, 800),
  ]
  const spot = findStagingSpot({
    cargo: { length_mm: 1000, width_mm: 1000, height_mm: 800 },
    staged: tower, frame,
    want: { sx: 0, sy: 0, sz: 2400 },
  })
  assert.equal(spot.status, 'FEASIBLE_POSITION_FOUND')
  assert.equal(spot.sz, 2400)
})
