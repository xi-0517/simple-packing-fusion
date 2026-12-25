import client from './client'

/**
 * Shapes returned by the multi-container loading endpoints.
 *
 * `POST /loading/excel/import` (with a customer profile) and
 * `POST /loading/customer-profiles/{id}/plan` both return `MultiContainerPlan`.
 * The per-container entries are the same canonical plan object the single-box
 * `/loading/solve` returns, so the planner can render one of them without any
 * translation step.
 */

export type ScoreObjective = {
  satisfied: boolean
  detail: string
  label: string
}

export type ContainerScore = {
  container_label: string
  container_code: string
  status: string
  placed_count: number
  floor_area_m2: number
  floor_used_m2: number
  floor_utilization: number
  cargo_volume_m3: number
  volume_utilization: number
  mass_kg: number
  payload_kg: number
  payload_usage: number
  max_height_mm: number
  stack_count: number
  layers: number
  cg_offset_x_mm: number | null
  cg_offset_y_mm: number | null
  color_groups: string[]
  heavy_bottom: boolean
  unplaced_count: number
}

export type MultiScoring = {
  score: number
  score_parts: {
    placed_packages?: number
    objectives?: number
    floor_utilization?: number
    mass_balance?: number
  }
  placed_count: number
  package_count: number
  container_count: number
  objectives: Record<string, ScoreObjective>
  colour_splits: Record<string, string[]>
  mass_spread_kg: number
  mass_mean_kg: number
  floor_utilization_avg: number
  containers: ContainerScore[]
}

export type AllocationStep = {
  color_group: string | null
  package_count: number
  chosen: string
  candidates?: string[]
  reason?: string
}

/**
 * Dimensions a single container position is allowed to carry.
 *
 * Only keys the operator actually edited are sent; an empty object means "the
 * built-in preset for this code".  The backend restricts this to the box itself
 * (`DIMENSION_KEYS` in `container_slots.py`), so nothing here can rewrite a
 * preset or a provenance field.
 */
export type SlotOverride = {
  internal_length_mm?: number
  internal_width_mm?: number
  internal_height_mm?: number
  corner_height_mm?: number | null
  corner_height_is_approximate?: boolean
  door_width_mm?: number
  door_height_mm?: number
  max_payload_kg?: number
  floor_load_kg_per_m2?: number | null
  container_type?: string
}

/** Where a slot's dimensions came from. */
export type SlotSource = 'preset' | 'template' | 'custom'

/** What the planner sends for one container position. */
export type SlotSpecInput = {
  code: string
  overrides?: SlotOverride
  source?: SlotSource
  template_id?: string | null
  template_name?: string | null
}

/** What the engine reports back for one container position after resolving it. */
export type SlotSummary = {
  label: string
  slot_index: number
  code: string
  container_type: string
  internal_length_mm: number
  internal_width_mm: number
  internal_height_mm: number
  corner_height_mm: number | null
  corner_height_is_approximate: boolean
  corner_height_geometry: {
    corner_height_mm: number | null
    internal_height_mm: number
    applies_to: string
    is_uniform_height_limit: boolean
    is_approximate: boolean
    description: string
  }
  max_payload_kg: number
  capacity_m3: number
  source: string
  template_id: string | null
  template_name: string | null
  overrides: SlotOverride
  is_preset: boolean
  spec_version: string
}

/**
 * Backend receipt for one requested container position.
 *
 * It carries the resolved geometry as well as the outcome, so the page shows the
 * dimensions that were actually solved instead of re-deriving them from the
 * preset — which would disagree the moment a slot overrides one.
 */
export type ContainerSlotReceipt = SlotSummary & {
  used: boolean
  status: string | null
  placed_count: number
  volume_utilization?: number | null
  occupied_length_mm?: number | null
  remaining_length_mm?: number | null
  max_loaded_height_mm?: number | null
  total_mass_kg?: number | null
}

/** The slot spec as the engine normalised it (what was actually sent). */
export type SlotSpecReceipt = {
  slot_index: number
  label: string
  code: string
  overrides: SlotOverride
  source: string
  template_id: string | null
  template_name: string | null
}

/** One canonical container plan; structure matches LoadingPlanner's `Plan`. */
export type ContainerPlan = Record<string, unknown> & {
  container_label?: string
  container_code?: string
  status?: string
  summary?: { placed_count?: number; unplaced_count?: number; strategy_code?: string | null }
  strategy?: { strategy_code?: string } | null
  surplus?: SurplusReport
  centring?: { applied?: boolean; dx_mm?: number; dy_mm?: number; method?: string }
}

export type SurplusReport = {
  occupied?: {
    length_mm?: number
    width_mm?: number
    max_height_mm?: number
    bounding_area_m2?: number
  }
  free?: {
    length_mm?: number
    width_mm?: number
    height_mm?: number
    floor_area_m2?: number
    largest_free_rectangle?: {
      length_mm?: number
      width_mm?: number
      area_m2?: number
      x_mm?: number
      y_mm?: number
    } | null
    gaps_mm?: Record<string, number>
  }
  floor_utilization?: number
  height_ceiling_mm?: number | null
  ceiling_source?: string
  estimate?: {
    kind?: string
    resolution_mm?: number
    caveat?: string
  }
}

