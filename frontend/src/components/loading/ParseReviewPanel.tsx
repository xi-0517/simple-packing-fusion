/**
 * Parse confirmation workbench.
 *
 * Three views of one parse, in the order an operator asks the questions:
 *
 *   A 原始明细      what the workbook said, line by line, with its source row
 *   B 三层树        the same data as groups and physical packages, which is
 *                   what the solver will actually place
 *   C 异常核验      every finding, with the cell it came from and what to do
 *
 * The state at the top is not computed here.  It comes from the server, which
 * also decides whether confirming is allowed -- a screen that invented its own
 * state could disagree with the gate that refuses the import.
 *
 * Corrections go to the server and come back as a re-derived preview.  This
 * component never recomputes a total: if it did, the number on screen and the
 * number handed to the solver could differ, and the difference would be
 * invisible.
 */
import { useCallback, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Checkbox, Collapse, Descriptions, Divider,
  Empty, Input, InputNumber, Modal, Select, Space, Statistic, Table, Tabs, Tag,
  Tooltip, Typography,
} from 'antd'
import type { TableColumnsType } from 'antd'
import {
  AimOutlined, CheckCircleOutlined, EditOutlined, ExclamationCircleOutlined,
  ReloadOutlined, UndoOutlined,
} from '@ant-design/icons'
import {
  acknowledgeSession, applyEdits, confirmSession, learnTemplate, revertEdits,
} from '../../api/parseReview'
import type {
  CargoLineRow, CargoPreview, EditSpec, GroupRow, ParseSession, ReviewIssue,
  Severity,
} from '../../api/parseReview'

const { Text, Paragraph } = Typography

const severityTag: Record<Severity, { color: string; label: string }> = {
  P0: { color: 'red', label: 'P0 阻断' },
  P1: { color: 'orange', label: 'P1 需确认' },
  P2: { color: 'blue', label: 'P2 提示' },
}

const stateTag: Record<string, { color: string; label: string }> = {
  UPLOADED: { color: 'default', label: '待解析' },
  PARSING: { color: 'processing', label: '解析中' },
  NEEDS_MAPPING: { color: 'gold', label: '需指定表头' },
  NEEDS_REVIEW: { color: 'orange', label: '需人工核验' },
  READY: { color: 'green', label: '可装柜' },
  FAILED: { color: 'red', label: '解析失败' },
}

type EditDraft = {
  spec: EditSpec
  target: string
  label: string
  numbers: Record<string, number | null>
  text: string
  reason: string
}

export type ParseReviewPanelProps = {
  preview: CargoPreview
  session: ParseSession | null
  containers: Array<{ code: string; name?: string }>
  containerCode: string
  onContainerChange: (code: string) => void
  onPreviewChange: (preview: CargoPreview, session: ParseSession) => void
  /** Re-run the whole workbook with a corrected mapping.  The panel cannot do
   *  this itself: it has no file handle, only a parse. */
  onReinspect: (args: {
    sheetName?: string
    headerRow?: number
    mappingOverride?: Record<string, unknown>
  }) => Promise<void>
  /** The confirmed box type travels with the callback: it is the answer this
   *  panel just recorded, and the caller must not solve with an older one. */
  onConfirmed: (containerCode: string) => void
  busy: boolean
  onBusy: (value: boolean) => void
}

const LENGTH_UNITS = ['mm', 'cm', 'm', 'in']
const WEIGHT_UNITS = ['kg', 'kg/pc', 'kg/pkg', 'g']
const COUNT_UNITS = ['pcs', 'pkg', 'ctns']
const VOLUME_UNITS = ['cbm', 'm3']

/** Fields that can be pointed at another column, with the units that make sense. */
const MAPPING_FIELDS: Array<{ key: string; label: string; units: string[] }> = [
  { key: 'cargo_name', label: '品名', units: [] },
  { key: 'cargo_code', label: '货号', units: [] },
  { key: 'item_quantity', label: '数量', units: COUNT_UNITS },
  { key: 'package_count', label: '件数', units: COUNT_UNITS },
  { key: 'piece_net_weight', label: '单件净重', units: WEIGHT_UNITS },
  { key: 'line_net_weight', label: '行净重', units: WEIGHT_UNITS },
  { key: 'group_gross_weight', label: '毛重', units: WEIGHT_UNITS },
  { key: 'dimensions', label: '尺寸', units: LENGTH_UNITS },
  { key: 'volume_per_package', label: '单件体积', units: VOLUME_UNITS },
]

function formatNumber(value: number | null | undefined, digits = 3): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  const rounded = Number(value.toFixed(digits))
  return String(rounded)
}

/** 重量口径的机器名翻成一句话，别把 gross_customer_rule_gross 直接摆给操作员看。 */
const BASIS_LABELS: Record<string, string> = {
  gross_customer_rule_gross: '毛重（客户口径）',
  customer_rule_gross: '毛重（客户口径）',
  gross_group_total: '毛重（组合计）',
  gross_per_package: '毛重（每箱）',
  net_only: '仅净重',
  package_total_unlabelled: '未标净/毛',
  group_gross_not_per_package: '组毛重未拆到每箱',
}

function basisLabel(basis: string | null | undefined): string {
  if (!basis) return ''
  return BASIS_LABELS[basis] ?? basis
}

