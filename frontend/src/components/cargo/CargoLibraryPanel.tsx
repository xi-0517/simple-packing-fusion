/**
 * Cargo Geometry Library panel (P1).
 *
 * Select a cargo type -> dynamic parameter form (schema-driven, six types are
 * data from the API, not hard-coded here) -> live validation preview showing
 * the conservative envelope and capability state. Customer templates can be
 * saved / recalled. This panel NEVER writes a formal Plan and NEVER changes
 * the solver; it prepares typed data for a later adapter step.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Card, Col, Descriptions, Empty, Input, message, Modal, Row, Select,
  Space, Spin, Table, Tag, Tooltip, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  fetchCargoTemplates, fetchCargoTypes, upsertCargoTemplate, validateCargo,
} from '../../api/cargoLibrary'
import type {
  CargoTemplate, CargoType, CargoTypeParam, ValidationResult,
} from '../../api/cargoLibrary'

const { Title, Text, Paragraph } = Typography

const CAPABILITY_LABEL: Record<string, string> = {
  EXACT: '精确几何',
  CONSERVATIVE_APPROX: '保守近似',
  UNSUPPORTED: '暂不支持',
}
const CAPABILITY_COLOUR: Record<string, string> = {
  EXACT: 'green',
  CONSERVATIVE_APPROX: 'orange',
  UNSUPPORTED: 'red',
}

/** A lightweight SVG shape glyph; a preview only, never the collision model. */
function ShapeGlyph({ shape, color }: { shape: string; color: string }) {
  const common = { fill: color, stroke: '#333', strokeWidth: 1 }
  if (shape === 'cylinder') {
    return (
      <svg width={54} height={54} viewBox="0 0 54 54">
        <ellipse cx={27} cy={13} rx={15} ry={6} {...common} />
        <rect x={12} y={13} width={30} height={28} {...common} />
        <ellipse cx={27} cy={41} rx={15} ry={6} {...common} />
      </svg>
    )
  }
  if (shape === 'pallet') {
    return (
      <svg width={54} height={54} viewBox="0 0 54 54">
        <rect x={8} y={10} width={38} height={28} rx={2} {...common} />
        <rect x={8} y={40} width={38} height={6} {...common} />
        <rect x={12} y={46} width={8} height={4} {...common} />
        <rect x={34} y={46} width={8} height={4} {...common} />
      </svg>
    )
  }
  if (shape === 'bar') {
    return (
      <svg width={54} height={54} viewBox="0 0 54 54">
        <rect x={6} y={22} width={42} height={10} rx={5} {...common} />
      </svg>
    )
  }
  if (shape === 'irregular') {
    return (
      <svg width={54} height={54} viewBox="0 0 54 54">
        <polygon points="8,40 14,14 30,8 46,20 40,44 22,46" {...common} />
      </svg>
    )
  }
  if (shape === 'machine') {
    return (
      <svg width={54} height={54} viewBox="0 0 54 54">
        <rect x={10} y={16} width={34} height={24} rx={2} {...common} />
        <rect x={6} y={40} width={42} height={6} {...common} />
        <circle cx={27} cy={28} r={6} fill="#fff" stroke="#333" />
      </svg>
    )
  }
  return (
    <svg width={54} height={54} viewBox="0 0 54 54">
      <rect x={10} y={12} width={34} height={30} rx={2} {...common} />
    </svg>
  )
}

function ParamField({ param, value, onChange }: {
  param: CargoTypeParam
  value: unknown
  onChange: (v: unknown) => void
}) {
  const label = (
    <Space size={4}>
      {param.label}
      {param.required && <Text type="danger">*</Text>}
      {param.help && (
        <Tooltip title={param.help}>
          <Text type="secondary" style={{ fontSize: 11, cursor: 'help' }}>?</Text>
        </Tooltip>
      )}
    </Space>
  )
  if (param.kind === 'bool') {
    return (
      <div style={{ marginBottom: 8 }}>
        {label}
        <Select
          size="small" style={{ width: '100%', marginTop: 2 }}
          value={value === undefined || value === null ? undefined : Boolean(value) ? 'true' : 'false'}
          onChange={(v) => onChange(v === 'true')}
          options={[{ value: 'true', label: '是' }, { value: 'false', label: '否' }]}
          placeholder="未指定"
          allowClear
        />
      </div>
    )
  }
  if (param.kind === 'enum') {
    return (
      <div style={{ marginBottom: 8 }}>
        {label}
        <Select
          size="small" style={{ width: '100%', marginTop: 2 }}
          value={value as string | undefined}
          onChange={onChange}
          options={(param.choices ?? []).map((c) => ({ value: c, label: c }))}
          placeholder="选择…"
          allowClear
        />
      </div>
    )
  }
  if (param.kind === 'points' || param.kind === 'point' || param.kind === 'string') {
    return (
      <div style={{ marginBottom: 8 }}>
        {label}
        <Input
          size="small" style={{ marginTop: 2 }}
          value={typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value)}
          onChange={(e) => onChange(e.target.value)}
          placeholder={param.kind === 'points' ? '如 [{x:0,y:0},{x:500,y:0}]' : '按字段格式填写'}
        />
      </div>
    )
  }
  return (
    <div style={{ marginBottom: 8 }}>
      {label}{param.unit && <Text type="secondary" style={{ fontSize: 11 }}> ({param.unit})</Text>}
      <Input
        size="small" type="number" style={{ marginTop: 2 }}
        value={value == null ? '' : String(value)}
        min={param.minimum}
        onChange={(e) => onChange(e.target.value === '' ? undefined : Number(e.target.value))}
        placeholder="—"
      />
    </div>
  )
}

