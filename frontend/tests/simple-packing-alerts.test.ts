/** V4 Phase A2 — parse alert presentation model. */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { collectParseAlerts, isBlocked, needsReview } from '../src/pages/simplePackingAlerts.ts'
import type { SimpleParseResult } from '../src/api/simplePacking.ts'

function parsed(over: Partial<SimpleParseResult> = {}): SimpleParseResult {
  return {
    module: 'simple', rule_version: 'v4', file_name: 'x.xlsx',
    parse_status: 'OK', packages: [],
    summary: {
      total_packages: 0, total_weight_kg: 0, unknown_weight_packages: 0,
      unverified_weight_semantics_packages: 0, missing_dimension_packages: 0,
    },
    blocking_reasons: [], warnings: [],
    ...over,
  }
}

test('no findings yields no alerts', () => {
  assert.deepEqual(collectParseAlerts(null), [])
  assert.deepEqual(collectParseAlerts(parsed()), [])
  assert.equal(isBlocked([]), false)
  assert.equal(needsReview([]), false)
})

test('warnings are surfaced with code and message', () => {
  const out = collectParseAlerts(parsed({
    warnings: [{ code: 'MISSING_DIMENSION', message: 'A1 缺少宽' }],
  }))
  assert.equal(out.length, 1)
  assert.equal(out[0].severity, 'WARNING')
  assert.equal(out[0].code, 'MISSING_DIMENSION')
  assert.match(out[0].message, /A1/)
})

test('blocking reasons are surfaced and never acknowledgeable', () => {
  const alerts = collectParseAlerts(parsed({
    blocking_reasons: [{ code: 'NO_VALID_ROWS', message: '没有识别到货物行' }],
  }))
  assert.equal(alerts[0].severity, 'BLOCKING')
  assert.equal(isBlocked(alerts), true)
})

test('quality gate conditional is WARNING (existing policy: CONDITIONAL is allowed)', () => {
  const alerts = collectParseAlerts(parsed({
    quality_gate: {
      verdict: 'CONDITIONAL', package_count: 2,
      blocking: [], blocking_count: 0,
      conditional: [{ package_id: 'A1', codes: ['MISSING_WEIGHT'], message: '缺重量' }],
      conditional_count: 1, implied_count_packages: 0, summary: '条件通过',
    },
  }))
  assert.equal(alerts.length, 1)
  assert.equal(alerts[0].severity, 'WARNING', 'CONDITIONAL 不得升级为强制确认，否则改变既有业务政策')
  assert.equal(alerts[0].packageId, 'A1')
  assert.deepEqual(alerts[0].codes, ['MISSING_WEIGHT'])
  assert.equal(needsReview(alerts), false)
  assert.equal(isBlocked(alerts), false)
})

test('only an explicit requires_confirmation warning escalates to NEEDS_REVIEW', () => {
  const alerts = collectParseAlerts(parsed({
    warnings: [{ code: 'AMBIGUOUS_HEADER', message: '表头不明确', requires_confirmation: true }],
  }))
  assert.equal(alerts[0].severity, 'NEEDS_REVIEW')
  assert.equal(needsReview(alerts), true)
  assert.equal(isBlocked(alerts), false)
})

test('quality gate blocked dominates and is listed first', () => {
  const alerts = collectParseAlerts(parsed({
    warnings: [{ code: 'W', message: '普通告警' }],
    quality_gate: {
      verdict: 'BLOCKED', package_count: 1,
      blocking: [{ package_id: 'B1', codes: ['NO_GEOMETRY'], message: '无尺寸' }],
      blocking_count: 1, conditional: [], conditional_count: 0,
      implied_count_packages: 0, summary: '阻断',
    },
  }))
  assert.equal(alerts[0].severity, 'BLOCKING')
  assert.equal(alerts.at(-1)!.severity, 'WARNING')
})

test('alert keys are stable across identical parses', () => {
  const p = parsed({ warnings: [{ code: 'X', message: 'y' }] })
  assert.deepEqual(
    collectParseAlerts(p).map((a) => a.key),
    collectParseAlerts(p).map((a) => a.key),
  )
})

test('duplicate warning shown by gate is not rendered twice', () => {
  const alerts = collectParseAlerts(parsed({
    warnings: [{ code: 'MISSING_WEIGHT', message: '缺重量' }],
    quality_gate: {
      verdict: 'CONDITIONAL', package_count: 1,
      blocking: [], blocking_count: 0,
      conditional: [{ package_id: 'A1', codes: ['MISSING_WEIGHT'], message: '缺重量' }],
      conditional_count: 1, implied_count_packages: 0, summary: '',
    },
  }))
  assert.equal(alerts.filter((a) => a.message === '缺重量').length, 1)
})
