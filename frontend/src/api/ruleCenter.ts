/**
 * V4.4 业务规则中心 API 客户端。
 *
 * 规则集版本 append-only；所有编译状态与执行证据都由后端返回，前端不推断
 * “已生效”。REVIEW / UNSUPPORTED 规则必须由界面显式区分，不能显示为 ACTIVE。
 */
import client from './client'

export type RuleSeverity = 'HARD' | 'SOFT' | 'PREFERENCE'

export type ConditionLeaf = { field: string; op: string; value?: unknown }
export type ConditionGroup = {
  logic: 'AND' | 'OR'
  children: Array<ConditionLeaf | ConditionGroup>
}
export type RuleCondition = ConditionLeaf | ConditionGroup | null

export type RuleAction = { action: string; value?: unknown }

export type RuleDraft = {
  rule_id: string
  name: string
  description?: string
  severity: RuleSeverity
  priority: number
  enabled: boolean
  version?: string
  condition: RuleCondition
  actions: RuleAction[]
}

export type RuleSetContent = {
  name: string
  description?: string
  customer_name?: string
  container_codes: string[]
  enabled: boolean
  rules: RuleDraft[]
}

export type RuleActionCapability = {
  action: string
  effect: string
  frontend_configurable: boolean
  frontend_label: string
  value_kind: string
  compiler_supported: boolean
  solver_2d_support: string
  solver_3d_support: string
  validator_support: string
  notes: string
}

export type CapabilityMatrix = {
  capability_version: string
  verdicts: string[]
  actions: Record<string, RuleActionCapability>
  effects: Record<string, {
    compiler_supported: boolean
    solver_2d_support: string
    solver_3d_support: string
    validator_support: string
    notes: string
  }>
  frontend: {
    fields: Array<{ value: string; label: string }>
    operators: Array<{ value: string; label: string }>
    actions: Array<{ value: string; value_kind?: string; label?: string }>
    condition_groups: string[]
    severities: Array<{ value: string; label: string }>
    fields_known: string[]
    operators_known: string[]
  }
  policy: Record<string, unknown>
}

export type RuleStatusEntry = {
  rule_id: string
  name?: string
  severity?: string
  compiler_severity?: string
  status: 'ACTIVE' | 'PARTIAL' | 'REVIEW' | 'UNSUPPORTED' | 'DISABLED' | string
  effective: boolean
  reason?: string
  actions: RuleActionCapability[]
  diagnostics: Array<Record<string, unknown>>
  execution_evidence: {
    passed_to_solver?: boolean
    solver_options_keys?: string[]
    validator_constraints_keys?: string[]
    solver_2d_supported?: boolean
    solver_3d_supported?: boolean
    validator_supported?: boolean
    scope?: string
    note?: string
  }
}

export type RuleCompileResult = {
  rule_center_version: string
  compiler_version?: string
  rule_count: number
  active_rule_ids: string[]
  review_rule_ids: string[]
  unsupported_rule_ids: string[]
  disabled_rule_ids: string[]
  withheld_effects: string[]
  solver_options: Record<string, unknown>
  validator_constraints: Record<string, unknown>
  rule_statuses: RuleStatusEntry[]
  authority_note: string
}

export type RuleSetSummary = {
  id: string
  name: string
  description?: string
  customer_name?: string
  enabled: boolean
  current_version: number
  rule_count: number
  active_rule_count: number
  review_rule_count: number
  content_hash: string
  created_at?: string
  updated_at?: string
}

export type RuleVersionRow = {
  id: string
  version: number
  content_hash: string
  compile_status: string
  created_by?: string | null
  note?: string | null
  parent_version?: number | null
  created_at?: string | null
}

export type RuleTestSummary = {
  tested_packages: number
  active_rules: number
  review_rules: number
  solver_ran: boolean
  solver_passed: boolean
  solver_delivery_eligible: boolean
}

export type RuleSetDetail = {
  id: string
  name: string
  description?: string
  customer_name?: string | null
  enabled: boolean
  current_version: number
  created_by?: string | null
  created_at?: string | null
  updated_at?: string | null
  content: RuleSetContent
  content_hash: string
  compile: RuleCompileResult
  versions: RuleVersionRow[]
  test_runs: Array<{
    id: string
    version: number
    input_hash: string
    created_by?: string | null
    created_at?: string | null
    summary?: RuleTestSummary | null
  }>
  is_authoritative_plan: boolean
}

