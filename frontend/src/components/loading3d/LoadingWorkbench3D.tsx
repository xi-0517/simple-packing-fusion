/**
 * 3D Loading Inspection & Editing Workbench (P4).
 *
 * Observes authoritative placements from the current result. Strictly separates
 * OBSERVE mode (camera only, never moves cargo) from EDIT mode (explicit manual
 * adjustments that produce a draft + trigger re-validation). It NEVER writes a
 * formal Plan and NEVER changes the solver; edits are local draft state with a
 * validation callback supplied by the parent.
 */
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  Alert, Button, Card, Checkbox, Col, Descriptions, Divider, Empty, InputNumber,
  Radio, Row, Segmented, Select, Space, Tag, Tooltip, Typography, message,
} from 'antd'
import client from '../../api/client'
import { SceneEngine } from './SceneEngine'
import type { ContainerBodyMode, DragAxis, DragPlane, HoverInfo, Placement3D } from './SceneEngine'
import GeometryDebugPanel from './GeometryDebugPanel'
import { checkPose, dropZ } from './poseCheck'
import type { PoseVerdict } from './poseCheck'
import { Collapse } from 'antd'
// P0 三维操纵：复用物理实验室已验证的几何内核（分轴 Swept AABB 约束移动 +
// 固定步长重力落体 + 支撑面对齐）。不重写引擎，只用它的纯函数。
import { moveWithConstraints, simulateFall, seatOnSupportBelow, type LabBox } from './lab/labMath'
import { firstContactZ } from './lab/labMath'
// UI V3.1 · 柜外暂存区/待装货物入柜落点：复用实验室已验证的「就近找不重叠空位」纯函数。
// 只决定 pending 的初始位姿（交互层），不改 pending 生命周期、不改服务端权威校验。
import { resolveEntryPose } from './lab/labEntry'
// UI V3.2 P0-04：尊重用户目标位置的落点策略（目标顶面优先，薄封装复用 resolveEntryPose）。
import { resolveEntryIntent } from './lab/entryIntent'
import { motionProbe } from '../../design/motion'
// 复用三维实验室同款操控模式：九模式单一权威源 + 与相机无关的 Z 高度面板。
// 不重写引擎，只用 SceneEngine 已内置的 Gizmo API 与 lab 里的纯 props 组件。
import type { ManipulationMode } from './lab/manipulationModes'
import ZAxisController from './lab/ZAxisController'
import type { ZStatusView } from './lab/ZAxisController'
import { geometricZRange, DEFAULT_Z_STEP_MM, type ZStepMm } from './lab/zAxis'

const { Text, Paragraph } = Typography

/** V3.5 未装货物池中的一件（真实尺寸小卡片）。 */
export type UnplacedCargo = {
  cargo_id: string
  cargo_name?: string
  length_mm: number
  width_mm: number
  height_mm: number
  gross_weight_kg?: number
  volume_m3?: number
  can_rotate_90?: boolean
  reason?: string
}

/** V3.5 拖放补装的预览候选。 */
export type DragCandidate = {
  status: 'LEGAL' | 'EXCEPTION' | 'REJECTED'
  cargo_id: string
  detail?: string
  candidates?: Array<{ x: number; y: number; z: number; length_mm: number; width_mm: number;
    height_mm: number; rotated: boolean; tier: number; distance_to_preferred_mm: number }>
  validator?: { hard_error_codes: string[]; customer_error_codes: string[]; note: string }
}

type Props = {
  placements: Placement3D[]
  interior: { code?: string; length_mm: number; width_mm: number; height_mm: number; door_height_mm?: number }
  emptyBoxes?: Array<{ x: number; y: number; z: number; length_mm: number; width_mm: number; height_mm: number; envelope_id?: string }>
  hasSpaceAnalysis?: boolean
  /** Called after a manual edit; parent runs the independent validator. */
  onRevalidate?: (placements: Placement3D[]) => Promise<{ status: string; message?: string }>
  /** V3.5 Gate 4：当前柜未装货物池（可选；不传则隐藏）。 */
  unplacedPool?: UnplacedCargo[]
  /** V3.5 Gate 4：拖放某件货物到柜内指定点；返回真实搜索候选供预览。 */
  onDropSearch?: (cargoId: string, preferred: [number, number, number]) => Promise<DragCandidate>
  /** V3.5 Gate 4：人工确认某候选，生成新 Plan 版本（父组件负责验证+持久化）。 */
  onConfirmPlacement?: (cargoId: string, candidate: NonNullable<DragCandidate['candidates']>[number]) => Promise<{ ok: boolean; message?: string }>
  /**
   * Gate 1R-A：本次渲染的是哪个柜位，以及还有哪些柜位可选。
   *
   * 跨柜移动不是在一张场景里同时画两只柜子（那等于重写引擎，R5 明令禁止），
   * 而是「选中货物 → 指定目标柜 → 服务端原子移动 → 重新取该柜快照」。
   * 因此这里只需要柜位清单，不需要第二套场景。
   */
  currentSlot?: number
  slotOptions?: Array<{ slot: number; label: string }>
  /** 提交一次移动（同柜改坐标 / 跨柜换柜同一路径）。服务端才是权威。 */
  onMoveCargo?: (args: {
    cargoId: string
    toSlot: number
    x: number
    y: number
    z: number
    rotated: boolean
  }) => Promise<{ ok: boolean; message?: string }>

  // -- V3.7 人工自主装柜 ---------------------------------------------------
  /**
   * 人工装柜模式。开启后：
   *  · 选中货物即在柜内画出 X/Y/Z 三轴手柄（红/绿/蓝）；
   *  · 拖手柄 = 真沿世界轴移动（射线-轴线最近点，不是按屏幕位移猜方向）；
   *  · 拖箱体 = 在选定平面内自由移动（XY 地面 / XZ / YZ）；
   *  · 拖拽结束只回调草稿位姿，是否落盘由父组件决定（服务端仍是权威）。
   */
  manualMode?: boolean
  /**
   * 人工摆放辅助（三轴手柄 + 拖拽平面），但**不走本地草稿**：
   * 每次松手仍交给 `onMoveCargo` / `onDropManual` 由服务端复核。
   * 供 B/B+ 未装货池「拖进来自己摆」使用；与 M 模式的 `manualMode`
   * （先攒草稿、点确认再提交）语义分开，避免两种提交口径互相冒充。
   */
  placementAssist?: boolean
  /** 拖拽/输入产生的草稿位姿。父组件负责「确认 → 提交服务端」。 */
  onDraftPoseChange?: (cargoId: string, pose: { x: number; y: number; z: number }) => void
  /** 选中哪一件（供父组件渲染 XYZ 输入/旋转/确认面板）；null = 取消选中。 */
  onSelectCargo?: (placement: Placement3D | null) => void
  /** 受控选中货物 ID：父组件（工作站共享草稿）才是选中身份的真相源。 */
  selectedCargoId?: string | null
  /**
   * 人工模式下从未装池把货拖进柜子：直接落在鼠标所指位置。
   * 与 `onDropSearch`（算法寻位）是两条独立路径，绝不互相冒充。
   */
  onDropManual?: (
    cargoId: string,
    at: [number, number, number],
    opts?: { rotated?: boolean; length_mm?: number; width_mm?: number },
  ) => Promise<{ ok: boolean; message?: string }>
}

/**
 * 人工直摆的"落下去"位姿：用与 OBSERVE 同一套 poseCheck 找到最低合法支撑面
 * （柜底或已有货顶面）。鼠标落在某件货上时，XY 对齐到那件货的顶面中心，
 * 避免原生拖放几像素偏差变成"半搭悬空"；最终仍由服务端重算并独立 Validator。
 */
function manualDropPose(
  placements: Placement3D[],
  interior: Props['interior'],
  cargoId: string,
  x: number, y: number,
  lengthMm: number, widthMm: number, heightMm: number,
): { x: number; y: number; z: number } {
  const self = {
    cargo_id: cargoId, x, y, z: interior.height_mm,
    length_mm: lengthMm, width_mm: widthMm, height_mm: heightMm,
  }
  const z = dropZ(self, placements, interior)
  if (z < 0 || z + heightMm > interior.height_mm + 0.5) return { x, y, z: 0 }
  if (z <= 0) return { x, y, z }

  const support = placements.find((o) => {
    if (o.cargo_id === cargoId) return false
    if (Math.abs(Number(o.z) + Number(o.height_mm) - z) > 0.5) return false
    const ol = Number(o.length_mm), ow = Number(o.width_mm)
    const ox = Math.min(x + lengthMm, Number(o.x) + ol) - Math.max(x, Number(o.x))
    const oy = Math.min(y + widthMm, Number(o.y) + ow) - Math.max(y, Number(o.y))
    return ox > 0 && oy > 0
  })
  if (!support) return { x, y, z }
  const snapX = Number(support.x) + (Number(support.length_mm) - lengthMm) / 2
  const snapY = Number(support.y) + (Number(support.width_mm) - widthMm) / 2
  if (snapX < 0 || snapY < 0
    || snapX + lengthMm > interior.length_mm + 0.5
    || snapY + widthMm > interior.width_mm + 0.5) return { x, y, z }
  return { x: snapX, y: snapY, z }
}

/**
 * UI V3.1 · 「待装/暂存货物入柜」落点：在指针附近找一个**不重叠、站得住**的空位。
 *
 * 根因：旧实现 manualDropPose 只找最低支撑面，不横向避让。货物落在已有货上方时
 * 一进去就重叠 → 三态红色 → 约束拖动从重叠态出发算出 allowed=0 → 用户看到
 * 「红住、卡死、切不了操纵模式、甚至进不去」。实验室 PhysicsLabPanel 早已用
 * resolveEntryPose 解决同类问题，这里复用同一套纯函数与两段式口径：
 *   ① 先锁在地坪层（sameZ:true）就近找空位——新货从清单拿出来就该从地面开始；
 *   ② 地坪真的满了才放开换层（叠到别人顶面是满柜时的唯一出路）。
 * 返回的位姿只作为 pending 初始位姿；几何预检三态、服务端 Validator 裁决链路
 * 全部不变。若整柜扫描仍无空位（status 非 FEASIBLE），退回指针夹紧位姿，
 * 让几何预检如实显示红色，绝不伪造「合法」。
 */
function entryDropPose(
  placements: Placement3D[],
  interior: Props['interior'],
  cargoId: string,
  x: number, y: number,
  lengthMm: number, widthMm: number, heightMm: number,
): { x: number; y: number; z: number; adjusted: boolean } {
  const maxX = Math.max(0, interior.length_mm - lengthMm)
  const maxY = Math.max(0, interior.width_mm - widthMm)
  const want = {
    x: Math.max(0, Math.min(maxX, x)),
    y: Math.max(0, Math.min(maxY, y)),
    z: 0,
  }
  const self = { id: cargoId, length_mm: lengthMm, width_mm: widthMm, height_mm: heightMm }
  const others = placements.filter((p) => p.cargo_id !== cargoId).map(toLabBox)
  // 第一段：锁地坪层就近找空位（避免「刚从清单拿出来就悬在半空」）。
  const floor = resolveEntryPose({ self, others, interior, want, budget: 180, sameZ: true })
  const entry = floor.status === 'FEASIBLE_POSITION_FOUND'
    ? floor
    : resolveEntryPose({ self, others, interior, want, budget: 180 })
  if (entry.status === 'FEASIBLE_POSITION_FOUND' && entry.pose) {
    return { ...entry.pose, adjusted: entry.adjusted }
  }
  // 没有可行空位：退回指针夹紧位姿，交给既定几何预检如实标红，不伪造合法。
  return { x: want.x, y: want.y, z: 0, adjusted: false }
}

/**
 * UI V3.2 P0-04：尊重用户空间意图的入柜落点。
 *
 * V3.1 的 entryDropPose 无条件锁地坪，用户把货拖到已有货顶部想叠放时，
 * 系统把货挪到旁边柜底——没碰撞却违背意图。这里先用 pickCargo 识别指针
 * 射线命中的已有货，取其顶面 z 作为目标高度层交给 resolveEntryIntent：
 *   · 指到货顶 → 优先在该顶面层找（尊重「放上面」）；
 *   · 指到空地 → 从柜底就近找（尊重原始落点）；
 *   · 目标层无位 → 就近退让，仍保留水平意图；
 *   · 全柜无位 → 保留指针位姿，由几何预检如实标红（不伪造合法）。
 * 只用几何内核选初始位姿；服务端 Validator / PLACE 版本链完全不变。
 */
function intentDropPose(
  engine: SceneEngine | null,
  placements: Placement3D[],
  interior: Props['interior'],
  cargoId: string,
  px: number, py: number,
  lengthMm: number, widthMm: number, heightMm: number,
  client: { clientX: number; clientY: number },
): { x: number; y: number; z: number; adjusted: boolean; reason: string; tier: string } {
  // 指针射线命中的已有货 → 用户很可能想放在它上面。
  const hit = engine?.pickCargo(client)
  const targetTopZ = hit && hit.cargo_id !== cargoId
    ? Number(hit.z ?? 0) + Number(hit.height_mm ?? 0)
    : null
  // 命中货顶时，优先用「命中货的顶面中心」作为目标 XY：
  // 指针在地面平面的交点与货顶投影会透视偏移，直接用地面 XY 会让目标层搜索
  // 落在货顶范围之外。叠放到命中货正上方中心，才真正尊重「放到这件货上」。
  const wantX = hit && targetTopZ != null
    ? Number(hit.x ?? 0) + (Number(hit.length_mm ?? 0) - lengthMm) / 2
    : px
  const wantY = hit && targetTopZ != null
    ? Number(hit.y ?? 0) + (Number(hit.width_mm ?? 0) - widthMm) / 2
    : py
  const self = { id: cargoId, length_mm: lengthMm, width_mm: widthMm, height_mm: heightMm }
  const others = placements.filter((p) => p.cargo_id !== cargoId).map(toLabBox)
  const result = resolveEntryIntent({ self, others, interior, want: { x: wantX, y: wantY }, targetTopZ })
  if (result.status === 'FEASIBLE_POSITION_FOUND' && result.pose) {
    return { ...result.pose, adjusted: result.adjusted, reason: result.reason, tier: result.tier }
  }
  // 无合法位置：夹紧到指针位姿，交给几何预检标红，绝不伪造成功。
  const maxX = Math.max(0, interior.length_mm - lengthMm)
  const maxY = Math.max(0, interior.width_mm - widthMm)
  return {
    x: Math.max(0, Math.min(maxX, wantX)), y: Math.max(0, Math.min(maxY, wantY)), z: 0,
    adjusted: false, reason: result.reason, tier: 'NONE',
  }
}

