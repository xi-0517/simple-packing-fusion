/**
 * V4.4 自主业务规则中心。
 *
 * 结构化规则编辑（不依赖 Agent、不手写 JSON）：
 *  - 规则名称/描述/客户/适用柜型、HARD/SOFT/优化偏好、优先级、启用状态
 *  - 嵌套 AND/OR 条件组（字段 + 操作符 + 比较值）
 *  - 多动作、按能力矩阵可选动作
 *  - 保存即追加新版本（append-only），历史版本只读留痕
 *  - 每项规则显示编译状态、是否真正下发 Solver/Validator 的证据
 *  - REVIEW / UNSUPPORTED / DISABLED 永不显示为“已生效”
 *  - 规则测试/模拟：匹配样本货物，可选调用 3D Solver + 生产 Validator（只读，不写正式 Plan）
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Checkbox, Divider, Empty, Input, InputNumber, Modal, Radio,
  Select, Space, Switch, Table, Tabs, Tag, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  DeleteOutlined, ExperimentOutlined, PlusOutlined,
  ReloadOutlined, SaveOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import {
  appendRuleSetVersion, compileRuleBlocks, compileRulePreview, createRuleSet,
  fetchRuleBlocks, fetchRuleCapabilities, fetchRuleSetCompiled, getRuleSet,
  listRuleSets, setRuleSetEnabled, testRuleSet,
  type CapabilityMatrix, type RuleAction, type RuleBlockCatalog, type RuleCompileResult,
  type RuleCondition, type RuleDraft, type RuleSetCompiled, type RuleSetContent,
  type RuleSetDetail, type RuleSetSummary, type RuleTestResult, type RuleSeverity,
} from '../api/ruleCenter'
import {
  addChild, describeCondition, emptyGroup, isGroup, newLeaf, parseTestPackages,
  removeAtPath, SEVERITY_LABEL, statusPresentation, updateAtPath,
  type ConditionNode, type Group, type Leaf,
} from './ruleCenterModel'

const { Text, Paragraph, Title } = Typography

const OPERATOR_FALLBACK = [
  { value: 'equals', label: '等于' }, { value: 'not_equals', label: '不等于' },
  { value: 'contains', label: '包含' }, { value: 'starts_with', label: '前缀为' },
  { value: 'ends_with', label: '后缀为' }, { value: 'in', label: '属于(逗号分隔)' },
  { value: 'not_in', label: '不属于(逗号分隔)' }, { value: 'greater_than', label: '大于' },
  { value: 'greater_equal', label: '大于等于' }, { value: 'less_than', label: '小于' },
  { value: 'less_equal', label: '小于等于' }, { value: 'is_empty', label: '为空' },
  { value: 'is_not_empty', label: '不为空' },
]

const FIELD_FALLBACK = [
  { value: 'case_id', label: 'CASE No.' }, { value: 'cargo_id', label: '货物编号' },
  { value: 'package_type', label: '包装类型' }, { value: 'cargo_name', label: '品名' },
  { value: 'description', label: '描述' }, { value: 'length_mm', label: '长度(mm)' },
  { value: 'width_mm', label: '宽度(mm)' }, { value: 'height_mm', label: '高度(mm)' },
  { value: 'gross_weight_kg', label: '毛重(kg)' }, { value: 'stackable', label: '可堆码' },
  { value: 'fragile', label: '易碎' }, { value: 'remarks', label: 'REMARKS' },
]

const NO_VALUE_OPS = new Set(['is_empty', 'is_not_empty'])
const BOOL_FIELDS = new Set(['stackable', 'fragile', 'stackable_known', 'p_sales_exact_two_layers'])

type DraftRule = Omit<RuleDraft, 'condition'> & { condition: Group }

function toGroup(condition: RuleCondition | undefined): Group {
  if (!condition) return emptyGroup('AND')
  if (isGroup(condition as ConditionNode)) return condition as Group
  return { logic: 'AND', children: [condition as Leaf] }
}

function normalizeDraft(detail: RuleSetDetail): {
  name: string; description: string; customer_name: string; container_codes: string[]
  enabled: boolean; rules: DraftRule[]
} {
  return {
    name: detail.content.name || detail.name,
    description: detail.content.description || '',
    customer_name: detail.content.customer_name || detail.customer_name || '',
    container_codes: detail.content.container_codes || [],
    enabled: Boolean(detail.content.enabled ?? detail.enabled),
    rules: (detail.content.rules || []).map((r) => ({
      rule_id: r.rule_id,
      name: r.name,
      description: r.description || '',
      severity: (r.severity || 'SOFT') as RuleSeverity,
      priority: Number(r.priority ?? 50),
      enabled: r.enabled !== false,
      version: r.version,
      condition: toGroup(r.condition),
      actions: (r.actions || []).map((a) => ({ ...a })),
    })),
  }
}

function newRule(index: number): DraftRule {
  return {
    rule_id: `R-${String(index + 1).padStart(3, '0')}`,
    name: `规则 ${index + 1}`,
    description: '',
    severity: 'SOFT',
    priority: 50,
    enabled: true,
    condition: { logic: 'AND', children: [newLeaf()] },
    actions: [{ action: 'set_color_group', value: 'A' }],
  }
}

function ValueInput({
  valueKind, value, onChange,
}: {
  valueKind: string
  value: unknown
  onChange: (next: unknown) => void
}) {
  if (valueKind === 'none') {
    return <Text type="secondary" style={{ fontSize: 12 }}>该动作无需参数</Text>
  }
  if (valueKind === 'boolean') {
    return (
      <Switch
        size="small"
        checked={Boolean(value)}
        onChange={(v) => onChange(v)}
        checkedChildren="是"
        unCheckedChildren="否"
      />
    )
  }
  if (valueKind === 'number') {
    return (
      <InputNumber
        size="small"
        style={{ width: 160 }}
        value={typeof value === 'number' ? value : (value === '' || value == null ? undefined : Number(value))}
        onChange={(v) => onChange(v ?? undefined)}
        placeholder="数值"
      />
    )
  }
  if (valueKind === 'list') {
    const text = Array.isArray(value) ? value.join(',') : String(value ?? '')
    return (
      <Input
        size="small"
        style={{ width: 240 }}
        value={text}
        placeholder="逗号分隔，如 A,B"
        onChange={(e) => onChange(e.target.value.split(',').map((x) => x.trim()).filter(Boolean))}
      />
    )
  }
  return (
    <Input
      size="small"
      style={{ width: 240 }}
      value={value == null ? '' : String(value)}
      placeholder="比较值"
      onChange={(e) => onChange(e.target.value)}
    />
  )
}

function ConditionEditor({
  group, path, fields, operators, onChange, onRemove,
}: {
  group: Group
  path: number[]
  fields: Array<{ value: string; label: string }>
  operators: Array<{ value: string; label: string }>
  onChange: (path: number[], updater: (node: RuleCondition) => RuleCondition) => void
  onRemove: (path: number[]) => void
}) {
  return (
    <div
      data-testid={`rule-condition-group-${path.join('-') || 'root'}`}
      style={{ border: '1px solid #e2e8f0', borderRadius: 8, padding: 8, background: '#f8fafc' }}
    >
      <Space size={6} wrap style={{ marginBottom: 6 }}>
        <Text style={{ fontSize: 12 }}>条件组</Text>
        <Radio.Group
          size="small"
          optionType="button"
          buttonStyle="solid"
          value={group.logic}
          onChange={(e) => {
            onChange(path, (node) => ({ ...(node as Group), logic: e.target.value }))
          }}
          options={[{ label: '全部满足 AND', value: 'AND' }, { label: '任一满足 OR', value: 'OR' }]}
        />
        <Button
          size="small"
          icon={<PlusOutlined />}
          onClick={() => onChange(path, (node) => addChild(node as Group, newLeaf()))}
        >条件</Button>
        <Button
          size="small"
          icon={<PlusOutlined />}
          onClick={() => onChange(path, (node) => addChild(node as Group, emptyGroup('OR')))}
        >子条件组</Button>
        {path.length > 0 && (
          <Button size="small" danger icon={<DeleteOutlined />} onClick={() => onRemove(path)}>
            删除该组
          </Button>
        )}
      </Space>
      {group.children.length === 0 && (
        <Text type="secondary" style={{ fontSize: 12 }}>尚未配置条件：该规则将无条件匹配全部货物（请确认）</Text>
      )}
      {group.children.map((child, idx) => {
        const childPath = [...path, idx]
        if (isGroup(child)) {
          return (
            <div key={idx} style={{ marginBottom: 6 }}>
              <ConditionEditor
                group={child}
                path={childPath}
                fields={fields}
                operators={operators}
                onChange={onChange}
                onRemove={onRemove}
              />
            </div>
          )
        }
        const leaf = child as Leaf
        const noValue = NO_VALUE_OPS.has(leaf.op)
        const valueKind = BOOL_FIELDS.has(leaf.field) ? 'boolean'
          : ['length_mm', 'width_mm', 'height_mm', 'gross_weight_kg', 'max_stack_layers'].includes(leaf.field)
            ? 'number' : 'text'
        return (
          <div key={idx} data-testid={`rule-condition-leaf-${childPath.join('-')}`}
            style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6, flexWrap: 'wrap' }}>
            <Select
              size="small" style={{ width: 150 }}
              value={leaf.field}
              showSearch
              options={fields}
              onChange={(v) => onChange(childPath, () => ({ ...leaf, field: v }))}
            />
            <Select
              size="small" style={{ width: 130 }}
              value={leaf.op}
              options={operators}
              onChange={(v) => onChange(childPath, () => ({
                ...leaf, op: v, value: NO_VALUE_OPS.has(v) ? undefined : leaf.value,
              }))}
            />
            {!noValue && (
              <ValueInput
                valueKind={valueKind}
                value={leaf.value}
                onChange={(v) => onChange(childPath, () => ({ ...leaf, value: v }))}
              />
            )}
            <Button size="small" danger icon={<DeleteOutlined />} onClick={() => onRemove(childPath)} />
          </div>
        )
      })}
    </div>
  )
}

export default function CustomerRulesPage({ onNavigate }: { onNavigate?: (page: string) => void }) {
  const { message } = AntApp.useApp()
  const [caps, setCaps] = useState<CapabilityMatrix | null>(null)
  const [list, setList] = useState<RuleSetSummary[]>([])
  const [detail, setDetail] = useState<RuleSetDetail | null>(null)
  const [draft, setDraft] = useState<{
    name: string; description: string; customer_name: string; container_codes: string[]
    enabled: boolean; rules: DraftRule[]
  } | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [preview, setPreview] = useState<RuleCompileResult | null>(null)
  const [capsOpen, setCapsOpen] = useState(false)
  const [activeTab, setActiveTab] = useState('editor')
  const [testPackagesText, setTestPackagesText] = useState(JSON.stringify([
    {
      cargo_id: 'P1', package_type: 'carton', cargo_name: '测试纸箱',
      length_mm: 600, width_mm: 400, height_mm: 300, gross_weight_kg: 10,
      package_count: 1, gross_weight_basis: 'per_package',
    },
    {
      cargo_id: 'P2', package_type: 'glass', cargo_name: '测试玻璃件',
      length_mm: 400, width_mm: 300, height_mm: 200, gross_weight_kg: 5,
      package_count: 1, gross_weight_basis: 'per_package',
    },
  ], null, 2))
  const [testContainer, setTestContainer] = useState('20GP')
  const [testRunSolver, setTestRunSolver] = useState(false)
  const [testBusy, setTestBusy] = useState(false)
  const [testResult, setTestResult] = useState<RuleTestResult | null>(null)
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null)
  const [versionCompile, setVersionCompile] = useState<RuleSetCompiled | null>(null)
  const [blockCatalog, setBlockCatalog] = useState<RuleBlockCatalog | null>(null)
  const [selectedBlocks, setSelectedBlocks] = useState<string[]>([])
  const [blockCompile, setBlockCompile] = useState<RuleCompileResult | null>(null)
  const [blockBusy, setBlockBusy] = useState(false)

  const fieldOptions = useMemo(
    () => (caps?.frontend.fields?.length ? caps.frontend.fields : FIELD_FALLBACK),
    [caps],
  )
  const operatorOptions = useMemo(
    () => (caps?.frontend.operators?.length ? caps.frontend.operators : OPERATOR_FALLBACK),
    [caps],
  )
  const actionOptions = useMemo(() => {
    if (!caps) return []
    return Object.values(caps.actions).map((cap) => ({
      value: cap.action,
      label: `${cap.frontend_label || cap.action}（${cap.action}）`,
    }))
  }, [caps])

  const refreshList = useCallback(async () => {
    try {
      setList(await listRuleSets())
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载规则集失败')
    }
  }, [message])

  useEffect(() => {
    void (async () => {
      try { setCaps(await fetchRuleCapabilities()) } catch { /* matrix drawer shows empty */ }
      try {
        const catalog = await fetchRuleBlocks()
        setBlockCatalog(catalog)
        setSelectedBlocks(catalog.blocks.filter((b) => b.default_selected).map((b) => b.block_id))
      } catch { /* block panel shows empty state */ }
      await refreshList()
    })()
  }, [refreshList])

  const openDetail = useCallback(async (id: string) => {
    try {
      const d = await getRuleSet(id)
      setDetail(d)
      setDraft(normalizeDraft(d))
      setPreview(null)
      setTestResult(null)
      setNote('')
      setActiveTab('editor')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载规则集详情失败')
    }
  }, [message])

  const startNew = () => {
    setDetail(null)
    setDraft({
      name: '', description: '', customer_name: '', container_codes: [],
      enabled: true, rules: [],
    })
    setPreview(null)
    setTestResult(null)
    setActiveTab('editor')
  }

  const runBlockCompile = useCallback(async (applyToEditor: boolean) => {
    if (!selectedBlocks.length) {
      message.warning('请先勾选至少一个规则块')
      return
    }
    setBlockBusy(true)
    try {
      const res = await compileRuleBlocks({ block_ids: selectedBlocks, name: '规则块组合' })
      setBlockCompile(res.compile)
      if (applyToEditor) {
        setDetail(null)
        setDraft({
          name: '规则块组合',
          description: '由可多选规则提示块生成，经 Rule Compiler 编译',
          customer_name: '',
          container_codes: [],
          enabled: true,
          rules: res.content.rules.map((r) => ({ ...r, condition: toGroup(r.condition) })),
        })
        setPreview(res.compile)
        setNote('')
        setActiveTab('editor')
        message.success(`已生成 ${res.content.rules.length} 条规则，ACTIVE ${res.compile.active_rule_ids.length} 条`)
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '规则块编译失败')
    } finally {
      setBlockBusy(false)
    }
  }, [selectedBlocks, message])

  const payload = (): RuleSetContent & { note?: string } => ({
    name: draft?.name || '未命名规则集',
    description: draft?.description || '',
    customer_name: draft?.customer_name || '',
    container_codes: draft?.container_codes || [],
    enabled: draft?.enabled !== false,
    rules: (draft?.rules || []).map((r) => ({
      ...r,
      condition: r.condition,
      actions: r.actions,
    })),
    note: note || undefined,
  })

  const save = async () => {
    if (!draft) return
    setBusy(true)
    try {
      const body = payload()
      const saved = detail
        ? await appendRuleSetVersion(detail.id, body)
        : await createRuleSet(body)
      const isAppend = Boolean(detail)
      setDetail(saved)
      setDraft(normalizeDraft(saved))
      setPreview(null)
      setNote('')
      await refreshList()
      message.success(isAppend ? `已追加版本 v${saved.current_version}` : `已创建规则集 v${saved.current_version}`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存规则集失败')
    } finally {
      setBusy(false)
    }
  }

  const runPreview = async () => {
    if (!draft) return
    setBusy(true)
    try {
      const res = await compileRulePreview(payload())
      setPreview(res.compile)
      message.success('已重新编译预览（未保存）')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '编译预览失败')
    } finally {
      setBusy(false)
    }
  }

  const toggleEnabled = async (enabled: boolean) => {
    if (!detail) return
    setBusy(true)
    try {
      const updated = await setRuleSetEnabled(detail.id, enabled)
      setDetail(updated)
      if (draft) setDraft({ ...draft, enabled: updated.enabled })
      await refreshList()
      message.success(enabled ? '规则集已启用' : '规则集已停用（版本内容不变）')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启用/停用失败')
    } finally {
      setBusy(false)
    }
  }

  /** V4.7 H1：选择历史版本做只读编译预览；不改动 current_version（append-only）。 */
  const compileSelectedVersion = async (version?: number) => {
    if (!detail) return
    const target = version ?? selectedVersion ?? detail.current_version
    setBusy(true)
    try {
      const res = await fetchRuleSetCompiled(detail.id, target)
      setSelectedVersion(res.selected_version)
      setVersionCompile(res)
      message.success(`已按 v${res.selected_version} 编译预览（只读，当前版本仍为 v${detail.current_version}）`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '版本编译失败')
    } finally {
      setBusy(false)
    }
  }

  const runTest = async () => {
    if (!detail) {
      message.warning('请先保存规则集，再执行规则测试')
      return
    }
    const parsed = parseTestPackages(testPackagesText)
    if (!parsed.ok) {
      message.error(`测试货物 JSON 无效：${parsed.error}`)
      return
    }
    setTestBusy(true)
    try {
      const res = await testRuleSet(detail.id, {
        packages: parsed.rows,
        container_code: testContainer,
        run_solver: testRunSolver,
        strategy: 'ems',
        time_limit_s: 1.5,
        max_attempts: 2,
      })
      setTestResult(res)
      await refreshList()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '规则测试失败')
    } finally {
      setTestBusy(false)
    }
  }

  const updateRule = (index: number, updater: (rule: DraftRule) => DraftRule) => {
    if (!draft) return
    setDraft({
      ...draft,
      rules: draft.rules.map((r, i) => (i === index ? updater(r) : r)),
    })
    setPreview(null)
  }

  const changeCondition = (ruleIndex: number, path: number[],
    updater: (node: RuleCondition) => RuleCondition) => {
    updateRule(ruleIndex, (rule) => ({
      ...rule,
      condition: (updateAtPath(rule.condition, path, updater) as Group) || emptyGroup('AND'),
    }))
  }

  const removeCondition = (ruleIndex: number, path: number[]) => {
    updateRule(ruleIndex, (rule) => ({
      ...rule,
      condition: (removeAtPath(rule.condition, path) as Group) || emptyGroup('AND'),
    }))
  }

  const compiled: RuleCompileResult | null = preview ?? detail?.compile ?? null
  const statusByRule = useMemo(() => {
    const map = new Map<string, RuleCompileResult['rule_statuses'][number]>()
    for (const st of compiled?.rule_statuses || []) map.set(st.rule_id, st)
    return map
  }, [compiled])

  const statusColumns: ColumnsType<RuleCompileResult['rule_statuses'][number]> = [
    { title: '规则', dataIndex: 'rule_id', width: 90 },
    { title: '名称', dataIndex: 'name', width: 140 },
    { title: '语义', dataIndex: 'severity', width: 100 },
    {
      title: '状态', key: 'status', width: 160,
      render: (_, row) => {
        const p = statusPresentation(row.status, row.effective)
        return <Tag color={p.color}>{p.label}</Tag>
      },
    },
    { title: '原因', dataIndex: 'reason', render: (v) => v || '—' },
    {
      title: '下发证据', key: 'evidence',
      render: (_, row) => {
        const ev = row.execution_evidence || {}
        return (
          <div style={{ fontSize: 11, lineHeight: 1.6 }}>
            <div>
              下发 Solver：{ev.passed_to_solver
                ? <Tag color="green">是</Tag>
                : <Tag>否</Tag>}
              {ev.scope === 'SELECTION_PREFERENCE_ONLY' && <Tag color="blue">仅偏好选择</Tag>}
            </div>
            {(ev.validator_constraints_keys?.length ?? 0) > 0 && (
              <div>Validator 约束：{ev.validator_constraints_keys!.join('、')}</div>
            )}
            {(ev.solver_options_keys?.length ?? 0) > 0 && (
              <div>Solver 选项：{ev.solver_options_keys!.join('、')}</div>
            )}
          </div>
        )
      },
    },
  ]

  const capsColumns: ColumnsType<CapabilityMatrix['actions'][string]> = [
    { title: '动作', dataIndex: 'action', width: 210 },
    { title: '中文名', dataIndex: 'frontend_label', width: 140 },
    {
      title: '前端可配置', key: 'fe', width: 100,
      render: (_, row) => (row.frontend_configurable ? <Tag color="green">支持</Tag> : <Tag color="red">不支持</Tag>),
    },
    {
      title: 'Rule Compiler', key: 'comp', width: 110,
      render: (_, row) => (row.compiler_supported ? <Tag color="green">支持</Tag> : <Tag color="red">不支持</Tag>),
    },
    { title: '2D Solver', dataIndex: 'solver_2d_support', width: 100 },
    { title: '3D Solver', dataIndex: 'solver_3d_support', width: 100 },
    { title: 'Validator', dataIndex: 'validator_support', width: 100 },
    { title: '说明', dataIndex: 'notes' },
  ]

  const versionColumns: ColumnsType<RuleSetDetail['versions'][number]> = [
    { title: '版本', dataIndex: 'version', width: 70, render: (v) => `v${v}` },
    { title: '编译状态', dataIndex: 'compile_status', width: 120 },
    { title: '内容哈希', dataIndex: 'content_hash', width: 170, render: (v: string) => `${String(v).slice(0, 12)}…` },
    { title: '说明', dataIndex: 'note' },
    { title: '创建人', dataIndex: 'created_by', width: 100, render: (v) => v || '—' },
    {
      title: '时间', dataIndex: 'created_at', width: 180,
      render: (v: string | null) => (v ? new Date(v).toLocaleString() : '—'),
    },
  ]

  return (
    <div data-testid="rule-center-page">
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
        <Title level={4} style={{ margin: 0 }}>业务规则中心</Title>
        <Tag color="blue">结构化规则 · 无需 Agent</Tag>
        <Tag>append-only 版本</Tag>
        <Space style={{ marginLeft: 'auto' }} wrap>
          <Button data-testid="rule-center-new" icon={<PlusOutlined />} onClick={startNew}>新建规则集</Button>
          <Button data-testid="rule-center-refresh" icon={<ReloadOutlined />} onClick={() => { void refreshList() }}>刷新</Button>
          <Button data-testid="rule-center-capabilities" onClick={() => setCapsOpen(true)}>统一能力矩阵</Button>
          <Button data-testid="rule-center-open-hybrid" onClick={() => onNavigate?.('hybrid-lab')}>Hybrid 求解实验</Button>
        </Space>
      </div>

      <Card
        size="small"
        data-testid="rule-blocks-panel"
        title="规则提示块（可多选）"
        extra={
          <Space wrap size={8}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              已选 {selectedBlocks.length} / {blockCatalog?.blocks.length ?? 0}
            </Text>
            <Button size="small" data-testid="rule-blocks-compile" loading={blockBusy}
              onClick={() => { void runBlockCompile(false) }}>编译所选块</Button>
            <Button size="small" type="primary" data-testid="rule-blocks-apply" loading={blockBusy}
              onClick={() => { void runBlockCompile(true) }}>生成规则集草稿</Button>
          </Space>
        }
        style={{ marginBottom: 12 }}
      >
        <Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 10 }}>
          {blockCatalog?.authority_note || '规则块为模板，必须经规则中心编译后方可执行。'}
        </Paragraph>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(250px, 1fr))', gap: 8 }}>
          {(blockCatalog?.blocks || []).map((b) => {
            const checked = selectedBlocks.includes(b.block_id)
            const cap3d = b.capabilities?.solver_3d_support || 'unknown'
            const capVal = b.capabilities?.validator_support || 'unknown'
            return (
              <div
                key={b.block_id}
                data-testid={`rule-block-${b.block_id}`}
                onClick={() => setSelectedBlocks((prev) => checked
                  ? prev.filter((x) => x !== b.block_id) : [...prev, b.block_id])}
                style={{
                  border: checked ? '1px solid #1677ff' : '1px solid #e2e8f0',
                  background: checked ? '#f0f7ff' : '#fff',
                  borderRadius: 8, padding: 10, cursor: 'pointer',
                }}
              >
                <Space size={6} wrap style={{ marginBottom: 4 }}>
                  <Checkbox checked={checked} onClick={(e) => e.stopPropagation()}
                    onChange={(e) => setSelectedBlocks((prev) => e.target.checked
                      ? [...prev, b.block_id] : prev.filter((x) => x !== b.block_id))} />
                  <Text strong>{b.label}</Text>
                  <Tag color={b.severity === 'PREFERENCE' ? 'blue' : b.severity === 'HARD' ? 'red' : 'orange'}>
                    {b.severity}
                  </Tag>
                  <Tag>{b.category}</Tag>
                </Space>
                <div style={{ fontSize: 12, color: '#334155' }}>{b.description}</div>
                <Space size={4} wrap style={{ marginTop: 6 }}>
                  <Tag color={cap3d === 'supported' ? 'green' : 'default'} style={{ fontSize: 10, marginInlineEnd: 0 }}>
                    3D {cap3d}
                  </Tag>
                  <Tag color={capVal === 'supported' ? 'green' : 'default'} style={{ fontSize: 10, marginInlineEnd: 0 }}>
                    Validator {capVal}
                  </Tag>
                </Space>
                <div style={{ fontSize: 11, color: '#64748b', marginTop: 4 }}>{b.support_note}</div>
              </div>
            )
          })}
        </div>
        {blockCompile && (
          <Alert
            style={{ marginTop: 10 }}
            type="info"
            showIcon
            message={`编译结果：ACTIVE ${blockCompile.active_rule_ids.length} · REVIEW/PARTIAL ${blockCompile.review_rule_ids.length} · UNSUPPORTED ${blockCompile.unsupported_rule_ids.length}`}
            description={`下发 Solver 键：${Object.keys(blockCompile.solver_options).join(', ') || '无'}；Validator 约束键：${Object.keys(blockCompile.validator_constraints).join(', ') || '无'}。${blockCompile.authority_note}`}
          />
        )}
      </Card>

      <div style={{ display: 'grid', gridTemplateColumns: '290px minmax(0,1fr)', gap: 12 }}>
        <Card size="small" title={`规则集（${list.length}）`} data-testid="rule-center-list">
          {list.length === 0 && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚无规则集，点击「新建规则集」开始" />
          )}
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            {list.map((item) => (
              <div
                key={item.id}
                data-testid={`rule-set-item-${item.id}`}
                onClick={() => { void openDetail(item.id) }}
                style={{
                  border: detail?.id === item.id ? '1px solid #1677ff' : '1px solid #e2e8f0',
                  background: detail?.id === item.id ? '#e6f4ff' : '#fff',
                  borderRadius: 8, padding: 8, cursor: 'pointer',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Text strong style={{ flex: 1, minWidth: 0 }} ellipsis>{item.name}</Text>
                  <Tag color={item.enabled ? 'green' : 'default'}>{item.enabled ? '启用' : '停用'}</Tag>
                </div>
                <div style={{ fontSize: 11, color: '#64748b', marginTop: 2 }}>
                  v{item.current_version} · 规则 {item.rule_count} · 生效 {item.active_rule_count} · 待复核/不支持 {item.review_rule_count}
                </div>
                {item.customer_name && (
                  <div style={{ fontSize: 11, color: '#94a3b8' }}>客户：{item.customer_name}</div>
                )}
              </div>
            ))}
          </Space>
        </Card>

        <Card
          size="small"
          data-testid="rule-center-editor"
          title={detail ? `${detail.name} · v${detail.current_version}` : (draft ? '新建规则集' : '规则集编辑')}
          extra={detail && (
            <Space size={8}>
              <Text type="secondary" style={{ fontSize: 12 }}>启用</Text>
              <Switch
                size="small"
                data-testid="rule-set-enabled"
                checked={detail.enabled}
                loading={busy}
                onChange={(v) => { void toggleEnabled(v) }}
              />
            </Space>
          )}
        >
          {!draft ? (
            <Empty description="请选择左侧规则集，或新建规则集" />
          ) : (
            <>
              <Space wrap size={8} style={{ marginBottom: 10 }}>
                <Input
                  data-testid="rule-set-name"
                  placeholder="规则集名称"
                  style={{ width: 220 }}
                  value={draft.name}
                  onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                />
                <Input
                  data-testid="rule-set-customer"
                  placeholder="客户（可选）"
                  style={{ width: 160 }}
                  value={draft.customer_name}
                  onChange={(e) => setDraft({ ...draft, customer_name: e.target.value })}
                />
                <Select
                  mode="multiple"
                  data-testid="rule-set-containers"
                  placeholder="适用柜型（空=全部）"
                  style={{ minWidth: 190 }}
                  value={draft.container_codes}
                  options={['20GP', '40GP', '40HC', '40HQ', '45HQ'].map((c) => ({ value: c, label: c }))}
                  onChange={(v) => setDraft({ ...draft, container_codes: v })}
                />
                <Input
                  data-testid="rule-set-description"
                  placeholder="描述"
                  style={{ width: 260 }}
                  value={draft.description}
                  onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                />
              </Space>

              <Tabs
                activeKey={activeTab}
                onChange={setActiveTab}
                items={[
                  {
                    key: 'editor',
                    label: `规则编辑（${draft.rules.length}）`,
                    children: (
                      <div data-testid="rule-center-tab-editor">
                        <Space style={{ marginBottom: 10 }} wrap>
                          <Button
                            data-testid="rule-add"
                            icon={<PlusOutlined />}
                            onClick={() => setDraft({ ...draft, rules: [...draft.rules, newRule(draft.rules.length)] })}
                          >添加规则</Button>
                          <Button
                            data-testid="rule-compile-preview"
                            icon={<ThunderboltOutlined />}
                            loading={busy}
                            onClick={() => { void runPreview() }}
                          >编译预览（未保存）</Button>
                          <Input
                            data-testid="rule-version-note"
                            placeholder="版本说明（保存时写入历史）"
                            style={{ width: 230 }}
                            value={note}
                            onChange={(e) => setNote(e.target.value)}
                          />
                          <Button
                            type="primary"
                            data-testid="rule-save"
                            icon={<SaveOutlined />}
                            loading={busy}
                            onClick={() => { void save() }}
                          >{detail ? '保存为新版本' : '创建规则集'}</Button>
                        </Space>

                        {draft.rules.length === 0 && (
                          <Empty description="还没有规则；点击「添加规则」配置第一条结构化规则" />
                        )}

                        {draft.rules.map((rule, idx) => {
                          const st = statusByRule.get(rule.rule_id)
                          const presentation = st ? statusPresentation(st.status, st.effective) : null
                          const statusKey = rule.rule_id || `idx-${idx}`
                          return (
                            <Card
                              key={statusKey}
                              size="small"
                              data-testid={`rule-card-${rule.rule_id}`}
                              style={{ marginBottom: 10 }}
                              title={(
                                <Space size={8} wrap>
                                  <Text strong>{rule.rule_id}</Text>
                                  <Text>{rule.name}</Text>
                                  {st && presentation && (
                                    <Tag color={presentation.color} data-testid={`rule-status-${rule.rule_id}`}>
                                      {presentation.label}
                                    </Tag>
                                  )}
                                  {rule.enabled === false && <Tag>规则已停用</Tag>}
                                </Space>
                              )}
                              extra={(
                                <Button
                                  size="small" danger icon={<DeleteOutlined />}
                                  onClick={() => setDraft({
                                    ...draft,
                                    rules: draft.rules.filter((_, i) => i !== idx),
                                  })}
                                >删除</Button>
                              )}
                            >
                              <Space wrap size={8} style={{ marginBottom: 8 }}>
                                <Input
                                  size="small" style={{ width: 100 }}
                                  value={rule.rule_id}
                                  onChange={(e) => updateRule(idx, (r) => ({ ...r, rule_id: e.target.value }))}
                                  placeholder="规则ID"
                                />
                                <Input
                                  size="small" style={{ width: 180 }}
                                  value={rule.name}
                                  onChange={(e) => updateRule(idx, (r) => ({ ...r, name: e.target.value }))}
                                  placeholder="规则名称"
                                />
                                <Select
                                  size="small" style={{ width: 140 }}
                                  value={rule.severity}
                                  options={[
                                    { value: 'HARD', label: SEVERITY_LABEL.HARD },
                                    { value: 'SOFT', label: SEVERITY_LABEL.SOFT },
                                    { value: 'PREFERENCE', label: SEVERITY_LABEL.PREFERENCE },
                                  ]}
                                  onChange={(v) => updateRule(idx, (r) => ({ ...r, severity: v as RuleSeverity }))}
                                />
                                <Text type="secondary" style={{ fontSize: 12 }}>优先级</Text>
                                <InputNumber
                                  size="small" min={0} max={999} style={{ width: 80 }}
                                  value={rule.priority}
                                  onChange={(v) => updateRule(idx, (r) => ({ ...r, priority: Number(v ?? 0) }))}
                                />
                                <Text type="secondary" style={{ fontSize: 12 }}>启用</Text>
                                <Switch
                                  size="small"
                                  checked={rule.enabled !== false}
                                  onChange={(v) => updateRule(idx, (r) => ({ ...r, enabled: v }))}
                                />
                              </Space>

                              <div style={{ fontSize: 12, color: '#475569', marginBottom: 8 }}>
                                条件摘要：{describeCondition(rule.condition,
                                  Object.fromEntries(fieldOptions.map((f) => [f.value, f.label])),
                                  Object.fromEntries(operatorOptions.map((o) => [o.value, o.label])))}
                              </div>

                              <ConditionEditor
                                group={rule.condition}
                                path={[]}
                                fields={fieldOptions}
                                operators={operatorOptions}
                                onChange={(p, u) => changeCondition(idx, p, u)}
                                onRemove={(p) => removeCondition(idx, p)}
                              />

                              <Divider style={{ margin: '8px 0' }} />
                              <div style={{ marginBottom: 4 }}>
                                <Text strong style={{ fontSize: 12 }}>动作（满足条件时执行）</Text>
                              </div>
                              {rule.actions.map((act, actIdx) => {
                                const cap = caps?.actions[act.action]
                                const valueKind = cap?.value_kind || 'text'
                                return (
                                  <div key={actIdx} style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6, flexWrap: 'wrap' }}>
                                    <Select
                                      size="small" style={{ width: 260 }} showSearch
                                      value={act.action}
                                      options={actionOptions}
                                      onChange={(v) => updateRule(idx, (r) => ({
                                        ...r,
                                        actions: r.actions.map((a, i) => (i === actIdx ? { action: v } : a)),
                                      }))}
                                    />
                                    <ValueInput
                                      valueKind={valueKind}
                                      value={act.value}
                                      onChange={(v) => updateRule(idx, (r) => ({
                                        ...r,
                                        actions: r.actions.map((a, i) => (i === actIdx ? { ...a, value: v } : a)),
                                      }))}
                                    />
                                    {cap && (
                                      <Tag color={
                                        cap.solver_3d_support === 'supported' && cap.validator_support === 'supported'
                                          ? 'green' : cap.solver_3d_support === 'unsupported' ? 'red' : 'gold'
                                      }>
                                        3D: {cap.solver_3d_support} · Validator: {cap.validator_support}
                                      </Tag>
                                    )}
                                    <Button
                                      size="small" danger icon={<DeleteOutlined />}
                                      onClick={() => updateRule(idx, (r) => ({
                                        ...r, actions: r.actions.filter((_, i) => i !== actIdx),
                                      }))}
                                    />
                                  </div>
                                )
                              })}
                              <Button
                                size="small" type="dashed" icon={<PlusOutlined />}
                                onClick={() => updateRule(idx, (r) => ({
                                  ...r,
                                  actions: [...r.actions, { action: 'set_hard_height_limit_mm', value: 2100 }],
                                }))}
                              >添加动作</Button>

                              {st && (
                                <div style={{ marginTop: 8 }} data-testid={`rule-evidence-${rule.rule_id}`}>
                                  <Alert
                                    type={st.status === 'ACTIVE' && st.effective ? 'success'
                                      : st.status === 'REVIEW' || st.status === 'UNSUPPORTED' ? 'warning' : 'info'}
                                    showIcon
                                    message={`编译结论：${presentation?.label ?? st.status}`}
                                    description={(
                                      <div style={{ fontSize: 12 }}>
                                        <div>{st.reason || presentation?.hint}</div>
                                        <div style={{ marginTop: 4 }}>
                                          是否真正下发 Solver：
                                          {st.execution_evidence?.passed_to_solver ? ' 是' : ' 否'}
                                          {(st.execution_evidence?.validator_constraints_keys?.length ?? 0) > 0
                                            && ` · Validator 约束键：${st.execution_evidence!.validator_constraints_keys!.join('、')}`}
                                          {(st.execution_evidence?.solver_options_keys?.length ?? 0) > 0
                                            && ` · Solver 选项键：${st.execution_evidence!.solver_options_keys!.join('、')}`}
                                        </div>
                                        <div style={{ marginTop: 2, color: '#64748b' }}>
                                          {presentation?.hint}
                                        </div>
                                      </div>
                                    )}
                                  />
                                </div>
                              )}
                            </Card>
                          )
                        })}

                        {compiled && (
                          <div style={{ marginTop: 12 }} data-testid="rule-compile-summary">
                            <Alert
                              type={compiled.active_rule_ids.length ? 'info' : 'warning'}
                              showIcon
                              message={`编译摘要：生效 ${compiled.active_rule_ids.length} · 待复核/部分 ${compiled.review_rule_ids.length} · 不支持 ${compiled.unsupported_rule_ids.length} · 停用 ${compiled.disabled_rule_ids.length}`}
                              description={(
                                <div style={{ fontSize: 12 }}>
                                  <div>{compiled.authority_note}</div>
                                  <div style={{ marginTop: 4 }}>
                                    下发 Validator 约束：{Object.keys(compiled.validator_constraints).join('、') || '无'}
                                    {' · '}下发 Solver 选项：{Object.keys(compiled.solver_options).join('、') || '无'}
                                  </div>
                                </div>
                              )}
                            />
                            <Table
                              style={{ marginTop: 10 }}
                              size="small"
                              rowKey="rule_id"
                              pagination={false}
                              dataSource={compiled.rule_statuses}
                              columns={statusColumns}
                            />
                          </div>
                        )}
                      </div>
                    ),
                  },
                  {
                    key: 'versions',
                    label: `版本历史（${detail?.versions.length ?? 0}）`,
                    children: (
                      <div data-testid="rule-center-tab-versions">
                        {!detail ? (
                          <Empty description="新建并保存后产生首个版本" />
                        ) : (
                          <>
                            <Alert
                              type="info" showIcon style={{ marginBottom: 10 }}
                              message="版本历史 append-only：每次保存追加新版本，旧版本内容与哈希不可修改。"
                              description={`当前版本 v${detail.current_version} · 内容哈希 ${detail.content_hash}`}
                            />
                            <Space wrap style={{ marginBottom: 10 }} data-testid="rule-version-selector">
                              <span>选择版本只读编译：</span>
                              <Select
                                size="small" style={{ width: 110 }}
                                data-testid="rule-version-select"
                                value={selectedVersion ?? detail.current_version}
                                onChange={(v) => setSelectedVersion(v)}
                                options={detail.versions.map((v) => ({ value: v.version, label: `v${v.version}` }))}
                              />
                              <Button size="small" data-testid="rule-version-compile"
                                loading={busy} onClick={() => { void compileSelectedVersion() }}>
                                编译所选版本
                              </Button>
                            </Space>
                            {versionCompile && (
                              <Alert
                                type={versionCompile.enabled && versionCompile.compile.active_rule_ids.length ? 'success' : 'warning'}
                                showIcon style={{ marginBottom: 10 }}
                                data-testid="rule-version-compile-summary"
                                message={`v${versionCompile.selected_version} 编译摘要（${versionCompile.enabled ? '规则集启用' : '规则集停用，不下发'}）：` +
                                  `ACTIVE ${versionCompile.compile.active_rule_ids.join('、') || '无'}；` +
                                  `REVIEW/PARTIAL ${versionCompile.compile.review_rule_ids.join('、') || '无'}；` +
                                  `UNSUPPORTED ${versionCompile.compile.unsupported_rule_ids.join('、') || '无'}`}
                                description={`下发 Validator 约束：${Object.keys(versionCompile.compile.validator_constraints).join('、') || '无'}；` +
                                  `下发 Solver 选项：${Object.keys(versionCompile.compile.solver_options).join('、') || '无'}；` +
                                  `当前版本仍为 v${versionCompile.current_version}（append-only）`}
                              />
                            )}
                            <Table
                              size="small" rowKey="id" pagination={false}
                              dataSource={detail.versions}
                              columns={versionColumns}
                            />
                          </>
                        )}
                      </div>
                    ),
                  },
                  {
                    key: 'test',
                    label: '规则测试 / 模拟',
                    children: (
                      <div data-testid="rule-center-tab-test">
                        <Alert
                          type="warning" showIcon style={{ marginBottom: 10 }}
                          message="测试/模拟只读：不会写入正式 Plan，也不会修改货物/历史方案。"
                          description="规则匹配按当前版本编译结果评估；勾选「运行 3D 求解」时只调用独立三维原型并通过生产 Validator 复核样本货物。"
                        />
                        {!detail && (
                          <Alert type="info" showIcon style={{ marginBottom: 10 }}
                            message="请先保存规则集，然后才能对当前版本执行测试。" />
                        )}
                        <Space wrap size={8} style={{ marginBottom: 8 }}>
                          <Select
                            size="small" style={{ width: 150 }}
                            value={testContainer}
                            options={['20GP', '40GP', '40HC'].map((c) => ({ value: c, label: c }))}
                            onChange={setTestContainer}
                            data-testid="rule-test-container"
                          />
                          <Space size={4}>
                            <Text style={{ fontSize: 12 }}>运行 3D 求解（只读）</Text>
                            <Switch
                              size="small"
                              data-testid="rule-test-runsolver"
                              checked={testRunSolver}
                              onChange={setTestRunSolver}
                            />
                          </Space>
                          <Button
                            size="small" type="primary"
                            data-testid="rule-test-run"
                            icon={<ExperimentOutlined />}
                            loading={testBusy}
                            disabled={!detail}
                            onClick={() => { void runTest() }}
                          >执行测试</Button>
                        </Space>
                        <Input.TextArea
                          data-testid="rule-test-packages"
                          rows={7}
                          value={testPackagesText}
                          onChange={(e) => setTestPackagesText(e.target.value)}
                          style={{ fontFamily: 'Consolas, monospace', fontSize: 12 }}
                          placeholder="样本货物 JSON 数组"
                        />
                        {testResult && (
                          <div style={{ marginTop: 12 }} data-testid="rule-test-result">
                            <Alert
                              type={testResult.summary.solver_ran
                                ? (testResult.summary.solver_passed ? 'success' : 'warning')
                                : 'info'}
                              showIcon
                              message={`测试完成 · 测试记录 ${testResult.test_run_id ?? '—'} · 版本 v${testResult.version}`}
                              description={(
                                <div style={{ fontSize: 12 }}>
                                  <div>样本 {testResult.summary.tested_packages} 件 · 生效规则 {testResult.summary.active_rules} 条 · 待复核/不支持 {testResult.summary.review_rules} 条</div>
                                  {testResult.solver_run && (
                                    <div style={{ marginTop: 4 }} data-testid="rule-test-solver-run">
                                      {testResult.solver_run.ran ? (
                                        <>
                                          3D Solver：已装 {testResult.solver_run.best_placed_count ?? 0} 件 · 未装 {testResult.solver_run.best_unplaced_count ?? 0} 件 · 合法候选 {testResult.solver_run.legal_candidate_count ?? 0} · 可交付候选 {testResult.solver_run.delivery_eligible_candidate_count ?? 0}
                                          {' · '}Validator：{testResult.solver_run.validator?.passed ? 'PASS' : 'FAIL'}
                                          {testResult.solver_run.validator?.status ? `（${testResult.solver_run.validator.status}）` : ''}
                                          {' · '}耗时 {testResult.solver_run.total_elapsed_s ?? '—'}s
                                          {(testResult.solver_run.solver_options_not_implemented?.length ?? 0) > 0 && (
                                            <div style={{ color: '#ad6800', marginTop: 2 }}>
                                              已接收但 3D 原型未实现的选项：{testResult.solver_run.solver_options_not_implemented!.join('、')}
                                            </div>
                                          )}
                                        </>
                                      ) : (
                                        <span style={{ color: '#cf1322' }}>
                                          Solver 未运行：{testResult.solver_run.error || '未知错误'}
                                        </span>
                                      )}
                                    </div>
                                  )}
                                  <div style={{ marginTop: 4, color: '#64748b' }}>{testResult.authority_note}</div>
                                </div>
                              )}
                            />
                            <Table
                              style={{ marginTop: 10 }}
                              size="small" rowKey="rule_id" pagination={false}
                              dataSource={testResult.rule_results}
                              columns={[
                                { title: '规则', dataIndex: 'rule_id', width: 90 },
                                { title: '名称', dataIndex: 'name', width: 140 },
                                {
                                  title: '状态', key: 'status', width: 170,
                                  render: (_, row) => {
                                    const p = statusPresentation(row.status, row.effective)
                                    return <Tag color={p.color}>{p.label}</Tag>
                                  },
                                },
                                { title: '匹配件数', dataIndex: 'matched_count', width: 90, render: (v) => v ?? 0 },
                                {
                                  title: '匹配货物', dataIndex: 'matched_ids',
                                  render: (v: string[]) => (v && v.length ? v.join('、') : '—'),
                                },
                                { title: '原因', dataIndex: 'reason', render: (v) => v || '—' },
                              ]}
                            />
                            <Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 6 }}>
                              测试记录写入 append-only 测试运行表；仅作证据留存，不构成正式方案合法性结论。
                            </Text>
                          </div>
                        )}
                      </div>
                    ),
                  },
                ]}
              />
              {detail && (
                <div style={{ fontSize: 11, color: '#64748b', marginTop: 8 }}>
                  当前哈希 {detail.content_hash.slice(0, 16)}… · 最近更新 {detail.updated_at ? new Date(detail.updated_at).toLocaleString() : '—'} · 规则测试记录 {detail.test_runs.length} 条
                </div>
              )}
            </>
          )}
        </Card>
      </div>

      <Modal
        open={capsOpen}
        onCancel={() => setCapsOpen(false)}
        footer={null}
        width={1180}
        title="统一规则能力矩阵（前端 / Rule Compiler / Solver / Validator）"
        data-testid="rule-capability-modal"
      >
        <Paragraph type="secondary" style={{ fontSize: 12 }}>
          每项动作分别给出：前端是否支持配置、Rule Compiler 是否支持、2D/3D Solver 能否执行、Validator
          是否具备权威裁决。只有四层完整且 Compiler 实际下发时才会被标记为 ACTIVE；不支持或缺少裁决能力的 HARD
          规则保持 REVIEW/UNSUPPORTED，不伪装生效。
        </Paragraph>
        <Table
          size="small" rowKey="action" pagination={{ pageSize: 12 }}
          dataSource={caps ? Object.values(caps.actions) : []}
          columns={capsColumns}
        />
      </Modal>
    </div>
  )
}
