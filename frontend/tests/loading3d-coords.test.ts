/** P4: coordinate mapping between cargo coords and three.js world space. */

import assert from 'node:assert/strict'
import test from 'node:test'

import { toCargoPoint, withinInterior, worldCenter, worldSize } from '../src/components/loading3d/coords.ts'

test('worldCenter maps cargo min-corner + z-up to three Y-up center', () => {
  const c = { x: 100, y: 200, z: 300, length_mm: 1000, width_mm: 800, height_mm: 600 }
  const w = worldCenter(c)
  assert.equal(w.x, 600)   // x + L/2
  assert.equal(w.y, 600)   // z + H/2 (up)
  assert.equal(w.z, 600)   // y + W/2
})

test('worldSize keeps dimensions aligned to the right axes', () => {
  const s = worldSize({ x: 0, y: 0, z: 0, length_mm: 1200, width_mm: 900, height_mm: 700 })
  assert.deepEqual(s, { w: 1200, h: 700, d: 900 })
})

test('toCargoPoint inverts the world mapping for hover probing', () => {
  const cargo = { x: 123, y: 456, z: 789 }
  const world = { x: cargo.x, y: cargo.z, z: cargo.y }
  assert.deepEqual(toCargoPoint(world), cargo)
})

test('withinInterior respects container boundaries', () => {
  const interior = { length_mm: 5850, width_mm: 2350, height_mm: 2350 }
  assert.equal(withinInterior({ x: 100, y: 100, z: 100 }, interior), true)
  assert.equal(withinInterior({ x: 5900, y: 100, z: 100 }, interior), false)
  assert.equal(withinInterior({ x: 100, y: 100, z: 2400 }, interior), false)
})
