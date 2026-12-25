import assert from 'node:assert/strict'
import test from 'node:test'

import {
  buildSpatialInfo, isVerifiedGross, nearestBoundary,
} from '../src/components/loading3d/lab/labSpatialInfo.ts'

const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }

test('isVerifiedGross only accepts written gross classes', () => {
  assert.equal(isVerifiedGross('gross'), true)
  assert.equal(isVerifiedGross('line_total_gross'), true)
  for (const s of ['net', 'line_total_net', 'package_total_unlabelled', 'estimated', 'missing', null]) {
    assert.equal(isVerifiedGross(s as string | null), false, String(s))
  }
})

test('nearestBoundary computes all four distances and keeps negative out-of-bounds values', () => {
  const b = nearestBoundary({ x: 50, y: 1000, length_mm: 1200, width_mm: 800 }, interior)
  assert.equal(b.head_mm, 50)
  assert.equal(b.door_mm, 4600)
  assert.equal(b.left_mm, 1000)
  assert.equal(b.right_mm, 550)
  assert.equal(b.nearest_side, '箱头')
  assert.equal(b.nearest_mm, 50)
  const oob = nearestBoundary({ x: -30, y: 2400, length_mm: 600, width_mm: 400 }, interior)
  assert.equal(oob.head_mm, -30)
  assert.equal(oob.right_mm, -450)
  assert.equal(oob.nearest_mm, -450)
})

test('placed cargo exposes true geometry and support from landing only', () => {
  const info = buildSpatialInfo({
    zone: 'PLACED',
    cargo: { package_id: 'C1', cargo_name: '木箱', length_mm: 1200, width_mm: 800, height_mm: 600, gross_weight_kg: 300, weight_semantics: 'gross' },
    placement: {
      id: 'C1', x: 100, y: 200, z: 0, length_mm: 1200, width_mm: 800, height_mm: 600,
      mass_kg: 300, weight_semantics: 'gross',
      landing: { contactIds: [], onFloor: true, supportRatio: 1, status: 'CANDIDATE', note: '落在柜底' },
    },
    interior,
  })
  assert.deepEqual(info.xyz, { x: 100, y: 200, z: 0 })
  assert.equal(info.top_mm, 600)
  assert.equal(info.ceiling_gap_mm, 1750)
  assert.equal(info.to_floor_mm, 0)
  assert.equal(info.boundary?.nearest_side, '箱头')
  assert.equal(info.support.status, 'CANDIDATE')
  assert.equal(info.weight.verified_gross, true)
  assert.match(info.weight.label, /已核实 G\.W\./)
  assert.equal(info.fields.dims_occupied.value, '1200 × 800 × 600 mm')
})

test('NW / unlabelled weight is never presented as verified gross', () => {
  const info = buildSpatialInfo({
    zone: 'PLACED',
    cargo: { package_id: 'C2', length_mm: 500, width_mm: 400, height_mm: 300, gross_weight_kg: 100, weight_semantics: 'net' },
    placement: { id: 'C2', x: 0, y: 0, z: 0, length_mm: 500, width_mm: 400, height_mm: 300, mass_kg: 100, weight_semantics: 'net' },
    interior,
  })
  assert.equal(info.weight.verified_gross, false)
  assert.match(info.weight.label, /规划质量/)
  assert.match(info.weight.label, /未核实毛重/)
  assert.doesNotMatch(info.weight.label, /已核实 G\.W\./)
  // no landing -> support is UNKNOWN, never "stable"
  assert.equal(info.support.status, 'UNKNOWN')
  assert.equal(info.support.supportRatio, null)
})

test('staged cargo exposes local coordinates only and no container clearances', () => {
  const info = buildSpatialInfo({
    zone: 'STAGED',
    cargo: { package_id: 'S1', cargo_name: '暂存箱', length_mm: 900, width_mm: 900, height_mm: 1200 },
    staged: { id: 'S1', sx: 80, sy: 80, sz: 0, length_mm: 900, width_mm: 900, height_mm: 1200 },
    interior,
  })
  assert.deepEqual(info.staged_local, { sx: 80, sy: 80, sz: 0 })
  assert.equal(info.xyz, null)
  assert.equal(info.boundary, null)
  assert.equal(info.ceiling_gap_mm, null)
  assert.equal(info.fields.ceiling_gap_mm.known, false)
  assert.equal(info.fields.ceiling_gap_mm.value, '—')
  assert.equal(info.fields.head_mm.value, '—')
})

test('pool cargo has only spec and no in-container coordinates', () => {
  const info = buildSpatialInfo({
    zone: 'POOL',
    cargo: { package_id: 'P1', cargo_name: '待装', length_mm: 800, width_mm: 600, height_mm: 500, weight_semantics: 'missing' },
    interior,
  })
  assert.equal(info.xyz, null)
  assert.equal(info.boundary, null)
  assert.equal(info.fields.xyz.value, '—')
  assert.equal(info.fields.weight.value, '重量待确认（—）')
  assert.equal(info.dims_mm?.length_mm, 800)
})

test('interaction state never pretends preview is committed', () => {
  const base = {
    zone: 'PLACED' as const,
    cargo: { package_id: 'C3', length_mm: 500, width_mm: 400, height_mm: 300 },
    placement: { id: 'C3', x: 0, y: 0, z: 0, length_mm: 500, width_mm: 400, height_mm: 300 },
    interior,
  }
  assert.match(buildSpatialInfo({ ...base, interaction: { dragPhase: 'dragging', heldMode: 'move' } }).interaction, /预览（未提交）/)
  assert.match(buildSpatialInfo({ ...base, interaction: { zPending: true } }).interaction, /待确认（预览未提交）/)
  assert.match(buildSpatialInfo({ ...base, interaction: { liftPlanStatus: 'BUDGET_EXHAUSTED' } }).interaction, /预算耗尽/)
  assert.match(buildSpatialInfo({ ...base }).interaction, /空闲（已选中）/)
})
