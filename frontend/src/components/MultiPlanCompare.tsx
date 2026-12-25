/**
 * Gate Z6 · 多方案比较与选择（B+ 专业满载寻优）。
 *
 * 这一块只做三件事：把用户对柜型/柜量的授权语义讲清楚、把服务端真实生成的
 * 候选摆成可比较的表、让用户显式选一套。它自己**不求解、不改 Plan**：
 * 求解与验证都在服务端，选择后由父组件走既有的正式 Plan 流程。
 *
 * 三条硬规则写进 UI，而不是只写在报告里：
 *  1. FIXED 下不提供替代组合的"应用"入口，只提示去切换语义；
 *  2. 未通过生产 Validator 的候选可以看，但标红且不可作为可交付方案；
 *  3. 排序第一 ≠ 装得最多，两个指标分开显示，避免误导。
 */
import { useMemo, useState } from 'react'
import {
  Alert, Button, Card, Col, Empty, Row, Segmented, Select, Space, Statistic,
  Switch, Table, Tag, Tooltip, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  generateMultiPlan,
  type MultiPlanCandidate,
  type MultiPlanMode,
  type MultiPlanResult,
} from '../api/simplePacking'

const { Text, Paragraph } = Typography

const MODE_HINT: Record<MultiPlanMode, string> = {
  FIXED: '柜型柜量是你指定的硬约束：只求解这一种，装不下就如实报未装，绝不自动加柜或换柜型。',
  PREFERRED: '先按你指定的组合求解；允许在下面的范围里另找组合，但只会作为建议，需你确认才应用。',
  FLEXIBLE: '在下面授权的柜型、柜量上限内搜索组合；不会使用你没勾选的柜型。',
}

interface Props {
  packages: Record<string, unknown>[]
  /** 用户当前选择的柜型序列（含重复），来自柜位配置行。 */
  fixedCodes: string[]
  /** 可选柜型池（权威柜型库），用于 PREFERRED / FLEXIBLE 的授权勾选。 */
  allowedOptions: Array<{ code: string; name: string }>
  profileId: string
  detectedCompany?: string | null
  confirmed: boolean
  rows?: Record<string, unknown>[]
  onApply: (candidate: MultiPlanCandidate) => void | Promise<void>
  /** 已应用过的候选 id，用于避免重复点击。 */
  appliedId?: string | null
}

function validatorTag(cand: MultiPlanCandidate) {
  if (cand.error) return <Tag color="red">求解异常</Tag>
  if (cand.stopped) return <Tag color="red">未完成</Tag>
  return cand.validator_passed
    ? <Tag color="green">无阻断</Tag>
    : <Tag color="red">阻断 {(cand.failures.blocking_codes ?? []).join('/') || '未标注'}</Tag>
}

