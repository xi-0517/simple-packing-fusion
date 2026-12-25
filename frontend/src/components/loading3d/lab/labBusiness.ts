/**
 * 三维物理操控实验室 · 业务状态层（纯函数）
 *
 * 实验室有三件容易混为一谈的事，界面必须分开说：
 *
 *   GEOMETRY_VALID      不越界、不重叠——几何成立
 *   PHYSICALLY_SETTLED  自由落体已经停住，且有几何接触——物理成立
 *   BUSINESS_FEASIBLE   正式 Validator 判过：G.W.、层数、客户 HARD 都满足
 *
 * 几何过 ≠ 物理落地 ≠ 业务允许。这个文件只负责把服务端结论翻译成这三行字，
 * 不自己发明第四条规则，也不把 UNKNOWN 说成"通过"。
 */

/** 服务端 `POST /v351/plans/{id}/lab-validate` 的返回体（只列用到的字段）。 */
export type LabBusinessVerdict = {
  status: 'BUSINESS_FEASIBLE' | 'BUSINESS_INFEASIBLE' | 'BUSINESS_UNKNOWN'
  severity: 'hard' | 'customer' | null
  reason: string
  message: string
  support?: { min_support_ratio: number; source: 'profile' | 'default'; note?: string }
  hard_error_codes: string[]
  customer_error_codes: string[]
  evidence_codes: string[]
  warning_codes: string[]
  findings: Array<{ code: string; severity: string; message: string; cargo_ids?: string[] }>
  per_container?: Array<Record<string, unknown>>
  placed_count: number
  plan_hash?: string
  plan_revision?: number
  stale?: boolean
  stale_message?: string
}

export type BusinessDisplay = {
  status: LabBusinessVerdict['status'] | 'VALIDATING' | 'BUSINESS_STALE'
  tag: string
  color: 'green' | 'red' | 'orange' | 'blue' | 'default'
  headline: string
  detail?: string
  /** 逐条违规说明，优先用人话（服务端 findings），没有再退回错误码。 */
  violations: string[]
}

/** 已知错误码的中文短名。只用于"没有 findings 时"的兜底显示。 */
const CODE_LABELS: Record<string, string> = {
  OVERLAP: '与其他货物三维重叠',
  NEGATIVE_COORD: '坐标为负',
  LENGTH_OVERFLOW: '长度方向越界',
  WIDTH_OVERFLOW: '宽度方向越界',
  HEIGHT_OVERFLOW: '高度方向越界',
  FLOATING_PACKAGE: '悬空（下面没有支撑）',
  SUPPORT_MISSING: '支撑货物不存在',
  SUPPORT_GAP: '与支撑面不接触',
  INSUFFICIENT_SUPPORT: '支撑面积不足',
  DOOR_HEIGHT_EXCEEDED: '高于门高',
  DOOR_WIDTH_EXCEEDED: '宽于门宽',
  PAYLOAD_EXCEEDED: '超过柜型额定载重（G.W.）',
  FLOOR_LOAD_EXCEEDED: '超过柜底单位面积承重',
  LOCAL_FLOOR_LOAD_EXCEEDED: '局部柜底承重超限',
  STACK_HEIGHT_LIMIT_EXCEEDED: '堆高超过客户限高',
  CUSTOMER_LAYER_LIMIT_EXCEEDED: '超过客户允许的堆叠层数',
  CUSTOMER_EXACT_LAYERS_VIOLATED: '未凑成客户要求的层数',
  CUSTOMER_MIN_LAYERS_VIOLATED: '未达到客户要求的层数下限',
  P_SALES_LAYER_REQUIREMENT_VIOLATED: '未满足 P 贩売件层数要求',
  STACK_INCOMPATIBLE: '客户规则不允许这两类货叠放',
  SAME_SIZE_ONLY_VIOLATED: '客户规则仅允许同尺寸叠放',
  STACK_LAYERS_EXCEEDED: '超过允许堆叠层数',
  ROTATION_NOT_ALLOWED: '该货不允许旋转',
  TOP_LOAD_EXCEEDED: '超过下方货物的顶载能力',
  CG_X_LIMIT_EXCEEDED: '重心纵向偏移超限',
  CG_Y_LIMIT_EXCEEDED: '重心横向偏移超限',
  CG_HEIGHT_LIMIT_EXCEEDED: '重心高度超限',
  NET_ONLY_WEIGHT: '只有净重，毛重待确认',
  TOP_LOAD_UNVERIFIED: '顶载能力未验证',
  STACK_TRIAL_UNVERIFIED: '堆码试算未确认',
  WEIGHT_BASIS_UNVERIFIED: '重量口径待确认',
  // 数据完整性类：不是"摆错了"，而是"这份清单还判断不了"。
  MISSING_DIMENSION: '有包装缺少完整尺寸，无法排布',
  NO_PACKAGES: '清单中没有可装柜的包装',
  PACKAGE_MISSING: '有包装未出现在布局里',
  DUPLICATE_PACKAGE: '同一包装出现多次',
}

export function codeLabel(code: string): string {
  return CODE_LABELS[code] ?? code
}

