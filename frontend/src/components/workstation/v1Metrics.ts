/**
 * UI V1 · 顶部指标栏的权威字段映射（纯展示，零业务判定）。
 *
 * 红线：
 *  - `delivery_eligible` 是后端严格 bool，无条件性第三态；null 仅表示「尚无权威结果」，不是业务状态。
 *  - Validator status 独立展示原文，绝不推导 delivery_eligible。
 *  - 「地坪饱和」只允许由服务端权威诊断字段/机器码触发，禁止前端硬编码百分比阈值。
 */

export type V1AuthorityMetrics = {
  hasResult: boolean
  /** true / false 来自权威布尔；null = 当前视图尚无权威判定（展示占位「—」）。 */
  deliveryEligible: boolean | null
  /** 权威 Validator status 原文，null = 未执行。 */
  validatorStatus: string | null
  placedCount: number | null
  totalCount: number | null
  unplacedCount: number | null
  /** 0..100 的原始百分比，不取整、不推断。 */
  floorUtilizationPct: number | null
  /** 非 null 时才允许显示「饱和」标签；内容为权威依据说明。 */
  floorSaturationBasis: string | null
  floorDiagnosisMessage: string | null
  floorRequiredM2: number | null
  floorAvailableM2: number | null
  placedWeightKg: number | null
  payloadLimitKg: number | null
  volumeM3: number | null
  volumeUtilizationPct: number | null
  contextLabel: string
  fileName: string
  ruleLabel: string
}

export const EMPTY_V1_METRICS: V1AuthorityMetrics = {
  hasResult: false,
  deliveryEligible: null,
  validatorStatus: null,
  placedCount: null,
  totalCount: null,
  unplacedCount: null,
  floorUtilizationPct: null,
  floorSaturationBasis: null,
  floorDiagnosisMessage: null,
  floorRequiredM2: null,
  floorAvailableM2: null,
  placedWeightKg: null,
  payloadLimitKg: null,
  volumeM3: null,
  volumeUtilizationPct: null,
  contextLabel: '',
  fileName: '',
  ruleLabel: '',
}

export const VALIDATOR_STATUS_LABEL: Record<string, string> = {
  FEASIBLE: 'FEASIBLE · 可行',
  CONDITIONAL: 'CONDITIONAL · 条件性',
  PARTIAL: 'PARTIAL · 未装满',
  INFEASIBLE: 'INFEASIBLE · 不可行',
  NOT_ENOUGH_DATA: 'NOT_ENOUGH_DATA · 数据不足',
}

export function validatorTone(status: string | null): 'pass' | 'pending' | 'violation' | 'idle' {
  if (status === 'FEASIBLE') return 'pass'
  if (status === 'CONDITIONAL' || status === 'PARTIAL') return 'pending'
  if (status === 'INFEASIBLE') return 'violation'
  return 'idle'
}