export default function MultiPlanCompare({
  packages, fixedCodes, allowedOptions, profileId, detectedCompany, confirmed,
  rows, onApply, appliedId,
}: Props) {
  const [mode, setMode] = useState<MultiPlanMode>('FIXED')
  const [allowed, setAllowed] = useState<string[]>(fixedCodes)
  const [maxCount, setMaxCount] = useState<number>(Math.max(1, fixedCodes.length))
  const [allowMix, setAllowMix] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<MultiPlanResult | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)

  const codeLabel = useMemo(() => {
    const map = new Map<string, string>()
    allowedOptions.forEach((o) => map.set(o.code, o.name))
    return (code: string) => map.get(code) ?? code
  }, [allowedOptions])

  const canRun = packages.length > 0 && fixedCodes.length > 0
    && (mode === 'FIXED' || allowed.length > 0)

  const run = async () => {
    setBusy(true); setError(null)
    try {
      const data = await generateMultiPlan({
        packages,
        profile_id: profileId,
        fixed_codes: fixedCodes,
        mode,
        allowed_codes: mode === 'FIXED' ? [] : allowed,
        max_count: mode === 'FIXED' ? fixedCodes.length : maxCount,
        min_count: mode === 'FIXED' ? fixedCodes.length : Math.min(fixedCodes.length, maxCount),
        allow_mix: mode === 'FIXED' ? false : allowMix,
        allow_add_count: mode !== 'FIXED',
        max_candidates: 8,
        detected_company: detectedCompany ?? null,
        profile_confirmed: confirmed,
        rows: rows ?? [],
      })
      setResult(data)
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: { message?: string } } } })
      setError(detail?.response?.data?.detail?.message || (err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const apply = async (cand: MultiPlanCandidate) => {
    if (!cand.payload) {
      setError('该候选没有可用的方案快照，无法进入工作台。')
      return
    }
    setBusyId(cand.candidate_id)
    try {
      await onApply(cand)
    } finally {
      setBusyId(null)
    }
  }

  const columns: ColumnsType<MultiPlanCandidate> = [
    {
      title: '方案', width: 92,
      render: (_, c) => (
        <Space direction="vertical" size={0}>
          <Text strong>{c.candidate_id ?? '—'}</Text>
          <Text type="secondary" style={{ fontSize: 11 }}>
            {c.composition.is_original ? '原始配置' : `偏离 ${c.composition.deviation_cost.toFixed(0)}`}
          </Text>
        </Space>
      ),
    },
    {
      title: '柜型组合', width: 150,
      render: (_, c) => (
        <Tooltip title={c.composition.codes.map(codeLabel).join(' + ')}>
          <Text>{c.composition.label}</Text>
        </Tooltip>
      ),
    },
    { title: '柜量', width: 60, dataIndex: 'container_count' },
    {
      title: '装载 / 总数', width: 110,
      render: (_, c) => (
        <Text type={c.unplaced ? 'warning' : 'success'}>
          {c.placed} / {c.total}（未装 {c.unplaced}）
        </Text>
      ),
    },
    {
      title: '体积利用率', width: 100,
      render: (_, c) => (c.volume_utilisation_pct == null ? <Text type="secondary">—</Text>
        : `${c.volume_utilisation_pct}%`),
    },
    { title: 'Validator', width: 130, render: (_, c) => validatorTag(c) },
    {
      title: '主要失败原因', width: 200,
      render: (_, c) => {
        const cats = c.failures?.categories ?? []
        if (!cats.length) return <Text type="secondary">—</Text>
        return (
          <Space size={4} wrap>
            {cats.slice(0, 3).map((x) => (
              <Tooltip key={x.category} title={`${x.label}（${x.codes.slice(0, 4).join('、')}）`}>
                <Tag>{x.label}</Tag>
              </Tooltip>
            ))}
          </Space>
        )
      },
    },
    {
      title: '说明', width: 240,
      render: (_, c) => (
        <Text type="secondary" style={{ fontSize: 12 }}>
          {c.score?.rationale ?? c.error ?? c.stop_reason ?? '—'}
        </Text>
      ),
    },
    {
      title: '操作', width: 130, fixed: 'right',
      render: (_, c) => {
        const blocked = mode === 'FIXED' && !c.composition.is_original
        return (
          <Space direction="vertical" size={2}>
            <Button
              size="small" type={c.candidate_id === result?.summary.best_candidate_id ? 'primary' : 'default'}
              disabled={blocked || !c.payload || busyId !== null}
              loading={busyId === c.candidate_id}
              onClick={() => { void apply(c) }}
            >
              用作当前方案
            </Button>
            {blocked && <Text type="secondary" style={{ fontSize: 11 }}>FIXED 下不可应用</Text>}
            {appliedId && appliedId === c.candidate_id
              && <Tag color="blue">已载入</Tag>}
          </Space>
        )
      },
    },
  ]

  const totalMass = useMemo(() => {
    const list = result?.candidates ?? []
    return list.length ? Math.max(...list.map((c) => c.total_mass_kg ?? 0)) : 0
  }, [result])

  return (
    <Card
      size="small" data-testid="multi-plan-card" style={{ marginBottom: 12 }}
      title={<Text strong>多方案对比 · 柜型柜量替代推荐</Text>}
      extra={<Tag color={mode === 'FIXED' ? 'default' : 'orange'}>{mode}</Tag>}
    >
      <Row gutter={[12, 8]} align="middle">
        <Col xs={24} md={7}>
          <div style={{ fontSize: 12, color: '#64748B' }}>柜型柜量授权语义</div>
          <Segmented
            data-testid="multi-plan-mode" size="small" block value={mode}
            onChange={(v) => setMode(v as MultiPlanMode)}
            options={[
              { label: '固定 FIXED', value: 'FIXED' },
              { label: '优先 PREFERRED', value: 'PREFERRED' },
              { label: '灵活 FLEXIBLE', value: 'FLEXIBLE' },
            ]}
          />
        </Col>
        <Col xs={24} md={9}>
          <div style={{ fontSize: 12, color: '#64748B' }}>允许柜型（仅非 FIXED 生效）</div>
          <Select
            data-testid="multi-plan-allowed" mode="multiple" size="small" style={{ width: '100%' }}
            disabled={mode === 'FIXED'} value={allowed} onChange={setAllowed}
            options={allowedOptions.map((o) => ({ value: o.code, label: `${o.code} · ${o.name}` }))}
          />
        </Col>
        <Col xs={12} md={3}>
          <div style={{ fontSize: 12, color: '#64748B' }}>柜量上限</div>
          <Select
            data-testid="multi-plan-max" size="small" style={{ width: '100%' }}
            disabled={mode === 'FIXED'} value={maxCount}
            onChange={setMaxCount}
            options={Array.from({ length: 12 }, (_, i) => ({
              value: i + 1, label: `${i + 1} 柜`,
            }))}
          />
        </Col>
        <Col xs={12} md={3}>
          <div style={{ fontSize: 12, color: '#64748B' }}>允许混装</div>
          <Switch data-testid="multi-plan-mix" size="small" disabled={mode === 'FIXED'}
            checked={allowMix} onChange={setAllowMix} />
        </Col>
        <Col xs={24} md={2}>
          <Button data-testid="multi-plan-run" type="primary" size="small" block
            loading={busy} disabled={!canRun} onClick={() => { void run() }}>
            生成候选
          </Button>
        </Col>
      </Row>

      <Paragraph type="secondary" style={{ fontSize: 12, marginTop: 8, marginBottom: 0 }}>
        {MODE_HINT[mode]}　当前指定：{fixedCodes.join(' + ') || '未选择柜型'}
        {fixedCodes.length ? `（共 ${fixedCodes.length} 柜）` : ''}
      </Paragraph>

      {error && <Alert style={{ marginTop: 8 }} type="error" showIcon message={error} />}

      {result && (
        <>
          <Alert
            data-testid="multi-plan-recommendation"
            style={{ marginTop: 10 }}
            type={result.summary.recommendation.code === 'ALTERNATIVE_BETTER'
              || result.summary.recommendation.code === 'FIXED_OK' ? 'success' : 'warning'}
            showIcon
            message={`${result.summary.recommendation.code}：${result.summary.recommendation.message}`}
            description={(
              <Space size={12} wrap>
                <Text>严格配置：{result.summary.strict_placed ?? '—'} / {result.summary.strict_total ?? '—'}</Text>
                <Text>候选 {result.summary.candidate_count} 条</Text>
                <Text>通过 Validator {result.summary.validated_candidate_count} 条</Text>
                <Text>完整装入且无阻断 {result.summary.complete_validated_candidate_count} 条</Text>
                <Text>去重移除 {result.search.duplicates_removed.length} 条</Text>
                {result.search.budget_exhausted && <Tag color="orange">搜索预算耗尽，部分组合未评估</Tag>}
              </Space>
            )}
          />

          {result.summary.binding_bottleneck && (
            <Alert
              data-testid="multi-plan-bottleneck"
              style={{ marginTop: 8 }} type="warning" showIcon
              message="瓶颈与柜量无关"
              description={result.summary.binding_bottleneck.message}
            />
          )}

          {result.summary.strict_complete
            && result.summary.recommendation.code === 'FIXED_OK' && (
            <Alert style={{ marginTop: 8 }} type="success" showIcon
              message="指定配置已完整装入，无需替代组合。" />
          )}

          <Row gutter={12} style={{ marginTop: 10 }}>
            <Col xs={12} md={5}><Statistic title="候选方案" value={result.candidates.length} /></Col>
            <Col xs={12} md={5}><Statistic title="完整装入且无阻断"
              value={result.summary.complete_validated_candidate_count} /></Col>
            <Col xs={12} md={5}><Statistic title="通过 Validator"
              value={result.summary.validated_candidate_count} /></Col>
            <Col xs={12} md={5}><Statistic title="最重方案总 G.W.(kg)"
              precision={0} value={totalMass} /></Col>
            <Col xs={12} md={4}><Statistic title="总耗时(s)"
              value={result.search.elapsed_seconds} precision={1} /></Col>
          </Row>

          <Table
            data-testid="multi-plan-table"
            style={{ marginTop: 10 }} size="small" rowKey={(c) => String(c.candidate_id ?? Math.random())}
            columns={columns} dataSource={result.candidates}
            pagination={false} scroll={{ x: 1180 }}
          />

          {!result.candidates.length && (
            <Empty style={{ marginTop: 16 }}
              description="授权范围内没有产生任何可评估的候选方案；这不是「装得下」的结论。" />
          )}

          {result.search.skipped_by_budget.length > 0 && (
            <Alert style={{ marginTop: 8 }} type="warning" showIcon
              message="以下组合因搜索预算耗尽未评估（不代表不可行）"
              description={result.search.skipped_by_budget
                .map((x) => x.label).join('、')} />
          )}

          <Paragraph type="secondary" style={{ fontSize: 12, marginTop: 8, marginBottom: 0 }}>
            每个候选都由服务端独立跑一次生产求解 + 生产 Validator；候选不会写正式 Plan，
            只有你点「用作当前方案」并走完确认流程才会成为正式方案。
            「排序第一」按硬约束优先，不等于「装得最多」。
          </Paragraph>
        </>
      )}
    </Card>
  )
}
