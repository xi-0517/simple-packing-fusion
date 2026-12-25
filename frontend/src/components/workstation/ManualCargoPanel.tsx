/**
 * 四模式共享的手动货物录入面板。
 *
 * 这里不保存第二份货物模型：表单只收集 SimplePackageIn 的身份字段，
 * 写入必须经过服务端 parse-session amendment，再拿服务端归一化后的
 * packages 回到同一个 parsed 状态，供 A/B/B+/M 共同使用。
 */
import { useMemo, useState } from 'react'
import { Alert, Button, Card, Input, InputNumber, Select, Space, Table, Tag, Tooltip, Typography } from 'antd'
import { AppstoreAddOutlined, DeleteOutlined, EditOutlined, PlusOutlined, UnorderedListOutlined } from '@ant-design/icons'
import {
  createManualParseSession, recordParseAmendment,
  type SimplePackage,
} from '../../api/simplePacking'
import { loadSession } from '../../api/auth'

const { Text } = Typography
const OPERATOR_KEY = 'v37.manualCargo.operator'

function initialOperator(): string {
  try {
    const saved = window.localStorage.getItem(OPERATOR_KEY)
    if (saved?.trim()) return saved.trim()
  } catch { /* private mode */ }
  const session = loadSession()
  return session?.display_name?.trim() || session?.username?.trim() || ''
}

type FormState = {
  cargo_name: string
  length_mm: number
  width_mm: number
  height_mm: number
  weight_kg: number
  quantity: number
  weight_semantics: string
  can_rotate_90: boolean
  stackable_declared: boolean | null
}

const EMPTY_FORM: FormState = {
  cargo_name: '',
  length_mm: 0,
  width_mm: 0,
  height_mm: 0,
  weight_kg: 0,
  quantity: 1,
  weight_semantics: 'gross',
  can_rotate_90: true,
  stackable_declared: null,
}

function newId(): string {
  const g = globalThis as { crypto?: { randomUUID?: () => string } }
  if (g.crypto?.randomUUID) return `MANUAL-${g.crypto.randomUUID().slice(0, 8).toUpperCase()}`
  return `MANUAL-${Date.now().toString(36).toUpperCase()}-${Math.random().toString(36).slice(2, 7).toUpperCase()}`
}

function validate(form: FormState): string | null {
  if (!form.cargo_name.trim()) return '品名不能为空'
  for (const key of ['length_mm', 'width_mm', 'height_mm', 'weight_kg'] as const) {
    if (!Number.isFinite(form[key]) || form[key] <= 0) return `${key} 必须是大于 0 的数值`
  }
  if (!Number.isInteger(form.quantity) || form.quantity < 1 || form.quantity > 100) {
    return '数量必须是 1~100 的整数'
  }
  return null
}

function changesOf(form: FormState): Record<string, unknown> {
  const changes: Record<string, unknown> = {
    cargo_name: form.cargo_name.trim(),
    length_mm: Number(form.length_mm),
    width_mm: Number(form.width_mm),
    height_mm: Number(form.height_mm),
    weight_kg: Number(form.weight_kg),
    quantity: Number(form.quantity),
    pieces: 1,
    weight_semantics: form.weight_semantics,
    package_count_basis: 'EXPLICIT',
    can_rotate_90: Boolean(form.can_rotate_90),
  }
  // 三态字段的 null 是“未声明”，不是可被改写成 null 的既然事实；
  // 修改登记只提交用户真正改变了的字段，避免把空值当新值。
  if (form.stackable_declared !== null) changes.stackable_declared = form.stackable_declared
  return changes
}

