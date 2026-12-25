/**
 * 一次满载求解结果 → V3.5.1 正式 Plan 快照。
 *
 * 为什么单独抽成纯模块：电脑端与小程序都要走这条映射（选中候选 → 建正式
 * Plan）。留在 `FullLoadPanel.tsx` 里就只能被 React 组件引用，移动端要么
 * 复制一份（两份迟早分叉），要么自己拼（拼错就是"方案里的柜型和界面不一致"）。
 *
 * 只搬运服务端已经算出的字段：不重算坐标、不补造未装、不改件数。
 */
export type FullLoadBinLike = {
  slot: number
  code?: string | null
  coords?: unknown[]
  unplaced?: unknown[]
  [k: string]: unknown
}

export type FullLoadResultLike = {
  result_id?: string
  cargo_count?: number
  result?: { per_bin?: FullLoadBinLike[] }
  space?: { per_bin?: Array<{ slot: number; [k: string]: unknown }> }
  [k: string]: unknown
}

export type SnapshotOptions = {
  slots: Array<{ code: string }>
  codes: string[]
  detectedCompany?: string | null
  professional: boolean
  planDrafts?: Array<Record<string, unknown>>
}

export function v351SnapshotFromResult(
  result: FullLoadResultLike,
  options: SnapshotOptions,
): Record<string, unknown> {
  const perBin = (result.result?.per_bin ?? []).map((b) => ({
    ...b,
    // 柜型取"用户选择的槽位"，槽位缺失才退回柜型序位；再不济才用 20GP。
    code: options.slots[b.slot]?.code ?? options.codes[b.slot] ?? '20GP',
    coords: b.coords ?? [],
    unplaced: b.unplaced ?? [],
    space: (result.space?.per_bin ?? []).find((s) => s.slot === b.slot) ?? {},
  }))
  const snapshot: Record<string, unknown> = {
    plan_id: result.result_id,
    algorithm: options.professional
      ? 'SIMPLE_PACKING_FULL_LOAD + V3.5.1 PRO WORKBENCH'
      : 'SIMPLE_PACKING_FULL_LOAD',
    customer_name: options.detectedCompany ?? null,
    cargo_count: result.cargo_count,
    per_bin: perBin,
    version_history: (options.planDrafts ?? []).map((d, i) => ({
      revision: i + 2, state: 'DRAFT_PLAN',
      plan_hash: String(d.draft_id ?? ''), operator: String(d.cargo_id ?? ''),
    })),
  }
  // F-01: carry ONLY the profile id as a hint.  The server re-loads the
  // authoritative rule snapshot via load_profile(profile_id); any client-side
  // profile content here is deliberately discarded, never trusted.
  const ruleHint = result.rule_snapshot
  if (ruleHint && typeof ruleHint === 'object') {
    const hintId = (ruleHint as Record<string, unknown>).profile_id
    if (typeof hintId === 'string' && hintId) {
      snapshot.rule_snapshot = { profile_id: hintId }
    }
  }
  return snapshot
}
