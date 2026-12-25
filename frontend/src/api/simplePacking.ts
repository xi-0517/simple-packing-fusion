/**
 * Client for the independent simple packing module.
 *
 * The module has its own routes and its own result identifier, so nothing here
 * touches the professional loading plan API.  The browser never computes a
 * fill rate, a centre of gravity or a "fits" verdict: it displays what the
 * server returned, including the reasons it refused something.
 */

import client from './client'
import { buildEngineeringPdfBody, buildFullLoadPdfBody, type FullLoadCaptures } from './fullLoadPdfBody'
import { reportFileName } from './reportNaming.ts'

export type SimpleContainer = {
  code: string
  name: string
  internal_length_mm: number
  internal_width_mm: number
  internal_height_mm: number
  door_width_mm: number
  door_height_mm: number
  max_payload_kg: number
  provenance?: string
}

export type SimplePackageIssue = { code: string; message: string }

export type SimplePackage = {
  package_id: string
  cargo_name: string
  quantity: number | null
  pieces: number | null
  length_mm: number | null
  width_mm: number | null
  height_mm: number | null
  weight_kg: number | null
  weight_semantics: string
  weight_semantics_label: string
  weight_source: string | null
  weight_unit: string
  stackable_declared: boolean | null
  declared_top_load_kg: number | null
  can_rotate_90: boolean
  volume_m3: number | null
  footprint_mm2: number
  has_geometry: boolean
  weight_known: boolean
  issues: SimplePackageIssue[]
}

export type SimpleParseResult = {
  module: string
  rule_version: string
  file_name: string | null
  /** V3.7 P0-6：这次解析在服务端的会话 id；建计划时带上它，服务端才能核对
   *  求解用的货物是否仍等于解析结果。旧后端不返回时为空。 */
  parse_session_id?: string | null
  file_sha256?: string | null
  package_digest?: string | null
  parse_status: string | null
  packages: SimplePackage[]
  summary: {
    total_packages: number
    total_weight_kg: number
    unknown_weight_packages: number
    unverified_weight_semantics_packages: number
    missing_dimension_packages: number
    cargo_item_line_count?: number | null
    package_group_count?: number | null
    physical_package_count?: number | null
    implied_count_packages?: number
    parse_session_error?: string | null
  }
  blocking_reasons: Array<{ code: string; message: string }>
  warnings: Array<{ code: string; message: string; requires_confirmation?: boolean; sheet?: string; row?: number; field?: string }>
  /** V3.7 质量门禁：READY / CONDITIONAL / BLOCKED 三档，不合并。 */
  quality_gate?: {
    verdict: 'READY' | 'CONDITIONAL' | 'BLOCKED'
    package_count: number
    blocking: Array<{ package_id: string; codes: string[]; message: string }>
    blocking_count: number
    conditional: Array<{ package_id: string; codes: string[]; message: string }>
    conditional_count: number
    implied_count_packages: number
    summary: string
  } | null
}

export type SimpleBalance = {
  total_mass_kg: number
  cg_x_mm: number | null
  cg_y_mm: number | null
  cg_z_mm: number | null
  offset_x_from_mid_mm: number | null
  offset_y_from_centre_mm: number | null
  left_mass_kg: number
  right_mass_kg: number
  front_half_mass_kg: number
  back_half_mass_kg: number
  left_right_difference_kg: number
  left_right_difference_percent: number
  front_back_difference_kg: number
  front_back_difference_percent: number
  left_share: number
  right_share: number
  front_share: number
  back_share: number
  cg_method: string
  cg_is_estimated: boolean
  notes: string[]
  zones: Array<{ index: number; from_mm: number; to_mm: number; mass_kg: number; share: number }>
}

export type SimpleStack = {
  stack_id: string
  container_index: number | null
  base_package_id: string
  upper_package_ids: string[]
  package_ids: string[]
  package_count: number
  layer_count: number
  lower_weight_kg: number | null
  upper_total_weight_kg: number
  weight_difference_kg: number | null
  weight_limit_kg: number | null
  weight_margin_kg: number | null
  support_ratio: number | null
  support_evidence: string
  stack_height_mm: number
  stack_footprint_mm: [number, number]
  stack_footprint_local_mm: [number, number]
  placement: { x: number; y: number; z: number; rotated: boolean }
  total_weight_kg: number | null
  warnings: string[]
  nodes: Array<Record<string, unknown>>
}

export type SimplePlacement = {
  cargo_id: string
  container_index: number
  x: number
  y: number
  z: number
  length_mm: number
  width_mm: number
  height_mm: number
  rotated: boolean
  tier: number
  mass_basis: string
  gross_weight_kg: number | null
  planning_mass_kg: number | null
  support_below: string[]
  stack_id: string | null
  validated: boolean
}

/** Gate 1B four-state safety verdict (additive; `primary` vocabulary unchanged). */
export type SimpleSafety = {
  code: 'GEOMETRY_FAILED' | 'HARD_RULE_FAILED' | 'CONDITIONAL' | 'STATIC_RULES_PASS' | string
  label: string
  reason: string
  geometry_violation_codes: string[]
  hard_rule_violation_codes: string[]
  needs_confirmation_codes: string[]
  supports_declared_top_load: boolean | null
}

export type SimpleStatus = {
  primary: string
  /** Gate 1B: finer-grained, mutually exclusive safety state. */
  safety?: SimpleSafety
  fill: string
  balance: string
  stacking_weight: string
  flags: Record<string, boolean>
  messages: Array<{ level: string; code: string; message: string }>
}

/** Gate 1B: per-supporter bearing evidence, recomputed from final placements. */
export type SimpleSupportAudit = {
  bridge_id: string
  support_id: string
  contact_area_mm2: number
  contact_area_m2: number
  footprint_m2: number
  support_coverage_ratio: number | null
  union_coverage_ratio: number
  allocated_share_kg: number
  already_carried_kg: number
  total_on_support_kg: number
  support_own_weight_kg: number
  declared_top_load_kg: number | null
  declared_is_binding: boolean
  limit_kg: number
  contiguous: boolean
}