export type RuleTestResult = {
  ruleset_id: string
  version: number
  content_hash: string
  compiled: RuleCompileResult
  rule_results: Array<RuleStatusEntry & {
    matched_count?: number
    matched_ids?: string[]
    evaluation_errors?: string[]
  }>
  solver_run: null | {
    ran: boolean
    container_code?: string
    solver3d_version?: string
    attempts?: number
    legal_candidate_count?: number
    delivery_eligible_candidate_count?: number
    best_placed_count?: number
    best_unplaced_count?: number
    validator?: { passed?: boolean; status?: string; delivery_eligible?: boolean; fill_codes?: string[]; hard_error_codes?: string[] } | null
    constraints_passed?: Record<string, unknown>
    solver_options_received?: Record<string, unknown>
    solver_options_not_implemented?: string[]
    total_elapsed_s?: number
    error?: string
  }
  summary: RuleTestSummary
  authority_note: string
  test_run_id?: string
}

export async function fetchRuleCapabilities(): Promise<CapabilityMatrix> {
  return client.get<CapabilityMatrix>('/rule-center/capabilities')
}

export async function compileRulePreview(payload: RuleSetContent): Promise<{
  content: RuleSetContent
  compile: RuleCompileResult
}> {
  return client.post('/rule-center/compile-preview', payload)
}

export async function listRuleSets(): Promise<RuleSetSummary[]> {
  const data = await client.get<{ rule_sets: RuleSetSummary[] }>('/rule-center/rule-sets')
  return data.rule_sets ?? []
}

export async function createRuleSet(payload: RuleSetContent & { note?: string; operator?: string }): Promise<RuleSetDetail> {
  return client.post<RuleSetDetail>('/rule-center/rule-sets', payload)
}

export async function getRuleSet(id: string): Promise<RuleSetDetail> {
  return client.get<RuleSetDetail>(`/rule-center/rule-sets/${encodeURIComponent(id)}`)
}

export async function appendRuleSetVersion(
  id: string,
  payload: RuleSetContent & { note?: string; operator?: string },
): Promise<RuleSetDetail> {
  return client.post<RuleSetDetail>(`/rule-center/rule-sets/${encodeURIComponent(id)}/versions`, payload)
}

export async function setRuleSetEnabled(id: string, enabled: boolean): Promise<RuleSetDetail> {
  return client.post<RuleSetDetail>(`/rule-center/rule-sets/${encodeURIComponent(id)}/enabled`, { enabled })
}

export type RuleSetCompiled = {
  ruleset_id: string
  name: string
  customer_name?: string | null
  enabled: boolean
  current_version: number
  selected_version: number
  content_hash: string
  compile: RuleCompileResult
  is_authoritative_plan: boolean
}

/** V4.7 H1：规则集/指定版本的统一编译输出（Hybrid Solver 唯一规则入口）。 */
export async function fetchRuleSetCompiled(
  id: string,
  version?: number,
): Promise<RuleSetCompiled> {
  const qs = version === undefined ? '' : `?version=${encodeURIComponent(String(version))}`
  return client.get<RuleSetCompiled>(`/rule-center/rule-sets/${encodeURIComponent(id)}/compiled${qs}`)
}

export async function testRuleSet(
  id: string,
  payload: {
    packages: Array<Record<string, unknown>>
    container_code?: string
    run_solver?: boolean
    strategy?: string
    time_limit_s?: number
    max_attempts?: number
    operator?: string
  },
): Promise<RuleTestResult> {
  return client.post<RuleTestResult>(`/rule-center/rule-sets/${encodeURIComponent(id)}/test`, payload)
}

/** V5.2: selectable rule-block catalog (template cards with honest capability labels). */
export type RuleBlock = {
  block_id: string
  label: string
  description: string
  severity: 'HARD' | 'SOFT' | 'PREFERENCE'
  action: string
  value?: unknown
  condition?: RuleCondition
  category: string
  priority: number
  default_selected: boolean
  scope: string
  support_note: string
  capabilities: Record<string, string>
  /** V6 通用规则标签：关键词与诚实执行口径（PREFERENCE_SOLVER / SOLVER_CONSTRAINT / REVIEW_PARTIAL）。 */
  tags?: string[]
  enforcement?: string
  sample_rule: RuleDraft
}

export type RuleBlockCatalog = {
  block_catalog_version: string
  preference_ranking_version: string
  preference_effects: string[]
  blocks: RuleBlock[]
  authority_note: string
}

export async function fetchRuleBlocks(): Promise<RuleBlockCatalog> {
  return client.get<RuleBlockCatalog>('/rule-center/rule-blocks')
}

export async function compileRuleBlocks(payload: {
  block_ids: string[]
  name?: string
  container_codes?: string[]
}): Promise<{ content: RuleSetContent; compile: RuleCompileResult; is_authoritative_plan: boolean }> {
  return client.post('/rule-center/rule-blocks/compile', payload)
}
