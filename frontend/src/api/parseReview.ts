/**
 * Parse confirmation: types and calls for the workbench.
 *
 * The server decides the state, the findings and what a correction is allowed
 * to touch.  Nothing here re-derives a total: a correction is sent, the server
 * re-parses with it, and the corrected preview comes back whole.  The panel
 * therefore never has to know how a volume is reconciled -- it only has to show
 * what it was given.
 */
import client from './client'

export type Severity = 'P0' | 'P1' | 'P2'

export type ReviewState = 'UPLOADED' | 'PARSING' | 'NEEDS_MAPPING' | 'NEEDS_REVIEW' | 'READY' | 'FAILED'

export type StateBlock = {
  state: ReviewState
  label: string
  reason: string | null
  hint: string
  next_actions: string[]
  can_confirm: boolean
  can_edit: boolean
  blocking_count: number
  warning_count: number
  info_count: number
  detail_row_count: number
  /** Findings the server still requires an answer for before confirm. */
  outstanding?: string[]
}

export type ReviewIssue = {
  code: string
  /** Per-finding key: the bare code when unique, `code::subtype` when a code
   *  is shared by several findings. Acknowledgement is keyed on this, not on
   *  the code, so two audit warnings can be answered one at a time. */
  finding_key: string
  subtype: string | null
  severity: Severity
  level: 'BLOCKING' | 'WARNING' | 'INFO'
  description: string
  source_file: string | null
  sheet: string | null
  row: number | null
  cell: string | null
  evidence_cells: string[]
  raw_value: unknown
  judgment: string
  suggestion: string
  allow_continue: boolean
  requires_acknowledgement: boolean
  fix_capability: string | null
}

export type EditSpec = {
  key: string
  group: 'mapping' | 'line' | 'group' | 'structure'
  label: string
  scope: 'shipment' | 'line' | 'group' | 'family'
  field?: string
  unit?: string | null
  requires_reparse: boolean
  targets?: string[]
  help: string
}

export type EditRecord = {
  edit_id: string
  capability: string
  label: string
  scope: string
  target: unknown
  field: string | null
  before: unknown
  after: unknown
  unit: string | null
  source_cell: string | null
  reason: string | null
  operator: string | null
  applied: boolean
  note: string | null
  group_key: string | null
  at: string
}

export type CargoLineRow = {
  source_row: number
  group_key: string | null
  cargo_name: string | null
  cargo_code: string | null
  drawing_no: string | null
  material: string | null
  item_quantity: number | null
  item_unit: string | null
  piece_net_weight_kg: number | null
  line_net_weight_kg: number | null
  inherited_fields: string[]
}

export type GroupRow = {
  group_key: string
  group_label: string
  package_count: number | null
  package_unit: string
  package_count_anchor_row: number | null
  qty_per_package: number | null
  item_quantity: number | null
  length_mm: number | null
  width_mm: number | null
  height_mm: number | null
  dimension_basis: string
  volume_per_package_m3: number | null
  computed_volume_m3: number | null
  volume_basis: string
  net_weight_total_kg: number | null
  gross_weight_total_kg: number | null
  gross_weight_basis: string
  planning_mass_kg: number | null
  planning_mass_basis: string
  package_type: string | null
  packing_note_raw: string | null
  stackable: boolean | null
  stackable_known: boolean
  fragile: boolean
  can_rotate_90: boolean
  color_group?: string | null
  lines: CargoLineRow[]
  issues: Array<{ code: string; severity: string; message: string }>
}

export type PackageRow = {
  cargo_id: string
  description: string | null
  package_type: string | null
  length_mm: number | null
  width_mm: number | null
  height_mm: number | null
  gross_weight_kg: number | null
  net_weight_kg: number | null
  planning_mass_kg: number | null
  planning_mass_basis: string
  contained_items?: Array<{ name?: string; quantity?: number }>
}

export type ReviewBlock = {
  state: StateBlock
  issues: ReviewIssue[]
  counts: {
    cargo_item_line_count: number | null
    package_group_count: number | null
    physical_package_count: number | null
  }
  views: {
    original_rows: { title: string; row_count: number; rows: CargoLineRow[] }
    structure_tree: { title: string; groups: GroupRow[]; packages: PackageRow[] }
    issues: { title: string; total: number; by_severity: Record<Severity, number>; rows: ReviewIssue[] }
  }
  capabilities: EditSpec[]
  container: { raw: string | null; token: string | null; status: string | null; code: string | null }
  acknowledged?: string[]
  can_confirm: boolean
}

export type MappingEntry = {
  column: string | null
  header: string | null
  confidence?: number
  unit_raw?: string | null
  normalized_unit?: string | null
  mapping_method?: string | null
  canonical_field?: string
}

export type ColumnEntry = {
  column: string
  header: string | null
  unit_raw?: string | null
  normalized_unit?: string | null
  unit_kind?: string | null
  semantic_field?: string | null
  mapping_method?: string | null
  samples?: unknown[]
}

export type SheetEntry = {
  name: string
  header_row?: number | null
  data_rows?: number
  recognized_fields?: string[]
}

