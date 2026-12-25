/**
 * CR-01 A — Rule Center V2 page: six domains, four severities, five-state
 * lifecycle visibility, honest implementation status, evaluation console and
 * expert-knowledge guard demo (expert entries can never be promoted to HARD).
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Card, Col, Input, Row, Space, Statistic, Table, Tabs, Tag, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  confirmExpert, createExpert, evaluateRuleV2, fetchRuleV2Catalog, listExperts, promoteExpert,
  type ExpertEntryView, type RuleEvaluateResponse, type RuleV2CatalogResponse, type RuleV2View,
} from '../api/ruleV2'
import {
  compileRuleBlocks, createRuleSet, fetchRuleBlocks,
  type RuleBlock, type RuleBlockCatalog, type RuleCompileResult,
} from '../api/ruleCenter'
import MotionStatusPill from '../components/motion/MotionStatusPill'
import type { MotionFeedbackState } from '../design/motion'

const { Text, Paragraph } = Typography

const SEVERITY_COLOR: Record<string, string> = {
  HARD: 'red', CONDITIONAL: 'orange', SOFT: 'blue', ADVISORY: 'default',
}
const STATUS_COLOR: Record<string, string> = {
  APPROVED: 'green', VALIDATED: 'cyan', PROPOSED: 'gold', DRAFT: 'default', DEPRECATED: 'default',
}
const IMPL_COLOR: Record<string, string> = {
  IMPLEMENTED: 'green', PARTIAL: 'gold', CATALOG_ONLY: 'default',
}

export default function RuleCenterV2Page() {
  const [catalog, setCatalog] = useState<RuleV2CatalogResponse | null>(null)
  const [experts, setExperts] = useState<ExpertEntryView[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [motionState, setMotionState] = useState<MotionFeedbackState>('loading')
  const [packagesText, setPackagesText] = useState(
    '[{"cargo_id":"P1","length_mm":600,"width_mm":400,"height_mm":300,"gross_weight_kg":12}]')
  const [evalResult, setEvalResult] = useState<RuleEvaluateResponse | null>(null)
  const [expertTitle, setExpertTitle] = useState('师傅经验：铸件木箱顶部加垫板')
  const [expertDesc, setExpertDesc] = useState('顶面集中载荷须加垫板分散，避免局部压坏木箱顶板')
  const [expertAction, setExpertAction] = useState('顶部加 15mm 胶合垫板')
  const [lastCreatedExpert, setLastCreatedExpert] = useState<ExpertEntryView | null>(null)
  // V6 · 通用规则标签库：可多选组合 → 编译 → 进入运行求解候选评分
  const [blockCatalog, setBlockCatalog] = useState<RuleBlockCatalog | null>(null)
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [tagCompile, setTagCompile] = useState<RuleCompileResult | null>(null)
  const [tagBusy, setTagBusy] = useState(false)
  const [tagNotice, setTagNotice] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    setError(null)
    try {
      const [cat, ex, blocks] = await Promise.all([
        fetchRuleV2Catalog(), listExperts(), fetchRuleBlocks().catch(() => null),
      ])
      setCatalog(cat)
      setExperts(ex.entries)
      if (blocks) setBlockCatalog(blocks)
      setMotionState('idle')
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载规则中心 V2 失败')
      setMotionState('error')
    } finally {
      setLoading(false)
    }
  }, [])

  const toggleTag = (blockId: string) => {
    setSelectedTags((prev) => prev.includes(blockId)
      ? prev.filter((x) => x !== blockId) : [...prev, blockId])
  }

  const runTagCompile = async (createRuleset: boolean) => {
    if (!selectedTags.length) {
      setTagNotice('请先勾选至少一个通用规则标签')
      return
    }
    setTagBusy(true); setError(null); setTagNotice(null)
    try {
      const res = await compileRuleBlocks({ block_ids: selectedTags, name: '通用规则标签组合' })
      setTagCompile(res.compile)
      if (createRuleset) {
        const created = await createRuleSet({
          ...res.content,
          name: '通用规则标签组合',
          description: '由规则中心通用标签多选编译生成；可在 Hybrid 求解实验中选用并参与候选评分',
          note: `通用标签 ${selectedTags.length} 项`,
        })
        setTagNotice(`已生成规则集「${created.name}」v${created.current_version ?? 1}（id ${created.id}）：可到「客户规则中心」查看，或在「Hybrid 求解实验」中选择后求解，偏好将参与候选排序。`)
      }
    } catch (err) {
      setError(errText(err))
    } finally {
      setTagBusy(false)
    }
  }

  useEffect(() => { void refresh() }, [refresh])

  const errText = (err: unknown): string => {
    const e = err as { code?: string; message?: string }
    return e?.code ? `${e.code}: ${e.message || ''}` : (e?.message || '操作失败')
  }

  const runEvaluate = async (persist = false) => {
    setBusy(true); setError(null); setMotionState('validating')
    try {
      let packages: Array<Record<string, unknown>>
      try {
        const parsed = JSON.parse(packagesText)
        packages = Array.isArray(parsed) ? parsed : parsed.packages
        if (!Array.isArray(packages) || !packages.length) throw new Error('packages 需为非空 JSON 数组')
      } catch (err) {
        throw new Error(`货物 JSON 解析失败：${err instanceof Error ? err.message : '格式错误'}`)
      }
      const res = await evaluateRuleV2({ packages, persist })
      setEvalResult(res)
      setMotionState('success')
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }

  const createExpertEntry = async () => {
    setBusy(true); setError(null); setNotice(null)
    try {
      const row = await createExpert({
        title: expertTitle, description: expertDesc, recommended_action: expertAction,
        severity_hint: 'ADVISORY',
      })
      setLastCreatedExpert(row)
      setExperts((prev) => [row, ...prev])
      setNotice('经验条目已创建为 DRAFT（ADVISORY）；需人工确认后才能参与建议输出，永不会自动成为 HARD 规则')
    } catch (err) {
      setError(errText(err))
    } finally {
      setBusy(false)
    }
  }

  const confirmAndPromote = async (entry: ExpertEntryView, promoteToHard: boolean) => {
    setBusy(true); setError(null); setNotice(null)
    try {
      let row = entry
      if (entry.status === 'DRAFT') {
        row = await confirmExpert(entry.id, {
          confirmed_by: 'qa-reviewer', status: 'APPROVED', evidence_refs: ['SOP-2026-07'],
        })
      }
      setExperts((prev) => prev.map((e) => (e.id === row.id ? row : e)))
      if (promoteToHard) {
        try {
          const promoted = await promoteExpert(row.id, 'HARD')
          setExperts((prev) => prev.map((e) => (e.id === promoted.id ? promoted : e)))
          setError('异常：经验条目竟然提升为 HARD，请立即排查')
        } catch (err) {
          setError(`预期拒绝 → ${errText(err)}`)
        }
      } else {
        const promoted = await promoteExpert(row.id, 'SOFT')
        setExperts((prev) => prev.map((e) => (e.id === promoted.id ? promoted : e)))
        setNotice('已提升为 SOFT（仅作为软偏好/建议），不会进入 HARD 约束')
      }
    } catch (err) {
      setError(errText(err))
    } finally {
      setBusy(false)
    }
  }

  const tagGroups = useMemo(() => {
    const map: Record<string, RuleBlock[]> = {}
    for (const b of blockCatalog?.blocks || []) {
      ;(map[b.category] = map[b.category] || []).push(b)
    }
    return Object.entries(map)
  }, [blockCatalog])

  const prefRuleCount = useMemo(() => {
    const raw = (tagCompile?.solver_options?.preference_rules as unknown[] | undefined) || []
    return Array.isArray(raw) ? raw.length : 0
  }, [tagCompile])

  const rulesByDomain = useMemo(() => {
    const map: Record<string, RuleV2View[]> = {}
    for (const rule of catalog?.rules || []) {
      ;(map[rule.rule_domain] = map[rule.rule_domain] || []).push(rule)
    }
    return map
  }, [catalog])

  const columns: ColumnsType<RuleV2View> = [
    {
      title: '规则 ID', dataIndex: 'rule_id', width: 168,
      render: (v: string, r) => (
        <span data-testid={`rule-row-${v}`}>
          <Text code>{v}</Text>{r.rule_version > 1 ? <Tag style={{ marginLeft: 4 }}>v{r.rule_version}</Tag> : null}
        </span>
      ),
    },
    { title: '规则名称', dataIndex: 'rule_name', width: 190 },
    {
      title: '效力', dataIndex: 'severity', width: 104,
      render: (v: string) => <Tag color={SEVERITY_COLOR[v] || 'default'}>{v}</Tag>,
    },
    {
      title: '生命周期', dataIndex: 'status', width: 104,
      render: (v: string) => <Tag color={STATUS_COLOR[v] || 'default'}>{v}</Tag>,
    },
    {
      title: '实现状态', dataIndex: 'implementation_status', width: 120,
      render: (v: string) => <Tag color={IMPL_COLOR[v] || 'default'}>{v}</Tag>,
    },
    { title: '来源', dataIndex: 'source_reference', ellipsis: true },
  ]

  const domainTabs = (catalog?.rule_domains || []).map((d) => ({
    key: d.key,
    label: `${d.label}（${(rulesByDomain[d.key] || []).length}）`,
    children: (
      <div data-testid={`rule-v2-section-${d.key}`}>
        <Table
          size="small"
          rowKey={(r) => `${r.rule_id}@${r.rule_version}`}
          columns={columns}
          dataSource={rulesByDomain[d.key] || []}
          pagination={false}
          scroll={{ x: 860 }}
        />
      </div>
    ),
  }))

  return (
    <div data-testid="rule-v2-page">
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
        <Typography.Title level={4} style={{ margin: 0 }}>规则中心 V2（Rule Center V2）</Typography.Title>
        <Tag color="blue">CR-01 · {catalog?.schema_version || 'rc2.snapshot.v1'}</Tag>
        <MotionStatusPill state={motionState} label={
          motionState === 'loading' ? '加载中' : motionState === 'validating' ? '规则评估中'
            : motionState === 'success' ? '评估完成' : motionState === 'error' ? '异常' : '就绪'
        } testId="rule-v2-status" />
        <Button size="small" onClick={() => { void refresh() }} loading={loading} data-testid="rule-v2-refresh">刷新</Button>
      </div>

      <Alert
        type="info" showIcon style={{ marginBottom: 12 }}
        message="规则中心只编译约束 / 优化目标 / 建议（is_authoritative=false）；最终方案合法性由独立 Validator 判定。缺失证据保持 UNKNOWN，师傅经验不会被自动提升为 HARD。"
      />
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 10 }} data-testid="rule-v2-error" />}
      {notice && <Alert type="success" showIcon message={notice} style={{ marginBottom: 10 }} data-testid="rule-v2-notice" />}

      <Row gutter={[12, 12]}>
        <Col xs={12} md={6}>
          <Card size="small" className="panel-transition">
            <Statistic title="规则总数" value={catalog?.summary.total_rules ?? 0} data-testid="rule-v2-total" />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small" className="panel-transition">
            <Statistic title="已批准（APPROVED）" value={catalog?.summary.by_status?.APPROVED ?? 0} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small" className="panel-transition">
            <Statistic title="仅目录（CATALOG_ONLY）" value={catalog?.summary.implementation?.CATALOG_ONLY ?? 0} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small" className="panel-transition">
            <Statistic title="六大规则域" value={(catalog?.rule_domains || []).length} />
          </Card>
        </Col>
      </Row>

      <Card size="small" title="规则目录（六大域 · 四级效力 · 五态生命周期）" style={{ marginTop: 12 }} data-testid="rule-v2-catalog">
        <Tabs data-testid="rule-v2-domain-tabs" items={domainTabs} />
      </Card>

      <Card
        size="small"
        style={{ marginTop: 12 }}
        data-testid="generic-tags-panel"
        title={`通用规则标签库（${blockCatalog?.blocks?.length ?? 0} 个 · 可多选组合 · 编译后进入运行求解）`}
        extra={(
          <Space wrap size={8}>
            <Text type="secondary" style={{ fontSize: 12 }}>已选 {selectedTags.length} / {blockCatalog?.blocks?.length ?? 0}</Text>
            <Button size="small" data-testid="btn-tag-compile" loading={tagBusy}
              onClick={() => { void runTagCompile(false) }}>编译所选标签</Button>
            <Button size="small" type="primary" data-testid="btn-tag-create-ruleset" loading={tagBusy}
              onClick={() => { void runTagCompile(true) }}>生成规则集（可求解）</Button>
          </Space>
        )}
      >
        <Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
          每枚小标签是一条通用规则：偏好类标签（PREFERENCE）编译为 <Text code>preference_rules</Text> 进入求解候选评分并真实改变排序；
          约束类标签（HARD/SOFT）下发求解器/Validator；缺失证据时保持中性，不伪造效果。可任意多选组合后生成规则集，在「Hybrid 求解实验」中选用求解。
        </Paragraph>
        {tagGroups.length === 0 && <Text type="secondary">暂无通用规则标签（请确认规则块接口可用）</Text>}
        {tagGroups.map(([group, blocks]) => (
          <div key={group} data-testid={`tag-group-${group}`} style={{ marginBottom: 6 }}>
            <div style={{ fontSize: 12, color: '#64748b', marginBottom: 4 }}>{group}</div>
            <Space size={[6, 6]} wrap>
              {blocks.map((b) => {
                const checked = selectedTags.includes(b.block_id)
                const color = b.severity === 'PREFERENCE' ? (checked ? 'blue' : 'default')
                  : b.severity === 'HARD' ? 'red' : 'orange'
                const tip = `${b.description}\n执行口径：${b.enforcement || b.scope}${b.tags?.length ? `\n关键词：${b.tags.join(' / ')}` : ''}`
                return (
                  <span key={b.block_id} title={tip}>
                    <Tag.CheckableTag
                      checked={checked}
                      onChange={() => toggleTag(b.block_id)}
                      data-testid={`generic-tag-${b.block_id}`}
                      style={{
                        border: checked ? '1px solid #1677ff' : '1px solid #d9e2ec',
                        borderRadius: 12, padding: '1px 10px', fontSize: 13,
                        background: checked ? '#e6f4ff' : '#fff', color: '#1f2d3d',
                      }}
                    >
                      {b.label}
                      <Tag color={color} style={{ marginLeft: 6, marginInlineEnd: 0, fontSize: 10 }}>{b.severity === 'PREFERENCE' ? '偏好' : b.severity}</Tag>
                    </Tag.CheckableTag>
                  </span>
                )
              })}
            </Space>
          </div>
        ))}
        {tagNotice && <Alert style={{ marginTop: 8 }} type="success" showIcon message={tagNotice} data-testid="tag-notice" />}
        {tagCompile && (
          <Alert
            style={{ marginTop: 8 }}
            type="info"
            showIcon
            data-testid="tag-compile-result"
            message={`编译结果：ACTIVE ${tagCompile.active_rule_ids.length} · REVIEW/PARTIAL ${tagCompile.review_rule_ids.length} · UNSUPPORTED ${tagCompile.unsupported_rule_ids.length} · 偏好评分规则 ${prefRuleCount} 条`}
            description={`下发 Solver 键：${Object.keys(tagCompile.solver_options).join(', ') || '无'}；Validator 约束键：${Object.keys(tagCompile.validator_constraints).join(', ') || '无'}。${tagCompile.authority_note}`}
          />
        )}
      </Card>

      <Row gutter={[12, 12]} style={{ marginTop: 12 }}>
        <Col xs={24} lg={12}>
          <Card size="small" title="规则执行台（评估输出：硬约束 / 优化目标 / 建议）" className="panel-transition" data-testid="rule-v2-eval-card">
            <Paragraph type="secondary" style={{ fontSize: 12 }}>
              输入货物 JSON（可省略承载证据观察 UNKNOWN 行为），服务端编译当前 APPROVED 规则并返回 snapshot_hash。
            </Paragraph>
            <Input.TextArea
              rows={4} value={packagesText} onChange={(e) => setPackagesText(e.target.value)}
              data-testid="rule-v2-eval-packages"
              style={{ fontFamily: 'monospace', fontSize: 12 }}
            />
            <Space style={{ marginTop: 8 }} wrap>
              <Button type="primary" size="small" loading={busy} onClick={() => { void runEvaluate(false) }} data-testid="btn-rule-v2-eval">评估（不落库）</Button>
              <Button size="small" loading={busy} onClick={() => { void runEvaluate(true) }} data-testid="btn-rule-v2-eval-persist">评估并保存快照</Button>
            </Space>
            {evalResult && (
              <div style={{ marginTop: 10 }} data-testid="rule-v2-eval-result" data-status={evalResult.status}
                data-snapshot-hash={evalResult.snapshot_hash}>
                <Space wrap size={6}>
                  <Tag color={evalResult.status === 'OK' ? 'green' : evalResult.status === 'CONFLICT' ? 'red' : 'gold'}>
                    status={evalResult.status}
                  </Tag>
                  <Tag>is_authoritative={String(evalResult.is_authoritative)}</Tag>
                  <Tag>硬约束 {evalResult.outputs.hard_constraints.length}</Tag>
                  <Tag>条件项 {evalResult.outputs.conditional_requirements.length}</Tag>
                  <Tag>优化目标 {evalResult.outputs.optimization_objectives.length}</Tag>
                  <Tag>建议 {evalResult.outputs.advisory_messages.length}</Tag>
                </Space>
                <div style={{ fontSize: 12, marginTop: 6 }} data-testid="rule-v2-unknowns">
                  UNKNOWN：{evalResult.unknowns.length ? evalResult.unknowns.map((u) => u.code).join(', ') : '无'}
                </div>
                {evalResult.conflicts.length > 0 && (
                  <div style={{ fontSize: 12, color: '#D64545' }} data-testid="rule-v2-conflicts">
                    CONFLICT：{evalResult.conflicts.map((c) => String(c.code)).join(', ')}
                  </div>
                )}
                <div style={{ fontSize: 11, color: '#7b8ba1', marginTop: 4 }}>
                  snapshot_hash {evalResult.snapshot_hash.slice(0, 24)}… {evalResult.persisted ? `已保存快照 ${evalResult.snapshot_id}` : '未落库'}
                </div>
              </div>
            )}
          </Card>
        </Col>
        <Col xs={24} lg={12}>
          <Card size="small" title="师傅经验知识库（永不可自动 HARD）" className="panel-transition" data-testid="rule-v2-expert-card">
            <Space direction="vertical" size={6} style={{ width: '100%' }}>
              <Input size="small" value={expertTitle} onChange={(e) => setExpertTitle(e.target.value)} data-testid="expert-title" placeholder="经验标题" />
              <Input size="small" value={expertDesc} onChange={(e) => setExpertDesc(e.target.value)} data-testid="expert-desc" placeholder="经验描述" />
              <Input size="small" value={expertAction} onChange={(e) => setExpertAction(e.target.value)} data-testid="expert-action" placeholder="建议动作" />
              <Space wrap>
                <Button type="primary" size="small" loading={busy} onClick={() => { void createExpertEntry() }} data-testid="btn-expert-create">新增经验（DRAFT / ADVISORY）</Button>
                {lastCreatedExpert && (
                  <>
                    <Button size="small" loading={busy} disabled={lastCreatedExpert.status !== 'DRAFT' && lastCreatedExpert.status !== 'APPROVED'}
                      onClick={() => { void confirmAndPromote(experts.find((e) => e.id === lastCreatedExpert.id) || lastCreatedExpert, true) }}
                      data-testid="btn-expert-promote-hard">尝试提升为 HARD（应 422 拒绝）</Button>
                    <Button size="small" loading={busy} disabled={lastCreatedExpert.status !== 'DRAFT' && lastCreatedExpert.status !== 'APPROVED'}
                      onClick={() => { void confirmAndPromote(experts.find((e) => e.id === lastCreatedExpert.id) || lastCreatedExpert, false) }}
                      data-testid="btn-expert-promote-soft">确认并提升为 SOFT</Button>
                  </>
                )}
              </Space>
              <div data-testid="expert-list" style={{ maxHeight: 150, overflow: 'auto', fontSize: 12 }}>
                {experts.length === 0 ? <Text type="secondary">暂无经验条目</Text> : experts.map((e) => (
                  <div key={e.id} data-testid={`expert-row-${e.id}`} style={{ padding: '3px 0', borderBottom: '1px dashed #e7edf5' }}>
                    <Tag color={e.status === 'APPROVED' ? 'green' : 'gold'}>{e.status}</Tag>
                    <Tag color={e.severity_hint === 'HARD' ? 'red' : 'blue'}>{e.severity_hint}</Tag>
                    <Text>{e.title}</Text>
                    {e.confirmed_by ? <Text type="secondary"> · 确认人 {e.confirmed_by}</Text> : null}
                  </div>
                ))}
              </div>
            </Space>
          </Card>
        </Col>
      </Row>
    </div>
  )
}
