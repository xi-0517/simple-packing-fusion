/**
 * Gate V4.1-D — lab draft snapshot round-trip + conflict messaging.
 * Draft is a working copy, never a formal Plan; restore must be version-gated.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  toDraftSnapshot, fromDraftSnapshot, draftConflictMessage,
} from '../src/components/loading3d/lab/labDraft.ts'

const session: any = {
  id: 'lab-1', slot: 0, code: '40GP',
  interior: { length_mm: 11800, width_mm: 2350, height_mm: 2650 },
  baseline: [{ id: 'A', x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 800, height_mm: 900, rotated: false }],
  placements: [{ id: 'A', x: 100, y: 0, z: 0, length_mm: 1000, width_mm: 800, height_mm: 900, rotated: false }],
  staged: [{ id: 'B', x: 12000, y: 0, z: 0, length_mm: 900, width_mm: 800, height_mm: 800 }],
  pool: [{ id: 'C', length_mm: 800, width_mm: 600, height_mm: 700 }],
  states: { A: 'LAB_PLACED', B: 'STAGED_OUTSIDE', C: 'AVAILABLE' },
  log: [{ at: 1, text: 'init' }],
  history: [{ label: 'old' }],
  future: [{ label: 'redo' }],
}

test('snapshot excludes undo/redo history and round-trips state', () => {
  const snap = toDraftSnapshot(session)
  assert.equal(snap.version, 1)
  assert.equal((snap as any).history, undefined)
  assert.equal(snap.placements[0].x, 100)
  assert.equal(snap.staged[0].id, 'B')
  const restored = fromDraftSnapshot(snap as unknown as Record<string, unknown>)!
  assert.ok(restored)
  assert.equal(restored.placements[0].x, 100)
  assert.equal(restored.staged[0].id, 'B')
  assert.equal(restored.pool[0].id, 'C')
  assert.deepEqual(restored.history, [])
  assert.deepEqual(restored.future, [])
})

test('source session is not mutated by snapshot', () => {
  const snap = toDraftSnapshot(session)
  snap.placements[0].x = 999
  assert.equal(session.placements[0].x, 100)
})

test('incompatible snapshot is rejected without throwing', () => {
  assert.equal(fromDraftSnapshot({}), null)
  assert.equal(fromDraftSnapshot({ version: 2, placements: [], pool: [] }), null)
  assert.equal(fromDraftSnapshot({ version: 1 }), null)
})

test('conflict message distinguishes CONFLICT / UNKNOWN / CLEAN', () => {
  assert.match(draftConflictMessage({ status: 'CONFLICT', reasons: ['hash changed'] }), /禁止静默覆盖/)
  assert.match(draftConflictMessage({ status: 'UNKNOWN' }), /禁止恢复/)
  assert.equal(draftConflictMessage({ status: 'CLEAN' }), '')
  assert.match(draftConflictMessage(null), /未知/)
})
