/** Cargo Geometry Library API (P1). Read-first; writes require loading:write. */
import client from './client'

export type CargoTypeParam = {
  name: string
  label: string
  kind: 'number' | 'integer' | 'bool' | 'enum' | 'string' | 'points' | 'point'
  unit?: string
  required?: boolean
  default?: unknown
  minimum?: number
  choices?: string[]
  help?: string
}

export type CargoType = {
  type_id: string
  name: string
  name_en: string
  category: string
  applies_to: string[]
  geometry: {
    display_model: string
    collision_model: string
    support_model: string
    handling_model: string[]
  }
  capability: 'EXACT' | 'CONSERVATIVE_APPROX' | 'UNSUPPORTED'
  capability_note: string
  parameters: CargoTypeParam[]
  default_constraints: Record<string, unknown>
  rendering: { color: string; shape: string }
}

export type CargoTemplate = {
  template_id: string
  name: string
  tier: 'system' | 'customer'
  customer_id: string | null
  type_id: string
  capability: string
  version: number
  enabled: boolean
  note: string
  values: Record<string, unknown>
  created_at?: string
  updated_at?: string
}

export type ValidationResult = {
  valid: boolean
  errors: Array<{ code: string; field?: string; message: string }>
  warnings: Array<{ code: string; message: string }>
  capability: string
  envelope: {
    length_mm: number
    width_mm: number
    height_mm: number
    volume_m3: number
    model: string
    exact: boolean
  } | null
}

export async function fetchCargoTypes(): Promise<{
  schema_version: string
  orientation_policies: string[]
  weight_states: string[]
  types: CargoType[]
}> {
  return client.get('/cargo-library/types')
}

export async function fetchCargoTemplates(params?: {
  customer_id?: string
  tier?: string
  type_id?: string
}): Promise<CargoTemplate[]> {
  const resp = await client.get<{ templates: CargoTemplate[] }>('/cargo-library/templates', { params })
  return resp.templates
}

export async function validateCargo(type_id: string, values: Record<string, unknown>): Promise<ValidationResult> {
  return client.post('/cargo-library/validate', { type_id, values })
}

export async function upsertCargoTemplate(body: {
  template_id?: string
  name: string
  customer_id: string
  type_id: string
  values: Record<string, unknown>
  note?: string
}): Promise<{ template: CargoTemplate }> {
  return client.put('/cargo-library/templates', body)
}

export async function setCargoTemplateEnabled(template_id: string, enabled: boolean): Promise<{ template: CargoTemplate }> {
  return client.patch(`/cargo-library/templates/${encodeURIComponent(template_id)}/enabled`, null, {
    params: { enabled },
  })
}
