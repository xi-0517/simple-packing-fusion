import client from './client'

/** CR-01 A — Rule Center V2 API client. */

export interface RuleV2View {
  id: string
  rule_id: string
  rule_version: number
  rule_name: string
  rule_domain: string
  rule_domain_label: string
  severity: 'HARD' | 'CONDITIONAL' | 'SOFT' | 'ADVISORY' | string
  status: 'DRAFT' | 'PROPOSED' | 'VALIDATED' | 'APPROVED' | 'DEPRECATED' | string
  applicability: Record<string, unknown>
  preconditions: Array<Record<string, unknown>>
  parameters: Record<string, unknown>
  definition: Record<string, unknown>
  source_type: string
  source_reference: string
  evidence: Array<Record<string, unknown>>
  effective_from?: string | null
  effective_until?: string | null
  approval_status: string
  override_policy: Record<string, unknown>
  implementation_status: 'IMPLEMENTED' | 'PARTIAL' | 'CATALOG_ONLY' | string
  created_by?: string | null
  content_hash: string
}

export interface RuleV2CatalogResponse {
  schema_version: string
  rule_domains: Array<{ key: string; label: string }>
  severities: string[]
  severity_rank: Record<string, number>
  statuses: string[]
  allowed_transitions: Record<string, string[]>
  source_types: string[]
  implementation_statuses: string[]
  rules: RuleV2View[]
  summary: {
    total_rules: number
    by_domain: Record<string, {
      label: string; total: number; approved: number; hard: number
      implemented: number; partial: number; catalog_only: number
    }>
    by_severity: Record<string, number>
    by_status: Record<string, number>
    implementation: Record<string, number>
    catalog_only_rules: string[]
  }
}

export interface ExpertEntryView {
  id: string
  title: string
  cargo_types: string[]
  scenario: string
  description: string
  recommended_action: string
  success_cases: Array<Record<string, unknown>>
  failure_cases: Array<Record<string, unknown>>
  evidence_refs: string[]
  status: string
  severity_hint: string
  confirmed_by?: string | null
  version: number
}

export interface RuleEvaluateResponse {
  status: 'OK' | 'CONDITIONAL' | 'CONFLICT' | 'VIOLATION' | string
  snapshot_hash: string
  rules: Array<{ rule_id: string; rule_version: number; severity: string; content_hash: string }>
  fired_rules: Array<{ rule_id: string; rule_version: number; content_hash: string }>
  outputs: {
    hard_constraints: Array<Record<string, unknown>>
    conditional_requirements: Array<Record<string, unknown>>
    optimization_objectives: Array<Record<string, unknown>>
    advisory_messages: Array<Record<string, unknown>>
    hard_violations: Array<Record<string, unknown>>
    conditional_flags: Array<Record<string, unknown>>
  }
  conflicts: Array<Record<string, unknown>>
  unknowns: Array<{ code: string; message?: string; rule_id?: string; cargo_id?: string }>
  snapshot_id?: string | null
  persisted: boolean
  is_authoritative: boolean
}

export async function fetchRuleV2Catalog(): Promise<RuleV2CatalogResponse> {
  return client.get('/rule-center/v2/catalog')
}

export async function createRuleV2(payload: Record<string, unknown>): Promise<RuleV2View> {
  return client.post('/rule-center/v2/rules', payload)
}

export async function transitionRuleV2(
  ruleId: string, newStatus: string, extra?: { version?: number; note?: string },
): Promise<RuleV2View> {
  return client.post(`/rule-center/v2/rules/${encodeURIComponent(ruleId)}/transition`, {
    new_status: newStatus, ...extra,
  })
}

export async function evaluateRuleV2(payload: {
  packages: Array<Record<string, unknown>>
  context?: Record<string, unknown>
  persist?: boolean
}): Promise<RuleEvaluateResponse> {
  return client.post('/rule-center/v2/evaluate', payload)
}

export async function listExperts(status?: string): Promise<{ entries: ExpertEntryView[] }> {
  return client.get('/rule-center/v2/experts', status ? { params: { status } } : undefined)
}

export async function createExpert(payload: {
  title: string; description: string; recommended_action?: string
  cargo_types?: string[]; evidence_refs?: string[]; severity_hint?: string
}): Promise<ExpertEntryView> {
  return client.post('/rule-center/v2/experts', payload)
}

export async function confirmExpert(entryId: string, payload: {
  confirmed_by: string; status?: string; evidence_refs?: string[]
}): Promise<ExpertEntryView> {
  return client.post(`/rule-center/v2/experts/${entryId}/confirm`, payload)
}

export async function promoteExpert(entryId: string, severity: string): Promise<ExpertEntryView> {
  return client.post(`/rule-center/v2/experts/${entryId}/promote`, { severity })
}
