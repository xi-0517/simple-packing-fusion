/**
 * 货物几何一致性调试面板（P0 几何专项 §七）。
 *
 * 这个面板存在的唯一目的，是让「为什么 800 高的箱子摆在 805 看着压住了」
 * 这类问题不再靠截图目测：它把**业务数字**和**三维模型真实占的地方**并排
 * 摊开，逐项算差值，并给一条明确的结论（一致 / 不一致 + 差多少毫米）。
 *
 * 数据来源只有一个：`SceneEngine.debugGeometry()`（读 Mesh 的真实变换与
 * `coords.ts` 的包围盒函数）。面板自己不做任何几何换算 —— 一旦这里也开
 * 始算，就等于又开了第二套坐标系，正是本轮要消灭的东西。
 *
 * 只读：不改位姿、不进 Plan、不影响碰撞判定。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, Button, Descriptions, Space, Table, Tag, Tooltip, Typography } from 'antd'
import type { SceneEngine } from './SceneEngine'
import type { Placement3D } from './SceneEngine'
import { auditGeometry, nearestNeighbor, worldBounds } from './coords'
import type { GeometryAudit } from './coords'

const { Text } = Typography

export type GeometryDebugPanelProps = {
  engine: SceneEngine | null
  cargoId: string
  /** 后端 Plan 的落位（权威）。缺省时只看场景里的 Mesh。 */
  placement?: Placement3D | null
  /** 同柜其他货物，用来算间隙/重叠。 */
  others?: Placement3D[]
  /** 轮询间隔 ms（拖动中要跟着动）。0 = 只在点击刷新时读一次。 */
  pollMs?: number
}

const mm = (x: number | undefined | null) =>
  x === undefined || x === null ? '—' : String(Math.round(x * 1000) / 1000)

const NUM = (x: number) => (Number.isFinite(x) ? String(Math.round(x * 1000) / 1000) : '—')

