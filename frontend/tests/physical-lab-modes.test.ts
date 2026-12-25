import assert from 'node:assert/strict'
import test from 'node:test'
import { PACKING_MODE_CARDS, needsModeSwitchConfirmation } from '../src/components/PackingModes.ts'

test('工作站四种模式名称与定位唯一且覆盖 A/B/B+/M', () => {
  assert.deepEqual(PACKING_MODE_CARDS.map((m) => m.code), ['A', 'B', 'B+', 'M'])
  assert.equal(new Set(PACKING_MODE_CARDS.map((m) => m.key)).size, 4)
  for (const mode of PACKING_MODE_CARDS) {
    assert.ok(mode.title.length > 0)
    assert.ok(mode.desc.length > 0)
  }
})

test('只有带未提交人工草稿离开 M 模式才要求确认', () => {
  assert.equal(needsModeSwitchConfirmation('manual', 'basic', true), true)
  assert.equal(needsModeSwitchConfirmation('manual', 'pro', true), true)
  assert.equal(needsModeSwitchConfirmation('manual', 'basic', false), false)
  assert.equal(needsModeSwitchConfirmation('basic', 'manual', true), false)
  assert.equal(needsModeSwitchConfirmation('full', 'pro', true), false)
})