function violationsOf(verdict: LabBusinessVerdict): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const finding of verdict.findings ?? []) {
    if (finding.severity === 'warning' && verdict.status === 'BUSINESS_INFEASIBLE') continue
    const text = `${finding.code} · ${finding.message}`
    if (seen.has(text)) continue
    seen.add(text)
    out.push(text)
  }
  if (out.length) return out.slice(0, 8)
  const codes = [
    ...(verdict.hard_error_codes ?? []),
    ...(verdict.customer_error_codes ?? []),
  ]
  return codes.slice(0, 8).map((c) => `${c} · ${codeLabel(c)}`)
}

/**
 * 把服务端结论翻成界面三态。
 *
 * `stale` 优先级最高：过期的结论（柜型已被切走、Plan 已有新版本）一律不能
 * 显示成"业务可行"，哪怕它当时真的可行。
 */
export function businessDisplay(verdict: LabBusinessVerdict | null,
  opts: { validating?: boolean } = {}): BusinessDisplay {
  if (verdict?.stale) {
    return {
      status: 'BUSINESS_STALE',
      tag: '会话已过期',
      color: 'orange',
      headline: verdict.stale_message
        ?? '方案版本已变化，本次实验结果不再适用于当前方案',
      detail: '请退出实验室，回到人工装箱确认当前柜型/版本后重新进入',
      violations: [],
    }
  }
  if (opts.validating) {
    return {
      status: 'VALIDATING',
      tag: '校验中',
      color: 'blue',
      headline: '正在用服务端 Validator 校验业务规则…',
      violations: [],
    }
  }
  if (!verdict) {
    return {
      status: 'BUSINESS_UNKNOWN',
      tag: '业务未校验',
      color: 'default',
      headline: '业务结论尚未产生（未连接服务端校验）',
      violations: [],
    }
  }
  if (verdict.status === 'BUSINESS_FEASIBLE') {
    return {
      status: 'BUSINESS_FEASIBLE',
      tag: '业务可行',
      color: 'green',
      headline: '业务校验通过：硬规则与客户规则均未报错',
      detail: (verdict.evidence_codes ?? []).length
        ? `仍有待确认证据：${verdict.evidence_codes.map(codeLabel).join('、')}`
        : undefined,
      violations: [],
    }
  }
  if (verdict.status === 'BUSINESS_UNKNOWN') {
    return {
      status: 'BUSINESS_UNKNOWN',
      tag: '业务未知',
      color: 'orange',
      headline: verdict.message || '业务校验无法完成，结论未知（不等于通过）',
      detail: verdict.reason ? `原因：${verdict.reason}` : undefined,
      violations: [],
    }
  }
  return {
    status: 'BUSINESS_INFEASIBLE',
    tag: verdict.severity === 'customer' ? '客户规则不通过' : '业务不可行',
    color: 'red',
    headline: verdict.severity === 'customer'
      ? '业务校验未通过：违反客户规则（承重/层数/叠放），物理站得住不等于允许这样装'
      : '业务校验未通过：存在物理/安全硬错误',
    detail: '该布局只能作为研究用，不能作为正式候选方案，也不会写入正式 Plan',
    violations: violationsOf(verdict),
  }
}

/** 支撑比例阈值：优先用服务端下发的客户档案值，其次是权威默认 100%。 */
export function supportThresholdOf(verdict: LabBusinessVerdict | null): {
  ratio: number; source: 'profile' | 'default' | 'unknown'; note: string
} {
  const support = verdict?.support
  if (!support || !Number.isFinite(support.min_support_ratio)) {
    return { ratio: 1, source: 'unknown', note: '阈值尚未从服务端取得，按权威默认 100% 判定' }
  }
  return {
    ratio: support.min_support_ratio,
    source: support.source,
    note: support.source === 'profile'
      ? '阈值来自客户档案'
      : '客户档案未下发，按权威默认 100%',
  }
}

/**
 * 实验布局指纹：布局、柜体、货物任一变化都换一个值。
 *
 * 用途只有一个——让"空间预检"缓存失效。柜型换了、货挪了，旧的
 * "还有位置"结论就不成立了；不能拿旧结论放行。
 */
export function labLayoutSignature(input: {
  code: string
  interior: { length_mm: number; width_mm: number; height_mm: number }
  placements: Array<{ id: string; x: number; y: number; z: number; length_mm: number; width_mm: number; height_mm: number; rotated?: boolean }>
}): string {
  const body = input.placements
    .map((p) => [p.id, Math.round(p.x), Math.round(p.y), Math.round(p.z),
      Math.round(p.length_mm), Math.round(p.width_mm), Math.round(p.height_mm), p.rotated ? 1 : 0].join(','))
    .sort()
    .join(';')
  return [input.code, input.interior.length_mm, input.interior.width_mm,
    input.interior.height_mm, body].join('|')
}

/** 服务端 Plan 版本是否已经离开实验会话的起点。 */
export function planIsStale(expected: string | undefined, actual: string | undefined): boolean {
  if (!expected || !actual) return false
  return expected !== actual
}