export function formatPct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${value.toFixed(digits)}%`
}

export function formatNum(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toFixed(digits)
}

/** 地坪饱和的唯一权威依据判定：绝不按百分比猜。 */
export function floorSaturationBasis(input: {
  floorAreaExceeded?: boolean | null
  requiredFloorM2?: number | null
  availableFloorM2?: number | null
  unplacedCodes?: string[]
}): string | null {
  if (input.floorAreaExceeded === true) {
    const req = input.requiredFloorM2 != null ? input.requiredFloorM2.toFixed(2) : '—'
    const avail = input.availableFloorM2 != null ? input.availableFloorM2.toFixed(2) : '—'
    return `依据 floor_diagnosis.floor_area_exceeded=true（需 ${req} / 可用 ${avail} m²）`
  }
  const code = (input.unplacedCodes ?? []).find(
    (c) => c === 'SPACE_FLOOR' || c === 'C_FLOOR_OR_CAVITY_MISMATCH' || c === 'B_SPACE_FRAGMENTATION')
  if (code) return `依据未装原因机器码 ${code}`
  return null
}

/** 基础装箱（SimpleSolveResult）权威指标映射：该结果无 delivery_eligible，故保持 null（未判定）。 */
export function buildBasicMetrics(input: {
  result: {
    status: { primary: string; flags: Record<string, boolean> }
    summary: {
      total_packages: number
      placed_packages: number
      unplaced_packages: number
      floor_utilization: number
      volume_utilization: number
      placed_weight_kg: number
      payload_limit_total_kg: number
    }
    floor_diagnosis?: {
      floor_area_exceeded: boolean
      required_floor_m2: number
      available_floor_m2: number
      message: string
    } | null
    unplaced?: Array<{ reason?: string | null; reason_category?: string | null }>
  } | null
  contextLabel: string
  fileName: string
  ruleLabel: string
}): V1AuthorityMetrics {
  const r = input.result
  if (!r) return { ...EMPTY_V1_METRICS, contextLabel: input.contextLabel, fileName: input.fileName, ruleLabel: input.ruleLabel }
  const fd = r.floor_diagnosis
  const unplacedCodes = (r.unplaced ?? []).map((u) => String(u.reason_category ?? u.reason ?? ''))
  const basis = floorSaturationBasis({
    floorAreaExceeded: fd?.floor_area_exceeded,
    requiredFloorM2: fd?.required_floor_m2,
    availableFloorM2: fd?.available_floor_m2,
    unplacedCodes,
  })
  return {
    hasResult: true,
    deliveryEligible: null,
    validatorStatus: r.status.primary,
    placedCount: r.summary.placed_packages,
    totalCount: r.summary.total_packages,
    unplacedCount: r.summary.unplaced_packages,
    floorUtilizationPct: Math.round(r.summary.floor_utilization * 10000) / 100,
    floorSaturationBasis: basis,
    floorDiagnosisMessage: fd?.message ?? null,
    floorRequiredM2: fd?.required_floor_m2 ?? null,
    floorAvailableM2: fd?.available_floor_m2 ?? null,
    placedWeightKg: r.summary.placed_weight_kg,
    payloadLimitKg: r.summary.payload_limit_total_kg,
    volumeM3: null,
    volumeUtilizationPct: r.summary.volume_utilization * 100,
    contextLabel: input.contextLabel,
    fileName: input.fileName,
    ruleLabel: input.ruleLabel,
  }
}

/** 专业/满载寻优：优先取服务端 Plan 的 validation（唯一权威），否则取求解响应布尔。 */
export function buildFullLoadMetrics(input: {
  result: {
    delivery_eligible: boolean
    result: { placed: number; total: number; total_mass_kg?: number }
    space?: {
      totals?: Record<string, number | string | boolean | null>
      per_bin?: Array<{ metrics?: Record<string, number | string | boolean | null> }>
    }
    rule_snapshot?: { name?: string; version?: string }
  } | null
  planValidation?: Record<string, unknown> | null
  /** 柜型清单中的权威 max_payload_kg × 柜数合计（由调用方按当前柜位行计算）。 */
  payloadLimitKg?: number | null
  contextLabel: string
  fileName: string
  ruleLabel: string
}): V1AuthorityMetrics {
  const r = input.result
  const val = input.planValidation
  const deliveryEligible = typeof val?.delivery_eligible === 'boolean'
    ? val.delivery_eligible
    : r ? r.delivery_eligible : null
  const validatorStatus = typeof val?.status === 'string' ? val.status : null
  const spaceTotals = r?.space?.totals ?? {}
  const perBin = r?.space?.per_bin ?? []
  const avg = (key: string): number | null => {
    const vals = perBin.map((b) => Number(b.metrics?.[key])).filter((n) => Number.isFinite(n))
    if (vals.length) return vals.reduce((a, b) => a + b, 0) / vals.length
    const t = Number(spaceTotals[key])
    return Number.isFinite(t) ? t : null
  }
  const unplacedCodes = [
    ...(Array.isArray(val?.hard_error_codes) ? val.hard_error_codes : []),
    ...(Array.isArray(val?.customer_error_codes) ? val.customer_error_codes : []),
    ...(Array.isArray(val?.unplaced_codes) ? val.unplaced_codes : []),
  ].map(String)
  const floorRaw = avg('floor_utilization')
  const floorPct = floorRaw !== null && floorRaw <= 1 ? floorRaw * 100 : floorRaw
  const basis = floorSaturationBasis({
    floorAreaExceeded: typeof val?.floor_area_exceeded === 'boolean' ? val.floor_area_exceeded : null,
    requiredFloorM2: typeof val?.required_floor_m2 === 'number' ? val.required_floor_m2 : null,
    availableFloorM2: typeof val?.available_floor_m2 === 'number' ? val.available_floor_m2 : null,
    unplacedCodes,
  })
  const total = r?.result.total ?? null
  const placed = r?.result.placed ?? null
  return {
    hasResult: Boolean(r || val),
    deliveryEligible,
    validatorStatus,
    placedCount: placed,
    totalCount: total,
    unplacedCount: placed !== null && total !== null ? total - placed : null,
    floorUtilizationPct: floorPct,
    floorSaturationBasis: basis,
    floorDiagnosisMessage: typeof val?.floor_diagnosis_message === 'string' ? val.floor_diagnosis_message : null,
    floorRequiredM2: typeof val?.required_floor_m2 === 'number' ? val.required_floor_m2 : null,
    floorAvailableM2: typeof val?.available_floor_m2 === 'number' ? val.available_floor_m2 : null,
    placedWeightKg: r?.result.total_mass_kg ?? null,
    payloadLimitKg: input.payloadLimitKg ?? null,
    volumeM3: typeof spaceTotals.occupied_cargo_volume_m3 === 'number'
      ? spaceTotals.occupied_cargo_volume_m3 : null,
    volumeUtilizationPct: avg('volume_utilization') !== null
      ? (avg('volume_utilization') as number) * 100 : null,
    contextLabel: input.contextLabel,
    fileName: input.fileName,
    ruleLabel: input.ruleLabel,
  }
}