function rawText(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'string') return value
  if (typeof value === 'number') return String(value)
  const record = value as Record<string, unknown>
  const declared = record.declared_kg ?? record.declared
  const detail = record.detail_sum_kg ?? record.detail
  const diff = record.difference_kg ?? record.difference
  if (declared !== undefined || detail !== undefined) {
    return `声明 ${formatNumber(declared as number)} / 明细 ${formatNumber(detail as number)} / 差 ${formatNumber(diff as number)}`
  }
  if (record.raw !== undefined) return String(record.raw ?? '—')
  return JSON.stringify(value)
}

export function ParseReviewPanel(props: ParseReviewPanelProps) {
  const {
    preview, session, containers, containerCode, onContainerChange,
    onPreviewChange, onReinspect, onConfirmed, busy, onBusy,
  } = props
  const { message } = AntApp.useApp()
  const review = preview.review
  const state = review.state
  const issues = review.issues
  const groups = preview.groups || []
  const lines = preview.cargo_lines || []
  // This sheet's single weight column may be a gross weight.  When a customer
  // profile says so, the numbers are still the numbers the sheet printed, but
  // printing 净重 over them would name them something the sheet never said.
  const isGrossBasis = ((preview.weight_basis ?? 'net') as string) === 'gross'
  const pieceWeightLabel = isGrossBasis ? '单件毛重' : '单件净重'
  const lineWeightLabel = isGrossBasis ? '行毛重' : '行净重'
  const weightShortLabel = isGrossBasis ? '毛重' : '净重'
  const mappingFields = MAPPING_FIELDS.map((field) => {
    if (field.key === 'piece_net_weight') return { ...field, label: pieceWeightLabel }
    if (field.key === 'line_net_weight') return { ...field, label: lineWeightLabel }
    return field
  })

  const [tab, setTab] = useState('rows')
  const [focusRow, setFocusRow] = useState<number | null>(null)
  const [focusGroup, setFocusGroup] = useState<string | null>(null)
  const [draft, setDraft] = useState<EditDraft | null>(null)
  const [acknowledged, setAcknowledged] = useState<string[]>(
    session?.acknowledged ?? [],
  )
  const [reparseHint, setReparseHint] = useState<Record<string, unknown> | null>(null)
  const [mapOpen, setMapOpen] = useState(false)
  const [mapSheet, setMapSheet] = useState<string | undefined>(
    preview.selected_sheet ?? undefined,
  )
  const [mapHeader, setMapHeader] = useState<number | null>(preview.header_row)
  const [mapColumns, setMapColumns] = useState<Record<string, string>>({})
  const [mapUnits, setMapUnits] = useState<Record<string, string>>({})
  // Learning a template is opt-in and named: the server refuses to learn from
  // an unconfirmed session, and this switch is where a person says "yes, this
  // mapping is the right one for this customer from now on".
  const [saveAsTemplate, setSaveAsTemplate] = useState(false)
  const [templateName, setTemplateName] = useState('')

  const editLog = preview.edit_log ?? session?.edits ?? []
  const ackKey = useCallback(
    (issue: ReviewIssue) => issue.finding_key || issue.code,
    [],
  )
  // A finding is answered when its own key is recorded.  A bare code is also
  // honoured, because sessions recorded before findings were keyed separately
  // stored the code; the server applies the same rule.
  const isAcked = useCallback(
    (issue: ReviewIssue) => (
      acknowledged.includes(ackKey(issue)) || acknowledged.includes(issue.code)
    ),
    [ackKey, acknowledged],
  )
  const missingAcks = useMemo(
    () => issues.filter((issue) => issue.requires_acknowledgement && !isAcked(issue)),
    [issues, isAcked],
  )

  const busyRun = useCallback(async (work: () => Promise<void>) => {
    onBusy(true)
    try {
      await work()
    } catch (error) {
      message.error(error instanceof Error ? error.message : '操作失败')
    } finally {
      onBusy(false)
    }
  }, [message, onBusy])

  /**
   * Send an answer to the server and take its verdict back.
   *
   * Ticking "已知悉" and choosing a container are both answers to a finding, and
   * the server decides whether they are enough.  Sending them immediately keeps
   * the state on screen equal to the state the confirm endpoint will enforce --
   * a locally computed "ready" that the API then rejects is the exact mismatch
   * this avoids.
   */
  const recordAnswers = useCallback((next: {
    acknowledged?: string[]
    container_code?: string | null
  }) => {
    if (!session) return
    void busyRun(async () => {
      const result = await acknowledgeSession(session.session_id, next)
      onPreviewChange({ ...preview, review: result.review }, result.session)
    })
  }, [busyRun, onPreviewChange, preview, session])

  const toggleAck = useCallback((issue: ReviewIssue) => {
    const key = ackKey(issue)
    const next = isAcked(issue)
      // Dropping both spellings keeps a legacy bare-code answer from
      // resurrecting itself after a single finding is un-ticked.
      ? acknowledged.filter((item) => item !== key && item !== issue.code)
      : [...acknowledged, key]
    setAcknowledged(next)
    recordAnswers({ acknowledged: next })
  }, [ackKey, acknowledged, isAcked, recordAnswers])

  const chooseContainer = useCallback((code: string) => {
    onContainerChange(code)
    recordAnswers({ container_code: code })
  }, [onContainerChange, recordAnswers])

  const submitEdit = useCallback((edit: Record<string, unknown>) => {
    if (!session) {
      message.warning('请先建立解析记录后再修正。')
      return
    }
    void busyRun(async () => {
      const result = await applyEdits(session.session_id, [edit])
      onPreviewChange(result.preview, result.session)
      if (result.requires_reparse) {
        setReparseHint(result.reparse_hints)
        message.info('该修正需要按新映射重新解析，请点击「按新映射重新解析」。')
      } else {
        message.success('已修正，合计已按修正后的解析重算。')
      }
      setDraft(null)
    })
  }, [busyRun, message, onPreviewChange, session])

  const revert = useCallback(() => {
    if (!session) return
    void busyRun(async () => {
      const result = await revertEdits(session.session_id)
      onPreviewChange(result.preview, result.session)
      setAcknowledged([])
      message.success('已撤销全部修正，回到工作簿原始解析结果。')
    })
  }, [busyRun, message, onPreviewChange, session])

  const confirm = useCallback(() => {
    if (!session) {
      message.warning('请先建立解析记录。')
      return
    }
    if (!containerCode) {
      message.warning('请先确认箱型。')
      return
    }
    if (saveAsTemplate && !templateName.trim()) {
      message.warning('请填写模板名称，或取消「存为解析模板」。')
      return
    }
    void busyRun(async () => {
      await confirmSession(session.session_id, {
        container_code: containerCode, acknowledged,
      })
      if (saveAsTemplate && templateName.trim()) {
        // Confirmed first, then learned: the template records the mapping this
        // session was actually confirmed with, not a draft.
        const template = await learnTemplate(
          session.session_id, templateName.trim(), session.customer_id,
        )
        message.success(`已存为客户模板「${template.name}」v${template.version}。`)
      }
      message.success('解析已确认，开始进入装柜计算。')
      onConfirmed(containerCode)
    })
  }, [acknowledged, busyRun, containerCode, message, onConfirmed, saveAsTemplate,
      session, templateName])

  const openLineEdit = useCallback((capability: string, line: CargoLineRow) => {
    const spec = review.capabilities.find((item) => item.key === capability)
    if (!spec) return
    const current = capability === 'line_quantity'
      ? line.item_quantity
      : capability === 'line_net_weight' ? line.line_net_weight_kg : null
    setDraft({
      spec, target: String(line.source_row),
      label: `第 ${line.source_row} 行 · ${line.cargo_name || line.cargo_code || '—'}`,
      numbers: {
        item_quantity: capability === 'line_quantity' ? current : null,
        line_net_weight: capability === 'line_net_weight' ? current : null,
      },
      text: capability === 'line_label' ? (line.cargo_name || '') : '',
      reason: '',
    })
  }, [review.capabilities])

  const openGroupEdit = useCallback((capability: string, group: GroupRow) => {
    const spec = review.capabilities.find((item) => item.key === capability)
    if (!spec) return
    setDraft({
      spec, target: group.group_key,
      label: `包装组 ${group.group_key}`,
      numbers: {
        package_count: group.package_count,
        length_mm: group.length_mm,
        width_mm: group.width_mm,
        height_mm: group.height_mm,
        volume_per_package_m3: group.volume_per_package_m3,
        gross_weight_total_kg: group.gross_weight_total_kg,
      },
      text: group.package_type || '',
      reason: '',
    })
  }, [review.capabilities])

  const submitDraft = useCallback(() => {
    if (!draft) return
    const { spec } = draft
    const edit: Record<string, unknown> = {
      capability: spec.key, target: draft.target, reason: draft.reason || null,
    }
    if (spec.key === 'group_dimensions') {
      edit.value = {
        length_mm: draft.numbers.length_mm,
        width_mm: draft.numbers.width_mm,
        height_mm: draft.numbers.height_mm,
      }
    } else if (spec.key === 'line_quantity') {
      edit.value = draft.numbers.item_quantity
    } else if (spec.key === 'line_net_weight') {
      edit.value = draft.numbers.line_net_weight
    } else if (spec.key === 'group_volume') {
      edit.value = draft.numbers.volume_per_package_m3
    } else if (spec.key === 'group_gross_weight') {
      edit.value = draft.numbers.gross_weight_total_kg
    } else if (spec.key === 'group_package_count') {
      edit.value = draft.numbers.package_count
    } else {
      edit.value = draft.text
    }
    submitEdit(edit)
  }, [draft, submitEdit])

  const locate = useCallback((issue: ReviewIssue) => {
    const code = issue.fix_capability
    if (issue.row) {
      setFocusRow(issue.row)
      setFocusGroup(null)
      setTab('rows')
      return
    }
    const group = groups.find((item) => (item.issues || [])
      .some((entry) => entry.code === issue.code))
    if (group) {
      setFocusGroup(group.group_key)
      setFocusRow(null)
      setTab('tree')
      return
    }
    if (code && code.startsWith('group_') && groups.length) {
      setFocusGroup(groups[0].group_key)
      setTab('tree')
    }
  }, [groups])

  // ------------------------------------------------------------ view A
  const lineColumns: TableColumnsType<CargoLineRow> = [
    { title: '源行', dataIndex: 'source_row', width: 70 },
    { title: '货号', dataIndex: 'cargo_code', width: 130, render: (v) => v || '—' },
    { title: '品名', dataIndex: 'cargo_name', ellipsis: true, render: (v) => v || '—' },
    { title: '图号', dataIndex: 'drawing_no', width: 120, render: (v) => v || '—' },
    {
      title: '数量', dataIndex: 'item_quantity', width: 90, align: 'right',
      render: (v) => formatNumber(v, 3),
    },
    {
      title: pieceWeightLabel, dataIndex: 'piece_net_weight_kg', width: 110, align: 'right',
      render: (v) => formatNumber(v, 3),
    },
    {
      title: lineWeightLabel, dataIndex: 'line_net_weight_kg', width: 110, align: 'right',
      render: (v) => formatNumber(v, 3),
    },
    { title: '组', dataIndex: 'group_key', width: 90, render: (v) => v || '—' },
    {
      title: '修正', key: 'actions', width: 190,
      render: (_, line) => (
        <Space size={4}>
          <Tooltip title="修正该行数量">
            <Button size="small" type="link" icon={<EditOutlined />}
              onClick={() => openLineEdit('line_quantity', line)}>数量</Button>
          </Tooltip>
          <Tooltip title={`修正该行${weightShortLabel}`}>
            <Button size="small" type="link" icon={<EditOutlined />}
              onClick={() => openLineEdit('line_net_weight', line)}>{weightShortLabel}</Button>
          </Tooltip>
          <Tooltip title="修正品名/货号">
            <Button size="small" type="link"
              onClick={() => openLineEdit('line_label', line)}>品名</Button>
          </Tooltip>
        </Space>
      ),
    },
  ]

  // ------------------------------------------------------------ view B
  const groupColumns: TableColumnsType<GroupRow> = [
    { title: '包装组', dataIndex: 'group_key', width: 110 },
    {
      title: '件数', dataIndex: 'package_count', width: 90, align: 'right',
      render: (v, group) => (
        <Space size={4}>
          <Text>{formatNumber(v, 3)}</Text>
          {group.package_count_anchor_row ? (
            <Tooltip title={`件数读自第 ${group.package_count_anchor_row} 行（可能是合并单元格）`}>
              <Tag color="gold">共用</Tag>
            </Tooltip>
          ) : null}
        </Space>
      ),
    },
    {
      title: '尺寸 mm', key: 'dims', width: 190,
      render: (_, group) => (group.length_mm && group.width_mm && group.height_mm
        ? `${formatNumber(group.length_mm, 0)}×${formatNumber(group.width_mm, 0)}×${formatNumber(group.height_mm, 0)}`
        : '—'),
    },
    {
      title: '单件体积 m³', key: 'volume', width: 150, align: 'right',
      render: (_, group) => (
        <Space direction="vertical" size={0}>
          <Text>{formatNumber(group.volume_per_package_m3, 6)}</Text>
          {group.computed_volume_m3 !== null
            && group.volume_per_package_m3 !== null
            && Math.abs(group.computed_volume_m3 - group.volume_per_package_m3) > 1e-6 ? (
              <Text type="secondary" style={{ fontSize: 11 }}>
                尺寸算得 {formatNumber(group.computed_volume_m3, 6)}
              </Text>
            ) : null}
        </Space>
      ),
    },
    {
      title: '净重 kg', dataIndex: 'net_weight_total_kg', width: 110, align: 'right',
      render: (v) => formatNumber(v, 3),
    },
    {
      title: '毛重 kg', dataIndex: 'gross_weight_total_kg', width: 130, align: 'right',
      render: (v, group) => (
        <Space direction="vertical" size={0}>
          <Text>{formatNumber(v, 3)}</Text>
          <Text type="secondary" style={{ fontSize: 11 }}>{basisLabel(group.planning_mass_basis)}</Text>
        </Space>
      ),
    },
    { title: '类型', dataIndex: 'package_type', width: 90, render: (v) => v || '—' },
    {
      title: '修正', key: 'actions', width: 300,
      render: (_, group) => (
        <Space size={2} wrap>
          <Button size="small" type="link"
            onClick={() => openGroupEdit('group_package_count', group)}>件数</Button>
          <Button size="small" type="link"
            onClick={() => openGroupEdit('group_dimensions', group)}>尺寸</Button>
          <Button size="small" type="link"
            onClick={() => openGroupEdit('group_volume', group)}>体积</Button>
          <Button size="small" type="link"
            onClick={() => openGroupEdit('group_gross_weight', group)}>毛重</Button>
          <Button size="small" type="link"
            onClick={() => openGroupEdit('group_package_type', group)}>类型</Button>
          {group.package_count_anchor_row
            && (anchorCounts[group.package_count_anchor_row] || []).length > 1 ? (
              <Tooltip title="该组与其他组共用同一个件数单元格；若实际各自成箱，在这里解除">
                <Button size="small" type="link" danger
                  onClick={() => splitShared(group)}>解除共用</Button>
              </Tooltip>
            ) : null}
        </Space>
      ),
    },
  ]

  // ------------------------------------------------------------ view C
  const issueColumns: TableColumnsType<ReviewIssue> = [
    {
      title: '级别', dataIndex: 'severity', width: 100,
      render: (v: Severity) => <Tag color={severityTag[v].color}>{severityTag[v].label}</Tag>,
    },
    { title: '代码', dataIndex: 'code', width: 210,
      render: (v, issue) => (issue.subtype ? `${v}/${issue.subtype}` : v) },
    { title: '描述', dataIndex: 'description', ellipsis: true },
    {
      title: '位置', key: 'where', width: 170,
      render: (_, issue) => (
        <Space direction="vertical" size={0}>
          <Text>{issue.sheet || '—'}</Text>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {issue.cell || (issue.row ? `第 ${issue.row} 行` : '整票')}
          </Text>
        </Space>
      ),
    },
    {
      title: '原始值', key: 'raw', width: 220, ellipsis: true,
      render: (_, issue) => <Text type="secondary">{rawText(issue.raw_value)}</Text>,
    },
    { title: '当前判断', dataIndex: 'judgment', ellipsis: true },
    { title: '建议', dataIndex: 'suggestion', ellipsis: true },
    {
      title: '能否继续', key: 'continue', width: 100,
      render: (_, issue) => (issue.allow_continue
        ? <Tag color="green">可继续</Tag>
        : <Tag color="red">不可继续</Tag>),
    },
    {
      title: '操作', key: 'ops', width: 160,
      render: (_, issue) => (
        <Space size={2}>
          <Button size="small" type="link" icon={<AimOutlined />}
            onClick={() => locate(issue)}>定位</Button>
          {issue.requires_acknowledgement ? (
            <Button size="small" type="link" onClick={() => toggleAck(issue)}>
              {isAcked(issue) ? '取消知悉' : '已知悉'}
            </Button>
          ) : null}
        </Space>
      ),
    },
  ]

  const rowClass = useCallback(
    (record: CargoLineRow) => (record.source_row === focusRow ? 'parse-focus-row' : ''),
    [focusRow],
  )

  const groupExpand = (group: GroupRow) => (
    <Space direction="vertical" size={4} style={{ width: '100%' }}>
      <Text type="secondary">组内明细（{group.lines.length} 行）</Text>
      <Table
        size="small" pagination={false} rowKey={(line) => `l-${line.source_row}`}
        dataSource={group.lines}
        columns={[
          { title: '源行', dataIndex: 'source_row', width: 70 },
          { title: '货号', dataIndex: 'cargo_code', width: 140, render: (v) => v || '—' },
          { title: '品名', dataIndex: 'cargo_name', ellipsis: true },
          { title: '数量', dataIndex: 'item_quantity', width: 90, align: 'right' },
          { title: lineWeightLabel, dataIndex: 'line_net_weight_kg', width: 110, align: 'right' },
        ]}
        scroll={{ x: 'max-content' }}
      />
      {group.issues?.length ? (
        <Alert type="warning" showIcon
          message={group.issues.map((entry) => `${entry.severity} ${entry.message}`).join('；')} />
      ) : null}
    </Space>
  )
  // The three volume totals are computed on the server; this only explains the
  // gap, cell by cell, instead of restating a number the panel cannot derive.
  const volumeAudit = useMemo(() => {
    const audit = (preview.volume_audit || {}) as {
      row_overcount_m3?: number
      counted_twice_groups?: Array<{
        group_key: string; cell: string | null; line_rows: number[];
        volume_per_package_m3: number; extra_m3: number;
      }>
    }
    return {
      row_overcount_m3: audit.row_overcount_m3,
      counted_twice_groups: audit.counted_twice_groups ?? [],
    }
  }, [preview.volume_audit])

  const counts = review.counts
  const editing = draft

  // Groups sharing one count cell are one carton today; the operator may know
  // better.  Offering the split only where the sheet actually merged keeps the
  // button off the 79 groups where it would mean nothing.
  const anchorCounts = useMemo(() => {
    const map: Record<number, string[]> = {}
    for (const group of groups) {
      const anchor = group.package_count_anchor_row
      if (!anchor) continue
      map[anchor] = [...(map[anchor] || []), group.group_key]
    }
    return map
  }, [groups])

  const splitShared = useCallback((group: GroupRow) => {
    const anchor = group.package_count_anchor_row
    const siblings = anchor
      ? [group.group_key, ...(anchorCounts[anchor] || []).filter((k) => k !== group.group_key)]
      : [group.group_key]
    const value: Record<string, number> = {}
    for (const key of siblings) value[key] = 1
    submitEdit({
      capability: 'group_split', targets: siblings, value,
      reason: '共用件数单元格，实际各自独立成箱',
    })
  }, [anchorCounts, submitEdit])

  const submitMapping = useCallback(() => {
    const override: Record<string, unknown> = {}
    for (const field of MAPPING_FIELDS) {
      const column = mapColumns[field.key]
      const unit = mapUnits[field.key]
      if (!column) continue
      override[field.key] = unit ? { column, unit } : column
    }
    void busyRun(async () => {
      await onReinspect({
        sheetName: mapSheet, headerRow: mapHeader ?? undefined,
        mappingOverride: Object.keys(override).length ? override : undefined,
      })
      setMapOpen(false)
    })
  }, [busyRun, mapColumns, mapHeader, mapSheet, mapUnits, onReinspect])


  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Alert
        type={state.state === 'READY' ? 'success'
          : state.state === 'FAILED' ? 'error'
            : state.state === 'NEEDS_REVIEW' ? 'warning' : 'info'}
        showIcon
        message={(
          <Space size={8} wrap>
            <Tag color={stateTag[state.state]?.color}>{stateTag[state.state]?.label}</Tag>
            <Text strong>{state.label}</Text>
            <Text>{state.reason || state.hint}</Text>
          </Space>
        )}
        description={(
          <Space size={16} wrap>
            <Text type="secondary">
              P0 {state.blocking_count} · P1 {state.warning_count} · P2 {state.info_count}
            </Text>
            <Text type="secondary">工作表 {preview.selected_sheet || '—'}</Text>
            <Text type="secondary">表头行 {preview.header_row ?? '—'}</Text>
            <Text type="secondary">解析器 {preview.parser_version}</Text>
            {isGrossBasis ? (
              <Text type="secondary">
                重量口径：客户档案规定该列记毛重（净重未申报，数值原样未改）
              </Text>
            ) : null}
          </Space>
        )}
      />

      <Space size={24} wrap>
        <Statistic title="明细行 cargo_item_line_count" value={counts.cargo_item_line_count ?? 0} />
        <Statistic title="包装组 package_group_count" value={counts.package_group_count ?? 0} />
        <Statistic title="物理包装 physical_package_count" value={counts.physical_package_count ?? 0} />
        <Statistic title="件数 item_quantity" value={formatNumber(preview.summary.item_quantity as number, 3)} />
        <Statistic title="净重 kg" value={formatNumber(preview.summary.net_weight_kg as number, 3)} />
        <Statistic title="毛重 kg" value={formatNumber(preview.summary.gross_weight_kg as number, 3)} />
        <Statistic title="物理包装体积 m³"
          value={formatNumber(preview.summary.physical_package_volume_total_m3 as number, 6)} />
        <Statistic title="逐行体积 m³"
          value={formatNumber(preview.summary.source_row_volume_total_m3 as number, 6)} />
        <Statistic title="整票申报体积 m³"
          value={formatNumber(preview.summary.shipment_declared_volume_total_m3 as number, 6)} />
      </Space>
      <Text type="secondary" style={{ fontSize: 12 }}>
        三种体积都保留、不调平：装柜空间按物理包装体积计算，逐行体积只用于核对申报，
        整票申报体积是表尾自己写的合计。
        {volumeAudit.counted_twice_groups.length ? (
          <Tooltip title={(
            <div>
              {volumeAudit.counted_twice_groups.map((item) => (
                <div key={item.group_key}>
                  包装 {item.group_key} · {item.cell ?? '—'}（明细行 {item.line_rows.join('、')}）
                  · 单箱 {formatNumber(item.volume_per_package_m3, 4)} m³ · 多计 {formatNumber(item.extra_m3, 4)} m³
                </div>
              ))}
            </div>
          )}>
            <Text style={{ fontSize: 12, marginLeft: 6, borderBottom: '1px dashed currentColor' }}>
              逐行多计 {formatNumber(volumeAudit.row_overcount_m3 ?? 0, 4)} m³
              （{volumeAudit.counted_twice_groups.length} 个包装含多条明细）
            </Text>
          </Tooltip>
        ) : null}
      </Text>

      <Space wrap>
        <Text strong>箱型</Text>
        <Select
          style={{ width: '100%', maxWidth: 220 }} value={containerCode || undefined}
          placeholder="请选择实际箱型"
          onChange={chooseContainer}
          options={containers.map((item) => ({
            value: item.code, label: `${item.code}${item.name ? ` · ${item.name}` : ''}`,
          }))}
        />
        {review.container.raw ? (
          <Text type="secondary">
            工作表原文「{review.container.raw}」
            {review.container.status === 'NEEDS_CONFIRMATION' ? '（无法唯一对应，需人工确认）' : ''}
          </Text>
        ) : null}
        <Button size="small" onClick={() => setMapOpen((value) => !value)}>
          {mapOpen ? '收起映射修正' : '映射修正（改列 / 表头 / 单位）'}
        </Button>
      </Space>

      {mapOpen ? (
        <Card size="small" title="映射修正（修改后需要整表重新解析）"
          extra={<Button size="small" onClick={() => setMapOpen(false)}>收起</Button>}>
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <Alert type="info" showIcon
              message="列映射、表头行、工作表、列单位这四项无法套用到已经读过的行上，提交后会按新映射重新读取工作簿。"
              description="重新解析会替换当前预览；此前的字段修正若仍适用需要重新提交。" />
            <Space wrap>
              <Text strong>工作表</Text>
              <Select
                style={{ width: '100%', maxWidth: 220 }} value={mapSheet} allowClear
                placeholder="保持自动选择"
                onChange={(value) => setMapSheet(value)}
                options={(preview.sheets || []).map((sheet) => ({
                  value: sheet.name,
                  label: `${sheet.name}${sheet.data_rows ? ` · ${sheet.data_rows} 行` : ''}`,
                }))}
              />
              <Text strong>表头行</Text>
              <InputNumber min={1} value={mapHeader}
                onChange={(value) => setMapHeader(value)} />
            </Space>
            <Table
              size="small" pagination={false}
              rowKey={(row) => row.key}
              dataSource={mappingFields}
              columns={[
                { title: '字段', dataIndex: 'label', width: 120 },
                {
                  title: '列', key: 'column', width: 260,
                  render: (_, field) => (
                    <Select
                      style={{ width: '100%' }} allowClear
                      value={mapColumns[field.key]
                        ?? preview.mapping?.[field.key]?.column ?? undefined}
                      onChange={(value) => setMapColumns((current) => ({
                        ...current, [field.key]: value,
                      }))}
                      options={(preview.columns || []).map((column) => ({
                        value: column.column,
                        label: `${column.column} · ${column.header || '（无表头）'}`
                          + `${column.semantic_field ? ` → ${column.semantic_field}` : ''}`,
                      }))}
                    />
                  ),
                },
                {
                  title: '单位', key: 'unit', width: 180,
                  render: (_, field) => (field.units.length ? (
                    <Select
                      style={{ width: '100%' }} allowClear placeholder="按表内容识别"
                      value={mapUnits[field.key]
                        ?? preview.mapping?.[field.key]?.normalized_unit ?? undefined}
                      onChange={(value) => setMapUnits((current) => ({
                        ...current, [field.key]: value,
                      }))}
                      options={field.units.map((unit) => ({ value: unit, label: unit }))}
                    />
                  ) : <Text type="secondary">—</Text>),
                },
                {
                  title: '当前', key: 'now', width: 200,
                  render: (_, field) => {
                    const entry = preview.mapping?.[field.key]
                    return entry
                      ? <Text type="secondary">
                        {entry.column || '—'} · {entry.header || '—'}
                        {entry.normalized_unit ? ` · ${entry.normalized_unit}` : ''}
                      </Text>
                      : <Text type="secondary">未映射</Text>
                  },
                },
              ]}
              scroll={{ x: 'max-content' }}
            />
            <Button type="primary" loading={busy} onClick={submitMapping}>
              按新映射重新解析
            </Button>
          </Space>
        </Card>
      ) : null}

      {reparseHint ? (
        <Alert type="info" showIcon
          message="有修正需要按新映射重新解析"
          description={(
            <Space direction="vertical" size={2}>
              <Text type="secondary">重新解析参数：{JSON.stringify(reparseHint)}</Text>
              <Text type="secondary">
                当前预览未改动——列映射的修正不能套用到已经读过的行上。
              </Text>
            </Space>
          )} />
      ) : null}

      <Tabs
        activeKey={tab} onChange={setTab}
        items={[
          {
            key: 'rows', label: `A 原始明细（${lines.length}）`,
            children: lines.length ? (
              <Table
                size="small" rowKey={(line) => `r-${line.source_row}`}
                dataSource={lines} columns={lineColumns}
                rowClassName={rowClass}
                pagination={{ pageSize: 20, showSizeChanger: false }}
                scroll={{ x: 'max-content' }}
              />
            ) : <Empty description="没有解析出明细行" />,
          },
          {
            key: 'tree', label: `B 包装组与物理包装（${groups.length} 组 / ${preview.packages.length} 件）`,
            children: groups.length ? (
              <Table
                size="small" rowKey="group_key" dataSource={groups}
                columns={groupColumns}
                rowClassName={(record) => (record.group_key === focusGroup ? 'parse-focus-row' : '')}
                expandable={{ expandedRowRender: groupExpand }}
                pagination={{ pageSize: 12, showSizeChanger: false }}
                scroll={{ x: 'max-content' }}
              />
            ) : <Empty description="没有识别到包装组" />,
          },
          {
            key: 'issues', label: `C 异常核验（${issues.length}）`,
            children: issues.length ? (
              <Table
                size="small" rowKey={(issue, index) => `${issue.code}-${index}`}
                dataSource={issues} columns={issueColumns}
                pagination={{ pageSize: 10, showSizeChanger: false }}
                scroll={{ x: 'max-content' }}
              />
            ) : <Empty description="没有异常" />,
          },
        ]}
      />

      <Divider style={{ margin: '4px 0' }} />
      <Space wrap align="center">
        <Checkbox checked={saveAsTemplate}
          onChange={(event) => setSaveAsTemplate(event.target.checked)}>
          存为此客户的解析模板
        </Checkbox>
        {saveAsTemplate ? (
          <Input style={{ width: '100%', maxWidth: 260 }} placeholder="模板名称，如「示例货主箱单格式」"
            value={templateName}
            onChange={(event) => setTemplateName(event.target.value)} />
        ) : null}
      </Space>
      <Text type="secondary" style={{ fontSize: 12 }}>
        模板记录的是这份表格的<b>结构特征</b>（表头文字、单位、表头行），下次同一客户换一份
        文件时会按结构重新定位字段列，列序变了也能命中；不同客户的表格不会互相套用。
      </Text>
      <Space wrap>
        <Button
          type="primary" icon={<CheckCircleOutlined />} loading={busy}
          disabled={!state.can_confirm || !containerCode || missingAcks.length > 0}
          onClick={confirm}
        >
          确认解析并进入装柜
        </Button>
        <Button icon={<UndoOutlined />} disabled={!editLog.length || busy} onClick={revert}>
          撤销全部修正（{editLog.length}）
        </Button>
        {missingAcks.length ? (
          <Text type="warning">
            还需在视图 C 标记 {missingAcks.length} 条 P1 已核验：
            {missingAcks.map((issue) => (
              issue.subtype ? `${issue.code}/${issue.subtype}` : issue.code
            )).join('、')}
          </Text>
        ) : null}
        {!state.can_confirm ? (
          <Text type="danger">当前状态不可确认：{state.reason || state.label}</Text>
        ) : null}
      </Space>

      {editLog.length ? (
        <Collapse
          size="small"
          items={[{
            key: 'log', label: `修正记录（${editLog.length} 条，含修正前后值）`,
            children: (
              <Table
                size="small" pagination={false} dataSource={editLog}
                rowKey={(record) => record.edit_id}
                columns={[
                  { title: '时间', dataIndex: 'at', width: 190,
                    render: (v: string) => (v ? v.replace('T', ' ').slice(0, 19) : '—') },
                  { title: '修正项', dataIndex: 'label', width: 130 },
                  { title: '对象', dataIndex: 'target', width: 110,
                    render: (v) => (v === null || v === undefined ? '—' : String(v)) },
                  { title: '原值', dataIndex: 'before', width: 110,
                    render: (v) => (v === null || v === undefined ? '—' : JSON.stringify(v)) },
                  { title: '新值', dataIndex: 'after', width: 110,
                    render: (v) => (v === null || v === undefined ? '—' : JSON.stringify(v)) },
                  { title: '原因', dataIndex: 'reason', ellipsis: true,
                    render: (v) => v || '—' },
                  { title: '备注', dataIndex: 'note', ellipsis: true,
                    render: (v) => v || '—' },
                ]}
                scroll={{ x: 'max-content' }}
              />
            ),
          }]}
        />
      ) : null}

      {preview.volume_audit ? (
        <Card size="small" title="体积双口径">
          <Descriptions size="small" column={{ xs: 1, sm: 2 }} items={[
            { key: 'row', label: '逐行体积 m³', children: formatNumber(
              preview.volume_audit.source_row_volume_total_m3 as number, 6) },
            { key: 'phys', label: '物理包装体积 m³', children: formatNumber(
              preview.volume_audit.physical_package_volume_total_m3 as number, 6) },
            { key: 'diff', label: '差额 m³', children: formatNumber(
              preview.volume_audit.volume_reconciliation_difference_m3 as number, 6) },
            { key: 'status', label: '核对结论', children: String(
              preview.volume_audit.volume_reconciliation_status || '—') },
          ]} />
        </Card>
      ) : null}

      <Modal
        width={{ xs: 'calc(100vw - 20px)', sm: 520 }}
        open={Boolean(editing)} title={editing ? `${editing.spec.label} · ${editing.label}` : ''}
        onCancel={() => setDraft(null)} onOk={submitDraft} okText="提交修正"
        confirmLoading={busy} destroyOnHidden
      >
        {editing ? (
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <Paragraph type="secondary" style={{ marginBottom: 0 }}>
              {editing.spec.help}
            </Paragraph>
            {editing.spec.key === 'group_dimensions' ? (
              <Space wrap style={{ width: '100%' }}>
                <InputNumber style={{ width: '100%', maxWidth: 140 }} addonBefore="长" value={editing.numbers.length_mm}
                  onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, length_mm: value } })} />
                <InputNumber style={{ width: '100%', maxWidth: 140 }} addonBefore="宽" value={editing.numbers.width_mm}
                  onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, width_mm: value } })} />
                <InputNumber style={{ width: '100%', maxWidth: 140 }} addonBefore="高" value={editing.numbers.height_mm}
                  onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, height_mm: value } })} />
              </Space>
            ) : editing.spec.key === 'line_quantity' ? (
              <InputNumber style={{ width: '100%' }} addonBefore="数量" value={editing.numbers.item_quantity}
                onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, item_quantity: value } })} />
            ) : editing.spec.key === 'line_net_weight' ? (
              <InputNumber style={{ width: '100%' }} addonBefore={`${lineWeightLabel} kg`} value={editing.numbers.line_net_weight}
                onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, line_net_weight: value } })} />
            ) : editing.spec.key === 'group_volume' ? (
              <InputNumber style={{ width: '100%' }} addonBefore="单件体积 m³"
                value={editing.numbers.volume_per_package_m3}
                onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, volume_per_package_m3: value } })} />
            ) : editing.spec.key === 'group_gross_weight' ? (
              <InputNumber style={{ width: '100%' }} addonBefore="毛重 kg"
                value={editing.numbers.gross_weight_total_kg}
                onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, gross_weight_total_kg: value } })} />
            ) : editing.spec.key === 'group_package_count' ? (
              <InputNumber style={{ width: '100%' }} addonBefore="件数"
                value={editing.numbers.package_count}
                onChange={(value) => setDraft({ ...editing, numbers: { ...editing.numbers, package_count: value } })} />
            ) : (
              <Input value={editing.text} onChange={(event) => setDraft({ ...editing, text: event.target.value })} />
            )}
            <Input.TextArea rows={2} placeholder="修正原因（会写入修正记录）"
              value={editing.reason}
              onChange={(event) => setDraft({ ...editing, reason: event.target.value })} />
            <Text type="secondary" style={{ fontSize: 12 }}>
              <ExclamationCircleOutlined /> 修正后所有合计（三种计数、体积、重量审计、包装清单）都会按修正后的解析重新计算。
            </Text>
          </Space>
        ) : null}
      </Modal>
    </Space>
  )
}

export default ParseReviewPanel