export type CargoPreview = {
  ok: boolean
  parser_version: string
  parse_status: string
  file_name: string
  file_sha256: string | null
  sheets: SheetEntry[]
  selected_sheet: string | null
  combined_sheets: string[]
  header_row: number | null
  mapping: Record<string, MappingEntry>
  columns: ColumnEntry[]
  summary: Record<string, number | null>
  issues: Array<Record<string, unknown>>
  blocking_reasons: Array<Record<string, unknown>>
  weight_audit: Record<string, unknown> | null
  /** 该票唯一重量列的口径：net = 历史读法（净重），gross = 客户档案规定的毛重。 */
  weight_basis?: 'net' | 'gross'
  weight_basis_receipt?: Record<string, unknown> | null
  volume_audit: Record<string, unknown> | null
  cargo_lines: CargoLineRow[]
  groups: GroupRow[]
  packages: PackageRow[]
  container: Record<string, unknown>
  declared: Record<string, unknown>
  review: ReviewBlock
  edit_log?: EditRecord[]
  requires_reparse?: boolean
  reparse_hints?: Record<string, unknown>
}

export type ParseSession = {
  session_id: string
  file_id: string | null
  file_name: string
  customer_id: string | null
  state: ReviewState
  status: 'DRAFT' | 'CONFIRMED'
  parse_status: string
  cargo_item_line_count: number
  package_group_count: number
  physical_package_count: number
  item_quantity: number | null
  net_weight_kg: number | null
  gross_weight_kg: number | null
  planning_mass_kg: number | null
  container_raw: string | null
  container_code: string | null
  edit_count: number
  edits: EditRecord[]
  acknowledged: string[]
  blocking_reasons: unknown[]
  created_at: string | null
  confirmed_at: string | null
}

export async function inspectCargo(
  file: File | null,
  fileId: string | null,
  extra?: { mappingJson?: string; sheetName?: string; headerRow?: number },
): Promise<CargoPreview> {
  const fields: Record<string, string> = {}
  if (fileId) fields.file_id = fileId
  if (extra?.mappingJson) fields.mapping_json = extra.mappingJson
  if (extra?.sheetName) fields.sheet_name = extra.sheetName
  if (extra?.headerRow !== undefined) fields.header_row = String(extra.headerRow)
  return client.upload<CargoPreview>('/loading/excel/inspect', file, { fields })
}

export async function createSession(payload: {
  file_id?: string | null
  file_name: string
  customer_id?: string | null
  container_code?: string | null
  preview: CargoPreview
}): Promise<ParseSession> {
  return client.post<ParseSession>('/loading/excel/parse-sessions', payload)
}

export async function applyEdits(
  sessionId: string,
  edits: Array<Record<string, unknown>>,
  acknowledged?: string[],
): Promise<{
  session: ParseSession
  preview: CargoPreview
  applied: EditRecord[]
  requires_reparse: boolean
  reparse_hints: Record<string, unknown> | null
}> {
  return client.post(`/loading/excel/parse-sessions/${sessionId}/edits`, {
    edits, acknowledged,
  })
}

export async function revertEdits(sessionId: string): Promise<{
  session: ParseSession
  preview: CargoPreview
}> {
  return client.post(`/loading/excel/parse-sessions/${sessionId}/revert`)
}

export async function confirmSession(
  sessionId: string,
  payload: { container_code: string; acknowledged: string[]; note?: string },
): Promise<{ session: ParseSession; state: StateBlock }> {
  return client.post(`/loading/excel/parse-sessions/${sessionId}/confirm`, payload)
}

/**
 * Record what the operator has read, and which box the sheet meant.
 *
 * Sent as soon as a P1 is ticked or a container is chosen -- not deferred to
 * the confirm click -- because the server's idea of "ready" depends on these
 * answers.  The returned review block replaces the one on screen, so the banner
 * and the confirm button always show the server's verdict, never a local guess.
 */
export async function acknowledgeSession(
  sessionId: string,
  payload: { acknowledged?: string[]; container_code?: string | null },
): Promise<{ session: ParseSession; review: ReviewBlock; state: StateBlock }> {
  return client.post(`/loading/excel/parse-sessions/${sessionId}/acknowledge`, payload)
}

export type CargoTemplate = {
  template_id: string
  name: string
  version: number
  customer_id: string | null
  active: boolean
  sheet_name: string | null
  header_row: number | null
  mapping: Record<string, string>
  structure: {
    sheet?: string | null
    header_row?: number | null
    fields?: Record<string, {
      column: string
      header: string
      header_key: string
      unit: string | null
      header_raw?: string | null
    }>
  }
  source_session_id: string | null
  last_used_at: string | null
}

/** Save a confirmed parse as a reusable template.
 *
 * `confirm` is sent explicitly because the server refuses to learn a mapping
 * from a session nobody confirmed -- an unreviewed column choice would then be
 * applied to every future file of that customer.
 */
export async function learnTemplate(
  sessionId: string,
  name: string,
  customerId?: string | null,
): Promise<CargoTemplate> {
  return client.post<CargoTemplate>('/loading/excel/templates/learn', {
    session_id: sessionId, name, customer_id: customerId ?? null, confirm: true,
  })
}

export async function listTemplates(customerId?: string | null): Promise<CargoTemplate[]> {
  return client.get<CargoTemplate[]>('/loading/excel/templates', {
    params: customerId ? { customer_id: customerId } : undefined,
  })
}