export type SimpleLayoutMode = 'stack' | 'flat' | 'layer' | 'shared'

/** One supporter of a shared-load bridge, with its area-based weight share. */
export type SimpleSharedSupport = {
  package_id: string
  contact_m2: number
  share_kg: number
  contact_ratio: number | null
}

export type SimpleSharedLoad = {
  package_id: string
  container_index: number
  placement: {
    x: number
    y: number
    z: number
    length_mm: number
    width_mm: number
    height_mm: number
    rotated: boolean
  }
  weight_kg: number | null
  support_split: SimpleSharedSupport[]
  support_mode: string
  warnings: string[]
  lift?: {
    package_id: string
    rested_on: string
    from_floor: { x: number; y: number }
    to: { x: number; y: number; z: number }
    rotated_for_lift?: boolean
    added_weight_kg: number
    aligned_with: string[]
    deck_top_z: number
  }
}

export type SimpleContainerResult = {
  index: number
  placed_packages: number
  stacks: number
  mass_kg: number
  unknown_mass_stacks: number
  volume_m3: number
  volume_utilization: number
  floor_area_mm2: number
  floor_utilization: number
  payload_limit_kg: number | null
  payload_exceeded: boolean
  balance: SimpleBalance
  balance_status: string
}

export type SimpleSolveResult = {
  module: string
  rule_version: string
  result_id: string
  container: SimpleContainer & { height_limit_mm: number; height_limit_source: string }
  request: {
    container_code: string
    container_count: number
    allow_stacking: boolean
    layout_mode: SimpleLayoutMode
    upper_load_tolerance_kg: number
  }
  layout_mode: SimpleLayoutMode
  floor_diagnosis: {
    mode: SimpleLayoutMode
    required_floor_m2: number
    available_floor_m2: number
    floor_area_exceeded: boolean
    area_only_upper_bound_packages: number
    message: string
  }
  status: SimpleStatus
  summary: {
    total_packages: number
    placed_packages: number
    unplaced_packages: number
    package_fill_rate: number
    total_pieces: number
    placed_pieces: number
    piece_fill_rate: number
    total_weight_kg: number
    placed_weight_kg: number
    payload_limit_total_kg: number
    volume_utilization: number
    floor_utilization: number
    stack_count: number
    multi_package_stack_count: number
    max_layer_count: number
    containers_used: number
    containers_requested: number
    unknown_weight_packages: number
    unverified_weight_semantics_packages: number
  }
  packages: SimplePackage[]
  containers: SimpleContainerResult[]
  stacks: SimpleStack[]
  placements: SimplePlacement[]
  unplaced: Array<{
    package_id: string
    cargo_name: string
    reason: string
    message: string
    container_index: number | null
    stack_id?: string
    code?: string
    reason_category?: string
    reason_category_label?: string
    suggestion?: string
    layer_rule?: Record<string, unknown>
  }>
  run_record?: {
    fingerprint_version: string
    request_id: string | null
    input_fingerprint: string
    constraints_fingerprint: string
    rules_source: string
    rules_version: string | null
    algorithm_version: string
    placed_count: number | null
    unplaced_count: number
    unplaced_reason_distribution: Record<string, number>
    validator_status: string | null
    delivery_eligible: boolean | null
    is_authoritative_plan: boolean
  }
  stacking_rejections: Array<{
    code: string
    package_id: string
    candidate_support: string
    upper_total_weight_kg: number
    limit_kg: number
    rule_limit_kg: number
    message: string
  }>
  multi_support_pending: Array<Record<string, unknown>>
  shared_loads: SimpleSharedLoad[]
  candidate_variants: Array<{
    variant: string
    placed_package_count: number
    shared_bridge_count?: number
    containers_used: number
    balance_key: [number, number]
    selected: boolean
  }>
  verification: {
    geometry_violations: Array<Record<string, unknown>>
    weight_rule_violations: Array<Record<string, unknown>>
    checked_packages: number
    /** Gate 1B additive fields (from final-placement recompute). */
    geometry_defects?: Array<Record<string, unknown>>
    hard_rule_violations?: Array<Record<string, unknown>>
    shared_load_violations?: Array<Record<string, unknown>>
    support_audit?: SimpleSupportAudit[]
    support_definitions?: Record<string, string>
  }
  notes: string[]
  views?: { top?: string; side?: string; end?: string }
  views_container_index?: number | null
}

export type SimpleSolvePayload = {
  packages: SimplePackage[]
  container_code: string
  container_count: number
  allow_stacking?: boolean
  layout_mode?: SimpleLayoutMode
  include_views?: boolean
  view_container_index?: number
  /** 与解析会话配套的锚点：手动录入/编辑后的货物必须带它才能走权威链路。 */
  parse_session_id?: string | null
  /** 仅旧客户端显式声明 legacy 时才允许无锚点求解；产品 UI 永远不传。 */
  anchor_policy?: 'require' | 'legacy'
}

export type SimpleContainerCatalogue = {
  module: string
  rule_version: string
  upper_load_tolerance_kg: number
  containers: SimpleContainer[]
}

export async function fetchSimpleContainers(): Promise<SimpleContainerCatalogue> {
  return client.get('/loading/simple-packing/containers')
}

// ---------------------------------------------------------------------------
// 自定义柜型库：内置柜型仍以服务端权威规格为准，这里只管理逐柜 user_override。
// ---------------------------------------------------------------------------

export type ContainerLibraryItem = {
  id: string
  name: string
  code: string
  overrides: Record<string, number | string | null>
  resolved?: Record<string, number | string | null>
  valid?: boolean
}

export type ContainerLibrary = {
  module: string
  source: string
  builtins: SimpleContainer[]
  customs: ContainerLibraryItem[]
  editable_fields: string[]
}

export async function fetchContainerLibrary(): Promise<ContainerLibrary> {
  return client.get('/loading/simple-packing/container-library')
}

export async function saveContainerLibrary(
  containers: ContainerLibraryItem[],
): Promise<{ saved: number; containers: ContainerLibraryItem[] }> {
  return client.post('/loading/simple-packing/container-library', { containers })
}

