import assert from 'node:assert/strict'
import test from 'node:test'
import { contextFromV351Plan, sessionForContext, type SharedLabContext } from '../src/components/workstation/workstationSession.ts'
import type { V351PlanRecord } from '../src/api/simplePacking.ts'

const containers = [{
  code: '40HC',
  internal_length_mm: 11800,
  internal_width_mm: 2350,
  internal_height_mm: 2650,
  door_height_mm: 2550,
}]

const plan = {
  id: 'plan-1',
  plan_hash: 'hash-1',
  revision: 7,
  snapshot: {
    cargo_packages: [
      { package_id: 'PKG-A', length_mm: 600, width_mm: 400, height_mm: 300 },
      { package_id: 'PKG-B', length_mm: 500, width_mm: 400, height_mm: 300 },
    ],
    per_bin: [
      { slot: 0, code: '40HC', coords: [{ cargo_id: 'PKG-A', x: 10, y: 20, z: 0, length_mm: 600, width_mm: 400, height_mm: 300, rotated: true }] },
      { slot: 1, code: '40HC', coords: [{ cargo_id: 'PKG-B', x: 0, y: 0, z: 0, length_mm: 500, width_mm: 400, height_mm: 300, rotated: false }] },
    ],
  },
} as unknown as V351PlanRecord

test('B/B+/M 接管 V351 Plan 时保留箱号、坐标、旋转与货物身份', () => {
  const ctx = contextFromV351Plan({
    plan, slot: 0, mode: 'B+', containers, fallbackPackages: [],
  })
  assert.equal(ctx.planId, 'plan-1')
  assert.equal(ctx.slot, 0)
  assert.equal(ctx.code, '40HC')
  assert.equal(ctx.coords.length, 1)
  assert.equal(ctx.coords[0].cargo_id, 'PKG-A')
  assert.equal(ctx.coords[0].rotated, true)
  assert.equal(ctx.packages.length, 2)
  assert.equal(ctx.cargoSourceNote, null)
})

test('同一方案同一柜位复用同一 LabSession，换柜位或方案才重建', () => {
  const ctx0 = contextFromV351Plan({ plan, slot: 0, mode: 'M', containers, fallbackPackages: [] })
  const ctx1 = contextFromV351Plan({ plan, slot: 1, mode: 'M', containers, fallbackPackages: [] })
  const first = sessionForContext(ctx0, null)
  const same = sessionForContext(ctx0, first)
  const otherSlot = sessionForContext(ctx1, first)
  assert.equal(same, first)
  assert.notEqual(otherSlot, first)
  assert.equal(otherSlot.session.slot, 1)
})

test('缺少 cargo_packages 时回落解析结果并显式提示同源限制', () => {
  const bare = { ...plan, snapshot: { per_bin: plan.snapshot.per_bin } } as unknown as V351PlanRecord
  const ctx = contextFromV351Plan({
    plan: bare, slot: 1, mode: 'M', containers,
    fallbackPackages: [{ package_id: 'PKG-B' }],
  })
  assert.equal(ctx.packages.length, 1)
  assert.match(String(ctx.cargoSourceNote), /暂用页面当前解析结果/)
})

test('不同模式切换但上下文 key 相同，不重建工作区会话', () => {
  const ctxM = contextFromV351Plan({ plan, slot: 1, mode: 'M', containers, fallbackPackages: [] })
  const ctxB = { ...ctxM, sourceMode: 'B' as SharedLabContext['sourceMode'] }
  const first = sessionForContext(ctxM, null)
  assert.equal(sessionForContext(ctxB, first), first)
})
