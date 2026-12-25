/**
 * 人工装柜 · 服务端复验结论的展示口径（纯函数，可单测）。
 *
 * 为什么要单独一层
 * ----------------
 * 复验结论有两个互相独立的维度，把它们压成一句话就会骗人：
 *
 *   安全维度：几何/承压/门洞是否违规  → INFEASIBLE / CONDITIONAL / FEASIBLE
 *   完整维度：清单里的货是否都装完了  → fill_complete（false = 还没装完）
 *
 * 服务端 validator 把「有货没装」也记成 error，因为它判断的是"这一次求解
 * 是否成功"；人工装柜摆到第 2 件时，这个 error 恒成立。若直接拿它当结论，
 * 屏幕上就会出现「20 尺柜装不下 2 个箱子」这种明显错误。所以这里是同一套
 * 口径的另一半：PARTIAL = 还没装完，既不是"装不下"，也不是"通过"。
 */

export type VerdictTone = 'success' | 'warning' | 'error' | 'info' | 'neutral'

export type VerdictMeta = {
  label: string
  /** antd Tag 的 color。 */
  color: string
  tone: VerdictTone
}

export const VERDICT_META: Record<string, VerdictMeta> = {
  FEASIBLE: { label: '通过', color: 'green', tone: 'success' },
  CONDITIONAL: { label: '条件性', color: 'gold', tone: 'warning' },
  PARTIAL: { label: '未装完', color: 'blue', tone: 'info' },
  INFEASIBLE: { label: '不可行', color: 'red', tone: 'error' },
  NOT_ENOUGH_DATA: { label: '数据不足', color: 'default', tone: 'neutral' },
}

export type ValidationLike = {
  status?: unknown
  hard_error_codes?: unknown
  customer_error_codes?: unknown
  evidence_codes?: unknown
  warning_codes?: unknown
  per_container?: unknown
  fill_complete?: unknown
  fill_codes?: unknown
  placed_count?: unknown
  unplaced_count?: unknown
} | null | undefined

function codes(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.map((v) => String(v)).filter(Boolean)
}