export default function CargoLibraryPanel() {
  const [types, setTypes] = useState<CargoType[]>([])
  const [loading, setLoading] = useState(true)
  const [selectedId, setSelectedId] = useState<string>('box')
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [validation, setValidation] = useState<ValidationResult | null>(null)
  const [templates, setTemplates] = useState<CargoTemplate[]>([])
  const [customerId, setCustomerId] = useState<string>('')
  const [saveOpen, setSaveOpen] = useState(false)
  const [templateName, setTemplateName] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    Promise.all([fetchCargoTypes(), fetchCargoTemplates()])
      .then(([catalog, tpls]) => {
        if (!alive) return
        setTypes(catalog.types)
        setTemplates(tpls)
        const first = catalog.types.find((t) => t.type_id === 'box') ?? catalog.types[0]
        if (first) {
          setSelectedId(first.type_id)
          const init: Record<string, unknown> = {}
          for (const p of first.parameters) if (p.default !== undefined) init[p.name] = p.default
          setValues(init)
        }
      })
      .catch((e) => message.error(`加载货物类型库失败：${e?.message ?? e}`))
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [])

  const selected = useMemo(
    () => types.find((t) => t.type_id === selectedId) ?? null,
    [types, selectedId],
  )

  const chooseType = useCallback((typeId: string) => {
    const t = types.find((x) => x.type_id === typeId)
    if (!t) return
    setSelectedId(typeId)
    const init: Record<string, unknown> = {}
    for (const p of t.parameters) if (p.default !== undefined) init[p.name] = p.default
    setValues(init)
    setValidation(null)
  }, [types])

  const runValidation = useCallback(async () => {
    if (!selected) return
    try {
      const r = await validateCargo(selected.type_id, values)
      setValidation(r)
    } catch (e: unknown) {
      message.error(`校验失败：${(e as { message?: string })?.message ?? e}`)
    }
  }, [selected, values])

  const saveTemplate = useCallback(async () => {
    if (!selected || !customerId.trim() || !templateName.trim()) {
      message.warning('请填写客户ID与模板名称')
      return
    }
    try {
      const r = await upsertCargoTemplate({
        name: templateName.trim(), customer_id: customerId.trim(),
        type_id: selected.type_id, values,
      })
      setTemplates((prev) => [...prev.filter((t) => t.template_id !== r.template.template_id), r.template])
      setSaveOpen(false)
      message.success('模板已保存（客户隔离，历史版本保留）')
    } catch (e: unknown) {
      message.error(`保存失败：${(e as { message?: string })?.message ?? e}`)
    }
  }, [selected, customerId, templateName, values])

  const applyTemplate = useCallback((tpl: CargoTemplate) => {
    setSelectedId(tpl.type_id)
    setValues({ ...tpl.values })
    setValidation(null)
    message.info(`已载入模板「${tpl.name}」v${tpl.version}`)
  }, [])

  const templateColumns: ColumnsType<CargoTemplate> = [
    { title: '名称', dataIndex: 'name', key: 'name' },
    { title: '类型', dataIndex: 'type_id', key: 'type_id', width: 90 },
    { title: '层级', dataIndex: 'tier', key: 'tier', width: 90,
      render: (v) => <Tag>{v === 'system' ? '公共' : '客户'}</Tag> },
    { title: '版本', dataIndex: 'version', key: 'version', width: 70 },
    { title: '能力', dataIndex: 'capability', key: 'capability', width: 110,
      render: (v) => <Tag color={CAPABILITY_COLOUR[v]}>{CAPABILITY_LABEL[v] ?? v}</Tag> },
    { title: '操作', key: 'op', width: 80,
      render: (_, row) => <Button size="small" type="link" onClick={() => applyTemplate(row)}>调用</Button> },
  ]

  if (loading) return <Spin tip="加载货物类型库…" style={{ display: 'block', marginTop: 60 }} />

  return (
    <div>
      <Alert
        type="info" showIcon style={{ marginBottom: 12 }}
        message="货物类型库 · 先理解货物，再建立几何模型"
        description="六类货物由服务端 schema 驱动；非长方体类型以保守外接包络参与现有长方体求解，明确标记「保守近似」，不冒充精确圆柱/异形装载。此处只准备数据，不写入正式装柜方案。"
      />
      <Row gutter={12}>
        <Col span={7}>
          <Card size="small" title="选择货物类型">
            {types.map((t) => (
              <Card
                key={t.type_id} size="small" style={{ marginBottom: 6, cursor: 'pointer',
                  border: selectedId === t.type_id ? '2px solid #1677ff' : undefined }}
                onClick={() => chooseType(t.type_id)}
              >
                <Space>
                  <ShapeGlyph shape={t.rendering.shape} color={t.rendering.color} />
                  <span>
                    <Text strong>{t.name}</Text>
                    <br />
                    <Tag color={CAPABILITY_COLOUR[t.capability]} style={{ marginTop: 3 }}>
                      {CAPABILITY_LABEL[t.capability]}
                    </Tag>
                  </span>
                </Space>
                <Paragraph type="secondary" style={{ fontSize: 11, margin: '6px 0 0' }}>
                  {t.capability_note}
                </Paragraph>
              </Card>
            ))}
          </Card>
        </Col>
        <Col span={10}>
          <Card
            size="small"
            title={selected ? `参数录入 · ${selected.name}` : '参数录入'}
            extra={<Space>
              <Button size="small" onClick={() => void runValidation()}>校验并计算包络</Button>
              <Button size="small" type="primary" onClick={() => setSaveOpen(true)}>存为模板</Button>
            </Space>}
          >
            {selected ? (
              <>
                {selected.parameters.map((p) => (
                  <ParamField
                    key={p.name} param={p} value={values[p.name]}
                    onChange={(v) => setValues((prev) => ({ ...prev, [p.name]: v }))}
                  />
                ))}
                {validation && (
                  <div style={{ marginTop: 10 }}>
                    {validation.valid
                      ? <Alert type="success" showIcon message="参数有效"
                          description={validation.envelope
                            ? `保守包络 ${validation.envelope.length_mm}×${validation.envelope.width_mm}×${validation.envelope.height_mm} mm，体积 ${validation.envelope.volume_m3} m³，精确=${validation.envelope.exact}`
                            : '未得到可用包络'}
                        />
                      : <Alert type="error" showIcon message="存在错误"
                          description={validation.errors.map((e) => e.message).join('；')} />}
                    {validation.warnings.map((w, i) => (
                      <Alert key={i} type="warning" showIcon style={{ marginTop: 6 }}
                        message={`${w.code}：${w.message}`} />
                    ))}
                  </div>
                )}
              </>
            ) : <Empty description="请选择类型" />}
          </Card>
        </Col>
        <Col span={7}>
          <Card size="small" title="模板库（公共 + 客户隔离）"
            extra={<Input size="small" style={{ width: 120 }} placeholder="客户ID筛选"
              value={customerId} onChange={(e) => setCustomerId(e.target.value)} />}>
            <Table size="small" rowKey="template_id" columns={templateColumns}
              dataSource={templates.filter((t) => !customerId || !t.customer_id || t.customer_id === customerId)}
              pagination={{ pageSize: 6 }} />
          </Card>
        </Col>
      </Row>

      <Modal title="存为客户模板" open={saveOpen} onCancel={() => setSaveOpen(false)}
        onOk={() => void saveTemplate()} okText="保存">
        <Space direction="vertical" style={{ width: '100%' }}>
          <Input placeholder="客户ID" value={customerId}
            onChange={(e) => setCustomerId(e.target.value)} />
          <Input placeholder="模板名称" value={templateName}
            onChange={(e) => setTemplateName(e.target.value)} />
          <Text type="secondary">保存会新建不可变版本；修改模板不会改写历史方案引用的快照。</Text>
        </Space>
      </Modal>
    </div>
  )
}