export async function parseSimpleWorkbook(file: File): Promise<SimpleParseResult> {
  return client.upload<SimpleParseResult>('/loading/simple-packing/parse', file)
}

export async function solveSimple(payload: SimpleSolvePayload): Promise<SimpleSolveResult> {
  return client.post('/loading/simple-packing/solve', payload)
}

async function saveDownload(blob: Blob, filename: string | null, fallback: string): Promise<void> {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename || fallback
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  // Revoking immediately can cancel the download in some browsers.
  window.setTimeout(() => URL.revokeObjectURL(url), 4000)
}

export async function downloadSimpleExport(payload: SimpleSolvePayload): Promise<void> {
  const { blob, filename } = await client.blob('/loading/simple-packing/export', payload)
  await saveDownload(blob, filename, '简易装箱.xlsx')
}

/** Same A3 landscape report layout as the professional loading module. */
export async function downloadSimplePdf(payload: SimpleSolvePayload): Promise<void> {
  const { blob, filename } = await client.blob('/loading/simple-packing/export-pdf', payload)
  await saveDownload(blob, filename, '简易装箱.pdf')
}

// ---------------------------------------------------------------------------
// V2.1 满载寻优（Full Load Optimizer）— Shadow
// ---------------------------------------------------------------------------

export type FullLoadProfile = {
  profile_id: string
  name: string
  customer_id: string | null
  version: string
  source: string
  sha256: string | null
  summary: string
  scope: string
  aliases?: string[]
  rule_ids?: string[]
}

export type FullLoadStackMember = {
  cargo_id: string
  category: string
  name?: string | null
  color_group?: string | null
  max_layers?: number | null
  layer: number
  support_below: string[]
  supports_above: string[]
  contact_area_mm2: Record<string, number>
  accumulated_load_kg: number
  weight_kg: number | null
  rule_ids: string[]
  verification: string
  source_ref: Record<string, unknown>
}

export type FullLoadStackGroup = {
  stack_group_id: string
  layer_count: number
  height_mm: number
  rule_ids: string[]
  verification: string
  failures: string[]
  bottom_cargo_ids: string[]
  upper_cargo_ids: string[]
  members: FullLoadStackMember[]
}

export type FullLoadResult = {
  module: string
  result_id: string
  stopped?: boolean
  reason?: string
  warnings: Array<{ code: string; severity?: string; message: string; requires_confirmation?: boolean }>
  rule_snapshot: { name: string; version: string; sha256: string | null; source: string; loaded_at: string }
  profile: { profile_id: string; name: string }
  cargo_count: number
  combos: {
    groups: FullLoadStackGroup[]
    singles: string[]
    hard_height_limit_mm: number
    constraints: Record<string, Record<string, unknown>>
  }
  allocation: {
    bins: Array<{ slot: number; container_code: string | null; stack_group_ids: string[]; cargo_ids: string[] }>
    search_report: Record<string, unknown>
  }
  result: {
    placed: number
    total: number
    occupy_m3: number
    total_mass_kg?: number
    violations: number
    blocking_violations?: number
    rule_exception_count?: number
    exception_codes?: string[]
    cohesion?: {
      same_bin_name_pairs: number
      same_name_stack_pairs: number
      split_name_count: number
      split_names: string[]
    }
    per_bin: Array<{
      slot: number
      placed: number
      count: number
      volume_m3: number
      unplaced: string[]
      /** Gate 10：Solver 原始未装 code/reason（按实际落位校正后）。 */
      unplaced_detail?: Array<{
        cargo_id: string
        code?: string | null
        reason?: string | null
      }>
      hard_errors?: string[]
      customer_errors?: string[]
      blocking_errors?: string[]
      coords?: Array<{
        cargo_id: string
        x: number
        y: number
        z: number
        length_mm: number
        width_mm: number
        height_mm: number
        rotated: boolean
        tier: number
        support_below: string[]
        mass_kg: number | null
      }>
    }>
  }
  /** 逐件搭配、规则/偏好例外，均按原客户规则识别。 */
  arrangement?: {
    items: Array<{
      slot: number
      cargo_id: string
      cargo_name: string
      color_group?: string | null
      category: string
      stack_group_id?: string | null
      stack_id?: string | null
      stack_layers: number
      position_in_stack: number | null
      tier: number | null
      x: number; y: number; z: number
      length_mm: number; width_mm: number; height_mm: number
      rotated: boolean
      support_below: string[]
      supports_above: string[]
      same_name_in_bin: number
      stacked_with_same_name: boolean
      exception_codes: string[]
      source_ref?: Record<string, unknown>
    }>
    exceptions: Array<{
      code: string; cargo_id: string; cargo_name: string; slot: number
      severity: string; message: string; source_ref?: Record<string, unknown>
    }>
    per_bin: Array<{
      slot: number; placed: number; color_groups: Record<string, number>
      mixed_color: boolean; stack_count: number
      same_name_groups: Record<string, number>
    }>
    summary: Record<string, unknown>
  }
  /** 最终落位重算的空间利用率与最大连续空余长方体。 */
  space?: {
    per_bin: Array<{
      slot: number
      container_code: string
      container_dimensions_mm: Record<string, number | null>
      metrics: Record<string, number | string | boolean | null>
      continuous_empty_boxes: Array<Record<string, unknown>>
      envelope_count: number
      unplaced_geometric_fit: Array<{
        cargo_id: string; matched_envelope_count: number
        best: Record<string, unknown> | null
        rejection_reasons: Array<Record<string, unknown>>
        status: string
      }>
      completeness?: Record<string, unknown>
      errors?: string[]
    }>
    totals: Record<string, number | null>
    largest_continuous_empty_box: Record<string, unknown> | null
    note: string
  }
  exception_preview?: Record<string, unknown>
  /**
   * Gate 10 Shadow：并列多策略候选。**不覆盖 result**，只作对比展示。
   * 选中项由后端按"配垛组不拆"的严格口径挑，拆组候选单列在
   * candidates_breaking_stack_groups 里，不会被当成优选方案。
   */
  shadow?: {
    enabled: boolean
    failed?: boolean
    reason?: string
    purpose?: string
    baseline_result?: FullLoadShadowCandidate | null
    portfolio_candidates?: FullLoadShadowCandidate[]
    selected_shadow_candidate?: FullLoadShadowCandidate | null
    best_unrestricted_candidate?: FullLoadShadowCandidate | null
    delta_vs_baseline?: { placed: number; volume_m3: number; blocking_violations: number } | null
    delta_unrestricted?: { placed: number; volume_m3: number; blocking_violations: number } | null
    integrity_note?: string | null
    candidates_breaking_stack_groups?: Array<{
      strategy_id: string; placed: number; split_count: number
      split_groups: Array<{ stack_group_id: string; cargo_ids: string[]; slots: number[] }>
    }>
    report?: Record<string, number | boolean | null>
    elapsed_seconds?: number
    notes?: string[]
  }
  delivery_eligible: boolean
  elapsed_seconds: number
}

