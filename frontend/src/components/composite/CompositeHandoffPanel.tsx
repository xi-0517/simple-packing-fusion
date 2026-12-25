/**
 * P3.1 — 主工作台 Cargo Dock 内的「组合货物」区。
 *
 * 展示由货物组合编辑器「加入正式装箱工作台」交接下来的 UNITIZED_LOAD：
 * 可直接作为 1 件物理货物写入当前待装清单（走服务端 amendment），或移除。
 * VIRTUAL_GROUP 永远不会出现在这里——它不是固定实体。
 */
import { useEffect, useState } from 'react'
import { Button, Empty, Popconfirm, Tooltip, Typography } from 'antd'
import { DeleteOutlined, PlusCircleOutlined } from '@ant-design/icons'
import {
  readHandoff, removeHandoff, subscribeHandoff, type CompositeHandoffEntry,
} from './compositeHandoff'

const { Text } = Typography

type Props = {
  busy?: boolean
  onAdopt: (entry: CompositeHandoffEntry) => void | Promise<void>
}

function footprint(entry: CompositeHandoffEntry): string {
  const spec = entry.unitized_spec ?? {}
  const env = (entry.envelope ?? {}) as Record<string, unknown>
  const len = Number(spec.outer_length_mm ?? env.outer_length_mm ?? 0)
  const wid = Number(spec.outer_width_mm ?? env.outer_width_mm ?? 0)
  const hgt = Number(spec.outer_height_mm ?? env.outer_height_mm ?? 0)
  if (!len || !wid || !hgt) return '外廓待补全'
  return `${Math.round(len)}×${Math.round(wid)}×${Math.round(hgt)} mm`
}

export default function CompositeHandoffPanel({ busy = false, onAdopt }: Props) {
  const [list, setList] = useState<CompositeHandoffEntry[]>(() => readHandoff())

  useEffect(() => subscribeHandoff(setList), [])

  return (
    <div className="p31-handoff" data-testid="cargo-handoff-panel" data-count={list.length}>
      <div className="p31-handoff__head">
        <span className="p31-handoff__title">组合货物</span>
        <Text type="secondary" className="p31-handoff__sub">
          来自货物组合编辑器 · UNITIZED_LOAD 单一实体
        </Text>
      </div>
      {list.length === 0 ? (
        <div className="p31-handoff__empty" data-testid="cargo-handoff-empty">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={<span className="p31-handoff__empty-text">暂无已交接的物理组合单元；在「货物组合」中创建 UNITIZED_LOAD 后点击「加入正式装箱工作台」</span>}
          />
        </div>
      ) : (
        <ul className="p31-handoff__list">
          {list.map((entry) => (
            <li key={entry.id} className="p31-handoff__item" data-testid={`cargo-handoff-${entry.id}`}>
              <div className="p31-handoff__main">
                <div className="p31-handoff__name" title={entry.name}>{entry.name || entry.id}</div>
                <div className="p31-handoff__meta ds-num">
                  {footprint(entry)} · {Number(entry.total_weight_kg || 0).toFixed(1)} kg · {entry.member_count || 0} 成员
                  {typeof entry.version === 'number' ? ` · v${entry.version}` : ''}
                </div>
              </div>
              <div className="p31-handoff__actions">
                <Tooltip title="作为 1 件物理货物写入当前待装清单（服务端 amendment 登记）">
                  <Button
                    size="small" type="primary" ghost icon={<PlusCircleOutlined />}
                    data-testid={`cargo-handoff-adopt-${entry.id}`} loading={busy}
                    onClick={() => { void onAdopt(entry) }}
                  >加入待装</Button>
                </Tooltip>
                <Popconfirm
                  title="从交接清单移除？"
                  description="只移除待装入口，不影响组合编辑器中的原始组合。"
                  okText="移除" cancelText="取消"
                  onConfirm={() => { removeHandoff(entry.id) }}
                >
                  <Button size="small" type="text" danger aria-label={`移除 ${entry.name || entry.id}`}
                    icon={<DeleteOutlined />} data-testid={`cargo-handoff-remove-${entry.id}`} />
                </Popconfirm>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
