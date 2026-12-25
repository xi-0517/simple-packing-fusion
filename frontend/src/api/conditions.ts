/**
 * Loading conditions: the catalogue, the pre-flight check, and saved sets.
 *
 * The catalogue is code; a saved set is a database row with a frozen snapshot.
 * The panel reads both, and it sends the *selection* to the solve endpoint,
 * which re-normalises it server-side.  Nothing here is the source of truth for
 * what a condition means -- the backend owns that, and the panel only renders
 * what it is told.
 */

import client from './client'

export type ConditionType = 'HARD' | 'OBJECTIVE' | 'PREFERENCE'

export type ConditionParameterSpec = {
  key: string
  kind: 'enum' | 'int' | 'bool' | string
  label: string
  default: unknown
  choices: string[]
  minimum: number | null
  maximum: number | null
  help: string
}

export type ConditionConflictRule = {
  code: string
  message: string
  with: string
}

export type ConditionDefinition = {
  condition_id: string
  name: string
  version: string
  category: string
  category_label: string
  condition_type: ConditionType
  description: string
  parameters: ConditionParameterSpec[]
  scope: string
  solver_handler: string
  validator_handler: string | null
  conflict_rules: ConditionConflictRule[]
  /** False means the library lists it but no solver reads it yet. */
  implemented: boolean
  enabled: boolean
  notes: string
}

export type CatalogueType = { key: ConditionType; label: string; note: string }

export type ConditionCatalogue = {
  conditions: ConditionDefinition[]
  categories: Array<{ key: string; label: string }>
  types: CatalogueType[]
}

/** What one condition looks like after the backend normalised it. */
export type AppliedCondition = {
  condition_id: string
  name: string
  version: string
  category: string
  category_label: string
  condition_type: ConditionType
  parameters: Record<string, unknown>
  applies_to: string[] | null
  applies_to_all: boolean
}

export type ConditionSelection = {
  applied: AppliedCondition[]
  conflicts: Array<Record<string, unknown> & { code?: string; message?: string }>
  warnings: string[]
  count: number
  hard_count: number
  objective_count: number
  preference_count: number
}

export type ConditionValidation = {
  conditions: ConditionSelection
  summary: string
  /** The exact block the solver will receive. */
  strategy_preview: Record<string, unknown>
}

export type ConditionSetRecord = {
  set_id: string
  name: string
  version: number
  customer_id: string | null
  description: string | null
  active: boolean
  conditions: Array<{ condition_id: string; parameters?: Record<string, unknown>; applies_to?: string[] | null }>
  condition_count: number
  validation: Record<string, unknown>
  versions: number[]
  created_at: string | null
  updated_at: string | null
}

/** What the panel sends. Parameters are omitted when the defaults are wanted. */
export type ConditionInput = {
  condition_id: string
  parameters?: Record<string, unknown>
  /** Container labels; omitted means every container in the run. */
  applies_to?: string[] | null
}

export async function fetchCatalogue(): Promise<ConditionCatalogue> {
  return client.get<ConditionCatalogue>('/loading/conditions')
}

export async function validateConditions(
  conditions: ConditionInput[],
  slotLabels?: string[],
): Promise<ConditionValidation> {
  return client.post<ConditionValidation>('/loading/conditions/validate', {
    conditions,
    slot_labels: slotLabels && slotLabels.length ? slotLabels : null,
  })
}

export async function listConditionSets(includeArchived = false): Promise<ConditionSetRecord[]> {
  // This endpoint answers with a bare array.  The union is deliberate: a client
  // that only understood `{items}` would read an array as "no saved sets" and
  // silently show an empty dropdown, which looks exactly like data loss.
  const data = await client.get<ConditionSetRecord[] | { items: ConditionSetRecord[] }>(
    '/loading/condition-sets',
    { params: { include_archived: includeArchived } },
  )
  return Array.isArray(data) ? data : (data.items || [])
}

export async function createConditionSet(payload: {
  name: string
  conditions: ConditionInput[]
  customer_id?: string | null
  description?: string | null
}): Promise<ConditionSetRecord> {
  return client.post<ConditionSetRecord>('/loading/condition-sets', payload)
}

export async function updateConditionSet(
  setId: string,
  payload: { name: string; conditions: ConditionInput[]; customer_id?: string | null; description?: string | null },
): Promise<ConditionSetRecord> {
  return client.put<ConditionSetRecord>(`/loading/condition-sets/${setId}`, payload)
}

export async function archiveConditionSet(setId: string): Promise<ConditionSetRecord> {
  return client.post<ConditionSetRecord>(`/loading/condition-sets/${setId}/archive`, {})
}