export type MultiContainerPlan = {
  ok: boolean
  containers: ContainerPlan[]
  /** Conditions selected for this run; null/absent = none sent. */
  conditions?: import('./conditions').AppliedCondition[] | null
  /** Which of those conditions actually ran in each box.  A plan-level echo
   * alone would make a C2-only condition look like it also ran in C1. */
  condition_scope?: Array<{ label: string; applied: string[]; run_total: number }> | null
  /** What the per-container quality check did and did not see. */
  quality_scope?: {
    rows_checked: number
    scope: string
    source_totals_compared: boolean
    row_level_checks_run: boolean
    note: string
  } | null
  strategy_code_source?: string | null
  condition_overrides?: Array<{ key: string; discarded: unknown; used: unknown }>
  /** One row per requested container, including the ones the engine left empty. */
  container_slots?: ContainerSlotReceipt[]
  /** The specs the engine resolved, echoed back for the slot editor. */
  slot_specs?: SlotSpecReceipt[]
  container_count: number
  requested_container_count: number
  placed_count: number
  package_count: number
  unplaced: Array<{ cargo_id?: string; reason?: string }>
  conflicts: Array<{ code?: string; message: string }>
  objectives?: string[]
  scoring?: MultiScoring
  score?: number
  score_parts?: MultiScoring['score_parts']
  allocation_trace?: AllocationStep[]
  profile_snapshot?: Record<string, unknown>
}

/** V3.1 dual-plan shadow evaluation (A: strict rules, B: approved-exception only). */
export type DualPlanKind = 'strict' | 'adjustment_evaluation'

export type DualPlanApproval = {
  exception_id: string
  category: 'A' | 'B' | 'C'
  title: string
  approval: Record<string, unknown>
  customer_approval_text: string
  approved: boolean
}

export type DualPlanRuleDiff = {
  rule_name: string
  original_value: unknown
  adjusted_value: unknown
  reason: string
  affected_cargo_ids: string[]
  affected_slots: string[]
  newly_loaded_cargo_ids: string[]
  layout_impact_cargo_ids: string[]
  required_customer_approval: string
  category: string
}

export type DualPlanSchemeStats = {
  total_cargo_count: number
  placed_count: number
  unplaced: string[]
  completeness: number
  container_count: number
  total_volume_m3: number
  total_gross_weight_kg: number
  per_container_placed: Record<string, number>
  per_container_remaining: Record<string, Record<string, unknown>>
  rule_diff_count: number
  safety: {
    geometry_valid: boolean
    physical_safety_ok: boolean
    evidence_sufficient: boolean
    delivery_eligible: boolean
  }
  elapsed_seconds: number
  status: string
  plan_hash: string
}

export type DualPlanResponse = {
  pair_id: string
  mode: string
  strict: Record<string, unknown>
  evaluation: Record<string, unknown>
  base_summaries: Record<string, { placed_count?: number; status?: string; unplaced?: string[] }>
  comparison: {
    scheme_a: DualPlanSchemeStats
    scheme_b: DualPlanSchemeStats
    newly_loaded_cargo_ids: string[]
    lost_cargo_ids: string[]
    coordinate_changed_cargo_ids: string[]
    rule_diff: DualPlanRuleDiff[]
    recommended_for_review: 'A' | 'B'
    note: string
  }
  verification: Record<string, Record<string, unknown>>
  applied_exceptions: DualPlanApproval[]
  rule_snapshots_equal: boolean
  original_rule_snapshot_hash: string
  adjusted_rule_snapshot_hash: string
}

export type DualPlanRequest = {
  rows?: Record<string, unknown>[]
  packages: Record<string, unknown>[]
  customer_id?: string | null
  profile_id?: string | null
  container_codes?: string[]
  slots?: Array<Record<string, unknown> | string>
  strategy_options?: Record<string, unknown> | null
  weight_audit?: Record<string, unknown> | null
  approved_exceptions?: Array<Record<string, unknown>>
  attempts?: number
  mode?: 'shadow'
}

export type DualPlanSaveResponse = {
  pair_id: string
  plans: Array<{
    plan_id: string
    plan_kind: DualPlanKind
    plan_hash: string
    status: string
    approval_status: string
  }>
  hashes_differ: boolean
  rule_snapshots_equal: boolean
  comparison: DualPlanResponse['comparison']
}

export async function solveDualPlan(payload: DualPlanRequest): Promise<DualPlanResponse> {
  return client.post<DualPlanResponse>('/loading/dual-plans/solve', payload, { timeout: 300000 })
}

export async function saveDualPlan(payload: DualPlanRequest & { name: string }): Promise<DualPlanSaveResponse> {
  return client.post<DualPlanSaveResponse>('/loading/dual-plans', payload, { timeout: 300000 })
}