/**
 * P0 三维操纵 · 待放置货物（pending placement）。
 *
 * 这是物理实验室「手持对象」在专业满载寻优工作台的落地：从未装货池拖入后，
 * 它是一件**真实货物对象**（尺寸/重量/id 全真），但尚未提交服务端。操纵期间
 * 它作为 draft 的临时成员参与 Gizmo/三轴/高度面板/碰撞预检——因为那些机制
 * 本来就读 draft，所以完全复用、零重写。只有点「确认落位」才走 onDropManual
 * 交给服务端权威校验；点「取消」或触发 PointerCancel 则整个对象消失，不留残留。
 */
type PendingPlacement = Placement3D & {
  /** 从哪个未装货池条目来的（用于确认时回查原始尺寸/重量）。 */
  sourceCargoId: string
  /** 是否旋转过 90°（占位尺寸已交换，与 SceneEngine 口径一致）。 */
  turn: boolean
}

/**
 * 几何预检结论 → 操纵三色（任务书 §4）：
 *   碰撞 / 越界 → 红；支撑不足 → 黄；合法 → 绿。
 *
 * 注意语义：绿色只表示"几何上站得住"，不等于承重/客户 HARD 规则通过。
 * 能否确认落位永远由服务端 Validator 裁决；这里只给现场人员一个诚实的几何反馈。
 */
function verdictTone(v: PoseVerdict | null): 'ok' | 'warn' | 'bad' | null {
  if (!v) return null
  if (v.overlaps.length || v.outOfBounds.length) return 'bad'
  if (v.unsupported) return 'warn'
  return 'ok'
}

/** Placement3D → labMath 的 LabBox（同一占位口径，仅 id 字段改名）。 */
function toLabBox(p: Placement3D): LabBox {
  return {
    id: p.cargo_id,
    x: Number(p.x ?? 0), y: Number(p.y ?? 0), z: Number(p.z ?? 0),
    length_mm: Number(p.length_mm ?? 0),
    width_mm: Number(p.width_mm ?? 0),
    height_mm: Number(p.height_mm ?? 0),
  }
}

/** 旋转 90°：交换占位长宽（与后端 cargo_coordinates 的旋转口径一致）。 */
function rotateFootprint(p: Placement3D): Pick<Placement3D, 'length_mm' | 'width_mm'> {
  return { length_mm: Number(p.width_mm ?? 0), width_mm: Number(p.length_mm ?? 0) }
}

/**
 * V3.7.2 拖拽阶段（任务书 §2.2）。
 *
 * PICKED/DRAGGING 是高频态，只活在 ref 与 Three.js 对象上，不进 React state，
 * 否则 180 件的柜子每帧都会重渲染整个工作台；VALIDATING 之后是结果态，
 * 每个会话只变一次，进 state 用于给出「正在验证 / 已确认 / 被拒绝 / 已取消」。
 */
type DragPhase = 'IDLE' | 'PICKED' | 'DRAGGING' | 'PREVIEW'
  | 'VALIDATING' | 'CONFIRMED' | 'REJECTED' | 'CANCELLED'

/**
 * 一次拖动会话。
 *
 * `origin` 是按下瞬间的权威位姿，`grab` 是按下瞬间射线在拖拽平面上的落点。
 * 之后每一帧都算 `origin + (本次落点 − grab)`，**从不累加增量**：
 * 增量累加会把每帧的取整误差攒起来，拖久了就漂；绝对计算则拖多久都回到同一处。
 */
type DragSession = {
  id: string
  /** manip = 实验室同款操纵 Gizmo（screen/xy/xz/yz/x/y/z，用 manipDragDelta 累计位移）。 */
  kind: 'axis' | 'plane' | 'manip'
  axis?: DragAxis
  plane?: DragPlane
  manipMode?: ManipulationMode
  origin: { x: number; y: number; z: number }
  grab: { x: number; y: number; z: number }
  /** 轴拖：按下瞬间的鼠标屏幕坐标（屏幕位移投影的基准）。 */
  grabScreen: { clientX: number; clientY: number }
  pointerId: number
  last: { x: number; y: number; z: number }
  moved: boolean
  /** 会话序号：异步提交回来时用它判断是不是最新一次拖动。 */
  seq: number
}

/**
 * 拖动中的读数（角标显示 + 自动化校验）。
 *
 * `px/py` 是当前位姿下货物几何中心投到画布的像素坐标，`probePx` 是该轴
 * 1000mm 在当前相机下占的像素。三者一起，让「箱子有没有真的跟着鼠标走」
 * 变成一个可以断言的量：`Δpx` 若与鼠标位移不符，就是跳变；相符而 z 变化
 * 很大，只说明这个视角下 1px 值很多毫米，不是 bug。
 */
type DragReadout = {
  x: number; y: number; z: number
  px?: number; py?: number; probePx?: number
  /** 拖动中的几何预检结论（提示用，不是落位裁定）。 */
  verdict?: PoseVerdict
}

const STATUS_LABEL: Record<string, { text: string; color: string }> = {
  EXACT: { text: '精确几何', color: 'green' },
  CONSERVATIVE_APPROX: { text: '保守近似', color: 'orange' },
  UNSUPPORTED: { text: '暂不支持', color: 'red' },
  OCCUPIED: { text: '已占用', color: 'blue' },
  FREE: { text: '已确认空闲', color: 'green' },
  RESERVED: { text: '预留/固定设施', color: 'purple' },
  BLOCKED: { text: '不可使用', color: 'red' },
  UNKNOWN: { text: '未知（不可当作通过）', color: 'gold' },
  NOT_CALCULATED: { text: '未计算', color: 'default' },
}

/**
 * 工作台对外句柄。
 *
 * 只开一个能力：**把当前场景截成一张图片**。PDF 报告要放"用户眼前的那一柜"，
 * 而不是后端按坐标重绘的示意图；引擎在组件内部，不给句柄就截不到。
 *
 * 刻意不暴露相机、不暴露改位姿的接口：报告只需要"看一眼"，任何能改状态的能力
 * 都会让导出变成一次隐式编辑。
 */
export type WorkbenchHandle = {
  captureView: (
    view?: 'iso' | 'top' | 'front' | 'side' | 'workspace',
    size?: { width: number; height: number },
  ) => string | null
}

