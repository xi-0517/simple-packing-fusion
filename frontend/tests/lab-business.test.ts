/**
 * 实验室业务状态层：几何 / 物理 / 业务三件事不能互相冒充。
 *
 * 这些断言只覆盖"服务端结论 → 界面措辞"的映射，不覆盖浏览器交互（另有 E2E）。
 * 真正的价值在于钉住两条容易被写松的口径：
 *   · UNKNOWN / STALE 一律不得显示成"业务可行"；
 *   · 支撑阈值以服务端下发为准，前端不写死 100%。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  businessDisplay, codeLabel, labLayoutSignature, planIsStale, supportThresholdOf,
  type LabBusinessVerdict,
} from '../src/components/loading3d/lab/labBusiness.ts'

const base: LabBusinessVerdict = {
  status: 'BUSINESS_FEASIBLE',
  severity: null,
  reason: 'OK',
  message: 'ok',
  hard_error_codes: [],
  customer_error_codes: [],
  evidence_codes: [],
  warning_codes: [],
  findings: [],
  placed_count: 1,
  support: { min_support_ratio: 1, source: 'default' },
}

test('没有结论时不显示成通过', () => {
  const display = businessDisplay(null)
  assert.equal(display.status, 'BUSINESS_UNKNOWN')
  assert.notEqual(display.color, 'green')
  assert.match(display.headline, /尚未产生/)
})

test('校验中显示独立状态，不提前报结论', () => {
  const display = businessDisplay(null, { validating: true })
  assert.equal(display.status, 'VALIDATING')
  assert.equal(display.color, 'blue')
})

test('业务可行：绿灯，但有过期证据要说明', () => {
  const display = businessDisplay({ ...base, evidence_codes: ['NET_ONLY_WEIGHT'] })
  assert.equal(display.status, 'BUSINESS_FEASIBLE')
  assert.equal(display.color, 'green')
  assert.match(display.detail ?? '', /净重|毛重/)
})

test('硬错误：红，且违规条目用人话给出', () => {
  const display = businessDisplay({
    ...base,
    status: 'BUSINESS_INFEASIBLE',
    severity: 'hard',
    hard_error_codes: ['PAYLOAD_EXCEEDED'],
    findings: [{ code: 'PAYLOAD_EXCEEDED', severity: 'error', message: '总质量 30000kg 超过 28200kg' }],
  })
  assert.equal(display.color, 'red')
  assert.match(display.headline, /硬错误/)
  assert.equal(display.violations.length, 1)
  assert.match(display.violations[0], /30000kg/)
})

test('客户规则违规：与硬错误分开措辞', () => {
  const display = businessDisplay({
    ...base,
    status: 'BUSINESS_INFEASIBLE',
    severity: 'customer',
    customer_error_codes: ['CUSTOMER_LAYER_LIMIT_EXCEEDED'],
  })
  assert.equal(display.tag, '客户规则不通过')
  assert.match(display.headline, /客户规则/)
  assert.match(display.violations[0], /层数/)
})

test('UNKNOWN 不是通过，也不是不可行', () => {
  const display = businessDisplay({ ...base, status: 'BUSINESS_UNKNOWN', reason: 'PLAN_CARGO_DATA_MISSING' })
  assert.equal(display.tag, '业务未知')
  assert.equal(display.color, 'orange')
  assert.match(display.detail ?? '', /PLAN_CARGO_DATA_MISSING/)
})

test('会话过期优先级高于一切（哪怕结论曾是可行）', () => {
  const display = businessDisplay({ ...base, stale: true, stale_message: '方案版本已变化' })
  assert.equal(display.status, 'BUSINESS_STALE')
  assert.equal(display.color, 'orange')
  assert.match(display.headline, /版本已变化/)
})

test('支撑阈值来自服务端；缺失时标 unknown 且按 100% 显示', () => {
  assert.equal(supportThresholdOf(base).ratio, 1)
  assert.equal(supportThresholdOf(base).source, 'default')

  const fromProfile = supportThresholdOf({ ...base, support: { min_support_ratio: 0.8, source: 'profile' } })
  assert.equal(fromProfile.ratio, 0.8)
  assert.equal(fromProfile.source, 'profile')
  assert.match(fromProfile.note, /客户档案/)

  const unknown = supportThresholdOf(null)
  assert.equal(unknown.source, 'unknown')
  assert.equal(unknown.ratio, 1)
})

test('布局指纹：挪货/旋转/换柜都会变，同布局稳定', () => {
  const input = {
    code: '40GP',
    interior: { length_mm: 11800, width_mm: 2350, height_mm: 2350 },
    placements: [{ id: 'A', x: 0, y: 0, z: 0, length_mm: 1000, width_mm: 1000, height_mm: 900 }],
  }
  const a = labLayoutSignature(input)
  assert.equal(a, labLayoutSignature(structuredClone(input)))
  assert.notEqual(a, labLayoutSignature({ ...input, placements: [{ ...input.placements[0], x: 1 }] }))
  assert.notEqual(a, labLayoutSignature({ ...input, placements: [{ ...input.placements[0], rotated: true }] }))
  assert.notEqual(a, labLayoutSignature({ ...input, code: '20GP' }))
})

test('版本比对：缺任一侧不判过期（拿不到就不猜）', () => {
  assert.equal(planIsStale(undefined, 'abc'), false)
  assert.equal(planIsStale('abc', undefined), false)
  assert.equal(planIsStale('abc', 'abc'), false)
  assert.equal(planIsStale('abc', 'def'), true)
})

test('错误码中文兜底存在，未知码原样返回', () => {
  assert.match(codeLabel('OVERLAP'), /重叠/)
  assert.equal(codeLabel('SOME_FUTURE_CODE'), 'SOME_FUTURE_CODE')
})