/** Shadow 候选（Gate 10）。字段与后端 _candidate_summary 一一对应。 */
export type FullLoadShadowCandidate = {
  strategy_id: string
  strategy_label?: string
  order?: string
  slot_mode?: string
  seed?: number | null
  slot_seeds?: number[] | null
  allocation_source?: 'group_level' | 'package_level' | 'baseline'
  /** balance = 均衡装载（历史）；largest_first = 大柜优先（混合柜型必需）。 */
  fill_mode?: 'balance' | 'largest_first'
  reused_production_result?: boolean
  integrity?: 'OK' | 'GROUP_SPLIT'
  group_integrity?: {
    split_count: number
    split_groups?: Array<{ stack_group_id: string; cargo_ids: string[]; slots: number[] }>
  }
  placed: number
  total: number
  volume_m3: number
  per_bin: Array<{
    slot: number
    container_code: string | null
    placed: number
    count: number
    volume_m3: number
    volume_utilization: number | null
    unplaced: string[]
    unplaced_detail: Array<{ cargo_id: string; code: string | null; reason: string | null }>
  }>
  lowest_utilization?: number | null
  unplaced: string[]
  unplaced_detail: Array<{ cargo_id: string; code: string | null; reason: string | null }>
  hard_error_codes: string[]
  customer_error_codes: string[]
  blocking_violations: number
  evidence_codes?: string[]
  delivery_eligible: boolean
  elapsed_seconds?: number | null
  evaluated_allocations?: number
  truncated_by_budget?: boolean
  score?: number | null
}

export async function fetchFullLoadProfiles(): Promise<FullLoadProfile[]> {
  const data = await client.get<{ profiles: FullLoadProfile[] }>(
    '/loading/simple-packing/full-load/profiles')
  return data.profiles
}

export interface FullLoadSolvePayload {
  packages: Record<string, unknown>[]
  profile_id: string
  container_codes: string[]
  /** 逐柜规格；自定义柜型通过 overrides 传给求解器，不修改内置预设。 */
  slots?: Array<{ code: string; label?: string; overrides?: Record<string, unknown> }>
  detected_company?: string | null
  profile_confirmed?: boolean
  options?: Record<string, unknown>
  rows?: Record<string, unknown>[]
}

export async function solveFullLoad(payload: FullLoadSolvePayload): Promise<FullLoadResult> {
  // Gate 10: 这个端点现在一次请求里要跑「生产求解 + 多策略 Shadow」两段。
  // 生产段本身在慢单上已经要 30–45s（40GP×1 实测约 31s，3×20GP 约 41s），
  // 60s 的默认超时在加 Shadow 之前就已经贴着上限。这里单独放宽到 180s；
  // 服务端另有自己的时间天花板（shadow.deadline_seconds，默认 55s），
  // 所以放宽客户端不会让请求真的跑满 180s。
  return client.post('/loading/simple-packing/full-load/solve', payload,
    { timeout: 180_000 })
}

/* ------------------------------------------------------------------ *
 * Gate Z6 · 多方案候选（FIXED / PREFERRED / FLEXIBLE）
 *
 * 每个候选都由服务端独立调用一次生产求解 + 生产 Validator 产生。
 * `payload` 是"选中该候选后用作当前方案"的完整快照，前端不得自行拼装坐标。
 * ------------------------------------------------------------------ */
export type MultiPlanMode = 'FIXED' | 'PREFERRED' | 'FLEXIBLE'

export interface MultiPlanPayload {
  packages: Record<string, unknown>[]
  profile_id: string
  fixed_codes: string[]
  mode: MultiPlanMode
  allowed_codes?: string[]
  min_count?: number | null
  max_count?: number | null
  allow_mix?: boolean
  allow_add_count?: boolean
  max_candidates?: number
  slots?: Array<{ code: string; label?: string; overrides?: Record<string, unknown> }>
  detected_company?: string | null
  profile_confirmed?: boolean
  rows?: Record<string, unknown>[]
  options?: Record<string, unknown>
  deadline_seconds?: number
  per_candidate_seconds?: number
}

export interface MultiPlanFailureCategory {
  category: string
  label: string
  codes: string[]
}

export interface MultiPlanCandidate {
  candidate_id: string | null
  rank?: number
  composition: {
    codes: string[]
    label: string
    is_original: boolean
    deviation_cost: number
  }
  container_count: number
  placed: number
  total: number
  unplaced: number
  completeness: number | null
  occupy_m3?: number
  container_volume_m3?: number | null
  volume_utilisation_pct?: number | null
  total_mass_kg?: number | null
  blocking_violations?: number
  hard_error_codes?: string[]
  customer_error_codes?: string[]
  evidence_codes?: string[]
  delivery_eligible?: boolean
  validator_passed: boolean
  allocation_signature?: string | null
  placement_signature?: string | null
  per_bin: Array<{
    slot: number; code: string | null; placed: number; count: number
    volume_m3?: number; unplaced: number; blocking_errors: string[]
  }>
  unplaced_detail?: Array<{ cargo_id: string; code?: string | null
    reason?: string | null; slot?: number }>
  failures: {
    categories: MultiPlanFailureCategory[]
    blocking_codes: string[]
    unplaced_codes: string[]
    truncated: boolean
  }
  truncated_by_budget: boolean
  elapsed_seconds: number
  score?: { parts: Record<string, number>; imbalance: number
    sort_key: number[]; rationale: string }
  error?: string
  stopped?: boolean
  stop_reason?: string
  payload?: Record<string, unknown>
}

