/**
 * V5.2 · Hybrid Solver experiment UI (8010 isolated / development only).
 *
 * Makes the previously API-only Hybrid Seed / Hybrid LNS chain visible:
 * 6 strategies, selectable rule blocks -> compiled ruleset -> candidate pool,
 * Top-K, Pareto front and per-rule preference execution evidence.
 *
 * Honest boundary: results are candidates with is_authoritative_plan=false;
 * they never write a formal V351 Plan, and preferences never override HARD
 * rules or the production Validator.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Checkbox, Col, Empty, Input, InputNumber, Row, Select,
  Space, Statistic, Table, Tabs, Tag, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import MotionStatusPill from '../components/motion/MotionStatusPill'
import type { MotionFeedbackState } from '../design/motion'
import { ExperimentOutlined, PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  compileRuleBlocks, createRuleSet, fetchRuleBlocks, listRuleSets,
  type RuleBlockCatalog, type RuleSetSummary,
} from '../api/ruleCenter'
import {
  fetchHybridCapabilities, fetchHybridDatasets, solveHybrid,
  type HybridCapabilities, type HybridCandidate, type HybridDataset,
  type HybridSolveResult,
} from '../api/hybridSolver'

const { Text, Paragraph, Title } = Typography

export default function HybridLabPage({ onNavigate }: { onNavigate?: (page: string) => void }) {
  const { message } = AntApp.useApp()
  const [caps, setCaps] = useState<HybridCapabilities | null>(null)
  const [datasets, setDatasets] = useState<Record<string, HybridDataset>>({})
  const [rulesets, setRulesets] = useState<RuleSetSummary[]>([])
  const [blockCatalog, setBlockCatalog] = useState<RuleBlockCatalog | null>(null)
  const [selectedBlocks, setSelectedBlocks] = useState<string[]>([])
  const [datasetName, setDatasetName] = useState<string>('mixed_stackable')
  const [customPackages, setCustomPackages] = useState<string>('')
  const [useCustom, setUseCustom] = useState(false)
  const [containerCode, setContainerCode] = useState('40GP')
  const [strategy, setStrategy] = useState('hybrid_lns')
  const [rulesetId, setRulesetId] = useState<string | undefined>(undefined)
  const [budgetS, setBudgetS] = useState(2.0)
  const [topK, setTopK] = useState(5)
  const [seed, setSeed] = useState(1)
  const [busy, setBusy] = useState(false)
  const [blockBusy, setBlockBusy] = useState(false)
  const [result, setResult] = useState<HybridSolveResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [solveMotion, setSolveMotion] = useState<MotionFeedbackState>('idle')

  const refresh = useCallback(async () => {
    try {
      const [c, d, rs, bc] = await Promise.all([
        fetchHybridCapabilities(), fetchHybridDatasets(), listRuleSets(), fetchRuleBlocks(),
      ])
      setCaps(c)
      setDatasets(d)
      setRulesets(rs)
      setBlockCatalog(bc)
      setSelectedBlocks(bc.blocks.filter((b) => b.default_selected).map((b) => b.block_id))
      const first = c.dataset_names?.[0] ?? 'mixed_stackable'
      if (d[first]) {
        setDatasetName(first)
        if (d[first].container_code) setContainerCode(d[first].container_code)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载 Hybrid 实验环境失败')
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  const onDatasetChange = (name: string) => {
    setDatasetName(name)
    const ds = datasets[name]
    if (ds?.container_code) setContainerCode(ds.container_code)
  }

  const createRulesetFromBlocks = async () => {
    if (!selectedBlocks.length) { message.warning('请先勾选规则块'); return }
    setBlockBusy(true)
    try {
      const compiled = await compileRuleBlocks({
        block_ids: selectedBlocks,
        name: `规则块组合 · ${selectedBlocks.length} 项`,
        container_codes: [containerCode],
      })
      const created = await createRuleSet({
        ...compiled.content,
        note: '由 Hybrid 实验页规则块一键生成',
      })
      setRulesets((prev) => [{
        id: created.id, name: created.name, enabled: created.enabled,
        current_version: created.current_version, rule_count: compiled.content.rules.length,
        active_rule_count: compiled.compile.active_rule_ids.length,
        review_rule_count: compiled.compile.review_rule_ids.length + compiled.compile.unsupported_rule_ids.length,
        content_hash: created.content_hash,
      }, ...prev])
      setRulesetId(created.id)
      message.success(`已创建并选用规则集（ACTIVE ${compiled.compile.active_rule_ids.length} 条）`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '创建规则集失败')
    } finally {
      setBlockBusy(false)
    }
  }

  const runSolve = async () => {
    let packages: Array<Record<string, unknown>>
    if (useCustom) {
      try {
        const parsed = JSON.parse(customPackages)
        packages = Array.isArray(parsed) ? parsed : parsed.packages
        if (!Array.isArray(packages) || !packages.length) throw new Error('货盘 JSON 需要非空数组')
      } catch (err) {
        setError(err instanceof Error ? `货盘 JSON 解析失败：${err.message}` : '货盘 JSON 解析失败')
        return
      }
    } else {
      packages = datasets[datasetName]?.packages || []
      if (!packages.length) { setError('内置货盘为空'); return }
    }
    setBusy(true)
    setError(null)
    setSolveMotion('solving')
    try {
      const out = await solveHybrid({
        packages,
        container_code: containerCode,
        strategy,
        ruleset_id: rulesetId || null,
        budget_s: budgetS,
        top_k: topK,
        seed,
      })
      setResult(out)
      setSolveMotion(out?.summary?.validator_passed ? 'success' : 'validating')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Hybrid 求解失败')
      setResult(null)
      setSolveMotion('error')
    } finally {
      setBusy(false)
    }
  }

  const candidateColumns: ColumnsType<HybridCandidate> = useMemo(() => [
    { title: '候选 ID', dataIndex: 'candidate_id', width: 150 },
    { title: '来源策略', dataIndex: 'strategy', width: 150 },
    { title: '已装', dataIndex: 'placed_count', width: 70 },
    {
      title: '偏好代价', dataIndex: 'preference_cost', width: 100,
      render: (v: number | undefined) => v === undefined ? '—' : v.toFixed(4),
    },
    {
      title: '可行性', dataIndex: 'feasibility_tier', width: 140,
      render: (v: string | undefined) => <Tag color={v === 'DELIVERABLE' ? 'green' : v === 'LOCALLY_FEASIBLE' ? 'blue' : 'red'}>{v || '—'}</Tag>,
    },
    {
      title: 'Validator', dataIndex: ['validator', 'status'], width: 120,
      render: (v: string | undefined) => v || '—',
    },
    {
      title: '2D 基线保护', dataIndex: 'protected_2d_baseline', width: 110,
      render: (v: boolean | undefined) => v ? <Tag color="gold">PROTECTED</Tag> : '—',
    },
  ], [])

  const prefRows = result?.preference_evidence?.best_candidate_rule_evaluation || []
  const prefColumns: ColumnsType<Record<string, unknown>> = useMemo(() => [
    {
      title: '规则 / 动作', dataIndex: 'rule_id',
      render: (v: string, row) => (
        <div>
          <div style={{ fontSize: 12, fontWeight: 600 }}>{v}</div>
          <div style={{ fontSize: 11, color: '#64748b' }}>{String(row.action || '')} · {String(row.effect || '')}</div>
        </div>
      ),
    },
    {
      title: '优先级 / 代价', dataIndex: 'cost', width: 110,
      render: (v: number | null, row) => (
        <div>
          <div style={{ fontSize: 11, color: '#64748b' }}>P{String(row.priority ?? '')}</div>
          <div>{row.neutral ? <Tag>中性(缺证据)</Tag> : v?.toFixed(4) ?? '—'}</div>
        </div>
      ),
    },
    {
      title: '实测依据', dataIndex: 'evidence',
      render: (v: Record<string, unknown>) => (
        <code style={{ fontSize: 11, wordBreak: 'break-all' }}>{JSON.stringify(v || {})}</code>
      ),
    },
  ], [])

  return (
    <div data-testid="hybrid-lab-page">
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
        <Title level={4} style={{ margin: 0 }}>Hybrid 求解实验台</Title>
        <Tag color="blue">Seed Pool · Destroy &amp; Repair · LNS</Tag>
        <Tag color="orange">实验链路 · 非权威 Plan</Tag>
        <Space style={{ marginLeft: 'auto' }} wrap>
          <MotionStatusPill state={solveMotion} label={
          solveMotion === 'solving' ? 'Hybrid 求解中' : solveMotion === 'success' ? '求解完成'
            : solveMotion === 'validating' ? '求解完成 · 待复核' : solveMotion === 'error' ? '求解异常' : '求解待命'
        } testId="hybrid-solve-motion" />
        <Button data-testid="hybrid-refresh" icon={<ReloadOutlined />} onClick={() => { void refresh() }}>刷新</Button>
          <Button data-testid="hybrid-open-rules" onClick={() => onNavigate?.('customer-rules')}>规则中心</Button>
        </Space>
      </div>

      <Alert
        type="warning"
        showIcon
        style={{ marginBottom: 12 }}
        message="能力边界（必读）"
        description={
          `${caps?.authority_note || 'Hybrid Solver 只产出候选；合法性由生产 Validator 裁决。'} `
          + 'PREFERENCE 规则块通过 P2.5 候选评分真实影响合法候选的选择，位于 P0 合法性与 P1 装载件数之后，不能覆盖 HARD 规则；'
          + '正式 2D 求解器与 Validator 不消费 preference_rules。'
        }
      />
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      <Row gutter={12}>
        <Col xs={24} lg={9}>
          <Card size="small" title="求解配置" data-testid="hybrid-config">
            <Space direction="vertical" size={10} style={{ width: '100%' }}>
              <div>
                <Text strong>货盘来源</Text>
                <div style={{ marginTop: 4 }}>
                  <Checkbox checked={useCustom} onChange={(e) => setUseCustom(e.target.checked)}>自定义货盘 JSON</Checkbox>
                </div>
                {useCustom ? (
                  <Input.TextArea rows={6} value={customPackages}
                    onChange={(e) => setCustomPackages(e.target.value)}
                    placeholder='[{"cargo_id":"P1","length_mm":600,"width_mm":400,"height_mm":300,"gross_weight_kg":10}]' />
                ) : (
                  <Select style={{ width: '100%' }} value={datasetName} onChange={onDatasetChange}
                    options={Object.keys(datasets).map((k) => ({ value: k, label: `${k}（${datasets[k].packages.length} 件 / ${datasets[k].container_code}）` }))} />
                )}
              </div>
              <Space wrap>
                <span>柜型</span>
                <Select style={{ width: 110 }} value={containerCode} onChange={setContainerCode}
                  options={['20GP', '40GP', '40HC'].map((c) => ({ value: c, label: c }))} />
                <span>策略</span>
                <Select style={{ width: 210 }} value={strategy} onChange={setStrategy}
                  options={(caps?.strategies || []).map((s) => ({ value: s, label: s }))} />
              </Space>
              <Space wrap>
                <span>规则集</span>
                <Select allowClear style={{ width: 260 }} value={rulesetId} onChange={setRulesetId}
                  placeholder="不使用规则集"
                  options={rulesets.map((r) => ({ value: r.id, label: `${r.name} (v${r.current_version}, ACTIVE ${r.active_rule_count})` }))} />
              </Space>
              <Space wrap>
                <span>预算(s)</span><InputNumber min={0.2} max={10} step={0.5} value={budgetS} onChange={(v) => setBudgetS(v || 2)} />
                <span>Top-K</span><InputNumber min={1} max={20} value={topK} onChange={(v) => setTopK(v || 5)} />
                <span>Seed</span><InputNumber min={1} max={9999} value={seed} onChange={(v) => setSeed(v || 1)} />
              </Space>
              <Button type="primary" size="large" block data-testid="hybrid-solve-run"
                icon={<PlayCircleOutlined />} loading={busy} onClick={() => { void runSolve() }}>
                运行 Hybrid 求解
              </Button>
            </Space>
          </Card>

          <Card size="small" title="规则块 → 一键编译并选用" style={{ marginTop: 12 }} data-testid="hybrid-blocks">
            <Paragraph type="secondary" style={{ fontSize: 12 }}>
              勾选块后创建规则集（append-only）并立即用于求解；PREFERENCE 块会进入 P2.5 候选评分。
            </Paragraph>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
              {(blockCatalog?.blocks || []).map((b) => {
                const checked = selectedBlocks.includes(b.block_id)
                return (
                  <div key={b.block_id} data-testid={`hybrid-block-${b.block_id}`}
                    onClick={() => setSelectedBlocks((prev) => checked
                      ? prev.filter((x) => x !== b.block_id) : [...prev, b.block_id])}
                    style={{
                      border: checked ? '1px solid #1677ff' : '1px solid #e2e8f0',
                      background: checked ? '#f0f7ff' : '#fff',
                      borderRadius: 6, padding: 6, cursor: 'pointer',
                    }}>
                    <Space size={4} wrap>
                      <Checkbox checked={checked} onClick={(e) => e.stopPropagation()}
                        onChange={(e) => setSelectedBlocks((prev) => e.target.checked
                          ? [...prev, b.block_id] : prev.filter((x) => x !== b.block_id))} />
                      <Text strong style={{ fontSize: 12 }}>{b.label}</Text>
                      <Tag color={b.severity === 'PREFERENCE' ? 'blue' : b.severity === 'HARD' ? 'red' : 'orange'}
                        style={{ fontSize: 10, marginInlineEnd: 0 }}>{b.severity}</Tag>
                    </Space>
                    <div style={{ fontSize: 11, color: '#64748b', marginTop: 2 }}>{b.description}</div>
                  </div>
                )
              })}
            </div>
            <Button style={{ marginTop: 10 }} block loading={blockBusy}
              data-testid="hybrid-blocks-create" icon={<ExperimentOutlined />}
              onClick={() => { void createRulesetFromBlocks() }}>
              编译所选块并创建规则集（{selectedBlocks.length} 项）
            </Button>
          </Card>
        </Col>

        <Col xs={24} lg={15}>
          {!result ? (
            <Card size="small" title="求解结果" data-testid="hybrid-result-empty">
              <Empty description="选择策略与规则集后点击「运行 Hybrid 求解」" />
            </Card>
          ) : (
            <Card size="small" title={`求解结果 · ${result.strategy} · ${result.container_code}`}
              data-testid="hybrid-result">
              <Row gutter={8} style={{ marginBottom: 12 }}>
                <Col span={6}><Statistic title="装载 / 总数" value={`${result.summary.placed} / ${result.summary.total}`} /></Col>
                <Col span={6}><Statistic title="Validator" value={result.summary.validator_status || '—'} /></Col>
                <Col span={6}><Statistic title="合法候选数" value={result.summary.legal_candidate_count} /></Col>
                <Col span={6}><Statistic title="耗时(s)" value={result.elapsed_s} precision={3} /></Col>
              </Row>
              <Space wrap style={{ marginBottom: 10 }}>
                <Tag color={result.summary.validator_passed ? 'green' : 'red'}>
                  validator_passed={String(result.summary.validator_passed)}
                </Tag>
                <Tag color={result.summary.delivery_eligible ? 'green' : 'default'}>
                  delivery_eligible={String(result.summary.delivery_eligible)}
                </Tag>
                <Tag>is_authoritative_plan={String(result.is_authoritative_plan)}</Tag>
                <Tag>preference_ranking={result.preference_evidence?.ranking_version}</Tag>
              </Space>

              <Tabs
                items={[
                  {
                    key: 'preference', label: '偏好执行证据',
                    children: (
                      <>
                        <Alert
                          type="info" showIcon style={{ marginBottom: 8 }}
                          message={`${result.preference_evidence?.active_rules?.length || 0} 条 PREFERENCE 规则参与 P2.5 排序`
                            + (result.preference_evidence?.changed_top1 === undefined ? '' : ` · 是否改变 Top-1：${result.preference_evidence.changed_top1 ? '是' : '否'}`)}
                          description={result.preference_evidence?.authority_note}
                        />
                        {prefRows.length ? (
                          <Table size="small" rowKey="rule_id" columns={prefColumns} dataSource={prefRows}
                            pagination={false} />
                        ) : (
                          <Text type="secondary">本次未启用 PREFERENCE 规则，候选按原始 P0→P1→P2→P3 分层排序。</Text>
                        )}
                      </>
                    ),
                  },
                  {
                    key: 'topk', label: `Top-K（${result.candidate_pool.top_k.length}）`,
                    children: <Table size="small" rowKey="candidate_id" columns={candidateColumns}
                      dataSource={result.candidate_pool.top_k} pagination={false} scroll={{ x: 800 }} />,
                  },
                  {
                    key: 'pareto', label: `Pareto 前沿（${result.candidate_pool.pareto_front.length}）`,
                    children: <Table size="small" rowKey="candidate_id" columns={candidateColumns}
                      dataSource={result.candidate_pool.pareto_front} pagination={false} scroll={{ x: 800 }} />,
                  },
                  {
                    key: 'rules', label: '规则执行证据',
                    children: (
                      <Alert type="info" showIcon
                        message={`规则集：${result.ruleset?.name || '未启用'}`}
                        description={
                          <div style={{ fontSize: 12 }}>
                            <div>ACTIVE：{(result.ruleset?.active_rule_ids || []).join(', ') || '无'}</div>
                            <div>REVIEW/PARTIAL：{(result.ruleset?.review_rule_ids || []).join(', ') || '无'}</div>
                            <div>UNSUPPORTED：{(result.ruleset?.unsupported_rule_ids || []).join(', ') || '无'}</div>
                            <div>Solver 键：{Object.keys(result.ruleset?.solver_options || {}).join(', ') || '无'}</div>
                            <div>Validator 约束键：{Object.keys(result.ruleset?.validator_constraints || {}).join(', ') || '无'}</div>
                            <div>{result.ruleset?.execution_evidence?.note}</div>
                          </div>
                        }
                      />
                    ),
                  },
                ]}
              />
            </Card>
          )}
        </Col>
      </Row>
    </div>
  )
}