const LoadingWorkbench3D = forwardRef<WorkbenchHandle, Props>(function LoadingWorkbench3D({
  placements, interior, emptyBoxes = [], hasSpaceAnalysis = false, onRevalidate,
  unplacedPool, onDropSearch, onConfirmPlacement,
  currentSlot, slotOptions, onMoveCargo,
  manualMode = false, placementAssist = false, onDraftPoseChange, onSelectCargo,
  selectedCargoId, onDropManual,
}, ref) {
  const hostRef = useRef<HTMLDivElement>(null)
  const engineRef = useRef<SceneEngine | null>(null)
  // V3.5 Gate 4 拖放补装状态
  const [dragCargo, setDragCargo] = useState<UnplacedCargo | null>(null)
  const [dragPreview, setDragPreview] = useState<DragCandidate | null>(null)
  /** 几何一致性调试面板（默认关闭）。 */
  const [geoDebug, setGeoDebug] = useState(false)
  // UI V3.2 P0-01：右侧统一 Inspector 插槽。宿主（B/B+ 与 A 模式）在 inspector
  // 区放一个 #wb3-object-slot；本组件把对象信息/待放置/编辑卡 Portal 过去，
  // 单一真相仍留在本组件内部 state，selected/pending/生命周期一律不搬。
  // 插槽不存在（M 模式 / 物理实验室 / 独立渲染）时兜底留在 stage 原位，零破坏。
  const [inspectorSlot, setInspectorSlot] = useState<HTMLElement | null>(null)
  useEffect(() => {
    const slot = document.getElementById('wb3-object-slot')
    setInspectorSlot(slot)
  }, [])
  const [dragSearching, setDragSearching] = useState(false)
  const [dropPoint, setDropPoint] = useState<[number, number, number] | null>(null)
  // P0 三维操纵：待放置货物（拖入但未确认）。它是 draft 里的临时成员，
  // 与已落位货共用全部操纵机制；确认或取消才决定它的去留。
  const [pending, setPending] = useState<PendingPlacement | null>(null)
  const pendingRef = useRef<PendingPlacement | null>(null)
  pendingRef.current = pending
  const [mode, setMode] = useState<'observe' | 'edit'>('observe')
  const [selected, setSelected] = useState<Placement3D | null>(null)
  const [hover, setHover] = useState<{ info: HoverInfo | null; x: number; y: number } | null>(null)
  const [spaceStatus, setSpaceStatus] = useState<Record<string, unknown> | null>(null)
  const [view, setView] = useState('iso')
  // V3.4 P5/P6 scene control state — all display-only, never in Plan hash.
  const [bodyMode, setBodyMode] = useState<ContainerBodyMode>('translucent')
  const [showRoof, setShowRoof] = useState(false)
  const [showWalls, setShowWalls] = useState(true)
  const [showDoor, setShowDoor] = useState(true)
  const [showAxes, setShowAxes] = useState(true)
  const [showGrid, setShowGrid] = useState(true)
  const [showDims, setShowDims] = useState(true)
  const [showIds, setShowIds] = useState(false)
  const [onlyExceptions, setOnlyExceptions] = useState(false)
  const [exceptionRule, setExceptionRule] = useState<string | undefined>()
  const [showCargo, setShowCargo] = useState(true)
  const [showEmpty, setShowEmpty] = useState(false)
  const [onlyChain, setOnlyChain] = useState(false)
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const [transparent, setTransparent] = useState<Set<string>>(new Set())
  const [clipAxis, setClipAxis] = useState<'x' | 'y' | 'z' | null>(null)
  const [clipValue, setClipValue] = useState(0)
  const [draft, setDraft] = useState<Placement3D[]>(placements)
  const [undo, setUndo] = useState<Placement3D[][]>([])
  const [redo, setRedo] = useState<Placement3D[][]>([])
  const [reval, setReval] = useState<{ status: string; message?: string } | null>(null)
  // Gate 1R-A：跨柜移动的目标柜位。默认留在本柜，只有用户明确选了别的柜才会变。
  const [targetSlot, setTargetSlot] = useState<number>(currentSlot ?? 0)
  const [moving, setMoving] = useState(false)
  const [committing, setCommitting] = useState(false)
  useEffect(() => { setTargetSlot(currentSlot ?? 0) }, [currentSlot])
  const hoverTimer = useRef<number | null>(null)
  // V3.7.2 拖拽会话要在 SceneEngine 的 onSelect 回调里读，必须早于建引擎声明。
  const sessionRef = useRef<DragSession | null>(null)
  /**
   * 刚从货池拖进来、等它出现在 `placements` 里就要选中的那件。
   *
   * 拖放的位姿要经过父组件草稿才回到 `placements`，回调里拿不到对象本身；
   * 但"拖进柜就等于选中它"是必须的：右侧精确坐标面板已经在 `onDropManual`
   * 里把选中改成了它，三维工作台不跟着改，就会出现「右栏写 SC-03、三维面板
   * 还在显示 SC-01」——两个面板各说各的，用户不知道该信哪个。
   */
  const pendingSelect = useRef<string | null>(null)

  // -- V3.7 人工装柜交互状态（纯显示/交互，不进 Plan） ----------------------
  /** 平面拖拽用哪个平面：xy 是地面平移，xz/yz 用来贴墙/贴层作业。 */
  const [dragPlane, setDragPlane] = useState<DragPlane>('xy')
  /** 吸附步长 mm；0 = 自由移动（默认）。 */
  const [snapMm, setSnapMm] = useState(0)
  /** 正在被三轴手柄拖拽的轴（用于 UI 提示与手柄保留）。 */
  const [activeAxis, setActiveAxis] = useState<DragAxis | null>(null)
  /** 是否显示人工摆放控件；提交口径仍由 manualMode 区分（草稿 vs 服务端直审）。 */
  const manualAffordance = manualMode || placementAssist

  // -- 实验室同款操控模式（复用 SceneEngine Gizmo + ZAxisController）----------
  /**
   * Gizmo 操控模式。null=关（回退到原拖拽平面/吸附条，兼容历史交互与 E2E）。
   * 只画在 placementAssist（B/B+ 人工直摆）下；Gizmo 松手仍走 commitPose →
   * 服务端复核，实验室的业务逻辑（沉降/智能搬运）不搬进来。
   */
  const [manipMode, setManipMode] = useState<ManipulationMode | null>(null)
  /** Gizmo 拖动中的只读位姿读数（rAF 合并前的结果态，用于操控条提示）。 */
  const [manipPose, setManipPose] = useState<{
    id: string; x: number; y: number; z: number
  } | null>(null)
  /** 高度面板步长（默认 10mm，与实验室一致）。 */
  const [zStep, setZStep] = useState<ZStepMm>(DEFAULT_Z_STEP_MM)
  /** 高度面板请求/可达/阻挡反馈（只描述这次请求，不等于合法性裁决）。 */
  const [zStatus, setZStatus] = useState<ZStatusView | null>(null)

  // sync draft when authoritative placements change
  // P0 三维操纵：待放置货物不是正式落位，placements 里没有它。快照刷新时若把它
  // 丢掉，用户拖到一半的货会凭空消失；所以只要它还没被服务端接纳（快照里没有同
  // id 的正式落位），就重新并入 draft。一旦确认落位，服务端快照含该 id，自然清除。
  useEffect(() => {
    setDraft((prev) => {
      const pend = pendingRef.current
      if (pend && !placements.some((p) => p.cargo_id === pend.cargo_id)) {
        return [...placements, pend]
      }
      return placements
    })
    setUndo([]); setRedo([]); setReval(null)
  }, [placements])

  /**
   * 补上「拖进来这件」的选中：等它落到 `draft` 里再选，避免用占位对象。
   *
   * 只改选中态，不动位姿、不入 Plan。父组件那边已经选过了，这里同步的是
   * 工作台自己的观察态（几何调试面板、手柄、图层过滤都看这个 selected）。
   */
  useEffect(() => {
    const id = pendingSelect.current
    if (!id) return
    const picked = draft.find((p) => p.cargo_id === id)
    if (!picked) return
    pendingSelect.current = null
    setSelected(picked)
    selectRef.current?.(picked)
  }, [draft])

  /**
   * 受控选中：工作站共享草稿 / 人工面板是货物身份的真相源。
   * 只同步工作台自己的观察态（手柄、目标柜位、对象信息），不回调父组件，
   * 避免和 onSelectCargo 形成回环；父组件点选改 ID 后这里自然跟随。
   */
  useEffect(() => {
    if (selectedCargoId === undefined) return
    if (!selectedCargoId) {
      setSelected(null)
      return
    }
    if (selected?.cargo_id === selectedCargoId) return
    const picked = draft.find((p) => p.cargo_id === selectedCargoId) ?? null
    setSelected(picked)
  }, [selectedCargoId, draft, selected?.cargo_id])

  const exceptionCargos = useMemo(() => draft.filter((p) =>
    (p.exception_codes?.length || 0) > 0 ||
    String(p.validation_status || '').toUpperCase().includes('EXCEPTION')), [draft])
  const exceptionRules = useMemo(() => Array.from(new Set(exceptionCargos.flatMap(
    (p) => p.exception_codes || []))), [exceptionCargos])

  const applyScene = useCallback(() => {
    const eng = engineRef.current
    if (!eng) return
    const hide = new Set(hidden)
    if (onlyExceptions) {
      // P6: hide normal cargo, keep exception items; filter by rule if chosen.
      draft.forEach((p) => {
        const codes = p.exception_codes || []
        const isExc = codes.length > 0 ||
          String(p.validation_status || '').toUpperCase().includes('EXCEPTION')
        if (!isExc || (exceptionRule && !codes.includes(exceptionRule))) hide.add(p.cargo_id)
      })
    }
    eng.setPlacements(draft, {
      showIds: showIds,
      hiddenIds: hide,
      transparentIds: transparent,
      clipAxis, clipValue,
      onlySelectedChain: onlyChain && selected ? selected.cargo_id : null,
    })
    eng.setEmptyBoxes(emptyBoxes)
    eng.setLayerVisibility({ cargo: showCargo, empty: showEmpty })
    eng.applyContainerMode(bodyMode, { showRoof, showWalls, showDoor,
      showAxes, showGrid, showDims })
    // V3.7 人工装柜：选中哪件就给哪件画三轴手柄；观察模式下不画（避免误拖）。
    //
    // 手柄位置取草稿里的最新位姿，不取 `selected`：用户可能刚在右侧输入框
    // 改了坐标，`selected` 还是上次点击的快照，用手柄会画在旧位置，
    // 于是"手柄和箱子不在一起"，拖起来就像在拖别的箱子。
    const selNow = manualAffordance && mode === 'edit' && selected
      ? (draft.find((p) => p.cargo_id === selected.cargo_id) ?? selected)
      : null
    // 实验室同款操控模式：选定模式就画 SceneEngine 的操纵 Gizmo（x/y/z/xy/xz/yz/
    // screen），关掉就退回原来的三轴手柄。两者互斥，绝不在同一件上画两套手柄。
    // numeric 是面板输入模式、smart 是路径规划，都不是 Gizmo 轴向，这里不画。
    const gizmoMode = manipMode && manipMode !== 'numeric' && manipMode !== 'smart'
      ? manipMode : null
    if (placementAssist && gizmoMode) {
      eng.setManipGizmo(selNow, selNow ? gizmoMode : null)
      eng.setHandles(null)
    } else {
      eng.setManipGizmo(null, null)
      eng.setHandles(selNow)
    }
    if (selected) eng.highlight(selected.cargo_id)
  }, [draft, hidden, transparent, clipAxis, clipValue, onlyChain, selected,
      emptyBoxes, showCargo, showEmpty, showIds, bodyMode, showRoof, showWalls,
      showDoor, showAxes, showGrid, showDims, onlyExceptions, exceptionRule,
      manualMode, placementAssist, manualAffordance, mode, manipMode])

  /**
   * 几何调试叠层（§七 可视化辅助）。
   *
   * 只在调试开关打开且选中了货物时存在；关掉就立刻清空，不给场景留残余。
   * 叠层是纯辅助物，不进 cargoGroup，因此既不会被射线拾取，也不影响
   * 任何一次落位判定。
   */
  useEffect(() => {
    const eng = engineRef.current
    if (!eng) return
    eng.setGeometryDebugOverlay(geoDebug && selected ? selected.cargo_id : null)
  }, [geoDebug, selected, draft])

  useEffect(() => {
    if (!hostRef.current) return
    const engine = new SceneEngine(hostRef.current, interior, {
      onHover: (info, x, y) => {
        if (hoverTimer.current) window.clearTimeout(hoverTimer.current)
        hoverTimer.current = window.setTimeout(() => {
          setHover({ info, x, y })
          if (info?.kind === 'cargo') motionProbe.recordInteraction('hover')
          if (info?.kind === 'empty' && info.point) {
            void client.post('/cargo-library/space/query-point', {
              interior,
              point: [info.point.x, info.point.y, info.point.z],
              placements: draft,
              empty_boxes: emptyBoxes,
              has_space_analysis: hasSpaceAnalysis,
            }).then((r: unknown) => setSpaceStatus(r as Record<string, unknown>)).catch(() => setSpaceStatus(null))
          } else {
            setSpaceStatus(null)
          }
        }, 60) // throttle hover -> avoids full recompute per frame
      },
      onSelect: (info) => {
        // V3.7.2：拖动进行中，引擎的 pointerdown 不该改写选中。
        // 拖动时用户按住的那件已经在会话里了，中途换选中只会让手柄跳到别处。
        if (sessionRef.current) return
        const picked = info?.kind === 'cargo' ? info.placement ?? null : null
        if (picked) motionProbe.recordInteraction('select')
        setSelected(picked)
        selectRef.current?.(picked)
      },
      onHandleHover: (axis) => {
        hoverAxisRef.current = axis
        // §3.2：把"现在对着哪根轴"写到容器上，鼠标光标也跟着变。
        // 这是给用户看的反馈（靠近哪个轴就点亮哪个），不是测试钩子——
        // 但它顺带让"抓的是哪根轴"成为页面上可读的状态。
        const el = hostRef.current
        if (!el) return
        if (axis) el.setAttribute('data-hover-axis', axis)
        else el.removeAttribute('data-hover-axis')
      },
    })
    engineRef.current = engine
    // P3-V: count real SceneEngine constructions in the motion probe. Motions
    // (hover/select/drag/rotate) must never trigger this effect again.
    motionProbe.recordEngineInit('loading-workbench-3d')
    // 只读投影探针（与物理实验室的 __labProbe 同一纪律）：仅供真机用例把
    // 柜内毫米坐标翻译成屏幕点；不参与渲染、判定或写入任何业务数据。
    const win = window as unknown as {
      __wbProbe?: Record<string, (...args: unknown[]) => unknown>
    }
    win.__wbProbe = {
      mmScreen: (x, y, z) => engine.projectInteriorMm(Number(x), Number(y), Number(z)),
      pointFromClient: (clientX, clientY) => engine.pointFromEvent(
        { clientX: Number(clientX), clientY: Number(clientY) } as PointerEvent),
      // 只读探针：Gizmo 模式 / 手柄屏幕位置（与实验室 __labProbe 同纪律，
      // 仅供真机用例确认"实验室同款操控模式"确实在引擎中生效，不参与判定）。
      manipModeString: () => engine.manipModeString(),
      manipHasGizmo: () => engine.hasManipGizmo(),
      manipHandleScreen: () => engine.manipHandleScreen(),
    }
    engine.setPlacements(draft)
    engine.setEmptyBoxes(emptyBoxes)
    return () => {
      if (win.__wbProbe?.mmScreen) delete win.__wbProbe
      engine.dispose()
      engineRef.current = null
      motionProbe.recordEngineDispose('loading-workbench-3d')
    }
    // §3.4：柜型一换，柜体外观、可用空间、门口净高都必须跟着换。
    // 门口高不进依赖时，两个内尺寸相同、门高不同的箱（40GP 2250 / 40HC 2550）
    // 切换后引擎不会重建，场景仍在按旧门高画门楣与净高提示。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interior.length_mm, interior.width_mm, interior.height_mm, interior.door_height_mm])

  useEffect(() => { applyScene() }, [applyScene])

  /**
   * 截图句柄。
   *
   * 依赖留空：句柄每次渲染都重新取 `engineRef.current`，引擎重建（换柜型）后
   * 拿到的仍是新的那个实例。若把引擎实例塞进依赖，句柄会在重建瞬间变成旧实例，
   * 导出的就是上一个柜型的画面——这是"报告与屏幕不一致"最隐蔽的一种来源。
   */
  useImperativeHandle(ref, () => ({
    captureView: (view, size) => engineRef.current?.captureView(view, size) ?? null,
  }), [])

  // 人工装柜 Tab 进来就该能拖：默认落在编辑模式，而不是先点一下再能拖。
  useEffect(() => { if (manualAffordance) setMode('edit') }, [manualAffordance])

  useEffect(() => {
    if (engineRef.current) engineRef.current.setView(view as 'iso' | 'top' | 'front' | 'back' | 'left' | 'right')
  }, [view])

  const pushEdit = useCallback((next: Placement3D[]) => {
    setUndo((u) => [...u, draft])
    setRedo([])
    setDraft(next)
    setReval(null)
  }, [draft])

  // ==========================================================================
  // P0 三维操纵 · 待放置货物操作族
  //
  // 四个不变量：
  //  1. 待放置货物同时存在于 `pending`（真相源）与 `draft`（渲染/操纵源），
  //     任何位姿变更必须同时更新两处（syncPending），否则快照刷新会把它弹回。
  //  2. 操纵期间一律不写服务端；只有 confirmPending 才走权威校验。
  //  3. 取消/PointerCancel 让整件对象从 draft 消失，服务端从未见过它。
  //  4. 几何预检只是诚实反馈；绿色 ≠ 承重/客户规则通过，确认永远由服务端裁决。
  // ==========================================================================

  /** 待放置货物的实时几何预检（越界/碰撞/悬空）。 */
  const pendingVerdict = useMemo(() => {
    if (!pending) return null
    const size = engineRef.current?.interiorSize ?? interior
    return checkPose(pending, draft.filter((p) => p.cargo_id !== pending.cargo_id), size)
  }, [pending, draft, interior])

  /** 同步更新待放置货物的位姿：pending 真相源 + draft 渲染副本一起改。 */
  const syncPending = useCallback((patch: Partial<PendingPlacement>) => {
    const cur = pendingRef.current
    if (!cur) return
    const next = { ...cur, ...patch }
    pendingRef.current = next
    setPending(next)
    setDraft((d) => d.map((p) => p.cargo_id === cur.cargo_id ? { ...p, ...patch } : p))
  }, [])

  /** 确认落位：唯一写入口。把当前位姿交给服务端，成功才清掉待放置对象。 */
  const commitPending = useCallback(async () => {
    const cur = pendingRef.current
    if (!cur || !onDropManual) return
    const at: [number, number, number] = [cur.x, cur.y, cur.z]
    const verdict = checkPose(cur, draft.filter((p) => p.cargo_id !== cur.cargo_id),
      engineRef.current?.interiorSize ?? interior)
    // 明显非法的几何不允许提交（不是放宽，而是先拦一道省一次往返）；
    // 承重/客户规则仍由服务端裁决，这里只挡越界/碰撞/悬空这类几何硬伤。
    if (!verdict.ok) {
      message.error(`当前位姿几何不合法（${verdict.message}），请调整后再确认`)
      return
    }
    setCommitting(true)
    try {
      const r = await onDropManual(cur.cargo_id, at, {
        rotated: cur.turn,
        length_mm: cur.length_mm, width_mm: cur.width_mm,
      })
      if (!r.ok) {
        message.error(r.message ?? '服务端拒绝该落位，请调整后重试')
        return
      }
      // 服务端已接纳：清掉待放置对象；正式快照带回该货后由 sync effect 收尾。
      pendingRef.current = null
      setPending(null)
      setDragPhase('CONFIRMED')
      setSelected(null)
      onSelectCargo?.(null)
      message.success(r.message ?? '服务端已确认落位')
    } finally {
      setCommitting(false)
    }
  }, [onDropManual, draft, interior, message, onSelectCargo])

  /** 取消放置：整件对象从 draft 消失，服务端从未见过它，货物回未装池。 */
  const cancelPending = useCallback(() => {
    const cur = pendingRef.current
    if (!cur) return
    pendingRef.current = null
    setPending(null)
    setDraft((d) => d.filter((p) => p.cargo_id !== cur.cargo_id))
    setSelected(null)
    onSelectCargo?.(null)
    setZPending(null)
    setZStatus(null)
    setManipMode(null)
    setDragPhase('CANCELLED')
    engineRef.current?.clearGhost()
    message.info(`${cur.cargo_id} 已取消放置，货物仍在未装货池`)
  }, [message, onSelectCargo])

  /**
   * 重力落位：复用物理实验室的 simulateFall + seatOnSupportBelow。
   * 从柜顶按固定步长落到首次几何接触，再尝试四边对齐到支撑面（≤80mm），
   * 全程走闭式 Swept 校验。用户先摆水平位置/初始高度，再让重力定最终 Z。
   */
  const gravityPending = useCallback(() => {
    const cur = pendingRef.current
    const eng = engineRef.current
    if (!cur || !eng) return
    motionProbe.recordInteraction('gravity-place')
    motionProbe.recordFeedback('gravity')
    const size = eng.interiorSize
    const othersP = draft.filter((p) => p.cargo_id !== cur.cargo_id)
    const others = othersP.map(toLabBox)
    const fromTop: LabBox = { ...toLabBox(cur), z: Math.max(0, size.height_mm - cur.height_mm) }
    const fall = simulateFall(fromTop, others, { floor: 0 })
    const touched: LabBox = { ...fromTop, z: fall.z }
    const seat = seatOnSupportBelow(touched, others, size)
    syncPending(seat.ok
      ? { x: seat.x, y: seat.y, z: seat.z }
      : { z: fall.z })
    const verdict = checkPose({ ...cur, x: seat.ok ? seat.x : cur.x,
      y: seat.ok ? seat.y : cur.y, z: seat.ok ? seat.z : fall.z }, othersP, size)
    setZStatus({ source: '重力落位', fromZ: cur.z, requestedZ: fall.z,
      allowedZ: seat.ok ? seat.z : fall.z,
      block: verdict.ok ? null : { limit: 'CARGO', byId: verdict.overlaps[0] ?? null } })
  }, [draft, syncPending])

  /** 旋转 90°：交换占位长宽（与后端 cargo_coordinates 旋转口径一致）。 */
  const turnPending = useCallback(() => {
    const cur = pendingRef.current
    if (!cur) return
    motionProbe.recordInteraction('rotate-pending')
    motionProbe.recordFeedback('rotating')
    syncPending({ ...rotateFootprint(cur), turn: !cur.turn, rotated: !cur.turn })
  }, [syncPending])

  const doUndo = useCallback(() => {
    setUndo((u) => {
      if (!u.length) return u
      const prev = u[u.length - 1]
      setRedo((r) => [draft, ...r])
      setDraft(prev)
      return u.slice(0, -1)
    })
  }, [draft])

  const doRedo = useCallback(() => {
    setRedo((r) => {
      if (!r.length) return r
      const next = r[0]
      setUndo((u) => [...u, draft])
      setDraft(next)
      return r.slice(1)
    })
  }, [draft])

  const changeSelected = useCallback((patch: Partial<Placement3D>) => {
    if (!selected || mode !== 'edit') return
    const next = draft.map((p) => p.cargo_id === selected.cargo_id ? { ...p, ...patch } : p)
    pushEdit(next)
    const updated = next.find((p) => p.cargo_id === selected.cargo_id) ?? null
    setSelected(updated)
  }, [selected, draft, mode, pushEdit])

  /**
   * 高度面板（实验室同款 ZAxisController）的预览/提交。
   *
   * 与实验室一致：Q/E、滑块、数值只改"预览 Z"，用 checkPose 给出诚实的目标/可达
   * 反馈；点「确认」才把这一个 Z 写进草稿（一次撤销），再走现有的
   * 「提交位姿调整（服务端复核）」按钮落地正式方案。绝不让滑块拖动产生 N 次草稿。
   * 这里只做几何预检（越界/碰撞/悬空），承重与客户规则仍由服务端 Validator 裁决。
   */
  const [zPending, setZPending] = useState<{ id: string; z: number } | null>(null)
  const applyHeightPreview = useCallback((rawZ: number, label: string) => {
    if (!selected || mode !== 'edit' || !manualAffordance) return
    const eng = engineRef.current
    const size = eng?.interiorSize ?? interior
    const h = Number(selected.height_mm ?? 0)
    const fromZ = Number((draft.find((p) => p.cargo_id === selected.cargo_id) ?? selected).z ?? 0)
    const requested = Math.round(rawZ)
    const candidate = { ...selected, z: requested }
    const verdict = checkPose(candidate,
      draft.filter((p) => p.cargo_id !== selected.cargo_id), size)
    if (verdict.ok) {
      setZPending({ id: selected.cargo_id, z: requested })
      setZStatus({ source: label, fromZ, requestedZ: requested,
        allowedZ: requested, block: null })
      return
    }
    // 被挡：不把非法位姿写进草稿，也不假装"实际可达"。反馈按真实原因归类。
    const block = verdict.overlaps.length
      ? { limit: 'CARGO' as const, byId: verdict.overlaps[0] }
      : verdict.outOfBounds.includes('z')
        ? { limit: (requested > size.height_mm - h ? 'TOP' : 'BOTTOM') as 'TOP' | 'BOTTOM', byId: null }
        : { limit: 'CARGO' as const, byId: null }
    setZStatus({ source: label, fromZ, requestedZ: requested,
      allowedZ: fromZ, block })
  }, [selected, draft, mode, manualAffordance, interior])
  const commitHeight = useCallback(() => {
    if (!zPending) return
    changeSelected({ z: zPending.z })
    setZPending(null)
    setZStatus(null)
  }, [zPending, changeSelected])
  const cancelHeight = useCallback(() => {
    setZPending(null)
    setZStatus(null)
  }, [])
  // 选中货物变了，预览 Height 必须作废，否则会把 A 货的预览 Z 提交给 B 货。
  useEffect(() => { setZPending(null); setZStatus(null) }, [selected?.cargo_id])

  const runRevalidate = useCallback(async () => {
    if (!onRevalidate) { message.warning('当前宿主未提供复验回调'); return }
    const r = await onRevalidate(draft)
    setReval(r)
  }, [onRevalidate, draft, message])

  /**
   * 把草稿里这一件的位姿提交给服务端（同柜改坐标 or 换柜）。
   *
   * 本地草稿永远不是结果：草稿只是"我想让它在这里"。点这个按钮之后，
   * 服务端会读权威快照、自行推导支撑、跑独立 Validator，再决定是否追加版本。
   * 失败时草稿保留，正式方案一个字都不动。
   */
  const commitMove = useCallback(async () => {
    if (!onMoveCargo || !selected) return
    // 提交的必须是草稿里现在的位姿（用户可能刚改过输入框），不是上次点选的快照。
    const cur = draft.find((p) => p.cargo_id === selected.cargo_id) ?? selected
    setMoving(true)
    try {
      const r = await onMoveCargo({
        cargoId: cur.cargo_id,
        toSlot: targetSlot,
        x: cur.x, y: cur.y, z: cur.z, rotated: Boolean(cur.rotated),
      })
      if (r.ok) message.success(r.message ?? '已提交，服务端已生成新版本')
      else message.error(r.message ?? '服务端拒绝该位姿，正式方案未改动')
      setReval({ status: r.ok ? 'FEASIBLE' : 'INFEASIBLE', message: r.message })
    } catch (e: any) {
      message.error(e?.message ?? '提交失败')
      setReval({ status: 'UNKNOWN', message: e?.message ?? '提交失败' })
    } finally {
      setMoving(false)
    }
  }, [onMoveCargo, selected, targetSlot, message])

  /**
   * V3.7 自由拖拽：在 3D 里按下已选中的货物直接拖到新位置。
   *
   * 三个刻意的取舍：
   *  1. 只拖**已选中**的那一件。按下即拖会让"点一下看看是什么"变成误移动。
   *  2. 拖拽过程中只移动那一块的网格（`previewMove`），不重建场景——
   *     180 件的柜子每帧重建会卡死。数据一处不动，所以松手前没有任何副作用。
   *  3. 松手时若宿主提供 `onMoveCargo` / `onDraftPoseChange`，就交给宿主判定；
   *     拒绝时草稿不会留下"移过去又弹回来"的假象（预览已复位，正式数据未变）。
   */
  // ==========================================================================
  // V3.7.2 M1：拖拽会话 —— 稳定锚点 / 显式状态机 / 帧合并
  //
  // 抖动不是"动画不够顺"，而是坐标本身在跳。这里把四个真实成因逐条堵住：
  //  1. 起点读 React state（上一帧的 selected）→ 改用引擎当场命中，按哪件拖哪件；
  //  2. 每帧 setState 重渲染整个工作台 → 位姿走 ref，UI 角标用 rAF 合并；
  //  3. 拖动中 hover 探测继续打后端并 setState → 引擎 dragging 期间直接短路；
  //  4. 射线与平面/轴线接近平行时交点飞到极远 → 引擎侧判退化并返回 null，
  //     这一帧保留上一位置，而不是跳到一个荒唐坐标再被 clamp 回来。
  //
  // 坐标计算一律「起始锚点 + 本次射线落点 − 起始射线落点」，不累积增量，
  // 所以拖多久都不会漂。
  // ==========================================================================
  const snapRef = useRef(0)
  snapRef.current = snapMm
  /** 拖拽角标显示的位姿（rAF 合并后写入，不是每帧）。 */
  const [dragPos, setDragPos] = useState<DragReadout | null>(null)
  /** 拖拽阶段（§2.2）。高频态不进这里，只有结果态与开始态才 setState。 */
  const [dragPhase, setDragPhase] = useState<DragPhase>('IDLE')

  /** 吸附（0 = 自由移动，只做整毫米取整）。 */
  const snapVal = (v: number) => {
    const s = snapRef.current
    return s > 0 ? Math.round(v / s) * s : Math.round(v)
  }

  /**
   * 支撑顶面候选高度（§3.3 / §3.4「跟随已有支撑顶面」）。
   *
   * 只列 0（柜底）与每件已落位货物的顶面：这些是当前几何下真实存在的水平面。
   * 两件货构成联合承托时，它们的顶面同高，自然会合并成同一个候选。
   * 这只是**吸附提示**，不改服务端位置，也不代表该高度一定合法 ——
   * 能否成立仍由服务端 Validator 判定。
   */
  const supportHeights = useMemo(() => {
    const hs = new Set<number>([0])
    draft.forEach((p) => {
      hs.add(Math.round(Number(p.z ?? 0) + Number(p.height_mm ?? 0)))
    })
    return Array.from(hs).sort((a, b) => a - b)
  }, [draft])
  const supportRef = useRef<number[]>([])
  supportRef.current = supportHeights

  const SNAP_TO_SUPPORT = -1
  /** 重力下落：横向移动时高度自动压到最低合法位置（见 dropZ）。 */
  const SNAP_GRAVITY = -2
  /** 高度吸附：选「跟随支撑面」时，150 mm 内贴到最近的真实支撑顶面。 */
  const snapZ = (v: number) => {
    if (snapRef.current !== SNAP_TO_SUPPORT) return snapVal(v)
    let best = Math.round(v)
    let bestD = Infinity
    for (const h of supportRef.current) {
      const d = Math.abs(h - v)
      if (d < bestD) { bestD = d; best = h }
    }
    return bestD <= 150 ? best : Math.round(v)
  }

  /**
   * 在选定平面内把鼠标点换算成新的货物原点，并夹在柜内。
   * 旋转过的货柜内 footprint 是宽×长，不能再用 length/width 原值。
   */
  const planePose = useCallback((item: Placement3D, plane: DragPlane,
    p: { x: number; y: number; z: number }) => {
    const eng = engineRef.current
    const size = eng?.interiorSize ?? { length_mm: 0, width_mm: 0, height_mm: 0 }
    const len = Number(item.length_mm ?? 0)
    const wid = Number(item.width_mm ?? 0)
    const hei = Number(item.height_mm ?? 0)
    // length_mm/width_mm 已经是当前朝向的占位尺寸（后端 cargo_coordinates 的
    // 口径）。这里再按 rotated 交换一次，会让转过 90° 的箱子用错边界：
    // 明明还能往里挪，却被挡住；或者被允许拖到柜外。
    const fpX = len
    const fpY = wid
    const clamp = (v: number, max: number) => Math.min(Math.max(v, 0), Math.max(0, max))
    const cur = { x: Number(item.x ?? 0), y: Number(item.y ?? 0), z: Number(item.z ?? 0) }
    const out = { ...cur }
    if (plane === 'xy') { out.x = clamp(p.x, size.length_mm - fpX); out.y = clamp(p.y, size.width_mm - fpY) }
    if (plane === 'xz') { out.x = clamp(p.x, size.length_mm - fpX); out.z = clamp(p.z, size.height_mm - hei) }
    if (plane === 'yz') { out.y = clamp(p.y, size.width_mm - fpY); out.z = clamp(p.z, size.height_mm - hei) }
    return { x: snapVal(out.x), y: snapVal(out.y), z: snapZ(out.z) }
  }, [])

  /** 最新位姿：只给 rAF 用，避免每帧 setState。 */
  const dragPosRef = useRef<DragReadout | null>(null)
  const dragRafRef = useRef(0)
  /** 拖动会话序号：`endDrag` 的异步结果据此判断自己是不是最新一次。 */
  const dragSeqRef = useRef(0)
  /** 引擎回调里拿到的最新 onSelectCargo（避免重建 SceneEngine 才能换回调）。 */
  const selectRef = useRef<Props['onSelectCargo']>(undefined)
  /** 引擎当前点亮的那根轴。按下时以它为准（见 beginDrag）。 */
  const hoverAxisRef = useRef<DragAxis | null>(null)
  /**
   * 当前选中件的**同步**副本。
   *
   * 引擎的 pointerdown 监听挂在 canvas 上，比 React 根节点上的 onPointerDown
   * 更早执行；它一旦动了选中，本次事件里 `selected` 这个闭包值就可能已经
   * 过期。按下判定读 ref，不读可能被同一次事件改掉的状态。
   */
  const selectedRef = useRef<Placement3D | null>(null)
  selectedRef.current = selected

  const pickNormal = (plane: DragPlane): DragAxis =>
    plane === 'xy' ? 'z' : plane === 'xz' ? 'y' : 'x'

  /** 进入拖动：关相机、开拖动抑制、抓指针。三件事必须同时成立。 */
  const startDrag = useCallback((e: React.PointerEvent, s: DragSession) => {
    sessionRef.current = s
    dragSeqRef.current = s.seq
    motionProbe.recordInteraction('drag-start')
    motionProbe.recordFeedback('dragging')
    const eng = engineRef.current
    if (eng) {
      eng.controls.enabled = false     // §2.3-10：拖动中相机不许动
      eng.setDragging(true)            // 引擎停止 hover 探测（不再打后端）
    }
    // 清掉待触发的 hover 防抖，否则拖动中还会补发一次空间查询
    if (hoverTimer.current) { window.clearTimeout(hoverTimer.current); hoverTimer.current = null }
    // Pointer Capture：指针移出容器甚至移出窗口，pointermove/up 仍然回到这里。
    // 没有它，快速拖动时事件会在画布外断开，回来时坐标突变——正是"抖动"。
    try { (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId) } catch { /* ignore */ }
    setDragPhase('DRAGGING')
    setDragPos(null)
  }, [])

  const beginDrag = useCallback((e: React.PointerEvent) => {
    if (mode !== 'edit' || e.button !== 0) return
    if (sessionRef.current) return                   // 已有会话：忽略重复 pointerdown
    const eng = engineRef.current
    if (!eng) return
    const native = e.nativeEvent

    const selNow = selectedRef.current

    // ⓪ 实验室同款操控 Gizmo 优先。placementAssist 下若选定了操控模式，
    // 画布上是 SceneEngine 的操纵 Gizmo（不是老三轴手柄）。命中手柄就用
    // manipDragDelta 从按下点累计位移，松手仍走 commitPose → 服务端复核。
    // screen 模式需在按下瞬间固定参考平面，之后相机微动不影响这一段拖动。
    if (placementAssist && manipMode && selNow) {
      const sel = draft.find((p) => p.cargo_id === selNow.cargo_id) ?? selNow
      const hitMode = eng.pickManipHandle(native)
      if (hitMode) {
        if (hitMode === 'screen') eng.snapshotManipPlane()
        const base = { x: Number(sel.x ?? 0), y: Number(sel.y ?? 0), z: Number(sel.z ?? 0) }
        startDrag(e, {
          id: sel.cargo_id, kind: 'manip', manipMode: hitMode,
          plane: undefined, axis: undefined,
          origin: { ...base }, grab: { ...base },
          grabScreen: { clientX: native.clientX, clientY: native.clientY },
          pointerId: e.pointerId, last: { ...base }, moved: false, seq: dragSeqRef.current + 1,
        })
        setManipMode(hitMode)
        return
      }
    }

    // ① 三轴手柄优先。手柄只画在 selected 上，所以轴拖的目标就是 selected。
    //
    // 起点坐标一律取 `draft`，不取 `selected`：用户可能刚用右侧输入框改过
    // 坐标，draft 已经变了，而 `selected` 还是上一次点击时的快照。用旧快照
    // 当锚点，一按下就会把货"瞬移"到旧坐标上——这正是拖动时突然跳一下的
    // 一个真实来源。
    if (manualAffordance && selNow) {
      const sel = draft.find((p) => p.cargo_id === selNow.cargo_id) ?? selNow
      // 以「界面上正亮着的那根轴」为第一依据：用户按下的是他看见的箭头。
      // 引擎的射线在细长箭头的边缘处可能与高亮结论不一致，两者取并集最稳。
      // 以「界面上正亮着的那根轴」为第一依据：用户按下的是他看见的箭头。
      // 引擎的射线在细长箭头的边缘处可能与高亮结论不一致，两者取并集最稳。
      const axis = eng.pickHandleAt(native) ?? hoverAxisRef.current
      if (axis) {
        const base = { x: Number(sel.x ?? 0), y: Number(sel.y ?? 0),
                       z: Number(sel.z ?? 0) }
        setActiveAxis(axis)
        startDrag(e, {
          id: sel.cargo_id, kind: 'axis', axis, plane: undefined,
          origin: { ...base }, grab: { ...base },
          grabScreen: { clientX: native.clientX, clientY: native.clientY },
          pointerId: e.pointerId, last: { ...base }, moved: false, seq: dragSeqRef.current + 1,
        })
        return
      }
    }

    // ② 平面拖：按在哪件就拖哪件。
    //
    // 这里刻意不读 `selected`：点击一件未选中的货时，引擎的 onSelect 刚把
    // setSelected 排进队列，本次事件里 React 状态还是旧的。旧写法会因此
    // 判定「命中的不是选中的那件」而直接放弃，表现为"第一下按不动，
    // 松手再按一次才跟手"。
    const hit = eng.pickCargo(native)
    if (!hit) return                                  // 空白处：交给引擎取消选中
    const cur = draft.find((p) => p.cargo_id === hit.cargo_id) ?? hit
    const base = { x: Number(cur.x ?? 0), y: Number(cur.y ?? 0), z: Number(cur.z ?? 0) }
    const p = eng.rayPointOnPlane(pickNormal(dragPlane), cur, native)
    if (!p) return                                    // 视线几乎平行于该平面，不作起点
    if (hit.cargo_id !== selectedRef.current?.cargo_id) {
      setSelected(cur)
      selectRef.current?.(cur)
    }
    startDrag(e, {
      id: hit.cargo_id, kind: 'plane', axis: undefined, plane: dragPlane,
      origin: { ...base }, grab: p,
      grabScreen: { clientX: native.clientX, clientY: native.clientY },
      pointerId: e.pointerId, last: { ...base }, moved: false, seq: dragSeqRef.current + 1,
    })
  }, [mode, manualMode, placementAssist, manualAffordance, selected, dragPlane, startDrag, draft, manipMode])

  const moveDrag = useCallback((e: React.PointerEvent) => {
    const s = sessionRef.current
    const eng = engineRef.current
    if (!s || !eng) return
    if (s.pointerId !== e.pointerId) return           // 忽略别的指针（多指/笔）
    const item = draft.find((x) => x.cargo_id === s.id)
    if (!item) return
    const native = e.nativeEvent
    let pose: { x: number; y: number; z: number } | null = null
    let probePx: number | undefined

    if (s.kind === 'manip' && s.manipMode) {
      // 实验室同款 Gizmo：从按下点累计位移（与实验室一致，不帧间累加）。
      // 合法性仍靠下面的 checkPose 预检 + 松手 commitPose 的服务端复核。
      const delta = eng.manipDragDelta(s.grabScreen, native)
      if (!delta) return                              // 退化：保留上一帧，绝不跳
      const size = eng.interiorSize
      const len = Number(item.length_mm ?? 0), wid = Number(item.width_mm ?? 0)
      const hei = Number(item.height_mm ?? 0)
      const clamp = (v: number, max: number) => Math.min(Math.max(v, 0), Math.max(0, max))
      pose = {
        x: snapVal(clamp(s.origin.x + delta.dx, size.length_mm - len)),
        y: snapVal(clamp(s.origin.y + delta.dy, size.width_mm - wid)),
        z: snapVal(clamp(s.origin.z + delta.dz, size.height_mm - hei)),
      }
    } else if (s.kind === 'axis' && s.axis) {
      const delta = eng.axisDragDelta(s.axis, item, s.grabScreen, native)
      if (delta === null) return                      // 轴正对相机：保留上一帧，绝不跳
      const size = eng.interiorSize
      const len = Number(item.length_mm ?? 0), wid = Number(item.width_mm ?? 0)
      const hei = Number(item.height_mm ?? 0)
      // 同 planePose：length/width 已是朝向后的占位尺寸，不再交换。
      const fpX = len
      const fpY = wid
      const maxV = s.axis === 'x' ? size.length_mm - fpX
        : s.axis === 'y' ? size.width_mm - fpY : size.height_mm - hei
      const raw = s.origin[s.axis] + delta
      const clamped = Math.min(Math.max(raw, 0), Math.max(0, maxV))
      const next = { ...s.origin }
      ;(next as Record<string, number>)[s.axis] =
        s.axis === 'z' ? snapZ(clamped) : snapVal(clamped)
      pose = next
      probePx = eng.axisScreenLength(s.axis, item) ?? undefined
    } else if (s.plane) {
      const p = eng.rayPointOnPlane(pickNormal(s.plane), item, native)
      if (!p) return
      pose = planePose(item, s.plane, {
        x: s.origin.x + (p.x - s.grab.x),
        y: s.origin.y + (p.y - s.grab.y),
        z: s.origin.z + (p.z - s.grab.z),
      })
    }
    if (!pose) return

    // 重力下落：横向挪动时高度自动压到"这只箱子最低能站住的地方"，像俄罗斯
    // 方块。轴拖 Z 时**不**介入——用户正在明确地调高度，把他的手拉回去只会
    // 让人以为拖不动。
    if (snapRef.current === SNAP_GRAVITY && s.kind !== 'manip'
      && !(s.kind === 'axis' && s.axis === 'z')) {
      const others = draft.filter((p) => p.cargo_id !== s.id)
      pose = { ...pose, z: dropZ({ ...item, ...pose, cargo_id: s.id }, others, eng.interiorSize) }
    }

    // 与上一帧同一位置（鼠标没动 / 已顶到边界）就什么也不做
    if (pose.x === s.last.x && pose.y === s.last.y && pose.z === s.last.z) return

    s.last = pose
    s.moved = true
    // 几何预检：越界 / 与其它箱抢同一块空间 / 底面悬空。只用于把"明显不可能"
    // 的位置在拖动时染红，**不替代**服务端 Validator 的承重与客户规则判定。
    const verdict = checkPose(
      { ...item, ...pose, cargo_id: s.id },
      draft.filter((p) => p.cargo_id !== s.id),
      eng.interiorSize,
    )
    // §十一：只更新这一块的 Mesh，不重建场景、不请求后端。
    // P0 三色：待放置货物拖动时按几何预检给出绿/黄/红反馈（已落位货保持原红/本色）。
    const tone = pendingRef.current?.cargo_id === s.id ? verdictTone(verdict) : null
    eng.previewMove(s.id, pose.x, pose.y, pose.z, tone ?? verdict.ok)
    // 角标用 rAF 合并：120Hz 鼠标一帧只 setState 一次
    const scr = eng.projectCargoCenter({ ...item, ...pose })
    dragPosRef.current = {
      ...pose,
      px: scr ? Math.round(scr.x) : undefined,
      py: scr ? Math.round(scr.y) : undefined,
      probePx: probePx === undefined ? undefined : Math.round(probePx * 10) / 10,
      verdict,
    }
    if (!dragRafRef.current) {
      dragRafRef.current = requestAnimationFrame(() => {
        dragRafRef.current = 0
        setDragPos(dragPosRef.current)
        if (s.kind === 'manip') {
          setManipPose({ id: s.id, x: pose.x, y: pose.y, z: pose.z })
        }
      })
    }
  }, [draft, planePose])

  /**
   * 一次位姿变更的统一出口。
   *
   * 人工模式：只回调草稿，父组件点「确认」才提交服务端（用户可以先摆好再一起确认）。
   * 有 onMoveCargo：立即交服务端复核。
   * 都没有：本地草稿（原 V3.5 行为）。
   *
   * 返回值表示「这个位姿有没有被接受」，拖拽结束靠它区分 CONFIRMED / REJECTED。
   */
  const commitPose = useCallback(async (id: string, pose: { x: number; y: number; z: number }) => {
    const item = draft.find((x) => x.cargo_id === id)
    if (!item) return false
    const moved = { ...item, ...pose }
    // P0 待放置货物：三维手柄/平面拖动松手只更新本地待放置位姿，
    // 绝不调用 onMoveCargo（它不在任何柜里，move 会失败）。落位只走确认按钮。
    if (pendingRef.current?.cargo_id === id) {
      syncPending(pose)
      setSelected((s) => s?.cargo_id === id ? { ...s, ...pose } : s)
      return true
    }
    if (manualMode && onDraftPoseChange) {
      onDraftPoseChange(id, pose)
      setSelected(moved)
      return true
    }
    if (onMoveCargo) {
      const r = await onMoveCargo({
        cargoId: id, toSlot: Number(currentSlot ?? 0),
        x: pose.x, y: pose.y, z: pose.z, rotated: Boolean(item.rotated),
      })
      if (!r.ok) {
        message.error(r.message ?? '服务端拒绝该位置，正式方案未改动')
        return false
      }
      setSelected(moved)
      return true
    }
    pushEdit(draft.map((p) => p.cargo_id === id ? moved : p))
    setSelected(moved)
    return true
  }, [draft, manualMode, onDraftPoseChange, onMoveCargo, currentSlot, pushEdit, message, syncPending])

  const endDrag = useCallback(async (cancelled = false) => {
    const s = sessionRef.current
    sessionRef.current = null
    if (s) {
      motionProbe.recordInteraction(cancelled ? 'drag-cancel' : 'drag-end')
      motionProbe.recordFeedback(cancelled ? 'idle' : 'selected')
    }
    if (dragRafRef.current) { cancelAnimationFrame(dragRafRef.current); dragRafRef.current = 0 }
    dragPosRef.current = null
    setDragPos(null)
    setActiveAxis(null)
    const closedManip = s?.kind === 'manip'
    if (closedManip) setManipPose(null)
    const eng = engineRef.current
    if (eng) {
      eng.controls.enabled = true
      eng.setDragging(false)
    }
    if (!s) { setDragPhase('IDLE'); return }

    // 先把预览放回权威位置：接下来要么由服务端返回的快照重画，要么由本地
    // 草稿重画；两种情况都不该看到"停在半路"的箱子。
    if (eng) eng.clearPreviewMove(s.id)

    if (cancelled || !s.moved) {
      setDragPhase(cancelled ? 'CANCELLED' : 'IDLE')
      return
    }
    setDragPhase('VALIDATING')
    const ok = await commitPose(s.id, s.last)
    // 只有这次会话仍是最新一次，才把结果写进 UI
    if (dragSeqRef.current === s.seq) setDragPhase(ok ? 'CONFIRMED' : 'REJECTED')
  }, [commitPose])

  // ---- 拖拽中断兜底（§2.3）-------------------------------------------------
  // Pointer Capture 已保证 pointerup 能回来；这里再兜四种情况：窗口失焦、
  // 标签页切走、按 Esc、组件卸载。四者都不该留下「预览停在半路、正式数据
  // 没变」的箱子。
  //
  // Esc 是用户最本能的中断手势：拖歪了想撤回，第一反应是按 Esc。没有它，
  // 用户只能硬着头皮松手，然后指望"撤销"能救回来——这不是可取消。
  const endDragRef = useRef(endDrag)
  endDragRef.current = endDrag
  useEffect(() => {
    const abort = () => { if (sessionRef.current) void endDragRef.current(true) }
    const onVis = () => { if (document.hidden) abort() }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') abort() }
    window.addEventListener('blur', abort)
    window.addEventListener('keydown', onKey)
    document.addEventListener('visibilitychange', onVis)
    return () => {
      window.removeEventListener('blur', abort)
      window.removeEventListener('keydown', onKey)
      document.removeEventListener('visibilitychange', onVis)
      // 卸载不提交：父组件可能已经卸载，提交反而制造半截状态。只复原引擎。
      const eng = engineRef.current
      if (eng) { eng.controls.enabled = true; eng.setDragging(false) }
      sessionRef.current = null
      if (dragRafRef.current) { cancelAnimationFrame(dragRafRef.current); dragRafRef.current = 0 }
    }
  }, [])

  const toggleSet = (setter: React.Dispatch<React.SetStateAction<Set<string>>>, id: string) => {    setter((prev) => {      const n = new Set(prev)
      if (n.has(id)) n.delete(id); else n.add(id)
      return n
    })
  }

  const selCap = selected?.geometry_capability ? STATUS_LABEL[selected.geometry_capability] : null

  return (
    <Card size="small" title="3D 装载观察与编辑工作台" className="wb-3d-card" extra={
      <Radio.Group size="small" value={mode} onChange={(e) => setMode(e.target.value)}>
        <Radio.Button value="observe">观察模式</Radio.Button>
        <Radio.Button value="edit">编辑模式</Radio.Button>
      </Radio.Group>
    }>
      <Alert type={mode === 'edit' ? 'warning' : 'info'} showIcon style={{ marginBottom: 10 }}
        message={mode === 'observe'
          ? '观察模式：鼠标只控制摄像机，单击选中货物，悬停查看信息；不会修改任何落位。'
          : placementAssist
            ? '人工摆放模式：选中货物后用「操控 Gizmo」的屏幕/X/Y/Z/XY/XZ/YZ 模式自由摆放，右侧高度面板可调高度（与实验室操作一致）；未装货池可直接拖入柜内。每次松手/提交都由服务端重算支撑并独立校验，不通过不会写入正式方案。'
            : manualMode
              ? '人工装柜模式：从左侧货物池拖入柜内任意位置；选中货物后拖红/绿/蓝手柄沿单轴移动，或拖箱体在选定平面内自由移动。位置先写入草稿，点「确认」才提交服务端。'
              : '编辑模式：调整坐标/旋转只产生未验证草稿，必须点击「重新验证」；只有通过的草稿才可交回正式方案。'}
      />
      <Row gutter={10}>
        {/* 画布优先：这一列里原本是「工具栏 → 拖拽平面 → 场景控制 → 剖切 → 画布」，
            在 620px 高的窗口里光是这些控件就把画布顶到视口之外（实测画布可见高度
            0~14px）。改成 flex column 并把画布 order:-1 提到最前——DOM 顺序、事件
            绑定、E2E 用到的 testid 全部不变，只是视觉上先给视口。 */}
        <Col span={inspectorSlot ? 24 : 18} style={{ display: 'flex', flexDirection: 'column' }}>
          <div style={{ marginBottom: 6 }}>
            <Space wrap size={4}>
              <Select size="small" value={view} onChange={setView} style={{ width: 110 }}
                options={[
                  { value: 'iso', label: '等轴测' }, { value: 'top', label: '顶视图' },
                  { value: 'front', label: '正视图(门)' }, { value: 'back', label: '后视图' },
                  { value: 'left', label: '左视图' }, { value: 'right', label: '右视图' },
                ]} />
              <Button size="small" onClick={() => { setView('iso'); engineRef.current?.fitAll() }}>适配整柜</Button>
              <Button size="small" disabled={!selected} onClick={() => selected && engineRef.current?.focusCargo(selected.cargo_id)}>聚焦选中</Button>
              <Divider type="vertical" />
              <Tooltip title="中键拖动旋转 / Shift+中键拖动平移 / 右键平移 / 滚轮缩放；双击货物聚焦">
                <Text type="secondary" style={{ fontSize: 11 }}>中键旋转·Shift+中键平移·滚轮缩放·双击聚焦</Text>
              </Tooltip>
            </Space>
          </div>
          {manualAffordance && (
            <div data-testid="manual-drag-strip" style={{ marginBottom: 6, padding: '6px 8px',
              background: '#F1F6FF', border: '1px solid #C7DBFF', borderRadius: 6 }}>
              <Space size={8} wrap>
                {placementAssist ? (
                  <>
                    {/* UI V3.1 P0-03：常用操作层——把普通用户最高频的四件事前置，
                        用业务语言命名，不必先理解 XYZ/轴控术语。按钮只调用现有回调，
                        不引入任何新操纵语义；Segmented 高级选项全部保留（E2E 依赖）。 */}
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 5, flexWrap: 'wrap' }}>
                      <Text style={{ fontSize: 11, color: '#64748B', fontWeight: 600 }}>常用</Text>
                      <Button size="small" type={manipMode === 'screen' ? 'primary' : 'default'}
                        onClick={() => { setManipMode('screen'); setManipPose(null) }}>移动货物</Button>
                      <Button size="small" type={manipMode === 'z' ? 'primary' : 'default'}
                        onClick={() => { setManipMode('z'); setManipPose(null) }}>调整高度</Button>
                      <Button size="small" disabled={!pending} onClick={gravityPending}>重力落位</Button>
                      <Button size="small" onClick={() => { setView('iso'); engineRef.current?.fitAll() }}>复位视角</Button>
                    </div>
                    {/* 当前操纵约束清晰反馈：普通用户随时知道「现在怎么移动」。 */}
                    <Text style={{ fontSize: 11, color: '#246BCE' }}>
                      当前操纵：{manipMode === 'screen' ? '自由移动' : manipMode === 'z' ? '调高度'
                        : manipMode ? `精细轴控 · ${manipMode.toUpperCase()}`
                        : '平面拖拽'}
                    </Text>
                    {/* UI V3.2 P0-02：精细轴控（X/Y/Z、XY/XZ/YZ、屏幕、锁定、自由）属于高级能力，
                        默认收纳进「高级操纵」，普通用户不被底层术语淹没；点开后全部原 label/
                        testid 与底层操纵能力原样保留，键盘快捷键不变。 */}
                    <div style={{ marginTop: 4 }}>
                      <Collapse size="small" ghost
                        items={[{
                          key: 'advanced',
                          label: <Text style={{ fontSize: 11, color: '#64748B' }}>高级操纵（精确轴控 / 屏幕 / 锁定）</Text>,
                          children: (
                            <Tooltip title={
                              <div style={{ fontSize: 11, lineHeight: 1.7 }}>
                                <div><b>屏幕</b>：随屏幕视角自由移动 XYZ，松手由服务端复核支撑</div>
                                <div><b>XY</b>：仅移动 X/Y，保持当前高度　<b>Z</b>：精确调整高度</div>
                                <div><b>X / Y / XZ / YZ</b>：按单轴或指定平面精调</div>
                                <div><b>关</b>：退回拖拽平面模式　高度可用右侧面板（与相机无关）</div>
                              </div>
                            }>
                              <span data-testid="wb-manip-mode">
                                <Segmented size="small" value={manipMode ?? 'off'}
                                  onChange={(v) => {
                                    const m = v as ManipulationMode | 'off'
                                    setManipMode(m === 'off' ? null : m)
                                    setManipPose(null)
                                    engineRef.current?.clearScreenLanding()
                                  }}
                                  options={[
                                    { label: '关', value: 'off' },
                                    { label: '屏幕', value: 'screen' },
                                    { label: 'XY', value: 'xy' },
                                    { label: 'Z', value: 'z' },
                                    { label: 'X', value: 'x' },
                                    { label: 'Y', value: 'y' },
                                    { label: 'XZ', value: 'xz' },
                                    { label: 'YZ', value: 'yz' },
                                  ]} />
                              </span>
                            </Tooltip>
                          ),
                        }]}
                      />
                    </div>
                    {manipPose && (
                      <Text data-testid="wb-manip-pose" style={{ fontSize: 11, color: '#2f7cf6' }}>
                        {manipPose.id} · X{Math.round(manipPose.x)} / Y{Math.round(manipPose.y)} / Z{Math.round(manipPose.z)} mm
                      </Text>
                    )}
                  </>
                ) : (
                  <>
                    {/* M 模式：保留原拖拽平面条（v37 / gate3 依赖此交互与 testid）。 */}
                    <Text style={{ fontSize: 12 }}>拖拽平面</Text>
                    <span data-testid="drag-plane-select">
                      <Radio.Group size="small" value={dragPlane}
                        onChange={(e) => setDragPlane(e.target.value as DragPlane)}>
                        <Radio.Button value="xy">XY 地面</Radio.Button>
                        <Radio.Button value="xz">XZ 纵剖</Radio.Button>
                        <Radio.Button value="yz">YZ 横剖</Radio.Button>
                      </Radio.Group>
                    </span>
                  </>
                )}
                <Divider type="vertical" />
                <Text style={{ fontSize: 12 }}>吸附</Text>
                <span data-testid="snap-select">
                  <Select size="small" style={{ width: 110 }} value={snapMm}
                    onChange={(v) => setSnapMm(Number(v))}
                    options={[
                      { value: 0, label: '自由（1mm）' },
                      { value: -2, label: '重力下落' },
                      { value: -1, label: '跟随支撑面' },
                      { value: 10, label: '10 mm' },
                      { value: 50, label: '50 mm' }, { value: 100, label: '100 mm' },
                      { value: 500, label: '500 mm' },
                    ]} />
                </span>
                <Divider type="vertical" />
                <Text style={{ fontSize: 12 }}>单轴手柄：</Text>
                <Tag color="red">X 柜长</Tag><Tag color="green">Y 柜宽</Tag><Tag color="blue">Z 柜高</Tag>
                {activeAxis && (
                  <Tag color="processing" data-testid="active-axis">
                    正在拖 {activeAxis.toUpperCase()}
                  </Tag>
                )}
              </Space>
            </div>
          )}
          <Collapse size="small" ghost style={{ marginBottom: 6 }}
            items={[{
              key: 'scene', label: <Text style={{ fontSize: 12 }}>场景控制 · 集装箱显示 / 图层 / 例外</Text>,
              children: (
                <div style={{ paddingBottom: 4 }}>
                  <div style={{ marginBottom: 6 }}>
                    <Text style={{ fontSize: 11 }}>箱体模式：</Text>
                    <Radio.Group size="small" value={bodyMode}
                      onChange={(e) => setBodyMode(e.target.value)}>
                      <Radio.Button value="full">完整箱体</Radio.Button>
                      <Radio.Button value="translucent">半透明箱体</Radio.Button>
                      <Radio.Button value="frame">框架模式</Radio.Button>
                    </Radio.Group>
                  </div>
                  <Space size={10} wrap>
                    <Checkbox checked={showWalls} onChange={(e) => setShowWalls(e.target.checked)}>侧壁</Checkbox>
                    <Checkbox checked={showRoof} onChange={(e) => setShowRoof(e.target.checked)}>柜顶</Checkbox>
                    <Checkbox checked={showDoor} onChange={(e) => setShowDoor(e.target.checked)}>门框</Checkbox>
                    <Checkbox checked={showAxes} onChange={(e) => { setShowAxes(e.target.checked); engineRef.current?.setLayerVisibility({ axes: e.target.checked }) }}>坐标轴</Checkbox>
                    <Checkbox checked={showGrid} onChange={(e) => setShowGrid(e.target.checked)}>底板网格</Checkbox>
                    <Checkbox checked={showDims} onChange={(e) => setShowDims(e.target.checked)}>尺寸标注</Checkbox>
                    <Checkbox checked={showIds} onChange={(e) => setShowIds(e.target.checked)}>货物编号</Checkbox>
                  </Space>
                  <div style={{ marginTop: 6 }}>
                    <Space size={10} wrap>
                      <Checkbox checked={showCargo} onChange={(e) => setShowCargo(e.target.checked)}>货物</Checkbox>
                      <Checkbox checked={showEmpty} onChange={(e) => setShowEmpty(e.target.checked)}>空闲空间</Checkbox>
                      <Checkbox checked={onlyChain} onChange={(e) => setOnlyChain(e.target.checked)}>仅选中及支撑链</Checkbox>
                      <Checkbox checked={onlyExceptions} onChange={(e) => setOnlyExceptions(e.target.checked)}>
                        只显示例外货物（{exceptionCargos.length}）
                      </Checkbox>
                      <Select size="small" allowClear placeholder="按规则高亮" style={{ width: 190 }}
                        value={exceptionRule} onChange={(v) => setExceptionRule(v)}
                        options={exceptionRules.map((r) => ({ value: r, label: r }))} />
                    </Space>
                  </div>
                </div>
              ),
            }]} />
          <div style={{ marginBottom: 6 }}>
            <Space size={4} wrap>
              <Text type="secondary" style={{ fontSize: 11 }}>剖切</Text>
              <Select size="small" allowClear placeholder="轴" style={{ width: 70 }}
                value={clipAxis} onChange={(v) => setClipAxis(v ?? null)}
                options={[{ value: 'x', label: 'X' }, { value: 'y', label: 'Y' }, { value: 'z', label: 'Z' }]} />
              <InputNumber size="small" style={{ width: 110 }} value={clipValue}
                onChange={(v) => setClipValue(Number(v ?? 0))} addonAfter="mm" />
              <Text type="secondary" style={{ fontSize: 11 }}>（仅显示层，不影响正式数据）</Text>
            </Space>
          </div>
          <div ref={hostRef}
            data-testid="scene-host"
            data-selected={selected?.cargo_id ?? ''}
            data-drag-phase={dragPhase}
            data-motion-state={dragPhase === 'DRAGGING' ? 'dragging' : selected ? 'selected' : 'idle'}
            onPointerDown={(e) => beginDrag(e)}
            onPointerMove={(e) => moveDrag(e)}
            onPointerUp={() => { void endDrag(false) }}
            onPointerCancel={() => { void endDrag(true) }}
            onDragOver={(e) => {
              if (!onDropManual && !onDropSearch) return
              // V3.7.2：只要本工作台接受拖放，就必须**无条件** preventDefault。
              //
              // 原来先判断 `dragCargo` 或 dataTransfer.types 里有没有 cargo-id 才
              // preventDefault。问题是 dragstart 里的 setState 是异步的，进入柜体
              // 的第一帧 dragover 往往还没拿到 dragCargo；浏览器看到 dragover 没被
              // 取消，就把这次拖放判为「不可放置」——光标变成禁止符号，drop 事件
              // 根本不会派发。用户看到的是"拖了半天没反应"。
              // 真正的筛选放到 onDrop 里做（那里能可靠读到 cargo-id）。
              e.preventDefault()
              if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
              // 人工模式：半透明候选箱跟着鼠标走，让"会落在哪"看得见。
              if (onDropManual && dragCargo && engineRef.current) {
                const p = engineRef.current.pointFromEvent(
                  { clientX: e.clientX, clientY: e.clientY } as PointerEvent)
                if (p) {
                  const fpX = dragCargo.can_rotate_90 && dragCargo.width_mm > dragCargo.length_mm
                    ? dragCargo.width_mm : dragCargo.length_mm
                  const gx = Math.max(0, p.x - fpX / 2)
                  const gy = Math.max(0, p.y - dragCargo.width_mm / 2)
                  const pose = manualDropPose(placements, interior, dragCargo.cargo_id,
                    gx, gy, dragCargo.length_mm, dragCargo.width_mm, dragCargo.height_mm)
                  engineRef.current.setGhost({
                    x: pose.x, y: pose.y, z: pose.z, length_mm: dragCargo.length_mm,
                    width_mm: dragCargo.width_mm, height_mm: dragCargo.height_mm, legal: null,
                  })
                }
              }
            }}
            onDragLeave={() => engineRef.current?.clearGhost()}
            onDrop={async (e) => {
              e.preventDefault()
              engineRef.current?.clearGhost()
              const cargoId = e.dataTransfer.getData('text/cargo-id')
                || e.dataTransfer.getData('text/plain')
                || dragCargo?.cargo_id
              if (!cargoId || !engineRef.current) return
              // 人工模式（P0 三维操纵）：拖入 ≠ 确认落位。
              // 创建一件真实货物对象进入"待放置"态，落在鼠标所指位置的上方
              // 支撑面；用户可继续用 Gizmo/三轴/高度面板调整 XYZ、抬高避让、
              // 重力落位、旋转，直到点「确认落位」才交给服务端权威校验。
              // 这样既有底层货时，新货先停在箱顶而不是被判重叠后直接拒绝。
              if (onDropManual) {
                const p = engineRef.current.pointFromEvent(
                  { clientX: e.clientX, clientY: e.clientY } as PointerEvent)
                const src = unplacedPool?.find((c) => c.cargo_id === cargoId)
                const lenMm = src?.length_mm ?? 0
                const widMm = src?.width_mm ?? 0
                const heiMm = src?.height_mm ?? 0
                const px = p ? Math.max(0, Math.min(interior.length_mm - lenMm, p.x - lenMm / 2)) : 0
                const py = p ? Math.max(0, Math.min(interior.width_mm - widMm, p.y - widMm / 2)) : 0
                // UI V3.2 P0-04：尊重用户空间意图——先识别指针命中的货顶面作为目标层，
                // 优先放到用户指的位置/高度；确实无位才就近退让，并明示真实落点。
                // 全程复用几何内核；服务端 Validator / PLACE 版本链完全不变。
                // 不能把「柜底平面交点」当作识别用户意图的前置条件：拖到已有货顶面时，
                // 视线可能不与柜底相交，pointFromEvent 会返回 null；此时射线仍明确命中
                // 顶层货，必须由 intentDropPose 自己读 pickCargo 取目标层。否则会错误
                // 回退到 (0,0,0)，表现为「拖到货顶却落到柜门底」。
                const pose = intentDropPose(engineRef.current, placements, interior, cargoId,
                  px, py, lenMm, widMm, heiMm, { clientX: e.clientX, clientY: e.clientY })
                const at: [number, number, number] = [pose.x, pose.y, pose.z]
                if (pose.tier === 'TARGET') {
                  void message.info(`已把 ${src?.cargo_name ?? cargoId} 放到你指的位置（Z${Math.round(pose.z)}），可继续微调`)
                } else if (pose.adjusted) {
                  void message.info(`${pose.reason}；${src?.cargo_name ?? cargoId} 已落在 X${Math.round(pose.x)}/Y${Math.round(pose.y)}/Z${Math.round(pose.z)}，可继续微调`)
                } else if (pose.tier === 'NONE') {
                  void message.warning(`${pose.reason || '当前柜没有可放的空位'}；货物留在待放置态，请调整位置或高度`)
                }
                setDropPoint(at)
                setDragCargo(null)
                const pend: PendingPlacement = {
                  cargo_id: cargoId,
                  cargo_name: src?.cargo_name ?? cargoId,
                  x: at[0], y: at[1], z: at[2],
                  length_mm: lenMm, width_mm: widMm, height_mm: heiMm,
                  rotated: false, turn: false, sourceCargoId: cargoId,
                  validation_status: 'PENDING',
                }
                setPending(pend)
                setDraft((d) => [...d.filter((q) => q.cargo_id !== cargoId), pend])
                setSelected(pend)
                selectRef.current?.(pend)
                setMode('edit')
                // 默认进入 XY 平面操纵（指针跟手），用户可切 Z 轴/高度面板精细调整。
                if (!manipMode) setManipMode('xy')
                setDragPhase('IDLE')
                return
              }
              if (!onDropSearch) return
              // 鼠标落点 -> 柜内偏好坐标（仅作偏好，不作最终坐标）
              const world = engineRef.current.pointFromEvent(
                { clientX: e.clientX, clientY: e.clientY } as PointerEvent)
              const preferred: [number, number, number] = world
                ? [Number(world.x ?? 0), Number(world.y ?? 0), Number(world.z ?? 0)]
                : [0, 0, 0]
              setDropPoint(preferred)
              setDragSearching(true)
              setDragPreview(null)
              try {
                const r = await onDropSearch(cargoId, preferred)
                setDragPreview(r)
              } catch (err) {
                setDragPreview({ status: 'REJECTED', cargo_id: cargoId,
                  detail: (err as Error).message })
              } finally {
                setDragSearching(false)
              }
            }}
            // 高度跟随视口：固定 460px 在 620px 高的窗口里（笔记本 1080p @150%）
            // 会把画布整体压到首屏之下，用户看不到柜子也就无从拖放。下限 260
            // 保证手柄/货物还点得中，上限 520 保持大屏上的观感不变。
            style={{ width: '100%', height: 'clamp(260px, 52vh, 520px)', order: -1,
              background: '#EDF1F5', borderRadius: 6,
              position: 'relative', border: dragCargo ? '2px dashed #1677ff' : '1px solid #D5DDE6',
              cursor: mode === 'edit' && selected ? 'grab' : 'default' }}>
            {dragPos && (
              <div data-testid="drag-pos-readout"
                data-x={dragPos.x} data-y={dragPos.y} data-z={dragPos.z}
                data-phase={dragPhase} data-axis={activeAxis ?? ''}
                data-cx={dragPos.px ?? ''} data-cy={dragPos.py ?? ''}
                data-probe-px={dragPos.probePx ?? ''}
                data-geo-ok={dragPos.verdict ? String(dragPos.verdict.ok) : ''}
                data-geo-msg={dragPos.verdict?.message ?? ''}
                data-grab={JSON.stringify(sessionRef.current?.grabScreen ?? null)}
                data-origin={JSON.stringify(sessionRef.current?.origin ?? null)}
                style={{
                  position: 'absolute', left: 10, top: 10, zIndex: 5, pointerEvents: 'none',
                  background: dragPos.verdict && !dragPos.verdict.ok
                    ? 'rgba(234,27,34,0.94)' : 'rgba(22,119,255,0.92)',
                  color: '#fff', padding: '4px 10px',
                  borderRadius: 4, fontSize: 12, fontWeight: 600, maxWidth: 420 }}>
                拖拽中{activeAxis ? ` · 仅 ${activeAxis.toUpperCase()} 轴` : ` · ${dragPlane.toUpperCase()} 平面`}
                {' · '}x {dragPos.x} · y {dragPos.y} · z {dragPos.z} mm（松手后写草稿）
                {dragPos.verdict && !dragPos.verdict.ok ? (
                  <div data-testid="drag-geo-verdict" style={{ fontWeight: 400, marginTop: 2 }}>
                    几何预检：{dragPos.verdict.message}（最终以服务端校验为准）
                  </div>
                ) : dragPos.verdict ? (
                  <div data-testid="drag-geo-verdict" style={{ fontWeight: 400, marginTop: 2, opacity: 0.9 }}>
                    几何预检通过 · 底面支撑 {Math.round(dragPos.verdict.supportRatio * 100)}%
                    （承重与客户规则仍由服务端判）
                  </div>
                ) : null}
              </div>
            )}
          </div>
          {/* V3.5 Gate 4：未装货物池（拖拽到柜内触发真实位置搜索） */}
          {unplacedPool && (
            <div data-testid="unplaced-pool" style={{ marginTop: 10, padding: 10,
              background: '#F8FAFC', borderRadius: 6, border: '1px solid #E2E8F0' }}>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8 }}>
                未装货物池（{unplacedPool.length} 件）·
                {manualMode ? ' 拖拽箱体到柜内任意位置，落点由你决定' : ' 拖拽箱体到柜内触发主动位置搜索'}
              </div>
              {unplacedPool.length === 0 ? (
                <Text type="secondary" style={{ fontSize: 11 }}>本柜无未装货物</Text>
              ) : (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                  {unplacedPool.map((c) => {
                    // 真实比例小箱体卡片（按最长边归一到 44px）
                    const maxDim = Math.max(c.length_mm, c.width_mm, c.height_mm, 1)
                    const w = Math.max(10, (c.length_mm / maxDim) * 44)
                    const h = Math.max(10, (c.height_mm / maxDim) * 34)
                    return (
                      <div key={c.cargo_id}
                        data-testid={`unplaced-cargo-${c.cargo_id}`}
                        draggable={Boolean(onDropSearch || onDropManual)}
                        onDragStart={(e) => {
                          e.dataTransfer.setData('text/cargo-id', c.cargo_id)
                          e.dataTransfer.setData('text/plain', c.cargo_id)
                          e.dataTransfer.effectAllowed = 'copy'
                          setDragCargo(c)
                          setDragPreview(null)
                        }}
                        onDragEnd={() => { setDragCargo(null); engineRef.current?.clearGhost() }}
                        title={`${c.cargo_id} ${c.length_mm}×${c.width_mm}×${c.height_mm}mm · ${c.gross_weight_kg ?? '—'}kg\n${c.reason ?? ''}`}
                        style={{ cursor: (onDropSearch || onDropManual) ? 'grab' : 'default', textAlign: 'center',
                          padding: '6px 8px', background: '#fff', borderRadius: 4,
                          border: '1px solid #CBD5E1', minWidth: 92 }}>
                        <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'flex-end', height: 38 }}>
                          <div style={{ width: w, height: h, background: dragCargo?.cargo_id === c.cargo_id ? '#1677ff' : '#5B8FF9',
                            border: '1px solid #2f6fbf', opacity: 0.85 }} />
                        </div>
                        <div style={{ fontSize: 10, marginTop: 2 }}>{c.cargo_id}</div>
                        <div style={{ fontSize: 9, color: '#94a3b8' }}>
                          {c.length_mm}×{c.width_mm}×{c.height_mm}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          )}
          {/* V3.5 Gate 4：拖放搜索预览（合法/例外/拒绝 + 确认） */}
          {dragSearching && (
            <Alert type="info" showIcon style={{ marginTop: 8 }}
              message="正在调用装载引擎搜索合法落位…" />
          )}
          {dragPreview && (
            <div data-testid="drag-preview" style={{ marginTop: 8 }}>
              <Alert
                type={dragPreview.status === 'LEGAL' ? 'success'
                  : dragPreview.status === 'EXCEPTION' ? 'warning' : 'error'}
                showIcon
                message={`候选状态：${dragPreview.status}`}
                description={
                  <div style={{ fontSize: 11 }}>
                    <div>偏好落点（鼠标）：{dropPoint ? dropPoint.map((v) => v.toFixed(0)).join(', ') : '—'} mm —— 仅作参考，非最终坐标</div>
                    {dragPreview.detail && <div style={{ color: '#cf1322' }}>{dragPreview.detail}</div>}
                    {dragPreview.candidates?.map((cand, i) => (
                      <div key={i} style={{ marginTop: 4, padding: 6, background: '#fff', border: '1px solid #E2E8F0', borderRadius: 4 }}>
                        <div>真实吸附坐标：x={cand.x.toFixed(0)} y={cand.y.toFixed(0)} z={cand.z.toFixed(0)} mm
                          {' · '}方向 {cand.rotated ? '旋转90°' : '原始'} · 第 {cand.tier + 1} 层
                          {' · '}距偏好 {cand.distance_to_preferred_mm.toFixed(0)} mm</div>
                        {onConfirmPlacement && dragPreview.status !== 'REJECTED' && (
                          <Button size="small" type="primary" data-testid={`confirm-placement-${dragPreview.cargo_id}`}
                            style={{ marginTop: 6 }}
                            onClick={async () => {
                              const res = await onConfirmPlacement(dragPreview.cargo_id, cand)
                              message[res.ok ? 'success' : 'error'](
                                res.message ?? (res.ok ? '已生成新 Plan 版本' : '确认失败'))
                              if (res.ok) { setDragPreview(null); setDragCargo(null) }
                            }}>
                            确认落入并生成新 Plan 版本
                          </Button>
                        )}
                      </div>
                    ))}
                    {dragPreview.validator && (
                      <div style={{ marginTop: 4, color: '#64748b' }}>
                        Validator：hard=[{(dragPreview.validator.hard_error_codes || []).join(', ') || '无'}]
                        {' '}customer=[{(dragPreview.validator.customer_error_codes || []).join(', ') || '无'}]
                      </div>
                    )}
                  </div>
                }
              />
            </div>
          )}
          {hover?.info && (
            <div data-testid="hover-tip" style={{
              position: 'fixed', pointerEvents: 'none',
              left: Math.min(hover.x + 14, window.innerWidth - 330), top: hover.y + 12,
              maxWidth: 310, background: 'rgba(20,24,30,0.94)', color: '#fff', padding: 10,
              borderRadius: 6, zIndex: 20, fontSize: 12, boxShadow: '0 4px 16px rgba(0,0,0,.4)',
            }}>
              {hover.info.kind === 'cargo' && hover.info.placement ? (
                <>
                  <Text strong style={{ color: '#fff' }}>{hover.info.placement.cargo_id} · {hover.info.placement.cargo_name || '—'}</Text>
                  <div>类型：{hover.info.placement.cargo_type_id || '—'}</div>
                  <div>尺寸：{hover.info.placement.length_mm}×{hover.info.placement.width_mm}×{hover.info.placement.height_mm} mm</div>
                  <div>坐标：(x {hover.info.placement.x}, y {hover.info.placement.y}, z {hover.info.placement.z})</div>
                  <div>层级：第 {hover.info.placement.tier ?? '—'} 层 · 承托：{(hover.info.placement.support_below || []).join(', ') || '地面'}</div>
                  {selCap && <Tag color={selCap.color}>{selCap.text}</Tag>}
                </>
              ) : hover.info.kind === 'empty' && hover.info.point ? (
                <>
                  <Text strong style={{ color: '#fff' }}>空间探测</Text>
                  <div>坐标：(x {hover.info.point.x.toFixed(0)}, y {hover.info.point.y.toFixed(0)}, z {hover.info.point.z.toFixed(0)}) mm</div>
                  {spaceStatus ? (
                    <>
                      <div>状态：<Tag color={STATUS_LABEL[String(spaceStatus.status)]?.color || 'default'}>
                        {STATUS_LABEL[String(spaceStatus.status)]?.text || String(spaceStatus.status)}
                      </Tag></div>
                      {spaceStatus.reason && <div>依据：{String(spaceStatus.reason)}</div>}
                    </>
                  ) : <Text type="secondary">查询中…</Text>}
                </>
              ) : null}
            </div>
          )}
        </Col>
        {(() => {
          // UI V3.2 P0-01：对象信息/待放置/编辑卡 Portal 到右侧统一 Inspector。
          // 单一真相仍在本组件内部 state；插槽不存在时兜底留 stage 原位（M/lab 零破坏）。
          const inspectorCards = (
        <Col span={inspectorSlot ? 24 : 6} style={inspectorSlot ? { maxWidth: '100%', flex: '0 0 100%' } : undefined}>
          <Card size="small" title="对象信息" style={{ marginBottom: 8 }}>
            {selected ? (
              <>
                <Descriptions size="small" column={1} bordered>
                  <Descriptions.Item label="编号">{selected.cargo_id}</Descriptions.Item>
                  <Descriptions.Item label="名称">{selected.cargo_name || '—'}</Descriptions.Item>
                  <Descriptions.Item label="类型">{selected.cargo_type_id || '—'}</Descriptions.Item>
                  <Descriptions.Item label="能力状态">
                    {selCap ? <Tag color={selCap.color}>{selCap.text}</Tag> : '—'}
                  </Descriptions.Item>
                  <Descriptions.Item label="坐标">
                    x {selected.x}, y {selected.y}, z {selected.z}
                  </Descriptions.Item>
                  <Descriptions.Item label="尺寸">
                    {selected.length_mm}×{selected.width_mm}×{selected.height_mm}
                  </Descriptions.Item>
                  <Descriptions.Item label="承托">{(selected.support_below || []).join(', ') || '地面'}</Descriptions.Item>
                  {selected.exception_codes && selected.exception_codes.length > 0 && (
                    <Descriptions.Item label="例外">{selected.exception_codes.join(', ')}</Descriptions.Item>
                  )}
                </Descriptions>
                {((selected.exception_codes?.length || 0) > 0 ||
                  String(selected.validation_status || '').toUpperCase().includes('EXCEPTION')) && (
                  <Alert style={{ marginTop: 8 }} type="warning" showIcon
                    message="规则例外货物（非严格合规）"
                    description={
                      <div style={{ fontSize: 11 }}>
                        <div>① 货物编号：{selected.cargo_id}</div>
                        <div>② 所属集装箱：{selected.exception_container_id ?? '当前柜'}</div>
                        <div>③ 实际坐标：x {selected.x}, y {selected.y}, z {selected.z} mm</div>
                        <div>④ 姿态：{selected.length_mm}×{selected.width_mm}×{selected.height_mm} mm，
                          {selected.rotated ? '已旋转90°' : '未旋转'}，第 {selected.tier ?? '—'} 层</div>
                        <div>⑤ 违反规则：{(selected.exception_codes || []).join(', ')}</div>
                        <div>⑥ 原规则要求：{selected.exception_required_value ?? '见逐件例外清单'}</div>
                        <div>⑦ 实际摆放：{selected.exception_actual_value ?? '见逐件例外清单'}</div>
                        <div>⑧ 偏差值：{selected.exception_deviation_value ?? '—'}</div>
                        <div>⑨ 违反原因：{selected.exception_reason ?? '为提高装载数量（见导出清单）'}</div>
                        <div>⑩ 装载收益：{selected.exception_loading_benefit ?? '—'}</div>
                        <div>⑪ 人工批准：{selected.exception_approval_status ?? '待批准（不得出运）'}</div>
                      </div>
                    } />
                )}
                <div style={{ marginTop: 8 }}>
                  <Button size="small" block
                    onClick={() => engineRef.current?.focusCargo(selected.cargo_id)}>
                    定位到 3D 柜内位置
                  </Button>
                </div>
                {/* 几何一致性调试：业务数字 vs Mesh 实际占位并排。默认收起，
                    只在有人怀疑"看着压住了/大小不对"时打开。 */}
                <div style={{ marginTop: 8 }}>
                  <Checkbox data-testid="geo-debug-toggle" checked={geoDebug}
                    onChange={(e) => setGeoDebug(e.target.checked)}>
                    几何一致性调试
                  </Checkbox>
                  {geoDebug ? (
                    <GeometryDebugPanel
                      engine={engineRef.current}
                      cargoId={selected.cargo_id}
                      placement={draft.find((p) => p.cargo_id === selected.cargo_id) ?? selected}
                      others={draft}
                    />
                  ) : null}
                </div>
              </>
            ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="单击货物选中" />}
            <Divider style={{ margin: '8px 0' }} />
            <Space size={4} wrap>
              <Checkbox checked={hidden.has(selected?.cargo_id || '')}
                disabled={!selected} onChange={() => selected && toggleSet(setHidden, selected.cargo_id)}>隐藏选中</Checkbox>
              <Checkbox checked={transparent.has(selected?.cargo_id || '')}
                disabled={!selected} onChange={() => selected && toggleSet(setTransparent, selected.cargo_id)}>半透明</Checkbox>
            </Space>
          </Card>

          {/* P0 三维操纵 · 待放置货物面板：拖入未确认的货物在这里完成 XYZ 调整、
              抬高避让、重力落位、旋转与实时碰撞状态；确认才写服务端。 */}
          {pending && pending.cargo_id === selected?.cargo_id && (
            <Card size="small" title="待放置货物（未确认）" style={{ marginBottom: 8 }}
              data-testid="pending-placement-panel">
              <div style={{ marginBottom: 6 }}>
                <Text style={{ fontSize: 12 }}>
                  {pending.cargo_name ?? pending.cargo_id} · <Text type="secondary">尚未落位</Text>
                </Text>
                <Tooltip title="可用三维手柄或下方数值调整位置、抬高避让；只有点「确认落位」才交服务端复核。几何预检通过不等于最终业务许可。">
                  <Text type="secondary" style={{ fontSize: 11, marginLeft: 6 }}>操作说明 ⓘ</Text>
                </Tooltip>
              </div>
              <div data-testid="pending-space-state" data-tone={verdictTone(pendingVerdict) ?? ''}
                style={{ marginBottom: 6 }}>
                <Text style={{ fontSize: 12 }}>空间状态：</Text>
                <Tag color={verdictTone(pendingVerdict) === 'bad' ? 'red'
                  : verdictTone(pendingVerdict) === 'warn' ? 'gold'
                  : verdictTone(pendingVerdict) === 'ok' ? 'green' : 'default'}>
                  {verdictTone(pendingVerdict) === 'bad' ? '碰撞 / 越界 · 不可确认'
                    : verdictTone(pendingVerdict) === 'warn' ? '支撑不足 · 需调整'
                    : verdictTone(pendingVerdict) === 'ok' ? '几何合法 · 可确认'
                    : '未判定'}
                </Tag>
                {pendingVerdict && !pendingVerdict.ok && (
                  <Text type="secondary" style={{ fontSize: 11 }}>{pendingVerdict.message}</Text>
                )}
              </div>
              <Text type="secondary" style={{ fontSize: 11, display: 'block', marginBottom: 4 }}>精确位置（毫米）</Text>
              {(['x', 'y', 'z'] as const).map((axis) => (
                <div key={axis} style={{ marginBottom: 6 }}>
                  <Text style={{ fontSize: 12 }}>{axis.toUpperCase()} (mm)：</Text>
                  <InputNumber size="small" data-testid={`pending-${axis}`}
                    value={Math.round(pending[axis])}
                    min={0}
                    max={axis === 'x' ? interior.length_mm - pending.length_mm
                      : axis === 'y' ? interior.width_mm - pending.width_mm
                      : interior.height_mm - pending.height_mm}
                    onChange={(v) => v != null && syncPending({ [axis]: Number(v) })} />
                </div>
              ))}
              {/* UI V3.2 P0-03：高度控件去重。主操作=上方 Z 输入（精确）/三维 Gizmo /
                  下方重力落位；步进/滑块/绝对高度属精细辅助，收进默认收起的分区，
                  全部共用同一 pending.z（syncPending 写同一 state），不产生重复确认态。 */}
              <Collapse size="small" ghost style={{ marginTop: 2 }}
                items={[{
                  key: 'fine-height',
                  label: <Text style={{ fontSize: 11, color: '#64748B' }}>精细高度（步进 / 滑块 / 绝对高度）▾</Text>,
                  children: <ZAxisController
                    currentZ={Math.round(pending.z)}
                    range={geometricZRange(interior.height_mm, pending.height_mm)}
                    step={zStep}
                    onStepChange={setZStep}
                    onNudge={(dz, label) => {
                      const base = Number(pending.z ?? 0)
                      const target = Math.round(base + dz)
                      const range = geometricZRange(interior.height_mm, pending.height_mm)
                      const clamped = Math.min(range.max, Math.max(range.min, target))
                      syncPending({ z: clamped })
                      setZStatus({ source: label, fromZ: base, requestedZ: target, allowedZ: clamped, block: null })
                    }}
                    onSetAbsolute={(z, label) => {
                      const range = geometricZRange(interior.height_mm, pending.height_mm)
                      const clamped = Math.min(range.max, Math.max(range.min, Math.round(z)))
                      syncPending({ z: clamped })
                      setZStatus({ source: label, fromZ: pending.z, requestedZ: z, allowedZ: clamped, block: null })
                    }}
                    status={zStatus}
                    pending={false}
                    onCommit={() => setZStatus(null)}
                    onCancel={cancelHeight}
                    interiorHeightMm={interior.height_mm}
                    boxHeightMm={pending.height_mm}
                    hint="高度只做几何预检；承重与客户规则由服务端 Validator 裁决"
                  />,
                }]}
              />
              <Space size={4} wrap style={{ marginTop: 6 }}>
                <Button size="small" data-testid="pending-gravity" onClick={gravityPending}>
                  重力落位（落到支撑面）
                </Button>
                <Button size="small" data-testid="pending-rotate" onClick={turnPending}>
                  旋转 90°
                </Button>
              </Space>
              <Divider style={{ margin: '8px 0' }} />
              <Space size={4} wrap>
                <Button size="small" type="primary" loading={committing}
                  data-testid="pending-confirm" onClick={() => void commitPending()}>
                  确认落位（服务端复核）
                </Button>
                <Button size="small" danger data-testid="pending-cancel" onClick={cancelPending}>
                  取消放置（货物回池）
                </Button>
              </Space>
            </Card>
          )}

          {/* 人工模式下坐标/旋转/验证由父组件的右侧面板统一负责，避免两套编辑器打架 */}
          {mode === 'edit' && selected && !manualMode && selected.cargo_id !== pending?.cargo_id && (
            <Card size="small" title="人工调整（草稿）" style={{ marginBottom: 8 }}>
              <Paragraph type="secondary" style={{ fontSize: 11 }}>
                调整仅改本地草稿；保存合规方案前必须重新验证通过。
              </Paragraph>
              {(['x', 'y', 'z'] as const).map((axis) => (
                <div key={axis} style={{ marginBottom: 6 }}>
                  <Text style={{ fontSize: 12 }}>{axis.toUpperCase()} (mm)：</Text>
                  <InputNumber size="small" value={selected[axis]}
                    onChange={(v) => changeSelected({ [axis]: Number(v ?? 0) })} />
                </div>
              ))}
              {/* 人工直摆：实验室同款高度面板（Q/E、步长、滑块、绝对高度）。
                  与相机无关，解决「屏幕/Z 手柄在俯视下退化就调不了高度」的问题。
                  调整只改预览，点「确认」才写入草稿，再走下方服务端复核提交。 */}
              {placementAssist && (
                <>
                  <Divider style={{ margin: '8px 0' }} />
                  <ZAxisController
                    currentZ={zPending?.id === selected.cargo_id ? zPending.z : Number(selected.z ?? 0)}
                    range={geometricZRange(interior.height_mm, Number(selected.height_mm ?? 0))}
                    step={zStep}
                    onStepChange={setZStep}
                    onNudge={(dz, label) => {
                      const base = zPending?.id === selected.cargo_id ? zPending.z : Number(selected.z ?? 0)
                      applyHeightPreview(base + dz, label)
                    }}
                    onSetAbsolute={(z, label) => applyHeightPreview(z, label)}
                    status={zStatus}
                    pending={zPending?.id === selected.cargo_id}
                    onCommit={commitHeight}
                    onCancel={cancelHeight}
                    interiorHeightMm={interior.height_mm}
                    boxHeightMm={Number(selected.height_mm ?? 0)}
                    hint="高度只做几何预检；承重与客户规则由服务端 Validator 裁决"
                  />
                </>
              )}
              <Button size="small" style={{ marginTop: 4 }}
                onClick={() => changeSelected({ rotated: !selected.rotated })}>
                旋转 90°（交换长宽）
              </Button>
              {onMoveCargo && (
                <>
                  <Divider style={{ margin: '8px 0' }} />
                  <Paragraph type="secondary" style={{ fontSize: 11, marginBottom: 4 }}>
                    改完坐标/旋转后提交给服务端：由服务端重算支撑、跑独立 Validator，
                    通过才追加版本；被拒绝则正式方案一个字都不改。
                  </Paragraph>
                  {(slotOptions?.length ?? 0) > 1 && (
                    <div style={{ marginBottom: 6 }}>
                      <Text style={{ fontSize: 12 }}>目标柜位：</Text>
                      <span data-testid="target-slot-select">
                        <Select size="small" style={{ width: 150 }} value={targetSlot}
                          onChange={(v) => setTargetSlot(Number(v))}
                          options={(slotOptions ?? []).map((o) => ({
                            value: o.slot, label: o.label }))} />
                      </span>
                      {targetSlot !== (currentSlot ?? 0) && (
                        <Tag color="orange" style={{ marginLeft: 6 }}>跨柜移动</Tag>
                      )}
                    </div>
                  )}
                  <Button size="small" type="primary" loading={moving} block
                    data-testid={`commit-move-${selected.cargo_id}`}
                    onClick={() => void commitMove()}>
                    {targetSlot === (currentSlot ?? 0) ? '提交位姿调整（服务端复核）' : '跨柜移动（服务端原子写入）'}
                  </Button>
                </>
              )}
            </Card>
          )}

          <Card size="small" title="编辑历史">
            <Space size={4}>
              <Button size="small" disabled={mode !== 'edit' || !undo.length} onClick={doUndo}>撤销</Button>
              <Button size="small" disabled={mode !== 'edit' || !redo.length} onClick={doRedo}>重做</Button>
              <Button size="small" type="primary" disabled={mode !== 'edit'} onClick={() => void runRevalidate()}>重新验证</Button>
            </Space>
            {reval && (
              <Alert style={{ marginTop: 8 }} type={reval.status === 'FEASIBLE' ? 'success' : reval.status === 'INFEASIBLE' ? 'error' : 'warning'}
                showIcon message={`复验：${reval.status}`} description={reval.message} />
            )}
          </Card>
        </Col>
          )
          return inspectorSlot ? createPortal(inspectorCards, inspectorSlot) : inspectorCards
        })()}
      </Row>
      <Paragraph type="secondary" style={{ fontSize: 11, marginTop: 8, marginBottom: 0 }}>
        说明：摄像机视角、图层、剖切、隐藏均为纯观察数据，不改变货物位置，也不进入正式方案 hash。
        空间状态由后端基于正式落位与 EMS 空腔判定；空白像素在缺少空腔覆盖时显示「未知」，不会显示为通过。
      </Paragraph>
    </Card>
  )
})

export default LoadingWorkbench3D
