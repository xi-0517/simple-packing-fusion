/**
 * V5.6.1 · Diagnostics 底部 Dock 面板。
 * 按任务书第六节整合：未装载货物、A1 输入诊断、Validator、业务证据、
 * 求解记录、A3 运行指纹；模式明细收纳为独立 Tab，避免常驻大卡片。
 */
import { Alert, Descriptions, Empty, Tabs, Table, Tag, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { ReactNode } from 'react'
import type { ParseAlert } from '../../../pages/simplePackingAlerts'
import type { SimpleSolveResult } from '../../../api/simplePacking'
import type { V1AuthorityMetrics } from '../v1Metrics'

const { Text } = Typography

export type UnplacedRow = {
  key: string
  cargo_id: string
  code: string
  reason: string
  category_label?: string
  suggestion?: string
}

export type DiagnosticsProps = {
  metrics: V1AuthorityMetrics
  unplacedRows: UnplacedRow[]
  parseAlerts: ParseAlert[]
  runRecord?: SimpleSolveResult['run_record']
  authorityVal?: Record<string, unknown> | null
  inspectionDrawer?: ReactNode
  issuesDrawer?: ReactNode
  modeContent?: ReactNode
  activeTab?: string
  onTabChange?: (tab: string) => void
}

const UNPLACED_COLUMNS: ColumnsType<UnplacedRow> = [
  { title: '货物', dataIndex: 'cargo_id', width: 120 },
  { title: 'A–I 分类 / 机器码', dataIndex: 'code', width: 190 },
  {
    title: '分类说明与建议',
    key: 'explanation',
    render: (_, row) => (
      <div>
        {row.category_label && <div style={{ fontSize: 12 }}>{row.category_label}</div>}
        {row.suggestion && <Text type="secondary" style={{ fontSize: 11 }}>{row.suggestion}</Text>}
      </div>
    ),
  },
  { title: '原始原因', dataIndex: 'reason' },
]

export default function DiagnosticsPanel({
  metrics, unplacedRows, parseAlerts, runRecord, authorityVal,
  inspectionDrawer, modeContent, activeTab, onTabChange,
}: DiagnosticsProps) {
  const hardCodes = Array.isArray(authorityVal?.hard_error_codes) ? authorityVal.hard_error_codes : []
  const customerCodes = Array.isArray(authorityVal?.customer_error_codes) ? authorityVal.customer_error_codes : []
  const evidenceCodes = Array.isArray(authorityVal?.evidence_codes) ? authorityVal.evidence_codes : []
  const deliveryText = metrics.deliveryEligible === null ? '—（未判定）'
    : metrics.deliveryEligible ? '可交付（DELIVERABLE）' : '不可交付（NOT DELIVERABLE）'

  return (
    <div className="v561-diagnostics" data-testid="v561-diagnostics">
      <Tabs
        size="small"
        activeKey={activeTab || 'validator'}
        onChange={onTabChange}
        tabBarStyle={{ marginBottom: 0, padding: '0 8px' }}
        items={[
          {
            key: 'unplaced',
            label: `未装载货物 (${unplacedRows.length})`,
            children: unplacedRows.length
              ? <Table size="small" rowKey="key" dataSource={unplacedRows}
                  columns={UNPLACED_COLUMNS} pagination={{ pageSize: 8, size: 'small' }} />
              : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无未装货物" />,
          },
          {
            key: 'a1',
            label: `输入诊断 (${parseAlerts.length})`,
            children: parseAlerts.length
              ? parseAlerts.map((a) => (
                  <Alert key={a.key} showIcon style={{ marginBottom: 6 }}
                    type={a.severity === 'BLOCKING' ? 'error'
                      : a.severity === 'NEEDS_REVIEW' || a.severity === 'WARNING' ? 'warning' : 'info'}
                    message={`${a.code} · ${a.message}`}
                    description={a.packageId ? `涉及：${a.packageId}` : undefined} />
                ))
              : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚无输入诊断结果" />,
          },
          {
            key: 'validator',
            label: 'Validator 与业务证据',
            children: (
              <div className="v561-diag-grid">
                <Descriptions size="small" column={2} bordered>
                  <Descriptions.Item label="Validator 状态">{metrics.validatorStatus || '未执行'}</Descriptions.Item>
                  <Descriptions.Item label="交付资格">
                    <Tag color={metrics.deliveryEligible === true ? 'green'
                      : metrics.deliveryEligible === false ? 'red' : 'default'}>{deliveryText}</Tag>
                  </Descriptions.Item>
                  <Descriptions.Item label="硬规则违规码">{hardCodes.join('、') || '—'}</Descriptions.Item>
                  <Descriptions.Item label="客户规则违规码">{customerCodes.join('、') || '—'}</Descriptions.Item>
                  <Descriptions.Item label="证据码">{evidenceCodes.join('、') || '—'}</Descriptions.Item>
                  <Descriptions.Item label="地坪诊断">{metrics.floorSaturationBasis || metrics.floorDiagnosisMessage || '无权威饱和诊断'}</Descriptions.Item>
                </Descriptions>
                <div className="v561-diag-note">
                  FEASIBLE ≠ CONDITIONAL ≠ DELIVERABLE；几何可行不代表业务证据完整，
                  实验候选始终 <code>is_authoritative_plan=false</code>。
                </div>
              </div>
            ),
          },
          {
            key: 'run-record',
            label: 'A3 运行指纹',
            children: runRecord ? (
              <Descriptions size="small" column={2} bordered data-testid="simple-run-record">
                <Descriptions.Item label="求解版本">{runRecord.algorithm_version} / 指纹 {runRecord.fingerprint_version}</Descriptions.Item>
                <Descriptions.Item label="输入指纹">{runRecord.input_fingerprint}</Descriptions.Item>
                <Descriptions.Item label="约束指纹">{runRecord.constraints_fingerprint}</Descriptions.Item>
                <Descriptions.Item label="规则来源 / 版本">{runRecord.rules_source} / {runRecord.rules_version || '—'}</Descriptions.Item>
                <Descriptions.Item label="Validator / 交付资格">{runRecord.validator_status || '未知'} / {String(runRecord.delivery_eligible)}</Descriptions.Item>
                <Descriptions.Item label="权威 Plan 标记">{String(runRecord.is_authoritative_plan)}</Descriptions.Item>
                <Descriptions.Item label="未装原因分布">
                  {Object.entries(runRecord.unplaced_reason_distribution || {}).map(([k, v]) => `${k}:${v}`).join('、') || '—'}
                </Descriptions.Item>
                <Descriptions.Item label="请求 ID">{runRecord.request_id || '—'}</Descriptions.Item>
              </Descriptions>
            ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="运行求解后展示脱敏运行记录" />,
          },
          {
            key: 'mode-detail',
            label: '模式明细',
            children: modeContent
              ? <div className="v561-mode-detail">{modeContent}</div>
              : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前模式无附加明细" />,
          },
          ...(inspectionDrawer ? [{
            key: 'inspection',
            label: '方案检查',
            children: <div className="v561-mode-detail">{inspectionDrawer}</div>,
          }] : []),
        ]}
      />
    </div>
  )
}
