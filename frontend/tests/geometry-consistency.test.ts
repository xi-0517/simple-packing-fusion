/**
 * 货物三维几何一致性（专项案例 A–G）。
 *
 * 这些用例只读纯几何层，不碰 WebGL、不碰网络。它们要钉死的是**同一件货在
 * 业务坐标、three.js 世界坐标、碰撞判定这三处必须是同一个长方体**：
 *
 *   业务坐标：X 箱头→门，Y 左→右，Z 柜底→顶，原点在包围盒**底部基准角**。
 *   世界坐标：worldX = cargo.x，worldY = cargo.z，worldZ = cargo.y，1:1 毫米。
 *   占位尺寸：length_mm/width_mm 已是当前朝向（含 90° 旋转）之后的尺寸。
 *
 * 一旦某处又开始"顺手交换长宽"或"漏掉半尺寸偏移"，案例 A/B/C 会立刻红。
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import {
  MM_PER_WORLD_UNIT, auditGeometry, businessBounds, declaredSize, nearestNeighbor, occupancy,
  relationBetween, worldBounds, worldCenter, worldOverlap, worldSize,
} from '../src/components/loading3d/coords.ts'
import { checkPose } from '../src/components/loading3d/poseCheck.ts'
import type { CargoBox } from '../src/components/loading3d/poseCheck.ts'

const BOX = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

function cargo(over: Partial<CargoBox> & { cargo_id: string }): CargoBox {
  return { x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 800, ...over }
}

// ------------------------------------------------------------------ 案例 A
test('A：A 高 800、B 底 805 → 5mm 间隙，视觉与碰撞都不重叠', () => {
  const a = cargo({ cargo_id: 'A', x: 0, y: 0, z: 0, height_mm: 800 })
  const b = cargo({ cargo_id: 'B', x: 0, y: 0, z: 805, height_mm: 600 })

  const ba = worldBounds(a)
  const bb = worldBounds(b)
  assert.equal(ba.y1, 800, 'A 的顶面世界 Y 必须是 800')
  assert.equal(bb.y0, 805, 'B 的底面世界 Y 必须是 805')
  assert.equal(bb.y0 - ba.y1, 5)

  const ov = worldOverlap(ba, bb)
  assert.equal(ov.hit, false, '5mm 间隙不该被判成重叠')
  assert.equal(ov.dy, 0)

  // 碰撞判定与包围盒必须给同一个结论：不重叠。
  const v = checkPose(b, [a], BOX)
  assert.deepEqual(v.overlaps, [])
  // 但 5mm 的空气也意味着"没有支撑"——不重叠 ≠ 放得住。这一条正是专项要
  // 防的误判：把"视觉上不压"当成"可以放"。
  assert.equal(v.unsupported, true)
  assert.equal(v.supportRatio, 0)
})

// ------------------------------------------------------------------ 案例 B
test('B：A 高 800、B 底 800 → 刚好接触，不算重叠', () => {
  const a = cargo({ cargo_id: 'A', z: 0, height_mm: 800 })
  const b = cargo({ cargo_id: 'B', z: 800, height_mm: 600 })
  const ov = worldOverlap(worldBounds(a), worldBounds(b))
  assert.equal(ov.dy, 0)
  assert.equal(ov.hit, false)
  assert.deepEqual(checkPose(b, [a], BOX).overlaps, [])
  // 支撑比例应为 1：底面完全压在 A 的顶面上。
  assert.equal(checkPose(b, [a], BOX).supportRatio, 1)
})

// ------------------------------------------------------------------ 案例 C
test('C：B 底 795 → 与 A 重叠 5mm，必须被识别', () => {
  const a = cargo({ cargo_id: 'A', z: 0, height_mm: 800 })
  const b = cargo({ cargo_id: 'B', z: 795, height_mm: 600 })
  const ov = worldOverlap(worldBounds(a), worldBounds(b))
  assert.equal(ov.dy, 5, '重叠量就是 5mm，不是"看起来压住了"')
  assert.equal(ov.hit, true)
  assert.deepEqual(checkPose(b, [a], BOX).overlaps, ['A'])
  assert.equal(checkPose(b, [a], BOX).ok, false)
})

// ------------------------------------------------------------------ 案例 D
test('D：不同尺寸的货物，绘制尺寸与业务尺寸逐项一致', () => {
  const cases = [
    { L: 1200, W: 800, H: 900 },
    { L: 600, W: 400, H: 1500 },
    { L: 2000, W: 1000, H: 300 },
  ]
  for (const c of cases) {
    const box = cargo({ cargo_id: 'X', x: 100, y: 200, z: 300, length_mm: c.L, width_mm: c.W, height_mm: c.H })
    const size = worldSize(box)
    assert.deepEqual(size, { w: c.L, h: c.H, d: c.W }, `世界尺寸映射错了：${JSON.stringify(c)}`)
    const b = worldBounds(box)
    assert.equal(b.x1 - b.x0, c.L)
    assert.equal(b.y1 - b.y0, c.H)
    assert.equal(b.z1 - b.z0, c.W)
    // 中心点必须落在包围盒正中：任何"多半格/少半格"的偏移都会在这里露出来。
    const cen = worldCenter(box)
    assert.equal(cen.x, (b.x0 + b.x1) / 2)
    assert.equal(cen.y, (b.y0 + b.y1) / 2)
    assert.equal(cen.z, (b.z0 + b.z1) / 2)
  }
})

// ------------------------------------------------------------------ 案例 E
test('E：二维业务坐标 ↔ 三维世界坐标来回转换不丢信息', () => {
  const box = cargo({ cargo_id: 'E', x: 2345, y: 678, z: 145, length_mm: 1200, width_mm: 800, height_mm: 900 })
  const b = businessBounds(box)
  const w = worldBounds(box)
  // 世界与业务的唯一差别是 Y/Z 互换，不含任何缩放或半尺寸偏移。
  assert.deepEqual(w, { x0: b.x0, y0: b.z0, z0: b.y0, x1: b.x1, y1: b.z1, z1: b.y1 })
  // 反过来构造业务包围盒，必须与原始完全一致（同一个 ID、同一套尺寸与坐标）。
  const back = { x0: w.x0, y0: w.z0, z0: w.y0, x1: w.x1, y1: w.z1, z1: w.y1 }
  assert.deepEqual(back, b)
  assert.equal(MM_PER_WORLD_UNIT, 1, '毫米与世界单位必须 1:1')
})

// ------------------------------------------------------------------ 案例 F
test('F：旋转 90° 后占位、中心、边界三者一致', () => {
  // 申报 1200（长）× 800（宽），转过 90° 后占位 800×1200。
  const rotated = cargo({
    cargo_id: 'F', x: 100, y: 50, z: 0,
    length_mm: 800, width_mm: 1200, height_mm: 900, rotated: true,
  })
  assert.deepEqual(occupancy(rotated), { fpX: 800, fpY: 1200 })
  // 申报尺寸要能还原回来（给界面显示"1200×800×900"）。
  assert.deepEqual(declaredSize(rotated), { length_mm: 1200, width_mm: 800 })

  const size = worldSize(rotated)
  assert.deepEqual(size, { w: 800, h: 900, d: 1200 })

  const cen = worldCenter(rotated)
  assert.equal(cen.x, 100 + 800 / 2)
  assert.equal(cen.z, 50 + 1200 / 2)

  const b = worldBounds(rotated)
  assert.deepEqual([b.x0, b.x1, b.z0, b.z1], [100, 900, 50, 1250])

  // 旋转后的边界判定必须用占位尺寸：800 长放在 x=5050 刚好贴到 5850。
  assert.equal(checkPose({ ...rotated, x: 5050 }, [], BOX).outOfBounds.includes('x'), false)
  assert.deepEqual(checkPose({ ...rotated, x: 5051 }, [], BOX).outOfBounds, ['x'])
})

// ------------------------------------------------------------------ 案例 G
test('G：不同尺寸连续堆叠，世界包围盒首尾相接、无偏移无重叠', () => {
  const layers = [
    { id: 'G1', h: 700 },
    { id: 'G2', h: 450 },
    { id: 'G3', h: 1200 },
  ]
  let z = 0
  const boxes: CargoBox[] = layers.map((l) => {
    const b = cargo({ cargo_id: l.id, x: 500, y: 400, z, length_mm: 1200, width_mm: 1000, height_mm: l.h })
    z += l.h
    return b
  })
  for (let i = 0; i < boxes.length; i += 1) {
    const b = worldBounds(boxes[i])
    assert.equal(b.y0, layers.slice(0, i).reduce((s, l) => s + l.h, 0), `${boxes[i].cargo_id} 底面高度错位`)
    assert.equal(b.y1 - b.y0, layers[i].h)
    if (i > 0) {
      const prev = worldBounds(boxes[i - 1])
      assert.equal(b.y0, prev.y1, `${boxes[i].cargo_id} 与上一层之间有缝隙或压入`)
      assert.equal(worldOverlap(prev, b).hit, false)
    }
  }
  assert.equal(z, 700 + 450 + 1200)
})

// ------------------------------------------------------- 视觉与碰撞同源
test('视觉包围盒与碰撞判定用的是同一套尺寸（不存在"看着不重叠、算着重叠"）', () => {
  const a = cargo({ cargo_id: 'A', z: 0, height_mm: 800 })
  // 边界情形：795 / 800 / 805 三个高度，视觉重叠量与判定结论必须同步。
  for (const [bz, expectHit] of [[795, true], [800, false], [805, false]] as const) {
    const b = cargo({ cargo_id: 'B', z: bz, height_mm: 600 })
    const visual = worldOverlap(worldBounds(a), worldBounds(b)).hit
    const judged = checkPose(b, [a], BOX).overlaps.length > 0
    assert.equal(visual, expectHit, `视觉在 z=${bz} 判错了`)
    assert.equal(judged, expectHit, `判定在 z=${bz} 判错了`)
    assert.equal(visual, judged, `视觉与判定在 z=${bz} 不一致`)
  }
})

// ------------------------------------------------- 接触 / 间隙 / 重叠可区分
test('关系三分：间隙 5mm / 刚好接触 / 压入 5mm 互不混淆', () => {
  const a = cargo({ cargo_id: 'A', z: 0, height_mm: 800 })

  const gap = relationBetween(a, cargo({ cargo_id: 'B', z: 805, height_mm: 600 }))
  assert.equal(gap.relation, 'gap')
  assert.equal(gap.gapMm, 5)
  assert.equal(gap.overlap.dz, 0)

  const touch = relationBetween(a, cargo({ cargo_id: 'B', z: 800, height_mm: 600 }))
  assert.equal(touch.relation, 'touch')
  assert.equal(touch.gapMm, 0)

  const over = relationBetween(a, cargo({ cargo_id: 'B', z: 795, height_mm: 600 }))
  assert.equal(over.relation, 'overlap')
  assert.equal(over.overlap.dz, 5, '压入量必须报 5mm')
})

test('侧面贴齐算接触，不算重叠（同层并排是正常装法）', () => {
  const a = cargo({ cargo_id: 'A', x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 800 })
  const b = cargo({ cargo_id: 'B', x: 1000, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 800 })
  const r = relationBetween(a, b)
  assert.equal(r.relation, 'touch')
  assert.equal(r.overlap.dx, 0)
})

test('最近邻居：优先报重叠，其次接触，最后才是留缝', () => {
  const self = cargo({ cargo_id: 'S', x: 0, y: 0, z: 0, height_mm: 800 })
  const far = cargo({ cargo_id: 'FAR', x: 5000, y: 0, z: 0 })
  const touching = cargo({ cargo_id: 'T', x: 1000, y: 0, z: 0 })
  const pressing = cargo({ cargo_id: 'P', x: 0, y: 0, z: 790, height_mm: 600 })

  // 只有一件很远 + 一件贴齐 → 报贴齐（间隙 0 < 4000）
  assert.equal(nearestNeighbor(self, [far, touching]).cargoId, 'T')
  // 加入一件压住的 → 必须报压住的那件，哪怕它只压了 10mm
  const n = nearestNeighbor(self, [far, touching, pressing])
  assert.equal(n.cargoId, 'P')
  assert.equal(n.relation, 'overlap')
  assert.equal(Math.min(n.overlap.dx, n.overlap.dy, n.overlap.dz) > 0, true)
})

test('没有邻居时不产生假的间隙数字', () => {
  const n = nearestNeighbor(cargo({ cargo_id: 'S' }), [])
  assert.equal(n.relation, 'none')
  assert.equal(n.gapMm, 0)
  assert.equal(n.cargoId, null)
})

// -------------------------------------------------- 视觉 / 业务逐项自检（§六）
test('自检通过：Mesh 尺寸/中心/包围盒与业务完全一致', () => {
  const p = cargo({ cargo_id: 'A', x: 120, y: 240, z: 0, length_mm: 1000, width_mm: 800, height_mm: 800 })
  const cen = worldCenter(p)
  const wb = worldBounds(p)
  const audit = auditGeometry({
    placement: p,
    meshLocal: { w: 1000, h: 800, d: 800 },
    meshWorldPos: cen,
    bboxWorld: {
      min: { x: wb.x0, y: wb.y0, z: wb.z0 },
      max: { x: wb.x1, y: wb.y1, z: wb.z1 },
    },
    meshScale: { x: 1, y: 1, z: 1 },
  })
  assert.equal(audit.ok, true, `不该报不一致：${audit.issues.join('；')}`)
  assert.deepEqual(audit.issues, [])
})

test('自检能抓到"按 rotated 二次交换长宽"这个真实缺陷', () => {
  const p = cargo({
    cargo_id: 'F', x: 0, y: 0, z: 0, length_mm: 800, width_mm: 1200, height_mm: 900, rotated: true,
  })
  const cen = worldCenter(p)
  const wb = worldBounds(p)
  // 错误实现：把占位尺寸又交换了一次（800×1200 → 1200×800）
  const audit = auditGeometry({
    placement: p,
    meshLocal: { w: 1200, h: 900, d: 800 },
    meshWorldPos: cen,
    bboxWorld: {
      min: { x: wb.x0, y: wb.y0, z: wb.z0 },
      max: { x: wb.x1, y: wb.y1, z: wb.z1 },
    },
  })
  assert.equal(audit.ok, false)
  assert.ok(audit.issues.some((s) => s.includes('Mesh 长')), audit.issues.join('；'))
  assert.ok(audit.issues.some((s) => s.includes('Mesh 宽')), audit.issues.join('；'))
})

test('自检能抓到"模型中心当原点"造成的半尺寸偏移', () => {
  const p = cargo({ cargo_id: 'D', x: 1000, y: 0, z: 0, length_mm: 1000, width_mm: 800, height_mm: 800 })
  const cen = worldCenter(p)
  const wb = worldBounds(p)
  // 错误实现：把业务底部基准角直接当中心写进 mesh.position
  const audit = auditGeometry({
    placement: p,
    meshLocal: { w: 1000, h: 800, d: 800 },
    meshWorldPos: { x: p.x, y: p.z, z: p.y },
    bboxWorld: {
      min: { x: wb.x0, y: wb.y0, z: wb.z0 },
      max: { x: wb.x1, y: wb.y1, z: wb.z1 },
    },
  })
  assert.equal(audit.ok, false)
  // 偏差正好是半尺寸：X 差 500、Y 差 400、Z 差 400
  const dX = audit.rows.find((r) => r.key === 'pos-x')!
  assert.equal(Number(dX.delta), -500)
  assert.equal(Number(audit.rows.find((r) => r.key === 'pos-y')!.delta), -400)
  assert.equal(Number(audit.rows.find((r) => r.key === 'pos-z')!.delta), -400)
  // 与 cen 无关的自检必须一致，避免"两边同时错"被当成通过
  assert.equal(cen.x, 1500)
})

test('自检能抓到装饰性缩放：scale ≠ 1 一律不通过', () => {
  const p = cargo({ cargo_id: 'S' })
  const cen = worldCenter(p)
  const wb = worldBounds(p)
  const audit = auditGeometry({
    placement: p,
    meshLocal: { w: p.length_mm, h: p.height_mm, d: p.width_mm },
    meshWorldPos: cen,
    bboxWorld: { min: { x: wb.x0, y: wb.y0, z: wb.z0 }, max: { x: wb.x1, y: wb.y1, z: wb.z1 } },
    meshScale: { x: 1.02, y: 1, z: 1 },
  })
  assert.equal(audit.ok, false)
  assert.ok(audit.issues.some((s) => s.includes('缩放 X')))
})
