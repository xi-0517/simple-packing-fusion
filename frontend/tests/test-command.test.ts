/**
 * Tests for the Node test-runner version decision.
 *
 * These matter because the failure they prevent is environment-dependent and
 * easy to misread: on Node 22.16 `npm test` used to abort with
 * ERR_UNKNOWN_FILE_EXTENSION, which looks like a code regression rather than a
 * missing interpreter flag.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  MIN_NODE_WITH_FLAG,
  MIN_NODE_WITHOUT_FLAG,
  parseNodeVersion,
  testPlanFor,
} from '../scripts/test-command.mjs'

test('node version strings parse with and without a leading v', () => {
  assert.deepEqual(parseNodeVersion('v24.21.0'), { major: 24, minor: 21, patch: 0 })
  assert.deepEqual(parseNodeVersion('22.16.0'), { major: 22, minor: 16, patch: 0 })
  assert.deepEqual(parseNodeVersion('20.19.1'), { major: 20, minor: 19, patch: 1 })
})

test('a two-part version is accepted with patch zero', () => {
  // The threshold constants are written as "22.6", so they must be usable too.
  assert.deepEqual(parseNodeVersion('22.6'), { major: 22, minor: 6, patch: 0 })
  assert.deepEqual(parseNodeVersion('v23.6'), { major: 23, minor: 6, patch: 0 })
})

test('an unparseable version is reported, not guessed', () => {
  assert.equal(parseNodeVersion(''), null)
  assert.equal(parseNodeVersion('not-a-version'), null)
  const plan = testPlanFor('weird')
  assert.equal(plan.args, null)
  assert.match(plan.error ?? '', /无法解析/)
})

test('Node 24 runs the tests without a flag', () => {
  const plan = testPlanFor('24.21.0')
  assert.equal(plan.error, null)
  assert.deepEqual(plan.args, ['--test', 'tests/**/*.test.ts'])
})

test('Node 23.6 and newer need no flag', () => {
  for (const version of ['23.6.0', '23.7.1', '25.0.0']) {
    const plan = testPlanFor(version)
    assert.equal(plan.error, null, version)
    assert.deepEqual(plan.args, ['--test', 'tests/**/*.test.ts'], version)
  }
})

test('Node 23.5 and older within 22/23 use --experimental-strip-types', () => {
  for (const version of ['22.6.0', '22.16.0', '22.20.0', '23.0.0', '23.5.9']) {
    const plan = testPlanFor(version)
    assert.equal(plan.error, null, version)
    assert.deepEqual(
      plan.args,
      ['--experimental-strip-types', '--test', 'tests/**/*.test.ts'],
      version,
    )
  }
})

test('Node 22.5 and older is refused with an actionable message', () => {
  for (const version of ['22.5.0', '22.0.0', '20.19.1', '18.20.0']) {
    const plan = testPlanFor(version)
    assert.equal(plan.args, null, version)
    assert.match(plan.error ?? '', /Node >= 22\.6/, version)
    // The message must not read like a code bug.
    assert.match(plan.error ?? '', /不是代码回归/, version)
  }
})

test('the boundary between flag and no-flag is exactly 23.6', () => {
  assert.deepEqual(testPlanFor('23.5.99').args?.[0], '--experimental-strip-types')
  assert.deepEqual(testPlanFor('23.6.0').args?.[0], '--test')
})

test('the declared minimums are consistent with each other', () => {
  assert.ok(MIN_NODE_WITH_FLAG[0] < MIN_NODE_WITHOUT_FLAG[0]
    || (MIN_NODE_WITH_FLAG[0] === MIN_NODE_WITHOUT_FLAG[0] && MIN_NODE_WITH_FLAG[1] < MIN_NODE_WITHOUT_FLAG[1]))
  // The flag threshold itself must be runnable.
  assert.equal(testPlanFor(`${MIN_NODE_WITH_FLAG.join('.')}`).error, null)
  assert.equal(testPlanFor(`${MIN_NODE_WITHOUT_FLAG.join('.')}`).error, null)
})

test('a custom test glob is passed through unchanged', () => {
  assert.deepEqual(testPlanFor('24.0.0', 'tests/only.test.ts').args, ['--test', 'tests/only.test.ts'])
  assert.deepEqual(
    testPlanFor('22.6.0', 'tests/only.test.ts').args,
    ['--experimental-strip-types', '--test', 'tests/only.test.ts'],
  )
})