export default function GeometryDebugPanel({
  engine, cargoId, placement, others = [], pollMs = 500,
}: GeometryDebugPanelProps) {
  const [tick, setTick] = useState(0)
  const [frozen, setFrozen] = useState(false)

  const refresh = useCallback(() => setTick((t) => t + 1), [])

  // 面板打开期间小步轮询：拖拽时 mesh 在动，而调试数字必须是当下的。
  // 500ms 是刻意的：再快会白白占掉拖动帧预算，再慢会让人怀疑没刷新。
  useEffect(() => {
    if (frozen || !pollMs) return
    const id = window.setInterval(() => setTick((t) => t + 1), pollMs)
    return () => window.clearInterval(id)
  }, [frozen, pollMs])

  const debug = useMemo(() => {
    // tick 是刻意让这个 memo 每轮失效的依赖：engine 是可变对象，React 看不到
    // 它内部 mesh.position 已经变了，只能靠轮询推动重算。
    void tick
    return engine?.debugGeometry(cargoId) ?? null
  }, [engine, cargoId, tick])

  const audit: GeometryAudit | null = useMemo(() => {
    if (!debug) return null
    return auditGeometry({
      placement: debug.business,
      meshLocal: debug.meshLocal,
      meshWorldPos: debug.meshWorldPos,
      bboxWorld: debug.bboxWorld,
      meshScale: debug.meshScale,
    })
  }, [debug])

  const near = useMemo(() => {
    if (!placement) return null
    return nearestNeighbor(placement, others.filter((o) => o.cargo_id !== cargoId))
  }, [placement, others, cargoId])

  const planBounds = useMemo(
    () => (placement ? worldBounds(placement) : null), [placement])

  if (!engine) {
    return <Alert data-testid="geo-debug-panel" style={{ marginTop: 8 }} type="info" showIcon
      message="三维场景尚未就绪" description="场景引擎还没建立，几何调试信息暂时取不到。" />
  }

  if (!debug) {
    return (
      <Alert data-testid="geo-debug-panel" style={{ marginTop: 8 }} type="warning" showIcon
        message="该货物没有三维模型"
        description={`${cargoId} 未在当前场景中渲染（可能被图层过滤或不在本柜），无法读取 Mesh 占位。`} />
    )
  }

  const b = debug.business
  const occ = { fpX: b.length_mm, fpY: b.width_mm }

  return (
    <div data-testid="geo-debug-panel" style={{ marginTop: 8, fontSize: 11 }}>
      <Space size={4} style={{ marginBottom: 6 }} wrap>
        <Tag color={audit?.ok ? 'green' : 'red'} data-testid="geo-audit-verdict">
          {audit?.ok ? '视觉 = 业务（一致）' : '视觉 ≠ 业务（不一致）'}
        </Tag>
        <Tag color="geekblue">{`单位 1 世界单位 = ${NUM(debug.mmPerWorldUnit)} mm`}</Tag>
        <Button size="small" data-testid="geo-debug-refresh" onClick={refresh}>刷新</Button>
        <Button size="small" type={frozen ? 'primary' : 'default'}
          data-testid="geo-debug-freeze" onClick={() => setFrozen((f) => !f)}>
          {frozen ? '已冻结' : '冻结'}
        </Button>
      </Space>

      {audit && !audit.ok && (
        <Alert style={{ marginBottom: 6 }} type="error" showIcon
          message="几何不一致，必须先修转换层"
          description={<div style={{ fontSize: 11 }}>{audit.issues.join('；')}</div>} />
      )}

      <Descriptions size="small" column={1} bordered
        styles={{ label: { width: 116, fontSize: 11, padding: '2px 6px' },
                  content: { fontSize: 11, padding: '2px 6px' } }}>
        <Descriptions.Item label="货物 ID">
          <Text copyable style={{ fontSize: 11 }} data-testid="geo-cargo-id">{debug.cargoId}</Text>
        </Descriptions.Item>
        <Descriptions.Item label="申报尺寸 L×W×H">
          {mm(debug.declared.length_mm)} × {mm(debug.declared.width_mm)} × {mm(b.height_mm)} mm
        </Descriptions.Item>
        <Descriptions.Item label="占位尺寸（当前朝向）">
          {mm(occ.fpX)} × {mm(occ.fpY)} × {mm(b.height_mm)} mm
        </Descriptions.Item>
        <Descriptions.Item label="旋转状态">
          <Tag color={b.rotated ? 'blue' : 'default'}>{b.rotated ? '已旋转 90°' : '未旋转'}</Tag>
          <Text type="secondary">（占位尺寸已是旋转后口径，不再交换）</Text>
        </Descriptions.Item>
        <Descriptions.Item label="业务 X/Y/Z（底部基准角）">
          <span data-testid="geo-business-xyz">{mm(b.x)} / {mm(b.y)} / {mm(b.z)}</span> mm
        </Descriptions.Item>
        <Descriptions.Item label="业务包围盒">
          <span data-testid="geo-business-bounds">
            [{mm(debug.businessBounds.x0)}, {mm(debug.businessBounds.y0)}, {mm(debug.businessBounds.z0)}]
            → [{mm(debug.businessBounds.x1)}, {mm(debug.businessBounds.y1)}, {mm(debug.businessBounds.z1)}]
          </span>
        </Descriptions.Item>
        <Descriptions.Item label="Mesh 本地尺寸">
          <span data-testid="geo-mesh-local">
            W {mm(debug.meshLocal.w)} × H {mm(debug.meshLocal.h)} × D {mm(debug.meshLocal.d)}
          </span>
          <Text type="secondary">（three：W=X 长，H=Y 高，D=Z 宽）</Text>
        </Descriptions.Item>
        <Descriptions.Item label="Mesh 世界坐标">
          <span data-testid="geo-mesh-pos">
            {mm(debug.meshWorldPos.x)} / {mm(debug.meshWorldPos.y)} / {mm(debug.meshWorldPos.z)}
          </span>
          <Text type="secondary">（中心点）</Text>
        </Descriptions.Item>
        <Descriptions.Item label="Mesh 世界包围盒">
          <span data-testid="geo-mesh-bbox">
            [{mm(debug.bboxWorld.min.x)}, {mm(debug.bboxWorld.min.y)}, {mm(debug.bboxWorld.min.z)}]
            → [{mm(debug.bboxWorld.max.x)}, {mm(debug.bboxWorld.max.y)}, {mm(debug.bboxWorld.max.z)}]
          </span>
        </Descriptions.Item>
        <Descriptions.Item label="碰撞包围盒">
          <span data-testid="geo-collision-bbox">
            {planBounds ? `[${mm(planBounds.x0)}, ${mm(planBounds.y0)}, ${mm(planBounds.z0)}] → `
              + `[${mm(planBounds.x1)}, ${mm(planBounds.y1)}, ${mm(planBounds.z1)}]` : '（缺后端落位）'}
          </span>
          <div><Text type="secondary">与业务包围盒同源，几何预检和世界包围盒都用它</Text></div>
        </Descriptions.Item>
        <Descriptions.Item label="模型缩放">
          <span data-testid="geo-mesh-scale">
            {NUM(debug.meshScale.x)} / {NUM(debug.meshScale.y)} / {NUM(debug.meshScale.z)}
          </span>
          {debug.meshScale.x !== 1 || debug.meshScale.y !== 1 || debug.meshScale.z !== 1
            ? <Tag color="red" style={{ marginLeft: 6 }}>缩放非 1，视觉将脱离业务尺寸</Tag>
            : <Text type="secondary">（装饰缩放必须为 1）</Text>}
        </Descriptions.Item>
        <Descriptions.Item label="最近邻居">
          {near === null ? '—' : near.relation === 'none' ? '无其他货物'
            : (
              <span data-testid="geo-nearest">
                {near.cargoId} ·
                {near.relation === 'overlap'
                  ? <Tag color="red">重叠 {Math.round(Math.min(near.overlap.dx, near.overlap.dy, near.overlap.dz))}mm</Tag>
                  : near.relation === 'touch'
                    ? <Tag color="gold">刚好接触</Tag>
                    : <Tag color="green">间隙 {Math.round(near.gapMm)}mm</Tag>}
              </span>
            )}
        </Descriptions.Item>
      </Descriptions>

      <div style={{ marginTop: 6 }}>
        <Text strong style={{ fontSize: 11 }}>逐项对照（业务 vs 视觉）</Text>
        <Table
          data-testid="geo-audit-table"
          size="small" pagination={false} rowKey="key"
          style={{ marginTop: 4 }}
          columns={[
            { title: '量', dataIndex: 'label', width: 96 },
            { title: '业务', dataIndex: 'business', width: 76, align: 'right' as const },
            { title: '视觉', dataIndex: 'mesh', width: 76, align: 'right' as const },
            {
              title: '差', dataIndex: 'delta', width: 64, align: 'right' as const,
              render: (v: string, r: { ok: boolean }) =>
                <span style={{ color: r.ok ? '#15803D' : '#B91C1C' }}>{v}</span>,
            },
            {
              title: '', dataIndex: 'ok', width: 38,
              render: (ok: boolean) => <Tag color={ok ? 'green' : 'red'}>{ok ? '✓' : '✗'}</Tag>,
            },
          ]}
          dataSource={audit?.rows ?? []}
        />
      </div>

      <Tooltip title="线框颜色：青绿 = 业务/碰撞包围盒，洋红 = Mesh 世界包围盒；两者完全重合时只能看到洋红线。橙球 = 业务原点（底部基准角），蓝球 = 业务中心，红块 = 与邻居重叠体积。">
        <Text type="secondary" style={{ fontSize: 10 }}>
          场景叠层已开启：青绿框 = 业务/碰撞边界，洋红框 = 视觉模型边界。
        </Text>
      </Tooltip>
    </div>
  )
}
