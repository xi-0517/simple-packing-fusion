/**
 * V5.2 · Hybrid Solver experiment API client.
 *
 * Experimental chain only: results carry `is_authoritative_plan=false` and
 * never write a formal V351 Plan. Legality is decided by the shared production
 * Validator, not by the UI.
 */
import client from './client'

export type HybridCapabilities = {
  hybrid_version: string
  strategies: string[]
  destroy_operators: string[]
  datasets: string[]
  dataset_names?: string[]
  objective_layers: string[]
  candidate_pool: string[]
  preference_ranking_version: string
  preference_blocks: string[]
  authority_note: string
}

export type HybridDataset = {
  container_code: string
  packages: Array<Record<string, unknown>>
}

export type HybridPreferenceEvidence = {
  ranking_version: string
  layer: string
  scope: string
  authority_note: string
  active_rules: Array<Record<string, unknown>>
  baseline_top1_candidate_id?: string
  preference_top1_candidate_id?: string
  changed_top1?: boolean
  best_candidate_rule_evaluation?: Array<{
    rule_id: string
    action: string
    effect: string
    priority: number
    cost: number | null
    neutral: boolean
    evidence: Record<string, unknown>
  }>
  evaluated_candidate_count?: number
}

export type HybridCandidate = {
  candidate_id: string
  strategy: string
  placed_count: number
  unplaced: Array<Record<string, unknown>>
  metrics?: Record<string, unknown>
  validator?: Record<string, unknown>
  feasibility_tier?: string
  preference_cost?: number
  preference_details?: Array<Record<string, unknown>>
  rank?: unknown[]
  protected_2d_baseline?: boolean
  candidate_provenance?: Record<string, unknown>
}

export type HybridSolveResult = {
  module: string
  hybrid_version: string
  solver3d_version: string
  strategy: string
  container_code: string
  package_count: number
  budget_s: number
  elapsed_s: number
  seed: Record<string, unknown>
  ruleset: {
    ruleset_id?: string
    name?: string
    active_rule_ids?: string[]
    review_rule_ids?: string[]
    unsupported_rule_ids?: string[]
    disabled_rule_ids?: string[]
    solver_options?: Record<string, unknown>
    validator_constraints?: Record<string, unknown>
    execution_evidence?: { note?: string; [key: string]: unknown }
  } | null
  summary: {
    placed: number
    total: number
    completion_rate: number
    unplaced_codes: string[]
    floor_utilization?: number
    volume_utilization?: number
    validator_status?: string
    validator_passed?: boolean
    hard_error_codes?: string[]
    customer_error_codes?: string[]
    delivery_eligible?: boolean
    legal_candidate_count: number
    elapsed_s: number
  }
  best: Record<string, unknown> | null
  candidate_pool: {
    legal_unique_count: number
    rejected_count: number
    strategy_candidate_counts: Record<string, number>
    protected_2d_baseline_id?: string | null
    top_k: HybridCandidate[]
    pareto_front: HybridCandidate[]
    rejected: Array<Record<string, unknown>>
  }
  preference_evidence: HybridPreferenceEvidence
  is_authoritative_plan: boolean
  authority_note: string
}

export async function fetchHybridCapabilities(): Promise<HybridCapabilities> {
  return client.get<HybridCapabilities>('/hybrid-solver/capabilities')
}

export async function fetchHybridDatasets(): Promise<Record<string, HybridDataset>> {
  const res = await client.get<{ datasets: Record<string, HybridDataset> }>('/hybrid-solver/datasets')
  return res.datasets || {}
}

export async function solveHybrid(payload: {
  packages: Array<Record<string, unknown>>
  container_code?: string
  strategy?: string
  ruleset_id?: string | null
  ruleset_version?: number | null
  budget_s?: number
  top_k?: number
  seed?: number
  max_attempts?: number
}): Promise<HybridSolveResult> {
  return client.post<HybridSolveResult>('/hybrid-solver/solve', payload)
}