type Props = {
  packages: SimplePackage[]
  parseSessionId: string | null
  /** 已经写进正式方案/当前落位的货物不允许在这里删除或改写。 */
  lockedIds: Set<string>
  /** 第三参数是新建手工解析会话时才存在的服务端身份；不能让父级继续拿 null。 */
  onPackagesChange: (
    packages: SimplePackage[], digest: string, parseSessionId?: string | null,
  ) => void
  /** P3.1：主导航「批量录入 / 创建组合」便捷入口（跳转到货物组合编辑器）。 */
  onOpenComposite?: (intent: 'batch' | 'build') => void
  /** P3.1：三维场景打开时共享草稿池已列出同一批货物，这里收成录入入口，避免重复列表。 */
  compact?: boolean
}

export default function ManualCargoPanel({
  packages, parseSessionId, lockedIds, onPackagesChange, onOpenComposite, compact = false,
}: Props) {
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  /** 服务端 amendment 强制署名；本地会话为空时由操作人显式填写。 */
  const [operator, setOperator] = useState(initialOperator)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  /** 录入表单默认收起：货物清单常显，录入字段点开再用，减少首屏噪声。编辑时强制展开。 */
  const [formOpen, setFormOpen] = useState(false)

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }))

  const reset = () => {
    setForm(EMPTY_FORM); setEditingId(null); setError(null); setFormOpen(false)
  }

  const beginEdit = (pkg: SimplePackage) => {
    setEditingId(pkg.package_id)
    setFormOpen(true)
    setForm({
      cargo_name: pkg.cargo_name,
      length_mm: Number(pkg.length_mm ?? 0),
      width_mm: Number(pkg.width_mm ?? 0),
      height_mm: Number(pkg.height_mm ?? 0),
      weight_kg: Number(pkg.weight_kg ?? 0),
      quantity: Number(pkg.quantity ?? 1),
      weight_semantics: pkg.weight_semantics || 'gross',
      can_rotate_90: pkg.can_rotate_90 !== false,
      stackable_declared: pkg.stackable_declared ?? null,
    })
  }

  const submit = async () => {
    if (!operator.trim()) { setError('请填写操作人：手动货物的每一次新增/修改都要署名登记。'); return }
    const invalid = validate(form)
    if (invalid) { setError(invalid); return }
    setBusy(true); setError(null); setNotice(null)
    try {
      const changes = changesOf(form)
      if (editingId) {
        const rec = await recordParseAmendment(parseSessionId!, {
          package_id: editingId, op: 'update', changes, operator: operator.trim(),
          reason: `手动编辑货物 ${editingId}`,
        })
        onPackagesChange(rec.packages, rec.current_digest)
        setNotice(`已服务端登记编辑：${editingId} · 修改序号 ${rec.amendment_count}`)
        reset()
        return
      }
      // 数量拆分：每一件都是独立 ID，避免“改一件等于改一组”。
      const rows = Array.from({ length: form.quantity }, () => ({
        ...changes,
        package_id: newId(),
        quantity: 1,
        pieces: 1,
      }))
      if (parseSessionId) {
        let last: Awaited<ReturnType<typeof recordParseAmendment>> | null = null
        for (const row of rows) {
          last = await recordParseAmendment(parseSessionId, {
            package_id: String(row.package_id), op: 'add', changes: row, operator: operator.trim(),
            reason: `手动新增货物 ${String(row.package_id)}`,
          })
        }
        onPackagesChange(last!.packages, last!.current_digest)
        setNotice(`已新增 ${rows.length} 件独立货物，均进入统一待装池`)
      } else {
        const created = await createManualParseSession({
          packages: rows,
          operator: operator.trim(),
          reason: '无 Excel 导入，手动创建货物并生成锚定解析会话',
        })
        onPackagesChange(created.packages, created.current_digest, created.parse_session_id)
        setNotice(`已创建手工解析会话并新增 ${rows.length} 件货物`)
      }
      reset()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const remove = async (pkg: SimplePackage) => {
    if (!parseSessionId) { setError('没有可修改的服务端解析会话，无法删除货物'); return }
    if (!operator.trim()) { setError('请填写操作人：删除货物也要署名登记。'); return }
    setBusy(true); setError(null)
    try {
      const rec = await recordParseAmendment(parseSessionId, {
        package_id: pkg.package_id, op: 'remove', operator: operator.trim(),
        changes: { package_id: pkg.package_id },
        reason: `删除尚未正式提交的手动货物 ${pkg.package_id}`,
      })
      onPackagesChange(rec.packages, rec.current_digest)
      setNotice(`已删除 ${pkg.package_id}；所有正式方案的旧锚点将标记为待重新验证`)
      if (editingId === pkg.package_id) reset()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const columns = useMemo(() => ([
    {
      title: '货物', key: 'cargo', ellipsis: true,
      render: (_: unknown, row: SimplePackage) => (
        <div className="p31-cargo-cell">
          <div className="p31-cargo-cell__name" title={`${row.cargo_name || '（未命名）'} · ${row.package_id}`}>
            <span className="p31-cargo-cell__title">{row.cargo_name || '（未命名）'}</span>
            {row.weight_source === 'MANUAL_ENTRY'
              ? <Tag color="blue" bordered={false} className="p31-mini-tag">手动</Tag>
              : <Tag bordered={false} className="p31-mini-tag">导入</Tag>}
          </div>
          <div className="p31-cargo-cell__meta ds-num" title={row.package_id}>{row.package_id}</div>
        </div>
      ),
    },
    {
      title: '规格 / 重量', key: 'spec', width: 92, align: 'right' as const,
      render: (_: unknown, row: SimplePackage) => (
        <div className="p31-cargo-spec">
          <div className="ds-num">{row.length_mm ?? '—'}×{row.width_mm ?? '—'}×{row.height_mm ?? '—'}</div>
          <div className="p31-cargo-spec__sub ds-num">{row.weight_kg ?? '—'} kg</div>
        </div>
      ),
    },
    {
      title: '操作', key: 'op', width: 66, align: 'right' as const,
      render: (_: unknown, row: SimplePackage) => (
        <Space size={0}>
          <Tooltip title={lockedIds.has(row.package_id) ? '已进入正式方案/落位，不可编辑' : '编辑货物'}>
            <Button size="small" type="text" aria-label={`编辑 ${row.package_id}`}
              data-testid={`manual-cargo-edit-${row.package_id}`}
              icon={<EditOutlined />} disabled={lockedIds.has(row.package_id)}
              onClick={() => beginEdit(row)} />
          </Tooltip>
          <Tooltip title={lockedIds.has(row.package_id) ? '已进入正式方案/落位，不可删除' : '删除货物'}>
            <Button size="small" type="text" danger aria-label={`删除 ${row.package_id}`}
              data-testid={`manual-cargo-remove-${row.package_id}`}
              icon={<DeleteOutlined />} disabled={lockedIds.has(row.package_id)}
              onClick={() => void remove(row)} />
          </Tooltip>
        </Space>
      ),
    },
  ]), [lockedIds, parseSessionId, editingId])

  return (
    <Card
      size="small"
      className="p31-cargo-card"
      data-testid="manual-cargo-card"
      data-compact={compact ? '1' : '0'}
      title={<span className="p31-card-title">待装货物 <span className="p31-card-title__sub">手动录入 · 四模式共享</span></span>}
      extra={<Text type="secondary" className="p31-card-extra">{packages.length} 件 · 服务端校验</Text>}
      style={{ marginBottom: 10 }}
    >
      <div className="sp-manual-cargo__bar p31-cargo-actions">
        <Button
          size="small"
          type="primary"
          ghost
          icon={<PlusOutlined />}
          data-testid="manual-cargo-form-toggle"
          onClick={() => setFormOpen((v) => !v)}
        >
          {formOpen ? '收起录入表单' : '手动添加货物'}
        </Button>
        {onOpenComposite && (
          <>
            <Tooltip title="前往货物组合编辑器：SKU 批量录入（生成独立实例，SKU_BATCH 仅输入层）">
              <Button size="small" icon={<UnorderedListOutlined />} data-testid="cargo-quick-batch"
                onClick={() => onOpenComposite('batch')}>批量录入</Button>
            </Tooltip>
            <Tooltip title="前往货物组合编辑器：虚拟货组 / 物理组合单元（UNITIZED_LOAD）">
              <Button size="small" icon={<AppstoreAddOutlined />} data-testid="cargo-quick-composite"
                onClick={() => onOpenComposite('build')}>创建组合</Button>
            </Tooltip>
          </>
        )}
      </div>
      {!compact && (
        <div className="p31-cargo-hint">
          单位固定 mm / kg；数量大于 1 时服务端按独立 package_id 拆分，均写入解析会话 amendment 账本。
        </div>
      )}
      {formOpen && (
      <div className="sp-manual-cargo__form p31-cargo-form">
        <Space wrap style={{ marginBottom: 8 }} size={6}>
          <Input
            size="small"
            placeholder="操作人（署名）"
            style={{ width: 132 }}
            value={operator}
            onChange={(e) => {
              const next = e.target.value
              setOperator(next)
              try { window.localStorage.setItem(OPERATOR_KEY, next.trim()) } catch { /* ignore */ }
            }}
          />
          <Input size="small" placeholder="品名" style={{ width: 132 }} value={form.cargo_name}
            onChange={(e) => set('cargo_name', e.target.value)} />
          <InputNumber size="small" min={0.001} placeholder="长 mm" style={{ width: 78 }} value={form.length_mm || undefined}
            onChange={(v) => set('length_mm', Number(v ?? 0))} />
          <InputNumber size="small" min={0.001} placeholder="宽 mm" style={{ width: 78 }} value={form.width_mm || undefined}
            onChange={(v) => set('width_mm', Number(v ?? 0))} />
          <InputNumber size="small" min={0.001} placeholder="高 mm" style={{ width: 78 }} value={form.height_mm || undefined}
            onChange={(v) => set('height_mm', Number(v ?? 0))} />
          <InputNumber size="small" min={0.001} placeholder="重量 kg" style={{ width: 82 }} value={form.weight_kg || undefined}
            onChange={(v) => set('weight_kg', Number(v ?? 0))} />
          <InputNumber size="small" min={1} max={100} placeholder="数量" style={{ width: 66 }} value={form.quantity}
            onChange={(v) => set('quantity', Number(v ?? 1))} />
          <Select size="small" style={{ width: 122 }} value={form.weight_semantics}
            onChange={(v) => set('weight_semantics', v)}
            options={[
              { value: 'gross', label: '已确认毛重' },
              { value: 'net', label: '净重（非毛重）' },
              { value: 'estimated', label: '估算重量' },
              { value: 'missing', label: '重量未知' },
            ]} />
          <Button size="small" type="primary" loading={busy} onClick={() => void submit()}>
            {editingId ? '保存编辑' : '新增并拆分 ID'}
          </Button>
          {editingId && <Button size="small" onClick={reset}>取消编辑</Button>}
        </Space>
        <div className="p31-cargo-hint">
          解析会话 amendment 账本记录每一次新增/编辑，Solver 与 Validator 看到的仍是同一份货物主数据。
        </div>
      </div>
      )}
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 6 }} />}
      {notice && <Alert type="success" showIcon message={notice} style={{ marginBottom: 6 }} />}
      {!compact && (
        <Table
          size="small"
          tableLayout="fixed"
          rowKey="package_id"
          dataSource={packages}
          columns={columns}
          pagination={{ pageSize: 8, size: 'small', showSizeChanger: false, simple: true }}
          scroll={{ y: 260 }}
          locale={{ emptyText: '暂无货物：点击「手动添加货物」或前往「批量录入」' }}
        />
      )}
    </Card>
  )
}