export interface MultiPlanResult {
  module: string
  module_version: string
  generated_at: string
  constraint: Record<string, unknown>
  search: {
    deadline_seconds: number
    per_candidate_seconds: number
    compositions_planned: number
    compositions_evaluated: number
    skipped_by_budget: Array<{ codes: string[]; label: string; reason: string }>
    duplicates_removed: Array<{ codes: string[]; label: string; duplicate_of: string }>
    budget_exhausted: boolean
    elapsed_seconds: number
  }
  strict_candidate: MultiPlanCandidate | null
  candidates: MultiPlanCandidate[]
  failed_candidates: MultiPlanCandidate[]
  summary: {
    strict_complete: boolean
    strict_placed: number | null
    strict_total: number | null
    strict_unplaced: number | null
    strict_failure_categories: string[]
    alternatives_allowed: boolean
    candidate_count: number
    validated_candidate_count: number
    complete_candidate_count: number
    complete_validated_candidate_count: number
    best_candidate_id: string | null
    best_by_placement_id: string | null
    best_by_placement_placed: number | null
    binding_bottleneck: {
      category: string; label: string; appeared_in_candidates: number
      candidate_count: number; distinct_container_counts: number[]
      authorised_max_count: number; reached_authorised_ceiling: boolean
      message: string
    } | null
    recommendation: { code: string; message: string }
    requires_user_confirmation: boolean
  }
  notes: string[]
}

export async function generateMultiPlan(payload: MultiPlanPayload): Promise<MultiPlanResult> {
  // 一个组合一次整票求解，多组合串行；客户端必须给足时间，服务端另有
  // deadline_seconds 兜底（默认 60s），超出的组合会登记为预算耗尽。
  return client.post('/loading/simple-packing/full-load/multi-plan', payload,
    { timeout: 240_000 })
}

/** V3.5 拖放补装：主动位置搜索。鼠标坐标仅作偏好区域，最终坐标由求解器真实落位给出。 */
export interface PlacementSearchPayload {
  packages: Record<string, unknown>[]
  cargo_id: string
  slot: number
  profile_id: string
  container_codes: string[]
  slots?: Array<{ code: string; label?: string; overrides?: Record<string, unknown> }>
  rows?: Record<string, unknown>[]
  detected_company?: string | null
  profile_confirmed?: boolean
  preferred_point?: [number, number, number]
}

export interface PlacementCandidate {
  x: number; y: number; z: number
  length_mm: number; width_mm: number; height_mm: number
  rotated: boolean; tier: number; support_below: string[]; mass_kg: number | null
  distance_to_preferred_mm: number
  source: string
}

export interface PlacementSearchResult {
  status: 'LEGAL' | 'EXCEPTION' | 'REJECTED'
  reason?: string
  cargo_id: string
  slot: number
  code: string
  candidates?: PlacementCandidate[]
  validator?: {
    hard_error_codes: string[]
    customer_error_codes: string[]
    note: string
  }
  detail?: string
  unplaced_ids?: string[]
  plan_hash?: string
  note?: string
}

export async function searchPlacement(payload: PlacementSearchPayload): Promise<PlacementSearchResult> {
  return client.post('/loading/simple-packing/full-load/search-placement', payload)
}

/**
 * 用同一份求解结果导出 PDF，不重新求解。
 *
 * `captures` 是**浏览器实时渲染的 JPEG dataURL**，键为视角名（iso/top/front/side）。
 * 它是可选段，但调用方应当**总是显式传**（哪怕截图为空）：
 *   · 传 `{ images: {}, slot }` → 后端知道"这台机器截不出图"，会印一页缺图说明
 *     并写原因，报告不会假装没有实景图这回事；
 *   · 完全不带该参数（老调用方）→ 后端保持原格式，不新增任何页。
 * `slot` 是被截的那一柜（报告标题要写"柜 N"，多柜时说明其余柜位未截）。
 */
export async function downloadFullLoadPdf(
  result: FullLoadResult, fileName?: string,
  captures?: FullLoadCaptures, reportName?: string,
): Promise<void> {
  const body = buildFullLoadPdfBody(result, fileName ?? null, captures ?? null, reportName)
  const { blob, filename } = await client.blob('/loading/simple-packing/full-load/export-pdf', body)
  await saveDownload(blob, filename, reportFileName(reportName, '满载寻优报告'))
}

/** V3.5.1 Gate 5：正式 Plan 生命周期（append-only；前端不自行拼状态）。 */
export type V351PlanRecord = {
  id: string
  case_key: string
  revision: number
  state: 'AUTO_PLAN' | 'DRAFT_PLAN' | 'VALIDATED_PLAN' | 'CONFIRMED_PLAN' | 'ARCHIVED_PLAN'
  plan_hash: string
  previous_hash: string | null
  parent_id: string | null
  snapshot: Record<string, unknown>
  validation: Record<string, unknown> | null
  operator: string | null
  note: string | null
  /** Gate 1: which operation produced this version (AUTO/DRAFT/UNDO/REDO/...). */
  op?: string | null
  operation_id?: string | null
  /** Server capability bits — never inferred from "history is non-empty". */
  can_undo?: boolean
  can_redo?: boolean
  delivery_eligible: boolean
  created_at: string | null
  /** V3.7：服务端现算的真实计数（per_bin.unplaced 每柜重复列同一批，
   *  前端绝不能自己把 unplaced 求和）。 */
  summary?: {
    total_packages: number
    placed_packages: number
    unplaced_packages: string[]
    unplaced_count: number
    per_bin: Array<{ slot: number; code: string | null; placed: number
      volume_m3: number; mass_kg: number; stack_height_mm: number }>
    slot_count: number
  }
}

