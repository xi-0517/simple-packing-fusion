import client from './client'

/** CR-01 B — Composite Loading Unit (batch entry / virtual group / unitized). */

export interface CargoTypeView {
  id: string
  sku_code: string
  name: string
  length_mm: number
  width_mm: number
  height_mm: number
  unit_weight_kg: number
  packaging_type?: string | null
  can_rotate_90: boolean
  stackable?: boolean | null
  stackable_known: boolean
  max_stack_layers?: number | null
  max_top_load_kg?: number | null
  top_load_bearing_known: boolean
  fragile: boolean
  moisture_sensitive: boolean
  attributes?: Record<string, unknown>
}

export interface CargoInstanceView {
  id: string
  cargo_id: string
  cargo_type_id: string
  batch_id?: string | null
  instance_index: number
  length_mm: number
  width_mm: number
  height_mm: number
  weight_kg: number
  status: string
  composite_id?: string | null
}

export interface BatchView {
  id: string
  mode: 'SKU_BATCH'
  is_physical_unit: false
  is_input_layer_only: true
  cargo_type_id: string
  batch_code: string
  name: string
  quantity: number
  active_count: number
  total_weight_kg: number
  cargo_ids: string[]
  instances: CargoInstanceView[]
  created_at?: string | null
}

export interface CompositeMemberView {
  cargo_id: string
  cargo_type_id?: string | null
  sku_code?: string | null
  local: { x: number; y: number; z: number }
  world?: { x: number; y: number; z: number }
  rotation: number
  rotated?: boolean
  length_mm: number
  width_mm: number
  height_mm: number
  weight_kg?: number
  tier?: number
}

export interface CompositeEnvelopeView {
  length_mm: number
  width_mm: number
  height_mm: number
  origin?: { x: number; y: number; z: number }
  gross_weight_kg?: number
  volume_m3?: number
  max_x_mm?: number
  max_y_mm?: number
  max_z_mm?: number
}

export interface CompositeView {
  id: string
  composite_id?: string
  name: string
  composite_kind: 'VIRTUAL_GROUP' | 'UNITIZED_LOAD'
  status: string
  origin: { x: number; y: number; z: number }
  envelope: CompositeEnvelopeView
  layout_spec?: Record<string, unknown>
  unitized_spec?: Record<string, unknown> | null
  members: CompositeMemberView[]
  member_count?: number
  total_count: number
  total_weight_kg: number
  current_version?: number
  version?: number
  current_hash?: string
  content_hash?: string
  persisted?: boolean
  plan_ref?: string | null
}

export interface OperationResult {
  composite: CompositeView
  composite_id: string
  operation_id: string
  op_type: string
  params: Record<string, unknown>
  previous_hash: string
  content_hash: string
  version: number
  detached: Array<Record<string, unknown>>
  plan: Record<string, unknown> | null
  persisted: boolean
  preview: boolean
  idempotent_replay: boolean
}

export interface ScenarioResult {
  scenario: string
  verdict: string
  reasons: string[]
  evidence_complete: boolean
  independent_recompute: boolean
  load_check: Record<string, unknown>
  rule_evaluation: {
    status: string
    snapshot_hash: string
    fired_rules: Array<{ rule_id: string; rule_version: number; content_hash: string }>
    unknowns: Array<{ code: string; message?: string }>
    conflicts: Array<Record<string, unknown>>
    outputs: Record<string, unknown>
    is_authoritative: boolean
  }
  is_authoritative: boolean
  validator_note: string
}

export async function listCargoTypes(): Promise<{ cargo_types: CargoTypeView[]; count: number }> {
  return client.get('/composite/cargo-types')
}

export async function createCargoType(payload: Partial<CargoTypeView> & { sku_code: string }): Promise<CargoTypeView> {
  return client.post('/composite/cargo-types', payload)
}

export async function updateCargoType(ident: string, patch: Record<string, unknown>): Promise<CargoTypeView> {
  return client.patch(`/composite/cargo-types/${encodeURIComponent(ident)}`, patch)
}

export async function listBatches(): Promise<{ batches: BatchView[] }> {
  return client.get('/composite/batches')
}

export async function createBatch(payload: {
  sku_code?: string; cargo_type_id?: string; quantity: number; batch_code?: string; name?: string
}): Promise<BatchView> {
  return client.post('/composite/batches', payload)
}

export async function adjustBatchQuantity(batchId: string, quantity: number): Promise<BatchView> {
  return client.patch(`/composite/batches/${batchId}/quantity`, { quantity })
}

export async function listComposites(): Promise<{ composites: CompositeView[]; count: number }> {
  return client.get('/composite/composites')
}

export async function createComposite(payload: {
  composite_kind?: 'VIRTUAL_GROUP' | 'UNITIZED_LOAD' | 'SKU_BATCH'
  name?: string
  cargo_ids?: string[]
  batch_id?: string
  layout?: Record<string, unknown>
  origin?: Record<string, number>
  unitized_spec?: Record<string, unknown>
}): Promise<CompositeView> {
  return client.post('/composite/composites', payload)
}

export async function applyCompositeOperation(
  compositeId: string,
  payload: {
    operation_id: string
    op_type: string
    params?: Record<string, unknown>
    preview?: boolean
    persist?: boolean
    expected_hash?: string
  },
): Promise<OperationResult> {
  return client.post(`/composite/composites/${compositeId}/operations`, payload)
}

export async function recombineComposite(
  compositeId: string,
  payload: { name?: string; cargo_ids?: string[]; layout?: Record<string, unknown>; operation_id?: string },
): Promise<{ new_composite: CompositeView; replaced_composite_id: string; content_hash: string }> {
  return client.post(`/composite/composites/${compositeId}/recombine`, payload)
}

export async function evaluateCastIronScenario(payload: {
  base_sku: string
  top_sku: string
  top_count: number
  layout?: Record<string, unknown>
  container_code?: string
}): Promise<ScenarioResult> {
  return client.post('/composite/scenarios/cast-iron-stack', payload)
}
