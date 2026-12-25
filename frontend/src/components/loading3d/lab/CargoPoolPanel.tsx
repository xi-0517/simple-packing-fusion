/**
 * 三维物理操控实验室 · 待装货物明细池
 *
 * 只负责"看和选"：分组、搜索、筛选、逐包装明细、状态。真正的抓取与物理操作
 * 仍然由 `PhysicsLabPanel` 的既有链路负责——这个组件不改任何实验状态。
 *
 * 三条硬约束：
 *   · 拖动对象是具体包装（`package_id`），分组标题不可拖；
 *   · 缺三维尺寸的包装显示"尺寸待确认"并禁止操作，不生成假模型；
 *   · 状态文字来自实验会话，不是组件自己数出来的。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Empty, Input, Segmented, Space, Tag, Tooltip, Typography } from 'antd'
import {
  buildPool, filterPool, isBusyState, poolTotals, statusLabel,
  type PoolFilter, type PoolGroup, type PoolRow,
} from './labCargoView'
import type { LabSession } from './labSession'

const { Text } = Typography

type Props = {
  packages: Array<Record<string, unknown>>
  session: LabSession
  /** 当前被抓起/高亮的包装：池子里滚动到可见位置。 */
  focusId: string | null
  /** 仅被选中（单击过、还没拖）的包装。 */
  selectedId: string | null
  /**
   * 按下某一行。**不在这里区分单击与拖拽**：阈值判定、预检、创建模型全部
   * 由控制层做，否则又会退化成"一点就自动落位"。
   */
  onRowPointerDown: (packageId: string, e: React.PointerEvent<HTMLDivElement>) => void
}

function stateColor(row: PoolRow): string {
  if (row.state === 'LAB_PLACED') return 'green'
  if (isBusyState(row.state)) return 'blue'
  if (!row.has_geometry) return 'red'
  return 'default'
}

function Row({ row, active, selected, onRowPointerDown }: {
  row: PoolRow
  active: boolean
  selected: boolean
  onRowPointerDown: (id: string, e: React.PointerEvent<HTMLDivElement>) => void
}) {
  // 只有"缺尺寸"是真的不可操作；操作中的那一行仍然允许点，点了要给出
  // "已经有一件在手上"的原因，而不是像坏了一样毫无反应。
  const disabled = !row.has_geometry
  const busy = isBusyState(row.state)
  const placed = row.state === 'LAB_PLACED'
  return (
    <div
      data-testid={`lab-pool-row-${row.id}`}
      data-state={row.state}
      data-has-geometry={row.has_geometry ? '1' : '0'}
      // 行里是可选中的文字。鼠标按住一拖，Chrome 可能走"文字选择"或"原生
      // HTML5 拖拽"分支——后者会补发一个 pointercancel，把整段拖拽当场掐断
      // （实测第二次拖同一行必踩）。三个开关一起关掉这条原生路径：
      //   draggable={false}        不给原生 DnD 入口
      //   onDragStart preventDefault  有的浏览器仍会起 dragstart
      //   userSelect: 'none'       连文字选择一起禁掉，顺带避免拖出蓝色选区
      draggable={false}
      onDragStart={(e) => e.preventDefault()}
      onPointerDown={(e) => {
        if (disabled) return
        onRowPointerDown(row.id, e)
      }}
      style={{
        userSelect: 'none',
        display: 'grid',
        gridTemplateColumns: '1fr 74px 54px',
        gap: 4,
        alignItems: 'center',
        padding: '4px 6px',
        border: `1px solid ${active ? '#1677ff' : selected ? '#91caff' : '#eef2f7'}`,
        background: active ? '#e6f4ff' : selected ? '#e6f4ff' : placed ? '#f6ffed' : '#fff',
        outline: selected && !active ? '2px solid #bae0ff' : 'none',
        borderRadius: 6,
        marginBottom: 4,
        cursor: disabled ? 'not-allowed' : busy ? 'progress' : placed ? 'pointer' : 'grab',
        opacity: disabled ? 0.65 : busy ? 0.8 : 1,
      }}
      title={row.has_geometry ? undefined : '缺少三维尺寸，不能生成物理模型'}
    >
      <div style={{ minWidth: 0 }}>
        <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
          <Text strong style={{ fontSize: 11 }} ellipsis>{row.id}</Text>
          <Tag color={stateColor(row)} style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: '16px' }}>
            {row.has_geometry ? statusLabel(row.state) : '尺寸待确认'}
          </Tag>
        </div>
        <div style={{ fontSize: 10, color: '#64748b' }}>{row.spec} mm</div>
      </div>
      <div style={{ fontSize: 10, color: row.weight_known ? '#334155' : '#b45309' }}>
        {row.weight_kg != null ? `${row.weight_kg} kg` : '待确认'}
        <div style={{ fontSize: 9, color: '#94a3b8' }}>{row.weight_label}</div>
      </div>
      <div style={{ fontSize: 9, color: '#94a3b8' }}>
        {row.packaging_type ?? '包装待确认'}
      </div>
    </div>
  )
}