export async function createV351Plan(payload: {
  case_key: string
  snapshot: Record<string, unknown>
  /** Gate 1: the cargo master + slots the solve used, stored inside the hash. */
  packages?: Record<string, unknown>[]
  slots?: Array<Record<string, unknown>>
  algorithm?: string
  solver_version?: string
  rule_version?: string
  container_version?: string
  operator?: string
  note?: string
  /** V3.7 P0-6：本次求解锚定的解析会话。带上后服务端会核对货物摘要，
   *  件数/尺寸被改动会以 PARSE_DIGEST_MISMATCH 拒绝写入。 */
  parse_session_id?: string | null
  /** 人工在解析后修正过货物（如改重量）时为 true，服务端据此把差异
   *  记录成「已修改」而不是当作解析结果。 */
  edited_after_parse?: boolean
}): Promise<V351PlanRecord> {
  return client.post('/loading/simple-packing/v351/plans', payload)
}

/** Gate 1：服务端从权威 Plan 重算一次人工落位，客户端只提交目标位姿。 */
export async function confirmPlacement(
  planId: string,
  payload: {
    operation_id: string
    expected_plan_hash: string
    cargo_id: string
    physical_package_id?: string
    slot: number
    x: number
    y: number
    z: number
    rotated: boolean
    operator?: string
    note?: string
    /** V3.7 人工装柜：允许写入「物理通过、客户规则暂时未满足」的中间态。
     *  只影响 customer 码；HARD/PHYSICAL 任何情况都拒绝。默认 false。 */
    allow_conditional?: boolean
  },
): Promise<V351PlanRecord & { placement?: Record<string, unknown>; verdict?: Record<string, unknown>
  conditional?: boolean; pending_customer_codes?: string[] }> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/placements/confirm`, payload)
}

/** Gate 1R：服务端原子移动（同柜/跨柜同一路径）。客户端只提交目标位姿。 */
export async function moveV351Placement(
  planId: string,
  payload: {
    operation_id: string
    expected_plan_hash: string
    cargo_id: string
    from_slot?: number
    to_slot: number
    x: number
    y: number
    z: number
    rotated: boolean
    operator?: string
    note?: string
    allow_conditional?: boolean
  },
): Promise<V351PlanRecord & { verdict?: Record<string, unknown>
  conditional?: boolean; pending_customer_codes?: string[] }> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/placements/move`, payload)
}

/** 非写入预览：同一个 Validator 给结论，但不产生任何版本。 */
export async function previewV351Placement(
  planId: string,
  payload: {
    cargo_id: string
    slot: number
    x: number
    y: number
    z: number
    rotated: boolean
    expected_plan_hash?: string
  },
): Promise<{
  written: boolean
  verdict: Record<string, unknown>
  coord?: Record<string, unknown> | null
  legal?: unknown
}> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/placements/preview`, payload)
}

export async function createV351Draft(
  planId: string,
  payload: { snapshot: Record<string, unknown>; expected_plan_hash: string; operator?: string; note?: string },
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/draft`, payload)
}

/** Server recomputes the verdict; any `validation` sent is ignored (Gate 1). */
export async function validateV351Plan(
  planId: string, payload: { operator?: string } = {},
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/validate`, payload)
}

export async function confirmV351Plan(
  planId: string, payload: { operator?: string; note?: string },
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/confirm`, payload)
}

// ---------------------------------------------------------------------------
// 柜型切换（人工装柜）
//
// 柜型是快照里的真数据（container_slots[].code + 内部尺寸），Validator 读的
// 就是它，所以切换必须是一次真正的方案变更，而不是前端 state。先 dry_run
// 预检（只算不写），用户确认后再落一个 append-only 新版本。
// ---------------------------------------------------------------------------

export type ContainerSwitchViolation = {
  slot: number
  cargo_id?: string
  code: string
  severity: 'blocking' | 'advisory' | string
  axis?: string
  overshoot_mm?: number
  overshoot_kg?: number
  detail: string
}

export type ContainerSwitchPreview = {
  dry_run: true
  feasible: boolean
  changes: Array<{
    slot: number
    from: string
    to: string
    name?: string
    interior: {
      length_mm: number; width_mm: number; height_mm: number
      door_height_mm?: number; door_width_mm?: number
    }
  }>
  violations: ContainerSwitchViolation[]
  blocking: ContainerSwitchViolation[]
  advisory: ContainerSwitchViolation[]
  counts: { slots_changed: number; blocking: number; advisory: number; cargo_affected: number }
  message: string
  current_plan_hash: string
}

export type ContainerSwitchResult = V351PlanRecord & {
  switch?: Omit<ContainerSwitchPreview, 'dry_run' | 'message'>
  verdict?: Record<string, unknown>
}

/** 预检：新柜型下已装货物还能不能待住（只算不写）。 */
export async function previewContainerSwitch(
  planId: string,
  payload: {
    operation_id: string
    expected_plan_hash: string
    slots: Array<{ slot: number; code: string }>
    operator?: string
  },
): Promise<ContainerSwitchPreview> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/container-type`,
    { ...payload, dry_run: true })
}

/** 落库：追加一个使用新柜型的新版本（坐标原样保留）。 */
export async function switchContainerType(
  planId: string,
  payload: {
    operation_id: string
    expected_plan_hash: string
    slots: Array<{ slot: number; code: string }>
    operator?: string
    note?: string
    /** 预检判为不可行时是否仍然写入（必须在界面上明确告知用户）。 */
    allow_infeasible?: boolean
  },
): Promise<ContainerSwitchResult> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/container-type`,
    { ...payload, dry_run: false })
}

// ---------------------------------------------------------------------------
// 三维物理操控实验室 · 业务校验（dry-run）
//
// 实验室的物理落地只证明"站得住"。这里把实验布局交给**正式 Validator** 判
// G.W./层数/客户 HARD，服务端不写库、不追加版本。返回三态，UNKNOWN 不等于通过。
// ---------------------------------------------------------------------------

