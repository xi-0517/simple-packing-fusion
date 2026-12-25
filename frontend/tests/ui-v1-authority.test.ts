/**
 * UI V1 · 权威指标映射的单元测试。
 * 红线：delivery_eligible 严格二值、Validator 条件性状态独立、地坪饱和不设前端阈值。
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  buildBasicMetrics, buildFullLoadMetrics, floorSaturationBasis,
  validatorTone,
} from '../src/components/workstation/v1Metrics.ts'

test('delivery_eligible 严格二值，Validator CONDITIONAL 不推导为可交付', () => {
  const m = buildFullLoadMetrics({
    result: {
      delivery_eligible: false,
      result: { placed: 10, total: 10, total_mass_kg: 1200 },
      rule_snapshot: { name: '通用', version: 'v1' },
    },
    planValidation: {
      status: 'CONDITIONAL',
      delivery_eligible: false,
      evidence_codes: ['TOP_LOAD_UNVERIFIED'],
    },
    contextLabel: '40GP × 1', fileName: 'a.xlsx', ruleLabel: '通用',
  })
  assert.equal(m.deliveryEligible, false)
  assert.equal(m.validatorStatus, 'CONDITIONAL')
  assert.equal(validatorTone(m.validatorStatus), 'pending')
  assert.equal(m.validatorStatus, 'CONDITIONAL')
})

test('基础装箱结果无 delivery_eligible，保持 null（未判定）而不自造三态', () => {
  const m = buildBasicMetrics({
    result: {
      status: { primary: 'CONDITIONAL', flags: { CONDITIONAL: true } },
      summary: {
        total_packages: 10, placed_packages: 8, unplaced_packages: 2,
        floor_utilization: 0.824, volume_utilization: 0.58,
        placed_weight_kg: 1000, payload_limit_total_kg: 26500,
      },
      floor_diagnosis: {
        floor_area_exceeded: false, required_floor_m2: 40, available_floor_m2: 58,
        message: '底面积允许单层铺开',
      },
      unplaced: [],
    },
    contextLabel: '40GP × 1', fileName: 'a.xlsx', ruleLabel: '通用',
  })
  assert.equal(m.deliveryEligible, null)
  assert.equal(m.validatorStatus, 'CONDITIONAL')
  assert.equal(m.floorSaturationBasis, null)
  assert.equal(m.floorUtilizationPct, 82.4)
})

test('地坪饱和只凭权威诊断或机器码，不按百分比阈值触发', () => {
  assert.equal(floorSaturationBasis({ floorAreaExceeded: false, unplacedCodes: ['NO_SPACE'] }), null)
  assert.equal(floorSaturationBasis({ floorAreaExceeded: true, requiredFloorM2: 62, availableFloorM2: 58 }),
    '依据 floor_diagnosis.floor_area_exceeded=true（需 62.00 / 可用 58.00 m²）')
  assert.equal(floorSaturationBasis({ unplacedCodes: ['SPACE_FLOOR'] }),
    '依据未装原因机器码 SPACE_FLOOR')
})
