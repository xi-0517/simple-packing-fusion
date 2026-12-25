import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Checkbox, Col, Collapse, Descriptions, Divider,
  Empty, Input, InputNumber, Modal, Row, Select, Space, Statistic, Table, Tag, Tooltip,
  Typography, Upload,
} from 'antd'
import type { TableColumnsType, UploadProps } from 'antd'
import {
  CloudUploadOutlined, FileExcelOutlined, SaveOutlined, SendOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import client from '../api/client'
import type { MultiContainerPlan } from '../api/loading'
import { acknowledgeSession, confirmSession, createSession, inspectCargo } from '../api/parseReview'
import type { CargoPreview, ParseSession } from '../api/parseReview'
import { ParseReviewPanel } from '../components/loading/ParseReviewPanel'

const { Title, Text, Paragraph } = Typography

type MappingCell = { column: string; header: string; confidence?: number }
type PreviewItem = {
  cargo_code: string; cargo_name: string; length_mm: number | null; width_mm: number | null;
  height_mm: number | null; quantity: number; unit_weight_kg: number | null;
  total_weight_kg: number | null; volume_cbm: number | null; source_row: number;
  recognition_confidence: number;
}
type Issue = { level: string; code: string; message: string; sheet?: string; row?: number; field?: string }
type Preview = {
  ok: boolean; file_name: string; file_sha256: string; sheets: Array<{
    name: string; header_row: number | null; data_rows: number; recognized_fields: string[]; score: number;
  }>; selected_sheet: string; header_row: number; mapping: Record<string, MappingCell>;
  columns: Array<{ column: string; header: string; samples: unknown[] }>;
  items: PreviewItem[]; packages: Array<Record<string, unknown>>;
  summary: { item_count: number; package_count: number; total_weight_kg: number;
    blocking_count: number; warning_count: number; confidence: number };
  issues: Issue[]; structure_hash: string; template_id?: string | null;
  combined_sheets?: string[];
  applied_template?: { template_id: string; name: string; version: number } | null;
}
type Template = {
  template_id: string; name: string; customer_id?: string | null; version: number;
  structure_hash?: string | null; sheet_name?: string | null; header_row?: number | null;
  mapping: Record<string, string>; active: boolean; last_used_at?: string | null;
  options?: Record<string, unknown>;
}
type CustomerProfile = {
  profile_id: string; name: string; version: number; enabled: boolean;
  defaults?: Record<string, unknown>;
}

/** The customer's declared stacking policy, read without inventing defaults. */
function policyOf(profile?: CustomerProfile | null): Record<string, unknown> {
  const defaults = (profile?.defaults ?? {}) as Record<string, unknown>
  return (defaults.stacking_policy ?? {}) as Record<string, unknown>
}

/** Which switches this profile can legally offer, and with what value. */
function ruleStateOf(profile?: CustomerProfile | null): Record<RuleKey, number | string | null> {
  const policy = policyOf(profile)
  const tolerance = Number(policy.mass_inversion_tolerance_pct ?? 0)
  const ratio = policy.oversize_base_area_ratio
  const volume = policy.enforce_volume_monotonic
  const fill = policy.stack_fill_strategy
  return {
    mass_inversion: tolerance > 0 ? tolerance : null,
    oversize_base: ratio === null || ratio === undefined ? null : Number(ratio),
    volume_free: volume === false ? 0 : null,
    fill_first: String(fill ?? '') === 'fill_first' ? 'fill_first' : null,
  }
}
type ImportResult = {
  preview: Preview
  packages: Array<Record<string, unknown>>
  multi?: MultiContainerPlan
  container_codes?: string[]
  session_id?: string | null
  confirmed?: boolean
}

/**
 * 柜型选项**只能**来自服务端权威规格（``/loading/containers``）。
 *
 * 这里原来写死了 ``['20GP','40GP','40HC','40HQ','45HQ']``：后端其实还支持
 * 20OT / 40OT / 40RF / 40FR，界面却选不到——开顶箱、冷藏箱、框架箱的货主
 * 打开这一页就是"柜型选不了"。反过来，写死的清单也不会随着后端新增柜型
 * 或停用某个柜型自动对齐，两边迟早各说各话。因此不再保留任何前端清单。
 */

/** Container geometry as the engine resolved it, for the door-height guard. */
type ContainerSpec = {
  code: string
  name?: string
  door_width_mm?: number
  door_height_mm?: number
  internal_length_mm?: number
  internal_width_mm?: number
  internal_height_mm?: number
  /** confirmed / user_override / default_estimate —— 只有前两者是核实过的。 */
  provenance?: string
}

/**
 * The four stacking switches, named for what they do rather than for the
 * internal key they set.
 *
 * Each one maps to a value the *customer profile* declares; the page never
 * invents a number. A profile that has not stated the value shows the switch
 * disabled with the reason, because a tick-box that silently supplies a default
 * would let a run be more permissive than the customer ever agreed to.
 */
type RuleKey = 'mass_inversion' | 'oversize_base' | 'volume_free' | 'fill_first'

const RULE_OPTIONS: Array<{ value: RuleKey; label: string; help: string; policyKey: string }> = [
  {
    value: 'mass_inversion', label: '允许上重容差',
    help: '上层比下层重、但幅度在档案声明的容差内时仍可叠放；容差只吸收称重与皮重均摊误差。',
    policyKey: 'mass_inversion_tolerance_pct',
  },
  {
    value: 'oversize_base', label: '底面大者可承更重',
    help: '下层底面积明显大于上层时，允许上层更重（载荷由更大底板承担）。每一层都会在结果里留下 OVERRIDE 标记。',
    policyKey: 'oversize_base_area_ratio',
  },
  {
    value: 'volume_free', label: '不要求体积递减',
    help: '取消“上层体积不得大于下层”这条约束。底面 100% 支撑与重量不倒挂仍然检查。',
    policyKey: 'enforce_volume_monotonic',
  },
  {
    value: 'fill_first', label: '先填满，余数落单',
    help: '先把垛填到层数上限，余数留作落单件去贴大底面垛；不勾则平均分配层数。',
    policyKey: 'stack_fill_strategy',
  },
]

const FIELD_LABELS: Record<string, string> = {
  cargo_code: '货物编号', cargo_name: '品名', length_mm: '长度', width_mm: '宽度',
  height_mm: '高度', dimensions: '尺寸表达式', quantity: '箱数 / 数量',
  unit_weight_kg: '单箱重量', total_weight_kg: '总重量', net_weight_kg: '净重',
  volume_cbm: '体积 m³', supplier: '供应商', cargo_group: '货物类别',
  package_type: '包装类型', marks: '唛头', remarks: '备注',
  fragile: '易碎', can_rotate: '允许旋转', can_stack: '允许堆码',
  max_top_load_kg: '允许顶载', max_stack_layers: '最大堆叠层数',
}
const CORE_FIELDS = new Set(['cargo_code', 'cargo_name', 'length_mm', 'width_mm', 'height_mm',
  'dimensions', 'quantity', 'unit_weight_kg', 'total_weight_kg'])

type Props = {
  onSendToLoading: (
    packages: Array<Record<string, unknown>>,
    multi?: MultiContainerPlan | null,
  ) => void
}

export default function ExcelCargoImport({ onSendToLoading }: Props) {
  const { message, modal } = AntApp.useApp()
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [busy, setBusy] = useState(false)
  const [sheetName, setSheetName] = useState<string | undefined>()
  const [headerRow, setHeaderRow] = useState<number | undefined>()
  const [mapping, setMapping] = useState<Record<string, string>>({})
  const [templates, setTemplates] = useState<Template[]>([])
  const [templateId, setTemplateId] = useState<string | undefined>()
  const [saveOpen, setSaveOpen] = useState(false)
  const [templateName, setTemplateName] = useState('')
  const [profiles, setProfiles] = useState<CustomerProfile[]>([])
  const [profileId, setProfileId] = useState<string | undefined>()
  const [containerCode, setContainerCode] = useState('20GP')
  const [containerCount, setContainerCount] = useState(3)
  const [strategyCode, setStrategyCode] = useState('N_LAYER_CONSTRAINT_AWARE')
  const [multi, setMulti] = useState<MultiContainerPlan | null>(null)
  // ---- run configuration -------------------------------------------------
  // These four are what the operator actually chooses.  Every value that a
  // solve depends on is visible here, so "why did it plan this way" never has
  // to be answered by reading the profile JSON.
  const [maxLayers, setMaxLayers] = useState(4)
  const [heightLimit, setHeightLimit] = useState<number | null>(2150)
  const [rules, setRules] = useState<RuleKey[]>([])
  const [acknowledgeAll, setAcknowledgeAll] = useState(false)
  const [containerSpecs, setContainerSpecs] = useState<ContainerSpec[]>([])
  const [planning, setPlanning] = useState(false)
  const resultRef = useRef<HTMLDivElement | null>(null)
  const appliedProfileRef = useRef<string | null>(null)
  // The parse is recorded as a session the moment it is read, so the box type
  // and every ticked finding have somewhere to live.  Without it, "confirmed"
  // would only ever be a value in this component's memory.
  const [session, setSession] = useState<ParseSession | null>(null)
  const [reviewPreview, setReviewPreview] = useState<CargoPreview | null>(null)
  const [reviewOpen, setReviewOpen] = useState(false)
  const confirmed = session?.status === 'CONFIRMED'

  const loadTemplates = useCallback(async () => {
    try {
      setTemplates(await client.get<Template[]>('/loading/excel/templates'))
    } catch {
      setTemplates([])
    }
  }, [])

  useEffect(() => { void loadTemplates() }, [loadTemplates])

  useEffect(() => {
    void client.get<CustomerProfile[]>('/loading/customer-profiles')
      .then((rows) => {
        setProfiles(rows)
        // One profile only: pick it instead of making the operator open a
        // dropdown that has a single entry.
        if (rows.length === 1) setProfileId((current) => current ?? rows[0].profile_id)
      })
      .catch(() => setProfiles([]))
  }, [])

  useEffect(() => {
    void client.get<ContainerSpec[]>('/loading/containers')
      .then(setContainerSpecs)
      .catch(() => setContainerSpecs([]))
  }, [])

  const activeProfile = useMemo(
    () => profiles.find((profile) => profile.profile_id === profileId) ?? null,
    [profileId, profiles],
  )
  const ruleState = useMemo(() => ruleStateOf(activeProfile), [activeProfile])
  const availableRules = useMemo(
    () => RULE_OPTIONS.filter((option) => ruleState[option.value] !== null),
    [ruleState],
  )

  /** Adopt the profile's declared numbers the moment it is chosen.
   *
   * The panel is a view of the profile, not a second copy of it:层数、限高、
   * 每一项特殊规则都先读档案，操作员再改也只是改这一次运行。Choosing the same
   * profile twice must not silently reset corrections, hence the ref guard. */
  useEffect(() => {
    if (!activeProfile || appliedProfileRef.current === activeProfile.profile_id) return
    appliedProfileRef.current = activeProfile.profile_id
    const defaults = (activeProfile.defaults ?? {}) as Record<string, unknown>
    setStrategyCode(String(defaults.default_strategy ?? 'N_LAYER_CONSTRAINT_AWARE'))
    setMaxLayers(Number(defaults.max_stack_layers ?? 4))
    setHeightLimit(defaults.hard_height_limit_mm === undefined || defaults.hard_height_limit_mm === null
      ? null : Number(defaults.hard_height_limit_mm))
    const declared = ruleStateOf(activeProfile)
    setRules((Object.keys(declared) as RuleKey[]).filter((key) => declared[key] !== null))
    const types = (defaults.container_types ?? []) as string[]
    if (types.length) {
      setContainerCode(types[0])
      setContainerCount(types.length)
    }
    const declaredCount = Number(defaults.container_count ?? 0)
    if (declaredCount > 0) setContainerCount(declaredCount)
  }, [activeProfile])

  const selectedSpec = useMemo(
    () => containerSpecs.find((item) => item.code === containerCode) ?? null,
    [containerCode, containerSpecs],
  )
  const doorHeight = selectedSpec?.door_height_mm ?? null
  const heightExceedsDoor = heightLimit !== null && doorHeight !== null && heightLimit > doorHeight

  const inspect = useCallback(async (selected: File, opts?: {
    mapping?: Record<string, string>; sheet?: string; header?: number; template?: string;
    /** Open the review straight after a fresh upload: reading the sheet and
     *  checking it are one gesture, and the gate is where the operator lands. */
    openReview?: boolean;
  }) => {
    setBusy(true)
    try {
      const fields: Record<string, string> = {}
      if (opts?.mapping) fields.mapping_json = JSON.stringify(opts.mapping)
      if (opts?.sheet) fields.sheet_name = opts.sheet
      if (opts?.header) fields.header_row = String(opts.header)
      if (opts?.template) fields.template_id = opts.template
      const data = await client.upload<Preview>('/loading/excel/inspect', selected, { fields })
      setPreview(data)
      setSheetName(data.selected_sheet)
      setHeaderRow(data.header_row)
      setMapping(Object.fromEntries(Object.entries(data.mapping).map(([key, cell]) => [key, cell.column])))
      if (!opts?.template) setTemplateId(data.template_id ?? undefined)
      if (data.applied_template) {
        message.info(`已自动套用模板：${data.applied_template.name} v${data.applied_template.version}`)
      }
      // Every read becomes a reviewable session.  Re-reading the same file for a
      // different mapping replaces it: the old session described a different parse.
      const created = await createSession({
        file_name: data.file_name,
        container_code: containerCode,
        preview: data as unknown as CargoPreview,
      })
      setSession(created)
      setReviewPreview(data as unknown as CargoPreview)
      setMulti(null)
      setAcknowledgeAll(false)
      // Only a blocking finding forces the workbench open.  A P1 list stays on
      // the run panel, where it can be answered without leaving the page.
      if (opts?.openReview || data.summary.blocking_count > 0) setReviewOpen(true)
      message.success(`已识别 ${data.summary.item_count} 条货物，${data.summary.package_count} 件包装`)
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Excel 识别失败')
    } finally {
      setBusy(false)
    }
  }, [containerCode, message])

  const uploadProps: UploadProps = {
    accept: '.xlsx,.xls,.xlsm',
    showUploadList: false,
    multiple: false,
    beforeUpload: (selected) => {
      setFile(selected as File)
      setPreview(null)
      setMulti(null)
      setAcknowledgeAll(false)
      void inspect(selected as File)
      return false
    },
  }

  const applyMapping = () => {
    if (!file) return
    void inspect(file, { mapping, sheet: sheetName, header: headerRow })
  }

  const applyTemplate = (id: string) => {
    setTemplateId(id)
    if (file) void inspect(file, { template: id })
  }

  /** Re-read the workbook after a mapping correction, and record the new parse.
   *  A mapping change cannot be applied to rows already read, so it has to go
   *  back through inspect -- and the session has to follow, or the confirmation
   *  would still be attached to the previous parse. */
  const reinspectFromReview = useCallback(async (args: {
    sheetName?: string
    headerRow?: number
    mappingOverride?: Record<string, unknown>
  }) => {
    if (!file) return
    setBusy(true)
    try {
      const fields: Record<string, string> = {}
      if (args.mappingOverride) fields.mapping_json = JSON.stringify(args.mappingOverride)
      if (args.sheetName) fields.sheet_name = args.sheetName
      if (args.headerRow) fields.header_row = String(args.headerRow)
      // Keep the template and the sheet the operator is working with.
      if (templateId) fields.template_id = templateId
      const data = await client.upload<Preview>('/loading/excel/inspect', file, { fields })
      setPreview(data)
      setSheetName(data.selected_sheet)
      setHeaderRow(data.header_row)
      setMapping(Object.fromEntries(Object.entries(data.mapping).map(([key, cell]) => [key, cell.column])))
      const created = await createSession({
        file_name: data.file_name,
        container_code: containerCode,
        preview: data as unknown as CargoPreview,
      })
      setSession(created)
      setReviewPreview(data as unknown as CargoPreview)
      message.success('已按新映射重新解析，需重新确认。')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '重新解析失败')
    } finally {
      setBusy(false)
    }
  }, [containerCode, file, message, templateId])

  const saveTemplate = async () => {
    if (!preview || !templateName.trim()) return
    setBusy(true)
    try {
      const created = await client.post<Template>('/loading/excel/templates', {
        name: templateName.trim(), structure_hash: preview.structure_hash,
        sheet_name: preview.selected_sheet, header_row: preview.header_row,
        mapping,
        options: { source: 'runtime_mapping' },
      })
      message.success(`模板已保存：${created.name} v${created.version}`)
      setSaveOpen(false)
      setTemplateName('')
      await loadTemplates()
    } catch (error) {
      message.error(error instanceof Error ? error.message : '模板保存失败')
    } finally {
      setBusy(false)
    }
  }

  const archiveTemplate = (template: Template) => {
    modal.confirm({
      title: `停用模板 ${template.name} v${template.version}？`,
      content: '历史版本不会删除，已导入的数据不受影响。',
      okText: '停用', cancelText: '取消',
      onOk: async () => {
        await client.delete(`/loading/excel/templates/${template.template_id}`)
        await loadTemplates()
        message.success('模板已停用')
      },
    })
  }

  const copyTemplate = async (template: Template) => {
    try {
      await client.post('/loading/excel/templates', {
        name: `${template.name} 副本`, mapping: template.mapping,
        sheet_name: template.sheet_name, header_row: template.header_row,
        structure_hash: template.structure_hash,
        options: template.options ?? {},
      })
      await loadTemplates()
      message.success('模板已复制为新版本')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '模板复制失败')
    }
  }

  /** What the server says still stands between this parse and a plan.
   *
   * It is read from the review the server returned, not from a local reading of
   * the issues: the same list is what the confirm endpoint will enforce, so the
   * tick-box on this panel can never promise more than the gate allows. */
  const pendingFindings = useMemo(
    () => (reviewPreview?.review?.state?.outstanding ?? [])
      // The box type is answered by the panel above, not by this list.
      .filter((code) => code !== 'CONTAINER_TYPE_UNCONFIRMED'),
    [reviewPreview],
  )

  /** Translate the visible switches into the strategy the engine reads.
   *
   * Every numeric value comes from the chosen profile.  A switch that is off
   * sends the strict value explicitly instead of dropping the key, because
   * "absent" would let the profile's permissive default apply to a run the
   * operator just asked to be strict. */
  const buildStrategy = useCallback((): Record<string, unknown> => {
    const strategy: Record<string, unknown> = { strategy_code: strategyCode }
    if (strategyCode === 'N_LAYER_CONSTRAINT_AWARE') {
      strategy.target_layers = maxLayers
      strategy.mass_inversion_tolerance_pct = rules.includes('mass_inversion')
        ? Number(ruleState.mass_inversion ?? 0) : 0
      strategy.enforce_volume_monotonic = !rules.includes('volume_free')
      // Off is sent as an explicit null, never by omitting the key: the backend
      // copies any missing key in from the profile, so leaving it out would
      // silently keep the customer's permissive value for a run the operator
      // just switched back to strict.
      strategy.oversize_base_area_ratio = rules.includes('oversize_base')
        && ruleState.oversize_base !== null
        ? Number(ruleState.oversize_base) : null
      strategy.stack_fill_strategy = rules.includes('fill_first') ? 'fill_first' : 'even'
    }
    if (heightLimit !== null) strategy.hard_height_limit_mm = heightLimit
    return strategy
  }, [heightLimit, maxLayers, ruleState, rules, strategyCode])

  /**
   * Record the answers the confirmation gate is waiting for.
   *
   * The box type and every P1 are written to the session before the solve, so a
   * plan is never produced from a parse the server still considers unread.  When
   * something is still unanswered the call refuses and says so; it never
   * acknowledges on the operator's behalf.
   */
  const ensureConfirmed = useCallback(async (): Promise<ParseSession | null> => {
    if (!session) {
      message.warning('解析记录尚未建立，请重新上传。')
      return null
    }
    if (session.status === 'CONFIRMED') return session
    const ack = await acknowledgeSession(session.session_id, { container_code: containerCode })
    const outstanding = ack.state?.outstanding ?? ack.review?.state?.outstanding ?? []
    setReviewPreview((previous) => (previous
      ? ({ ...previous, review: ack.review } as unknown as CargoPreview)
      : previous))
    if (outstanding.length && !acknowledgeAll) {
      message.warning(`还有 ${outstanding.length} 项识别提示需要确认，勾选面板上的确认项后再试。`)
      return null
    }
    const confirmed = await confirmSession(session.session_id, {
      container_code: containerCode, acknowledged: outstanding,
    })
    setSession(confirmed.session)
    setReviewPreview((previous) => (previous
      ? ({
        ...previous,
        review: { ...previous.review, state: confirmed.state ?? previous.review.state },
      } as unknown as CargoPreview)
      : previous))
    return confirmed.session
  }, [acknowledgeAll, containerCode, message, session])

  /** Send the confirmed manifest to the planner without solving here. */
  const sendToPlanner = async () => {
    if (!preview) return
    setPlanning(true)
    try {
      const confirmed = await ensureConfirmed()
      if (!confirmed) return
      onSendToLoading(preview.packages, multi)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '送入装柜失败')
    } finally {
      setPlanning(false)
    }
  }

  /**
   * Upload → configure → run, in one gesture.
   *
   * The confirmation gate is not skipped, it is *answered in place*: the
   * operator ticks the findings on this panel, and the same list is sent to the
   * confirm endpoint.  What is removed is the modal round trip, not the record.
   */
  const runPlan = async () => {
    if (!preview) {
      message.warning('请先上传货物清单。')
      return
    }
    if (!profileId) {
      message.warning('请选择客户规则档案：柜型、限高与例外规则都来自它。')
      return
    }
    if (heightExceedsDoor) {
      message.error(`高度上限 ${heightLimit} mm 超过 ${containerCode} 门口净高 ${doorHeight} mm，无法装柜。`)
      return
    }
    setPlanning(true)
    try {
      const confirmedSession = await ensureConfirmed()
      if (!confirmedSession) return
      const codes = Array.from({ length: containerCount }, () => containerCode)
      const fields: Record<string, string | string[]> = {
        session_id: confirmedSession.session_id,
        customer_profile_id: profileId,
        container_codes: codes,
        container_count: String(containerCount),
      }
      if (strategyCode !== 'PROFILE_DEFAULT') {
        fields.strategy_json = JSON.stringify(buildStrategy())
      }
      const data = await client.upload<ImportResult>('/loading/excel/import', null, { fields })
      const result = data.multi ?? null
      setMulti(result)
      if (!result) {
        message.error('后端未返回多柜方案')
        return
      }
      const placed = result.placed_count
      const total = result.package_count
      if (result.conflicts?.length) {
        message.warning(`多柜方案存在冲突：${result.conflicts[0].message}`)
      } else if (placed === total) {
        message.success(`${result.container_count} 柜方案完成：${placed}/${total} 件全部装载`)
      } else {
        message.warning(`多柜方案：${placed}/${total} 件，未装 ${total - placed} 件`)
      }
      // The result is rendered below the panel; bring it into view rather than
      // leaving the operator to scroll and wonder whether anything happened.
      window.setTimeout(() => resultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 60)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '客户规则排柜失败')
    } finally {
      setPlanning(false)
    }
  }

  const columns = useMemo(() => (preview?.columns ?? []).map((column) => ({
    value: column.column,
    label: `${column.column} · ${column.header || '（无表头）'}${column.samples.length ? ` · ${column.samples.join(' / ')}` : ''}`,
  })), [preview])

  const mappingRows = useMemo(() => Object.keys(FIELD_LABELS).map((field) => ({
    field, label: FIELD_LABELS[field], column: mapping[field] ?? '',
    confidence: preview?.mapping[field]?.confidence,
  })), [mapping, preview])

  const mappingColumns: TableColumnsType<(typeof mappingRows)[number]> = [
    { title: '标准字段', dataIndex: 'label', width: 150 },
    { title: 'Excel 列', dataIndex: 'column', width: 280, render: (value: string, row) => (
      <Select
        allowClear style={{ width: '100%' }} value={value || undefined}
        placeholder={row.field === 'dimensions' ? '尺寸表达式列' : '未识别'}
        options={columns}
        onChange={(next) => setMapping((current) => ({ ...current, [row.field]: next || '' }))}
      />
    ) },
    { title: '置信度', dataIndex: 'confidence', width: 100,
      render: (value?: number) => value ? <Tag color={value >= 0.9 ? 'green' : 'orange'}>{Math.round(value * 100)}%</Tag> : <Tag>未识别</Tag> },
  ]

  const itemColumns: TableColumnsType<PreviewItem> = [
    { title: '编号', dataIndex: 'cargo_code', width: 100 },
    { title: '品名', dataIndex: 'cargo_name', ellipsis: true },
    { title: 'L×W×H mm', width: 170,
      render: (_v, r) => `${r.length_mm ?? '—'} × ${r.width_mm ?? '—'} × ${r.height_mm ?? '—'}` },
    { title: '数量', dataIndex: 'quantity', width: 70 },
    { title: '单重 kg', dataIndex: 'unit_weight_kg', width: 90 },
    { title: '总重 kg', dataIndex: 'total_weight_kg', width: 90 },
    { title: '体积 m³', dataIndex: 'volume_cbm', width: 90 },
    { title: '来源行', dataIndex: 'source_row', width: 70 },
    { title: '置信度', dataIndex: 'recognition_confidence', width: 80,
      render: (v: number) => `${Math.round(v * 100)}%` },
  ]

  // One row per container as the engine reports it.  The engine is the source:
  // we do not recompute a placed count on the client, we read the one the
  // solver and validator produced.
  const multiRows = useMemo(() => (multi?.containers ?? []).map((container, index) => {
    const score = multi?.scoring?.containers?.[index]
    return {
      label: String(container.container_label ?? `C${index + 1}`),
      code: String(container.container_code ?? ''),
      status: String(container.status ?? ''),
      placed: Number(container.summary?.placed_count ?? 0),
      strategy: String(container.summary?.strategy_code ?? ''),
      floor: score?.floor_utilization ?? 0,
      payload: score?.payload_usage ?? 0,
      maxHeight: score?.max_height_mm ?? 0,
      colors: (score?.color_groups ?? []).join(' / ') || '—',
    }
  }), [multi])

  const multiColumns: TableColumnsType<(typeof multiRows)[number]> = [
    { title: '柜号', dataIndex: 'label', width: 70 },
    { title: '箱型', dataIndex: 'code', width: 80 },
    { title: '件数', dataIndex: 'placed', width: 70 },
    { title: '颜色', dataIndex: 'colors', width: 120, ellipsis: true },
    { title: '最高垛 mm', dataIndex: 'maxHeight', width: 100,
      render: (v: number) => (v ? v.toFixed(0) : '—') },
    { title: '地面利用', dataIndex: 'floor', width: 90,
      render: (v: number) => `${v.toFixed(1)}%` },
    { title: '载荷占用', dataIndex: 'payload', width: 90,
      render: (v: number) => `${v.toFixed(1)}%` },
    { title: '状态', dataIndex: 'status', width: 110,
      render: (v: string) => <Tag color={v === 'INFEASIBLE' ? 'red' : v === 'FEASIBLE' ? 'green' : 'orange'}>{v}</Tag> },
  ]

  return (
    <div className="lp-page">
      <div className="lp-hero">
        <div>
          <Title level={2} style={{ color: '#fff', margin: 0 }}>
            <Space><FileExcelOutlined />Excel 货物清单导入</Space>
          </Title>
          <Paragraph style={{ color: '#c7d2e1', margin: '8px 0 0', maxWidth: 980 }}>
            自动识别任意工作表、表头和尺寸写法，确认字段映射后转换成标准货物数据，直接进入现有装柜引擎。
            识别规则优先使用列名词典、单位、数值和来源结构，不依赖客户专用 Python 分支。
          </Paragraph>
        </div>
      </div>

      <Card bordered={false} className="section-gap" title="01 · 上传清单，配置后运行"
        extra={preview ? (
          <Text type="secondary">{preview.file_name} · {preview.summary.package_count} 件</Text>
        ) : null}>
        <Upload.Dragger {...uploadProps}>
          <p className="ant-upload-drag-icon" style={{ marginBottom: 4 }}>
            <CloudUploadOutlined />
          </p>
          <p className="ant-upload-text" style={{ fontSize: 15 }}>
            {file ? file.name : '点击或拖拽 XLSX / XLS 到这里'}
          </p>
          <p className="ant-upload-hint" style={{ marginBottom: 0 }}>
            自动识别工作表、表头与尺寸写法；识别结果可在下方展开核对。
          </p>
        </Upload.Dragger>

        <Divider style={{ margin: '18px 0 14px' }} />

        <Row gutter={[14, 12]}>
          <Col xs={24} md={6}>
            <Text type="secondary">客户规则档案</Text>
            <Select allowClear showSearch optionFilterProp="label" style={{ width: '100%' }}
              value={profileId} placeholder="选择客户规则档案"
              onChange={(value) => { setProfileId(value); setMulti(null) }}
              options={profiles.map((p) => ({ value: p.profile_id, label: `${p.name} v${p.version}` }))} />
            <Text type="secondary" style={{ fontSize: 12 }}>
              {activeProfile ? '柜型、限高与例外规则默认取自该档案' : '未选档案时柜型与规则不受客户约束'}
            </Text>
          </Col>
          <Col xs={12} md={4}>
            <Text type="secondary">柜型</Text>
            <div data-testid="container-code-select">
              <Select style={{ width: '100%' }} value={containerCode}
                loading={!containerSpecs.length}
                placeholder={containerSpecs.length ? '选择柜型' : '柜型清单读取中…'}
                onChange={(value) => { setContainerCode(value); setMulti(null) }}
                options={containerSpecs.map((item) => ({
                  value: item.code,
                  label: item.provenance === 'default_estimate'
                    ? `${item.code} · 未核实尺寸`
                    : item.code,
                }))} />
            </div>            {!containerSpecs.length && (
              <Text type="danger" style={{ fontSize: 12 }}>
                柜型清单取不到，无法选择柜型；请刷新重试
              </Text>
            )}
            {/* 尺寸只从服务端权威规格取，前端不写任何数字：口径改了这里跟着改，
                用户在下单前就能核对"选中的柜子到底多大、门多高"。 */}
            {selectedSpec && selectedSpec.internal_length_mm ? (
              <div data-testid="container-spec-hint" style={{ fontSize: 11, color: '#64748b', lineHeight: 1.5 }}>
                <div>
                  内 {selectedSpec.internal_length_mm}×{selectedSpec.internal_width_mm}×{selectedSpec.internal_height_mm} mm
                </div>
                {selectedSpec.door_width_mm && selectedSpec.door_height_mm ? (
                  <div>门 {selectedSpec.door_width_mm}×{selectedSpec.door_height_mm} mm</div>
                ) : null}
              </div>
            ) : null}
          </Col>
          <Col xs={12} md={3}>
            <Text type="secondary">柜数</Text>
            <InputNumber min={1} max={20} style={{ width: '100%' }} value={containerCount}
              onChange={(value) => { setContainerCount(value ?? 1); setMulti(null) }} />
          </Col>
          <Col xs={12} md={5}>
            <Text type="secondary">最高可摞层数</Text>
            <InputNumber min={1} max={6} style={{ width: '100%' }} value={maxLayers}
              disabled={strategyCode !== 'N_LAYER_CONSTRAINT_AWARE'}
              onChange={(value) => { setMaxLayers(value ?? 1); setMulti(null) }} />
            <Text type="secondary" style={{ fontSize: 12 }}>
              {strategyCode === 'N_LAYER_CONSTRAINT_AWARE'
                ? '全局层数预算，各品类上限仍按档案'
                : '仅多层约束求解使用层数'}
            </Text>
          </Col>
          <Col xs={12} md={6}>
            <Text type="secondary">硬高度上限 mm</Text>
            <span data-testid="height-limit-input" style={{ display: 'block' }}>
              <InputNumber min={500} max={3000} step={50} style={{ width: '100%' }}
                value={heightLimit ?? undefined} placeholder="不限"
                status={heightExceedsDoor ? 'error' : undefined}
                onChange={(value) => { setHeightLimit(value ?? null); setMulti(null) }} />
            </span>
            <span data-testid="door-height-hint">
              <Text type={heightExceedsDoor ? 'danger' : 'secondary'} style={{ fontSize: 12 }}>
                {doorHeight === null
                  ? '按现场可装高度填写'
                  : heightExceedsDoor
                    ? `${containerCode} 门口净高仅 ${doorHeight} mm，此上限装不进门`
                    : `${containerCode} 门口净高 ${doorHeight} mm`}
              </Text>
            </span>
          </Col>
        </Row>

        <div className="section-gap">
          <Space align="baseline" wrap>
            <Text strong>特殊规则</Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              勾选即本次生效；不勾按严格口径（不允许上重、不允许底面覆压、要求体积递减、平均分垛）。
            </Text>
          </Space>
          <div style={{ marginTop: 8 }}>
            <Checkbox.Group value={rules} onChange={(values) => { setRules(values as RuleKey[]); setMulti(null) }}>
              <Space wrap size={18}>
                {RULE_OPTIONS.map((option) => {
                  const declared = ruleState[option.value]
                  const available = declared !== null
                  const suffix = !available ? ''
                    : option.value === 'mass_inversion' ? `（${declared}%）`
                      : option.value === 'oversize_base' ? `（≥${declared} 倍底面积）`
                        : ''
                  return (
                    <Tooltip key={option.value}
                      title={available ? option.help
                        : `当前档案未声明 ${option.policyKey}，不能在此临时创造口径；请先在客户档案登记。`}>
                      <Checkbox value={option.value} disabled={!available}>
                        {option.label}{suffix}
                      </Checkbox>
                    </Tooltip>
                  )
                })}
              </Space>
            </Checkbox.Group>
          </div>
          <Space wrap className="section-gap" size={10}>
            <Text type="secondary">求解策略</Text>
            <Select style={{ width: 240 }} value={strategyCode}
              onChange={(value) => { setStrategyCode(value); setMulti(null) }}
              options={[
                { value: 'N_LAYER_CONSTRAINT_AWARE', label: '多层约束求解（执行层数与特殊规则）' },
                { value: 'TWO_LAYER_WEIGHT_AWARE', label: '双层重量优先' },
                { value: 'PROFILE_DEFAULT', label: '跟随客户档案默认' },
              ]} />
            {strategyCode !== 'N_LAYER_CONSTRAINT_AWARE' && (
              <Text type="warning" style={{ fontSize: 12 }}>
                该策略不执行层数上限与特殊规则，仅按两层解算。
              </Text>
            )}
          </Space>
        </div>

        {pendingFindings.length > 0 && (
          <Alert className="section-gap" type="warning" showIcon
            message={`识别有 ${pendingFindings.length} 项提示需要确认（不影响计算，但要记录已阅）`}
            description={(
              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {pendingFindings.map((code) => (
                    <li key={code}>
                      <Text code>{code}</Text>
                      {preview?.issues.find((issue) => issue.code === code)?.message
                        ? ` · ${preview.issues.find((issue) => issue.code === code)?.message}`
                        : ''}
                    </li>
                  ))}
                </ul>
                <Checkbox checked={acknowledgeAll} onChange={(event) => setAcknowledgeAll(event.target.checked)}>
                  我已阅读上述提示，按当前识别数据计算
                </Checkbox>
              </Space>
            )} />
        )}

        <Space wrap className="section-gap" size={12} align="center">
          <Button type="primary" size="large" icon={<ThunderboltOutlined />}
            loading={planning} disabled={!preview || !profileId || heightExceedsDoor}
            onClick={() => void runPlan()}>
            {planning ? '正在计算…' : `运行计算（${containerCount} × ${containerCode}）`}
          </Button>
          <Button disabled={!preview || !session || preview.summary.blocking_count > 0}
            loading={planning} onClick={() => void sendToPlanner()}>
            直接送入装柜
          </Button>
          <Button disabled={!session} onClick={() => setReviewOpen(true)}>
            打开解析核验
          </Button>
          <Text type="secondary">
            {preview
              ? `识别 ${preview.summary.item_count} 行 / ${preview.summary.package_count} 件；点击运行即按上方配置排柜`
              : '上传后即可按上方配置一键排柜'}
          </Text>
        </Space>
      </Card>

      <div ref={resultRef} />

      {multi && (
        <Card bordered={false} className="section-gap" title="02 · 计算结果"
          extra={(
            <Space>
              <Tag color={multi.placed_count === multi.package_count ? 'green' : 'orange'}>
                {multi.placed_count}/{multi.package_count} 件
              </Tag>
              <Tag>{multi.container_count} × {containerCode}</Tag>
            </Space>
          )}>
          <Row gutter={[14, 14]}>
            <Col xs={12} md={6}><Statistic title="装入件数" value={multi.placed_count} suffix={`/ ${multi.package_count}`} /></Col>
            <Col xs={12} md={6}><Statistic title="使用柜数" value={multi.container_count} suffix="柜" /></Col>
            <Col xs={12} md={6}><Statistic title="未装件数" value={multi.unplaced.length}
              valueStyle={{ color: multi.unplaced.length ? '#cf1322' : undefined }} /></Col>
            <Col xs={12} md={6}><Statistic title="方案评分" value={multi.scoring?.score ?? 0} precision={2} /></Col>
          </Row>

          <Alert className="section-gap" type={multi.placed_count === multi.package_count ? 'success' : 'warning'} showIcon
            message={multi.placed_count === multi.package_count
              ? '全部货物已装入指定柜数'
              : `仍有 ${multi.unplaced.length} 件未装入，可增加柜数或核对规则`}
            description={(
              <Space direction="vertical" size={4}>
                <Text type="secondary">
                  求解策略：{multiRows[0]?.strategy || '—'} · 层数预算 {maxLayers} · 限高 {heightLimit ?? '不限'} mm
                </Text>
                <Space wrap>
                  {Object.entries(multi.scoring?.objectives ?? {}).map(([key, item]) => (
                    <Tag key={key} color={item.satisfied ? 'green' : 'red'}>
                      {item.label}：{item.detail}
                    </Tag>
                  ))}
                </Space>
              </Space>
            )} />

          <Table rowKey="label" size="small" className="section-gap" pagination={false}
            dataSource={multiRows} columns={multiColumns} />

          {multi.unplaced.length > 0 && (
            <div className="section-gap">
              <Text strong>未装货物</Text>
              <Table rowKey={(row) => String(row.cargo_id ?? row.reason)} size="small" pagination={{ pageSize: 8 }}
                dataSource={multi.unplaced}
                columns={[
                  { title: '货物编号', dataIndex: 'cargo_id', width: 160 },
                  { title: '原因', dataIndex: 'reason', render: (v?: string) => v || '—' },
                ]} />
            </div>
          )}

          <Space className="section-gap" wrap>
            <Button type="primary" icon={<SendOutlined />}
              onClick={() => onSendToLoading(preview?.packages ?? [], multi)}>
              送入智能装柜方案设计
            </Button>
            <Text type="secondary">
              柜号严格等于指定柜数（C1–C{multi.container_count}），引擎不会自行增加柜数。
            </Text>
          </Space>
        </Card>
      )}

      {preview && (
        <Collapse
          className="section-gap"
          items={[
            {
              key: 'structure',
              label: `解析明细与字段映射（${preview.summary.item_count} 行 / ${preview.summary.package_count} 件${
                preview.summary.blocking_count > 0 ? ` · ${preview.summary.blocking_count} 个阻断项` : ''}）`,
              children: (
                <>
                  <Row gutter={[14, 14]}>
                    <Col xs={12} md={6}><Statistic title="货物行" value={preview.summary.item_count} /></Col>
                    <Col xs={12} md={6}><Statistic title="物理包装" value={preview.summary.package_count} suffix="件" /></Col>
                    <Col xs={12} md={6}><Statistic title="来源重量合计" value={preview.summary.total_weight_kg} precision={1} suffix="kg" /></Col>
                    <Col xs={12} md={6}><Statistic title="识别置信度" value={preview.summary.confidence * 100} precision={0} suffix="%" /></Col>
                  </Row>
                  <Descriptions size="small" bordered column={{ xs: 1, md: 3 }} className="section-gap">
                    <Descriptions.Item label="选中 Sheet">{preview.combined_sheets?.join(' + ') || preview.selected_sheet}</Descriptions.Item>
                    <Descriptions.Item label="表头行">{preview.header_row}</Descriptions.Item>
                    <Descriptions.Item label="解析状态">{confirmed ? '已确认' : '待确认'}</Descriptions.Item>
                  </Descriptions>
                  <Space wrap className="section-gap">
                    <Text strong>Sheet</Text>
                    <Select style={{ minWidth: 180 }} value={sheetName} options={preview.sheets.map((s) => ({ value: s.name, label: `${s.name}（${s.data_rows} 行）` }))}
                      onChange={(value) => { setSheetName(value); if (file) void inspect(file, { sheet: value }) }} />
                    <Text strong>表头行</Text>
                    <InputNumber min={1} value={headerRow} onChange={(value) => setHeaderRow(value ?? undefined)} />
                    <Button onClick={applyMapping} loading={busy}>重新识别映射</Button>
                    <Select allowClear style={{ minWidth: 220 }} placeholder="套用已保存模板"
                      value={templateId} onChange={(id) => id && applyTemplate(id)}
                      options={templates.map((t) => ({ value: t.template_id, label: `${t.name} v${t.version}` }))} />
                    <Button icon={<SaveOutlined />} onClick={() => setSaveOpen(true)} disabled={!preview}>保存为模板</Button>
                  </Space>

                  {(preview.summary.blocking_count > 0 || preview.summary.warning_count > 0) && (
                    <Alert className="section-gap" type={preview.summary.blocking_count ? 'error' : 'warning'} showIcon
                      message={`识别提示：${preview.summary.blocking_count} 个阻断项，${preview.summary.warning_count} 个警告`}
                      description={<ul>{preview.issues.slice(0, 12).map((issue, index) => (
                        <li key={`${issue.code}-${issue.sheet}-${issue.row}-${index}`}>
                          <Tag color={issue.level === 'BLOCKING' ? 'red' : issue.level === 'WARNING' ? 'orange' : 'default'}>{issue.level}</Tag>
                          {issue.sheet} 行 {issue.row}：{issue.message}
                        </li>
                      ))}</ul>} />
                  )}

                  <Divider titlePlacement="start" plain>字段映射</Divider>
                  <Space style={{ marginBottom: 8 }}>
                    <Button size="small" type="primary" onClick={applyMapping} loading={busy}>应用映射并重新预览</Button>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      尺寸表达式列和单独长/宽/高列任选一种；单位不明确时保留警告，不静默假定。
                    </Text>
                  </Space>
                  <Table rowKey="field" size="small" pagination={false} dataSource={mappingRows}
                    columns={mappingColumns} />

                  <Divider titlePlacement="start" plain>标准货物预览</Divider>
                  <Table rowKey={(row) => `${row.cargo_code}-${row.source_row}`} size="small"
                    dataSource={preview.items} columns={itemColumns} pagination={{ pageSize: 10 }} />
                </>
              ),
            },
          ]}
        />
      )}

      <Card bordered={false} className="section-gap" title="客户 Excel 模板档案库"
        extra={<Button size="small" onClick={() => void loadTemplates()}>刷新</Button>}>
        <Table rowKey="template_id" size="small" dataSource={templates} pagination={{ pageSize: 6 }}
          columns={[
            { title: '模板', dataIndex: 'name' },
            { title: '版本', dataIndex: 'version', width: 70, render: (v: number) => `v${v}` },
            { title: 'Sheet', dataIndex: 'sheet_name', width: 160 },
            { title: '状态', dataIndex: 'active', width: 80, render: (v: boolean) => <Tag color={v ? 'green' : 'default'}>{v ? '启用' : '停用'}</Tag> },
            { title: '最近使用', dataIndex: 'last_used_at', width: 170, render: (v?: string | null) => v ? new Date(v).toLocaleString('zh-CN') : '—' },
            { title: '操作', key: 'actions', width: 180, render: (_v, row) => (
              <Space size={4}>
                <Button size="small" type="link" disabled={!file} onClick={() => applyTemplate(row.template_id)}>套用</Button>
                <Button size="small" type="link" onClick={() => void copyTemplate(row)}>复制</Button>
                <Button size="small" type="link" danger disabled={!row.active} onClick={() => archiveTemplate(row)}>停用</Button>
              </Space>
            ) },
          ]} />
      </Card>

      <Modal title="解析确认工作台" open={reviewOpen} width={1240} footer={null}
        maskClosable={false} onCancel={() => setReviewOpen(false)}
        styles={{ body: { maxHeight: '78vh', overflowY: 'auto' } }}>
        {reviewPreview && reviewPreview.review ? (
          <ParseReviewPanel
            preview={reviewPreview}
            session={session}
            containers={containerSpecs.map((item) => ({
              code: item.code,
              name: item.name,
              door_height_mm: item.door_height_mm,
            }))}
            containerCode={containerCode}
            onContainerChange={(code) => {
              setContainerCode(code)
              setMulti(null)
            }}
            onPreviewChange={(next, nextSession) => {
              setReviewPreview(next)
              setSession(nextSession)
              setPreview({
                ...(preview as unknown as Preview),
                packages: (next as unknown as { packages?: Array<Record<string, unknown>> }).packages
                  ?? preview?.packages ?? [],
                summary: {
                  ...(preview as unknown as Preview).summary,
                  item_count: next.summary.cargo_item_line_count ?? 0,
                  package_count: next.summary.physical_package_count ?? 0,
                  total_weight_kg: next.summary.total_weight_kg ?? 0,
                  blocking_count: (next as unknown as { blocking_reasons?: unknown[] })
                    .blocking_reasons?.length ?? 0,
                  warning_count: next.issues.filter((issue) => issue.severity === 'P1').length,
                  confidence: preview?.summary.confidence ?? 0,
                },
              })
            }}
            onReinspect={reinspectFromReview}
            onConfirmed={(confirmedCode) => {
              // The panel only calls this after the server accepted the
              // confirmation; the local record has to follow, or the plan
              // button would stay disabled although the gate is open.
              setSession((current) => (current ? { ...current, status: 'CONFIRMED' } : current))
              // The box that was just confirmed is the one this page will solve
              // with: keeping the pre-confirmation choice would send a plan
              // request that disagrees with its own parse record.
              setContainerCode(confirmedCode)
              setReviewOpen(false)
              setMulti(null)
              message.success('解析已确认，可以排柜。')
            }}
            busy={busy}
            onBusy={setBusy}
          />
        ) : <Empty description="正在解析…" />}
      </Modal>

      <Modal title="保存 Excel 映射模板" open={saveOpen} onCancel={() => setSaveOpen(false)}
        onOk={() => void saveTemplate()} confirmLoading={busy} okText="保存">
        <Input value={templateName} onChange={(e) => setTemplateName(e.target.value)}
          placeholder="例如：客户箱规模板" maxLength={255} />
        <Text type="secondary">保存后将按名称递增版本；下次同一结构可直接套用。</Text>
      </Modal>
    </div>
  )
}