export type LabValidatePayload = {
  slot: number
  //: 只送位姿；尺寸、重量、支撑由服务端按货物主数据重算。
  placements: Array<{
    cargo_id: string; x: number; y: number; z: number; rotated?: boolean
  }>
  /** 实验会话基于的 Plan 版本；不匹配时服务端标 stale，界面据此要求重进。 */
  expected_plan_hash?: string
}

export async function validateLabLayout(
  planId: string, payload: LabValidatePayload,
): Promise<import('../components/loading3d/lab/labBusiness').LabBusinessVerdict> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/lab-validate`, payload)
}

/**
 * 实验室会话 → PDF 装箱报告。
 *
 * 走 `client.blob`：失败时后端返回的是 422 JSON，而 blob 拦截器会把响应体
 * 重新读成文本再解析，用户看到的是"快照结构版本不支持"这种能改的话，不是
 * 一句 "Request failed with status code 422"。
 *
 * `images` 是浏览器实时渲染的 PNG dataURL，服务端不重绘、不伪造；缺图时
 * 报告照出，但页面上会明写"缺少实景图"。
 */
export async function exportLabPdf(
  planId: string,
  payload: import('../components/loading3d/lab/labExport').LabPdfRequest,
): Promise<{ blob: Blob; filename: string | null }> {
  return client.blob(`/loading/simple-packing/v351/plans/${planId}/lab-report.pdf`, payload)
}

export async function archiveV351Plan(
  planId: string, payload: { operator?: string } = {},
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/archive`, payload)
}

export async function undoV351Plan(
  planId: string, payload: { operator?: string } = {},
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/undo`, payload)
}

export async function redoV351Plan(
  planId: string, payload: { operator?: string } = {},
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/redo`, payload)
}

export async function restoreV351Plan(
  planId: string, payload: { operator?: string } = {},
): Promise<V351PlanRecord> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/restore`, payload)
}

export async function fetchV351Plan(planId: string): Promise<V351PlanRecord> {
  return client.get(`/loading/simple-packing/v351/plans/${planId}`)
}

// ---------------------------------------------------------------------------
// V3.7 — 人工自主装柜（空柜起步，不经过求解器）

export type ManualPlanCreated = V351PlanRecord & {
  manual: {
    mode: 'MANUAL'
    summary: NonNullable<V351PlanRecord['summary']>
    quality_gate: Record<string, unknown> | null
    unplaceable: Array<{ cargo_id: string; reason: string }>
    slots: Array<{ slot: number; code: string; interior: Record<string, unknown> }>
  }
}

/**
 * 从空柜创建人工方案：服务端把全部物理包装放进共享未装池，不生成任何坐标。
 * 货物主数据必须来自服务端解析会话，所以人工入口不降低任何算术可信度。
 */
export async function createManualV351Plan(payload: {
  case_key: string
  parse_session_id: string
  slots: Array<{ code: string; overrides?: Record<string, unknown> }>
  profile_id: string
  operator?: string
  note?: string
}): Promise<ManualPlanCreated> {
  return client.post('/loading/simple-packing/v351/manual-plans', payload)
}

/** 增删空柜位：服务端检查箱内货物并追加新版本，前端不能改快照。 */
export async function editPlanContainerSlot(planId: string, payload: {
  operation_id: string
  expected_plan_hash: string
  action: 'add' | 'remove'
  code?: string | null
  slot?: number | null
  operator?: string
  note?: string
}): Promise<V351PlanRecord> {
  return client.post(
    `/loading/simple-packing/v351/plans/${encodeURIComponent(planId)}/container-slots`,
    payload)
}

/**
 * 智能装箱工作站动态报告：服务端按 plan_id 读取同一份最终快照并逐柜展开。
 * 浏览器只提交身份和报告名，不能提交快照、坐标或 Validator 结果。
 */
export async function downloadWorkstationPdf(payload: {
  plan_id: string
  file_name?: string | null
  report_name?: string | null
  version?: 'client' | 'internal'
  allow_preview?: boolean
}): Promise<void> {
  const { blob, filename } = await client.blob('/loading/simple-packing/workstation/export-pdf', payload)
  await saveDownload(blob, filename, '工作站装箱报告.pdf')
}

/** 手动录入货物：服务端按标准包模型校验后写入同一份解析会话账本。 */
export async function createManualParseSession(payload: {
  packages: Array<Record<string, unknown>>
  reason: string
  operator?: string
}): Promise<{
  parse_session_id: string
  current_digest: string
  amendment_count: number
  file_sha256: string
  parser_version: string
  packages: SimplePackage[]
  reason: string
  operator: string
}> {
  return client.post('/loading/simple-packing/v351/manual-parse-sessions', payload)
}

/** add / update / remove 都走服务端 append-only amendment，禁止客户端自改 digest。 */
export async function recordParseAmendment(sessionId: string, payload: {
  package_id: string
  op: 'add' | 'update' | 'remove'
  changes: Record<string, unknown>
  reason: string
  operator?: string
}): Promise<{
  package_id: string
  op: string
  previous_digest: string
  current_digest: string
  amendment_count: number
  packages: SimplePackage[]
}> {
  return client.post(
    `/loading/simple-packing/v351/parse-sessions/${encodeURIComponent(sessionId)}/amendments`,
    payload)
}

/** 撤回一件已落位货物，回到共享未装池（原子编辑 + 独立复核 + 追加版本）。 */
export async function unplaceV351Cargo(
  planId: string,
  payload: { operation_id: string; expected_plan_hash: string; cargo_id: string
    operator?: string; note?: string },
): Promise<V351PlanRecord & { unplaced_from_slot?: number }> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/placements/unplace`, payload)
}

/**
 * 导出带**真实 3D 渲染图**的 PDF：图片来自当前 Plan 快照的实际渲染，
 * 任一柜渲染失败服务端会 422 指出柜号与视角，不会退回纯文字 PDF。
 */
export async function downloadV351Manual3DReport(
  planId: string,
  payload: { title?: string; file_name?: string; width?: number; height?: number
    /** 用户自填的报告名；给了它文件名与页眉标题都用这个名字。 */
    report_name?: string } = {},
): Promise<void> {
  const { blob, filename } = await client.blob(
    `/loading/simple-packing/v351/plans/${planId}/report-3d`, payload)
  await saveDownload(blob, filename,
    reportFileName(payload.report_name, payload.file_name || '人工装柜3D报告'))
}