function Group({ group, focusId, selectedId, onRowPointerDown, defaultOpen }: {
  group: PoolGroup
  focusId: string | null
  selectedId: string | null
  onRowPointerDown: (id: string, e: React.PointerEvent<HTMLDivElement>) => void
  defaultOpen: boolean
}) {
  const [open, setOpen] = useState(defaultOpen)
  const containsFocus = Boolean(focusId && group.rows.some((r) => r.id === focusId))
  useEffect(() => {
    if (containsFocus) setOpen(true)
  }, [containsFocus])

  return (
    <div data-testid={`lab-pool-group-${group.name}`} style={{ marginBottom: 6 }}>
      <div
        data-testid={`lab-pool-group-head-${group.name}`}
        onClick={() => setOpen((v) => !v)}
        style={{
          display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer',
          padding: '4px 6px', background: '#f8fafc', borderRadius: 6,
          border: '1px solid #e5e7eb',
        }}
      >
        <span style={{ fontSize: 10, color: '#64748b', width: 10 }}>{open ? '▾' : '▸'}</span>
        <Text strong style={{ fontSize: 12, flex: 1 }} ellipsis>{group.name}</Text>
        <Tag style={{ marginInlineEnd: 0, fontSize: 10 }}>{group.spec}</Tag>
        <Text style={{ fontSize: 10, color: '#64748b' }}>
          共 {group.total} · 已放 {group.placed} · 待装 {group.available}
        </Text>
      </div>
      {open && (
        <div style={{ marginTop: 4 }}>
          {group.rows.map((row) => (
            <Row key={row.id} row={row} active={row.id === focusId}
              selected={row.id === selectedId} onRowPointerDown={onRowPointerDown} />
          ))}
        </div>
      )}
    </div>
  )
}

export default function CargoPoolPanel({
  packages, session, focusId, selectedId, onRowPointerDown,
}: Props) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<PoolFilter>('all')
  const scroller = useRef<HTMLDivElement | null>(null)

  const groups = useMemo(() => buildPool(packages, session.states), [packages, session.states])
  const shown = useMemo(() => filterPool(groups, query, filter), [groups, query, filter])
  const totals = useMemo(() => poolTotals(groups), [groups])

  // 从三维场景重新选中已放置货物时，池子要跟着滚到那一行——否则用户在长
  // 列表里根本找不到"我现在抓的是哪一件"。
  useEffect(() => {
    if (!focusId || !scroller.current) return
    const el = scroller.current.querySelector(`[data-testid="lab-pool-row-${focusId}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [focusId, shown])

  return (
    <div data-testid="lab-pool">
      <Space size={4} style={{ marginBottom: 6 }} wrap>
        <Tag data-testid="lab-pool-left" color="blue" style={{ marginInlineEnd: 0 }}>
          {totals.available}
        </Tag>
        <Text style={{ fontSize: 11 }}>待装</Text>
        <Text style={{ fontSize: 11, color: '#64748b' }}>
          / 已放 {totals.placed} / 共 {totals.total}
        </Text>
      </Space>
      <Input
        size="small"
        allowClear
        placeholder="搜索货名 / 规格 / package_id"
        data-testid="lab-pool-search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        style={{ marginBottom: 6 }}
      />
      <Segmented
        size="small"
        block
        data-testid="lab-pool-filter"
        value={filter}
        onChange={(v) => setFilter(v as PoolFilter)}
        options={[
          { label: '全部', value: 'all' },
          { label: '待装', value: 'available' },
          { label: '操作中', value: 'busy' },
          { label: '已放置', value: 'placed' },
        ]}
        style={{ marginBottom: 6 }}
      />
      <div ref={scroller} style={{ maxHeight: 430, overflow: 'auto', paddingRight: 2 }}>
        {shown.length === 0 && (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={groups.length ? '没有匹配的货物' : '没有待装货物'} />
        )}
        {shown.map((group, index) => (
          <Group key={group.key} group={group} focusId={focusId || selectedId}
            selectedId={selectedId} onRowPointerDown={onRowPointerDown}
            defaultOpen={index === 0 || Boolean((focusId || selectedId) && group.rows.some((r) => r.id === (focusId || selectedId)))} />
        ))}
      </div>
      <Tooltip title="分组只用于浏览；拖动的永远是具体包装（package_id）">
        <div style={{ fontSize: 10, color: '#94a3b8', marginTop: 4 }}>
          共 {groups.length} 个货名 · {totals.total} 个包装实例
        </div>
      </Tooltip>
    </div>
  )
}