function num(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

/** 取结论状态；没有结论时返回空串（不能回落成 FEASIBLE）。 */
export function verdictStatusOf(validation: ValidationLike): string {
  const status = validation?.status
  return typeof status === 'string' ? status.trim().toUpperCase() : ''
}

export function verdictMeta(status: string): VerdictMeta {
  return VERDICT_META[status] ?? { label: status || '无结论', color: 'default', tone: 'neutral' }
}

/** 是否「还有货没装」。缺字段时按「未知即未完成」处理，绝不当成装完。 */
export function isFillIncomplete(validation: ValidationLike): boolean {
  if (!validation) return false
  if (validation.fill_complete === false) return true
  if (validation.fill_complete === true) return false
  // 旧快照可能没有方案级计数，只有逐柜明细：汇总后再判。
  const { unplaced } = fillCounts(validation)
  return unplaced !== null && unplaced > 0
}

export type FillCounts = { placed: number | null; unplaced: number | null }

export function fillCounts(validation: ValidationLike): FillCounts {
  const bins = Array.isArray(validation?.per_container) ? validation!.per_container : []
  let placed: number | null = num(validation?.placed_count)
  let unplaced: number | null = num(validation?.unplaced_count)
  if (placed === null || unplaced === null) {
    let p = 0
    let u = 0
    let seen = false
    for (const bin of bins) {
      const row = bin as Record<string, unknown>
      const bp = num(row?.placed_count)
      const bu = num(row?.unplaced_count)
      if (bp !== null) { p += bp; seen = true }
      if (bu !== null) { u += bu; seen = true }
    }
    if (seen) {
      if (placed === null) placed = p
      if (unplaced === null) unplaced = u
    }
  }
  return { placed, unplaced }
}

/** 方案状态标签（不是"已通过"，而是"复验过，结论如下"）。 */
export function stateTag(state: string, validation: ValidationLike): { text: string; color: string } {
  const status = verdictStatusOf(validation)
  if (state === 'VALIDATED_PLAN') {
    const meta = verdictMeta(status)
    return { text: `已复验 · ${meta.label}`, color: meta.color }
  }
  if (state === 'DRAFT_PLAN') return { text: '人工草案（未验证）', color: 'orange' }
  if (state === 'CONFIRMED_PLAN') return { text: '已确认（不等于可出运）', color: 'green' }
  if (state === 'ARCHIVED_PLAN') return { text: '已归档', color: 'default' }
  return { text: state || '未知', color: 'default' }
}

/** 一句话结论：说清"是没装完"还是"装不下"还是"条件性"。 */
export function verdictHeadline(validation: ValidationLike): string {
  const status = verdictStatusOf(validation)
  const hard = codes(validation?.hard_error_codes)
  const customer = codes(validation?.customer_error_codes)
  const evidence = codes(validation?.evidence_codes)
  const { placed, unplaced } = fillCounts(validation)
  const progress = (placed !== null && unplaced !== null)
    ? `已装 ${placed} 件、未装 ${unplaced} 件`
    : ''

  if (status === 'INFEASIBLE') {
    return `不可行：${hard.length ? `硬性安全问题 ${hard.join('、')}` : '存在硬性安全问题'}（${progress || '件数未知'}）`
  }
  if (status === 'PARTIAL') {
    const tail = unplaced !== null ? `还有 ${unplaced} 件没装` : '还有货没装'
    return `未装完：${tail}（${progress || '件数未知'}）。这是"还没摆完"，不是"装不下"；已装部分未发现硬性安全问题`
  }
  if (status === 'CONDITIONAL') {
    const reasons = [...customer, ...evidence]
    const incomplete = isFillIncomplete(validation)
    // 条件性与"装完了"是两件事：规则/证据有问题时可能一件都还没装。
    // 早先这里写死"已装完"，在人工草案上直接说反了。
    // 未装完时把件数放在最前面：用户最先要知道的是"还没摆完"。
    const fillNote = incomplete
      ? `还有 ${unplaced ?? 0} 件未装${placed !== null ? `（已装 ${placed} 件）` : ''}，未装完≠装不下`
      : '清单已全部落位'
    return `条件性：${fillNote}；存在待确认项${reasons.length ? ` ${reasons.join('、')}` : ''}；不等于放行`
  }
  if (status === 'FEASIBLE') {
    return `通过：${progress || '装载完整'}，硬性安全与客户规则均满足`
  }
  if (!status) return '尚无服务端复验结论：请点「服务端复验」'
  return `结论 ${status}${progress ? `（${progress}）` : ''}`
}

/** 不可出运的具体原因——不写"系统默认"，按维度如实说。 */
export function deliveryBlockReason(validation: ValidationLike): string {
  if (!validation) return '还没有运行服务端复验，没有任何可出运依据'
  const status = verdictStatusOf(validation)
  const hard = codes(validation?.hard_error_codes)
  const customer = codes(validation?.customer_error_codes)
  const evidence = codes(validation?.evidence_codes)
  const { unplaced } = fillCounts(validation)
  if (hard.length) return `存在硬性安全问题：${hard.join('、')}`
  if (isFillIncomplete(validation) || status === 'PARTIAL') {
    return unplaced !== null
      ? `方案还没装完（${unplaced} 件未装），未完成方案不可出运`
      : '方案还没装完，未完成方案不可出运'
  }
  if (customer.length) return `客户规则未满足：${customer.join('、')}`
  if (evidence.length) return `证据不足：${evidence.join('、')}（缺顶载/承重实测证据一律不可出运）`
  return '缺少顶载实测证据，按现行口径不可出运'
}

/** 单柜状态标签（与方案级同一套口径）。 */
export function binStatusLabel(status: string): VerdictMeta {
  return verdictMeta(String(status || '').toUpperCase())
}

export type BinRow = {
  label: string
  status: string
  placed: number | null
  unplaced: number | null
  errors: string[]
}

export function binRows(validation: ValidationLike): BinRow[] {
  const bins = Array.isArray(validation?.per_container) ? validation!.per_container : []
  return bins.map((bin, index) => {
    const row = (bin ?? {}) as Record<string, unknown>
    return {
      label: String(row.label ?? `slot-${index}`),
      status: String(row.validation_status ?? '').toUpperCase(),
      placed: num(row.placed_count),
      unplaced: num(row.unplaced_count),
      errors: codes(row.error_codes),
    }
  })
}