export async function fetchV351History(caseKey: string): Promise<{
  case_key: string
  version_count: number
  versions: Array<Record<string, unknown>>
}> {
  return client.get('/loading/simple-packing/v351/history', { params: { case_key: caseKey } })
}

/** V3.5.1 Gate 6：两版报告共用同一冻结快照，导出不重新求解。 */
export async function downloadV351EngineeringReport(
  frozen: Record<string, unknown>, kind: 'client' | 'internal', fileName?: string,
  scenes?: Record<string, Record<string, string>> | null,
  reportName?: string,
): Promise<void> {
  const { blob, filename } = await client.blob(
    `/loading/simple-packing/v351/report/${kind}`,
    buildEngineeringPdfBody(frozen, fileName ?? null, scenes, reportName))
  await saveDownload(blob, filename,
    reportFileName(reportName, kind === 'client' ? '客户展示版' : '内部工程版'))
}

export async function downloadLoadingGuidePdf(
  result: FullLoadResult, fileName?: string, reportName?: string,
): Promise<void> {
  const { blob, filename } = await client.blob('/loading/simple-packing/full-load/export-guide-pdf', {
    result, file_name: fileName ?? null, report_name: reportName ?? null,
  })
  await saveDownload(blob, filename, reportFileName(reportName, '现场装柜指导'))
}

// ---------------------------------------------------------------------------
// 导入页列识别（名称 / 尺寸 / 毛重 / 数量）
// ---------------------------------------------------------------------------

export type DetectedColumn = {
  field: string
  column: string
  header: string
  confidence: number
}

export type DetectedSheet = {
  sheet: string
  header_row: number | null
  score: number | null
  all_fields: Array<{ field: string; column: string; header: string }>
  four_columns: Record<'name' | 'size' | 'weight' | 'quantity', DetectedColumn[]>
}

export async function detectSimpleColumns(file: File): Promise<{
  file_name: string
  detected_company?: string | null
  sheets: DetectedSheet[]
  note: string
}> {
  return client.upload('/loading/simple-packing/detect-columns', file)
}

/** 上传并按用户确认的四列映射解析。 */
export async function parseSimpleWorkbookWithColumns(
  file: File,
  columnMapping: Record<string, string>,
  selectedSheet?: string | null,
): Promise<SimpleParseResult> {
  const fields: Record<string, string> = {
    column_mapping: JSON.stringify(columnMapping),
  }
  if (selectedSheet) fields.selected_sheet = selectedSheet
  return client.upload<SimpleParseResult>('/loading/simple-packing/parse', file, { fields })
}

// ---------------------------------------------------------------------------
// Gate V4.1-D · 实验室草稿（Lab Draft）
//
// 草稿是实验室工作副本，不是正式 Plan。保存/恢复都必须带 plan 身份校验；
// 服务端只在 CLEAN 时才返回 snapshot，冲突时前端保留当前操作状态并提示。
// ---------------------------------------------------------------------------

export type LabDraftSummary = {
  id: string
  plan_id: string
  label: string | null
  plan_hash: string | null
  plan_revision: number | null
  created_at: string | null
  updated_at: string | null
}

export type LabDraftIdentity = {
  status: 'CLEAN' | 'CONFLICT' | 'UNKNOWN'
  reasons?: string[]
  [key: string]: unknown
}

export type LabDraftSaved = LabDraftSummary & { identity_at_save: LabDraftIdentity }

export async function saveLabDraft(payload: {
  plan_id: string
  plan_hash: string
  plan_revision?: number | null
  snapshot: Record<string, unknown>
  label?: string | null
}): Promise<LabDraftSaved> {
  return client.post('/loading/simple-packing/v351/lab-drafts', payload)
}

export async function listLabDrafts(planId: string): Promise<{
  plan_id: string
  drafts: LabDraftSummary[]
}> {
  return client.get('/loading/simple-packing/v351/lab-drafts', { params: { plan_id: planId } })
}

export async function restoreLabDraft(draftId: string): Promise<{
  id: string
  plan_id: string
  label: string | null
  identity: LabDraftIdentity
  snapshot: Record<string, unknown> | null
  restore_allowed: boolean
}> {
  return client.get(`/loading/simple-packing/v351/lab-drafts/${draftId}`)
}

export async function deleteLabDraft(draftId: string): Promise<{ deleted: string }> {
  return client.delete(`/loading/simple-packing/v351/lab-drafts/${draftId}`)
}

/** W2: 共享服务端顺序草稿模拟（dry-run 不写库；与正式提交共用同一逻辑）。 */
export interface DraftBatchOperation {
  op_id: string
  type: 'PLACE' | 'MOVE' | 'ROTATE' | 'UNPLACE' | 'SETTLE'
  cargo_id: string
  slot?: number
  from_slot?: number | null
  x?: number
  y?: number
  z?: number
  rotated?: boolean
}

export interface DraftBatchPayload {
  operation_id: string
  expected_plan_hash: string
  operations: DraftBatchOperation[]
  operator?: string
  note?: string
  allow_conditional?: boolean
}

export async function previewV351DraftBatch(
  planId: string,
  payload: DraftBatchPayload,
): Promise<{
  dry_run: true
  plan_id: string
  parent_plan_hash: string
  candidate_plan_hash: string
  operation_id: string
  verdict: Record<string, unknown>
  step_results: Array<Record<string, unknown>>
  unsupported: string[]
  operations_count: number
}> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/draft-batch/preview`, payload)
}

export async function commitV351DraftBatch(
  planId: string,
  payload: DraftBatchPayload,
): Promise<V351PlanRecord & {
  dry_run: false
  replayed: boolean
  operation_id: string
  verdict: Record<string, unknown>
  step_results: Array<Record<string, unknown>>
  unsupported: string[]
  operations_count: number
}> {
  return client.post(`/loading/simple-packing/v351/plans/${planId}/draft-batch/commit`, payload)
}
