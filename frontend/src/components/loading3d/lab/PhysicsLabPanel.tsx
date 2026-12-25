/**
 * 三维物理操控实验室（实验模式）
 *
 * 与正式人工装箱的关系：**并列，不是改造**。正式流程照旧走 Plan + Validator；
 * 这里拿到一份快照拷贝，在内存里做游戏式操控，退出即丢弃。
 *
 * 三条不妥协：
 *   1. 抓起前先做空间准入。没有位置就不让进场景，不创建可提交对象。
 *   2. 移动中始终有碰撞与边界约束（分轴 Swept），关掉吸附也不关碰撞。
 *   3. 松手先自由落体到**首次几何接触**，再谈支撑。几何能碰 ≠ 业务能承。
 *
 * 三维渲染复用 `SceneEngine`（同一个引擎类，不新建第二套），只为它提供一套
 * 实验控制器：Pointer 抓取 → 射线平面求交 → 约束移动 → 预览 → 落体。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useDockSlots, type DockSlotKey } from '../../workstation/v561/dockSlots'
import {
  Alert, Button, Card, Col, Divider, Empty, InputNumber, Row, Segmented, Select, Space, Statistic, Switch, Table, Tag, Tooltip, Typography, message,
} from 'antd'
import { SceneEngine } from '../SceneEngine'
import type { ContainerInterior, Placement3D } from '../SceneEngine'
import { checkPose } from '../poseCheck'
import { occupancy } from '../coords'
import { LABEL_MODE_LABEL, type LabelMode } from '../cargoLabels'
import {
  contactsOf, firstContactZ, moveWithConstraints, resolveSnap,
  seatOnSupportBelow, simulateFall, snapCandidates, supportBelow,
  type LabBox, type LabInterior, type SeatOutcome, type SnapActive,
} from './labMath'
import { applyCascade, cascadeAfterRemoval, type CascadeMove, type CascadeResult } from './labGravity'
import { planLiftAndPlace, type LiftPlan } from './smartLift'
import ZAxisController, { type ZStatusView } from './ZAxisController'
import {
  DEFAULT_Z_STEP_MM, Z_COARSE_STEP_MM, geometricZRange, zBlockOf,
  type ZStepMm,
} from './zAxis'
import {
  AXIS_PROBE_MM, axisDeltaMm, classifyAxisProjection,
  type AxisProjection, type ProjectionGrade,
} from './zProjection'
import { normalizeGizmoMode, SCREEN_MODE, type ManipulationMode } from './manipulationModes'

/**
 * 级联卡片要展示的结果。
 *
 * `kind` 区分两种触发：`remove`（抽出柜内货物 / 移到暂存区 / 移回待装栏）与
 * `move`（在柜内从 A 点挪到 B 点）。两者跑的是同一个 `cascadeAfterRemoval`，
 * 但用户看到的原因不同——"抽出"是货走了，"移走"是货挪了位置，压在它上面的
 * 货一样会失去支撑。文案必须分开，否则用户会以为系统把货删了。
 */
type CascadeView = { removedId: string; result: CascadeResult; kind?: 'remove' | 'move' }
import { precheckSpace, precheckLabel, type PrecheckResult } from './spacePrecheck'
import {
  canRedo, canUndo, clearSession, commitPlacement, createLabSession, movePlacement, moveStaged, redoSession,
  refreshPool, reserveCargo, resetSession, returnCargo, selectCargo, snapshotOf, stageOut, stagedToCargo,
  undoSession,
  type LabCargo, type LabPlacement, type LabSession,
} from './labSession'
import {
  clampToStaging, countZones, resolveStagingPlacement,
  stagingAreaM2, stagingFrameFor, stagingFreeSlots,
  stagedFitsAt, stagedLayerStep, stagedOverlaps, stagedSupportRatio,
  stagedWorldPose, workspaceZoneOf, unboundedZoneOf,
  STAGING_HARD_MAX_DEPTH_MM, STAGING_HARD_MAX_SPAN_MM,
  type LabStaged, type StagingFrame,
} from './labStaging'
import { resolveEntryPose, resolveFlushPose } from './labEntry'
import {
  clampManualPose, gravitySettlePose, manualGeometricVerdict, manualLanding, manualReleaseDecision,
  settledLanding,
  type GravityState,
} from './manualFreePlacement'
import {
  evaluatePose, planAutoPlacement,
  type AutoCandidate, type AutoPlacementPlan, type Pose3,
} from './autoPlacement'
import {
  businessDisplay, codeLabel, labLayoutSignature, supportThresholdOf,
  type LabBusinessVerdict,
} from './labBusiness'
import { buildSpatialInfo, type SpatialInfo } from './labSpatialInfo'
import { buildLabExport, downloadBlob, downloadLabExport, labPdfFilename, type LabPdfRequest } from './labExport'
import CargoPoolPanel from './CargoPoolPanel'
import {
  exportLabPdf, validateLabLayout, saveLabDraft, listLabDrafts, restoreLabDraft,
  deleteLabDraft, type LabDraftSummary,
} from '../../../api/simplePacking'
import { toDraftSnapshot, fromDraftSnapshot, draftConflictMessage } from './labDraft'
import ReportNameField from '../../ReportNameField'
import { motionProbe } from '../../../design/motion'
import './labWorkstation.css'

const { Text, Paragraph } = Typography

const SNAP_ENTER_MM = 10
const SNAP_EXIT_MM = 24
const FALL_STEP_MS = 8
const HEIGHT_STEP_MM = Z_COARSE_STEP_MM
/**
 * 单击 vs 拖拽的判定阈值（px）。
 *
 * 没有这个阈值，`pointerdown` 就等于"抓起"，而人手按下鼠标几乎必然产生
 * 几像素位移，于是"点一下看属性"会变成"抓起并自动落位"。阈值以内的移动
 * 一律当单击处理。
 */
const DRAG_THRESHOLD_PX = 4
/**
 * 画布点选容差（px）：画布按下即抓起，真实鼠标点击常带 2~5px 抖动。
 * 位移小于该容差时只更新选中态，不改写货物 XYZ（V5.6.2 纠偏 · 坐标异常 A）。
 */
const SCENE_CLICK_SLOP_PX = 6
/**
 * 落位时"对齐下方顶面"允许的最大横向位移（mm）。
 *
 * 为什么需要它：客户口径要求支撑率 100%。两件**同规格**的货叠二层，只要横向
 * 错开 20 mm，底面就有 20 mm 悬空 → 支撑率 98%，判"支撑不足"。而鼠标放同一
 * 尺寸的两个箱子，错开几十毫米是常态，斜视角下还看不出区别。
 *
 * 80 mm ≈ 一件 1200 mm 货的 6.7%：仍属"手放歪了"的范围，再大就不是对齐而是
 * 替用户挪货了。超出即明确拒绝，不做暗改。
 */
const SEAT_TOL_MM = 80

type Props = {
  interior: { code?: string; length_mm: number; width_mm: number; height_mm: number; door_height_mm?: number }
  slot: number
  coords: Array<Record<string, unknown>>
  packages: Array<Record<string, unknown>>
  /** 正式方案 id：业务校验要针对"当前这一版"跑，不能拿本地默认值。 */
  planId: string
  /** 进入实验那一刻的 plan_hash：服务端据此判断实验会话是否过期。 */
  planHash: string
  /** 方案 revision：草稿保存/恢复据此检测跨版本覆盖。 */
  planRevision?: number | null
  /**
   * 货物清单来源提醒（null = 清单与方案同源，不必提醒）。
   *
   * 实验室的清单只认 Plan 快照的 `cargo_packages`；页面解析结果可能来自另一份
   * Excel，两者不同源时服务端业务校验必然只能给"未知"。原因必须写在屏幕上，
   * 否则用户会把它读成"系统算错了"。
   */
  cargoSourceNote?: string | null
  /**
   * 清单不同源时，「用当前箱单新建方案」为什么点不了；null = 可以点。
   *
   * 新建方案要服务端认可那份解析会话，前端不能拿兜里的货物清单硬造一个方案。
   * 条件不满足就把按钮换成一句原因，而不是让用户点下去才吃 422。
   */
  rebuildBlockedReason?: string | null
  /** 正在新建方案（按钮 loading）。 */
  rebuilding?: boolean
  /** 按页面当前箱单新建方案并重新进入实验；由外层负责做完这两步。 */
  onRebuildFromCurrent?: () => void | Promise<void>
  onExit: () => void
  /** 工作站共享会话：传入后实验状态不再随面板卸载而丢失。 */
  session?: LabSession
  onSessionChange?: (session: LabSession) => void
  manipMode?: ManipulationMode | null
  onManipModeChange?: (mode: ManipulationMode | null) => void
  /** 拖拽事务进行中/结束：父组件据此安全阻止模式切换。 */
  onActiveChange?: (active: boolean) => void
  /** 工作站共享的“当前选中货物”；未接入共享层的旧调用方仍用内部状态。 */
  selectedId?: string | null
  onSelectedIdChange?: (id: string | null) => void
  /**
   * V4.1 统一三维工作台：嵌入唯一产品壳层的主工作区。
   * 只改变外框呈现与标题口径，不改变任何实验会话/物理语义。
   */
  embedded?: boolean
  /** 注入左 Cargo Dock 的额外内容（箱单上传、识别结果、手动添加）。 */
  dockExtra?: ReactNode
  /** 注入右 Inspector 顶部的额外内容（集装箱配置、求解参数、质量关卡）。 */
  inspectorExtra?: ReactNode
}

function toLabBox(p: LabPlacement): LabBox {
  return { id: p.id, x: p.x, y: p.y, z: p.z,
    length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm }
}

function toRenderable(p: LabPlacement): Placement3D {
  return {
    cargo_id: p.id, x: p.x, y: p.y, z: p.z,
    length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
    rotated: p.rotated,
  }
}

/** 允许朝向：默认只允许原朝向；`canRotate` 的货物再加一个 90° 水平旋转。 */
function orientationsOf(c: LabCargo) {
  const base = {
    length_mm: c.length_mm, width_mm: c.width_mm, height_mm: c.height_mm, rotated: false,
  }
  if (!c.canRotate || Math.abs(c.length_mm - c.width_mm) < 1) return [base]
  return [base, {
    length_mm: c.width_mm, width_mm: c.length_mm, height_mm: c.height_mm, rotated: true,
  }]
}

/** Gate VIS-1.2：拖动中的三段读数（探针也读它，必须与渲染同源）。 */
type GizmoFeedback = {
  id: string
  mode: string
  current: { x: number; y: number; z: number }
  /** 手柄意图 raw（未经 Swept），只用于区分"拖到哪"。 */
  target: { x: number; y: number; z: number }
  /** 紫色实体真实预览位姿 g.last（Swept 后），与 landing 同源。 */
  candidate: { x: number; y: number; z: number }
  delta: { dx: number; dy: number; dz: number }
  landing: { x: number; y: number; z: number } | null
  /** 绿色框是否通过 checkPose；false 时不画绿框，绝不伪造通过态。 */
  landingValid: boolean
  /** 目标版本；同一次 pointermove / 高度调整都会递增，旧预测不得覆盖。 */
  revision: number
  blocked: boolean
}

export default function PhysicsLabPanel({
  interior, slot, coords, packages, planId, planHash, planRevision, cargoSourceNote,
  rebuildBlockedReason, rebuilding, onRebuildFromCurrent, onExit,
  session: controlledSession, onSessionChange,
  manipMode: controlledManipMode, onManipModeChange, onActiveChange,
  selectedId: controlledSelectedId, onSelectedIdChange,
  embedded = false, dockExtra, inspectorExtra,
}: Props) {
  const hostRef = useRef<HTMLDivElement | null>(null)
  const engineRef = useRef<SceneEngine | null>(null)
  const heldRef = useRef<{
    mode: 'new' | 'move' | 'staging'
    cargo: LabCargo
    box: LabPlacement
    origin?: LabPlacement
    /** 从暂存区抓起时，原暂存位姿（失败要能放回原处）。 */
    fromStaged?: LabStaged
    grab: { x: number; y: number }
    offset: { x: number; y: number }
    z: number
    snap: SnapActive
    /** 本次拖拽的起点是否已经与别人重叠（决定要不要走"自由跟随"）。 */
    startOverlapped?: boolean
  } | null>(null)
  const rafRef = useRef<number>(0)
  /**
   * 释放后的重力沉降动画会话（一次释放只允许一次提交）。
   * token 用来作废"已被取消/会话已切换"的旧 rAF 回调；finish 用于立即结束动画。
   */
  const fallRef = useRef<{ token: number; id: string; finish: () => void } | null>(null)
  const fallTokenRef = useRef(0)
  const poseTickRef = useRef<number>(0)
  const lastPointer = useRef<{ clientX: number; clientY: number }>({ clientX: 0, clientY: 0 })
  /**
   * 从暂存区拖回柜内时，当前已自动套用的"目标层货物"id。
   * 只在射线命中的目标货**变化**时重设 Z，避免用户按 Q/E 或改高度面板之后，
   * 下一次 pointermove 又把手动高度拽回目标货顶面。每次 beginHold 重置。
   */
  const autoTopIdRef = useRef<string | null>(null)
  /**
   * 货物池行拖拽会话：按下时只登记，移动超过阈值才置 active。
   * `enteredCanvas` 决定"在画布外松手"是**取消**（从没拖进工作台）
   * 还是**保持悬浮**（已经在工作台里，用户只是去点 Z 输入框）。
   */
  const rowDragRef = useRef<{
    id: string; startX: number; startY: number; pointerId: number
    active: boolean; enteredCanvas: boolean
  } | null>(null)
  /** 画布内拖拽（已放置货物重新摆放）是否仍在进行。 */
  const sceneDragRef = useRef(false)
  const sceneGrabStartRef = useRef<{ x: number; y: number } | null>(null)
  /**
   * RC-1 阶段五：当前由拖拽会话持有的 pointer capture 元素。
   * 只有它的 lostpointercapture 才算"拖拽被系统中断"。Z 轴按钮等 UI 控件
   * 也会为长按自行 setPointerCapture，松手时同样冒泡 lostpointercapture；
   * 若不按元素区分，点一次 ▲ 就会把悬浮中的货物误判成"指针捕获丢失"而取消。
   */
  const dragCaptureElRef = useRef<HTMLElement | null>(null)
  const selectedRef = useRef<string | null>(null)
  const dragPhaseRef = useRef<'idle' | 'dragging' | 'floating'>('idle')
  /**
   * 工作站共享拖拽事务的三类真实来源：货物池/场景拖拽、Gizmo 拖动、
   * 释放后的重力沉降。只有三者都空闲，父组件才允许在同一帧切换模式。
   */
  const [gizmoActive, setGizmoActive] = useState(false)
  const [fallActive, setFallActive] = useState(false)
  const [engineSeq, setEngineSeq] = useState(0)
  /** 用户自填的报告名：只影响导出文件名与页眉「报告名称」，实验编号仍是 plan_id。 */
  const [reportName, setReportName] = useState('')
  /** Gate V4.1-D：实验室草稿列表与保存/恢复状态。 */
  const [drafts, setDrafts] = useState<LabDraftSummary[]>([])
  const [draftLabel, setDraftLabel] = useState('')
  const [draftSaving, setDraftSaving] = useState(false)
  const [draftMsg, setDraftMsg] = useState<{ kind: 'ok' | 'warn' | 'error'; text: string } | null>(null)

  const [internalSession, internalSetSession] = useState<LabSession>(() => createLabSession({
    id: `lab-${Date.now()}`,
    slot,
    code: String(interior.code ?? ''),
    interior: { length_mm: interior.length_mm, width_mm: interior.width_mm, height_mm: interior.height_mm },
    coords,
    packages,
  }))
  // 工作站共享会话优先；未接入共享层的旧调用方仍走原来的内部 state。
  const session = controlledSession ?? internalSession
  const setSession = useCallback((value: LabSession | ((prev: LabSession) => LabSession)) => {
    // 同一事件内可能连续 setSession（例如 finalize 提交布局后紧接 selectById 只改选中态）。
    // 受控模式下不能用渲染帧的 controlledSession 解析函数式更新：那会把刚提交的会话
    // 覆盖回提交前的旧快照。以同步维护的 sessionRef 为基准，保证链式更新单调前进。
    const base = sessionRef.current ?? controlledSession ?? internalSession;
    const next: LabSession = typeof value === 'function' ? value(base) : value;
    sessionRef.current = next;
    if (!controlledSession) {
      internalSetSession(next)
      return
    }
    onSessionChange?.(next)
  }, [controlledSession, internalSession, onSessionChange])
  const [snapOn, setSnapOn] = useState(true)
  /**
   * P3.1 · 搬运模式（默认 = 人工自由摆放）。
   *
   * · `free`（人工自由摆放，默认）：拖动路径**不**做中间货物拦截，预览可以
   *   穿过既存货物占据的空间；松开鼠标时只检查最终位置（重叠/越界拒绝并
   *   回滚，合法则进入提交链）。保留 XYZ 操纵器、抬升、旋转、数值微调。
   * · `physical`（物理搬运模式，需显式切换）：保留原有 Swept 路径碰撞、
   *   自动对位/重力落位与支撑门槛；该模式绝不受人工自由摆放影响。
   *
   * 旧版默认 `physical`，导致柜内货物被别的货挡住时怎么拖都到不了后面的
   * 空位（P0 缺陷）。新键 `v563.placementMode` 不复用旧键，避免旧浏览器里
   * 保存的 `'false'` 把默认值悄悄改回物理模式。
   */
  const FREE_MODE_KEY = 'v563.placementMode'
  const readStoredFreeMode = (): boolean => {
    try {
      return localStorage.getItem(FREE_MODE_KEY) !== 'physical'
    } catch { /* ignore */ }
    return true
  }
  const [freeMode, setFreeMode] = useState<boolean>(readStoredFreeMode)
  const freeModeRef = useRef(freeMode)
  const applyFreeMode = useCallback((next: boolean) => {
    setFreeMode(next)
    freeModeRef.current = next
    try { localStorage.setItem(FREE_MODE_KEY, next ? 'free' : 'physical') } catch { /* ignore */ }
  }, [])
  const [gravityState, setGravityState] = useState<GravityState>('GRAVITY_SETTLED')
  const gravityStateRef = useRef<GravityState>('GRAVITY_SETTLED')
  const manipModeRef = useRef<ManipulationMode | null>(null)
  /** 松手时是否自动对齐下方顶面（叠二层的主要入口）。 */
  const [seatOnDrop, setSeatOnDrop] = useState(true)
  /**
   * 人工设定的承载率（0..1）。null = 跟随服务端/客户口径。
   *
   * 这是**实验内的临时口径**：用户明确要求"我可以自己规定承载率"。它只影响
   * 实验室的落位判定，服务端 Validator 仍按客户规则跑，两者必须同时显示，
   * 不允许把人工放宽说成"客户规则通过了"。
   */
  const [supportPct, setSupportPct] = useState<number | null>(null)
  const seatRef = useRef(true)
  const pctRef = useRef<number | null>(null)
  /** 标签模式的最新值：引擎重建时要用它恢复显示，不能读渲染期的 state。 */
  const labelModeRef = useRef<LabelMode>('all')
  /** 悬浮中读到的下方支撑（每 80ms 刷新一次，只用于显示）。 */
  const [supportHint, setSupportHint] = useState<{ id: string; top: number; ratio: number } | null>(null)
  const [heldPose, setHeldPose] = useState<{ id: string; x: number; y: number; z: number } | null>(null)
  /**
   * Gate M1-A · Z 轴高度控制的状态。
   *
   * `zStep` 是用户选的微调步长（1/5/10/25/50mm）；`zStatus` 记录**最近一次**
   * 高度请求的 请求值 / 实际可达值 / 阻挡原因，供高度面板区分"我要 1500"
   * 和"实际到 1420"。`zPending` 是已落位货物的**未提交预览**：调整先预览，
   * 点"确认"才走 commitNumericXYZ 提交一次事务（一次撤销回到操作前）。
   */
  const [zStep, setZStep] = useState<ZStepMm>(DEFAULT_Z_STEP_MM)
  const [zStatus, setZStatus] = useState<ZStatusView | null>(null)
  const zStatusRef = useRef<ZStatusView | null>(null)
  type ZPending = {
    id: string; fromZ: number; z: number; requestedZ: number
    block: { limit: 'TOP' | 'BOTTOM' | 'CARGO'; byId: string | null } | null
  }
  const [zPending, setZPending] = useState<ZPending | null>(null)
  /** 长按/连点会在同一帧序列里连续调用，state 读到的可能是旧值，必须走 ref。 */
  const zPendingRef = useRef<ZPending | null>(null)
  /** 退化提示只提示一次/一次拖拽，避免每帧刷状态栏。 */
  const zDegenerateRef = useRef(false)
  /** Shift+滚轮的迁移提示只弹一次：每滚一下就刷状态栏会让画布读数不可读。 */
  const shiftWheelNoticeRef = useRef(false)
  /** 抓取点相对货物包围盒原点的偏移：证明"抓哪儿就是哪儿"，不会跳回中心。 */
  const [grabOffset, setGrabOffset] = useState<{ x: number; y: number } | null>(null)
  /** 货物池要跟着高亮/滚动的包装 id：手里那件，或刚从场景点中的已放置货物。 */
  const [focusId, setFocusId] = useState<string | null>(null)
  /** 仅被选中（单击过、还没拖）的包装：与"手上那件"是两件事。 */
  const [internalSelectedId, internalSetSelectedId] = useState<string | null>(null)
  const selectedId = controlledSelectedId !== undefined ? controlledSelectedId : internalSelectedId
  const setSelectedId = useCallback((id: string | null) => {
    if (controlledSelectedId === undefined) {
      internalSetSelectedId(id)
      return
    }
    onSelectedIdChange?.(id)
  }, [controlledSelectedId, onSelectedIdChange])
  const [dragPhase, setDragPhase] = useState<'idle' | 'dragging' | 'floating'>('idle')
  const interactionActive = dragPhase !== 'idle' || gizmoActive || fallActive
  useEffect(() => {
    onActiveChange?.(interactionActive)
  }, [interactionActive, onActiveChange])
  useEffect(() => () => { onActiveChange?.(false) }, [onActiveChange])
  /**
   * 标签显示模式（任务书 §2.3）。默认全部货名——用户不该再靠悬停猜货名。
   * 只是显示开关：不改任何布局、不进 Plan、不影响拾取。
   */
  const [labelMode, setLabelMode] = useState<LabelMode>('all')
  /** Stage 2 视觉辅助开关：off=关闭；selected=仅选中货物（默认）；all=常显柜体框。 */
  const [visualAidMode, setVisualAidMode] = useState<'off' | 'selected' | 'all'>('selected')
  const visualAidModeRef = useRef<'off' | 'selected' | 'all'>('selected')
  visualAidModeRef.current = visualAidMode
  const spatialInfoRef = useRef<SpatialInfo | null>(null)
  /**
   * 最近一次"抽出 + 级联"的结果（任务书 §4.6）。
   *
   * 与 `landed` 分开：landed 是"落了一件货"，这里是"抽走了一件、牵连了几件"。
   * 只用于展示与验收读取，不参与任何判定。
   */
  const [cascade, setCascade] = useState<CascadeView | null>(null)
  /** 指针是否停在待装栏回收区上（拖拽中显示可接收态）。 */
  const [overPool, setOverPool] = useState(false)
  const overPoolRef = useRef(false)
  const poolDropRef = useRef<HTMLDivElement | null>(null)
  const [status, setStatus] = useState<{ tone: 'ok' | 'warn' | 'bad' | 'idle'; text: string; detail?: string }>(
    { tone: 'idle', text: '单击货物池里的行只会选中；按住并按出去拖，才会抓起模型' })
  const [prechecks, setPrechecks] = useState<Record<string, PrecheckResult>>({})
  // Smart Lift & Place：目标 XY + 规划结果（只存预览，确认前不写 session/Plan）。
  const [liftTarget, setLiftTarget] = useState<{ x: number; y: number }>({ x: 0, y: 0 })
  const [liftPlan, setLiftPlan] = useState<LiftPlan | null>(null)
  // Gate Z3-A：统一可见 Gizmo 的操控模式（null=不显示）。
  const [internalManipMode, internalSetManipMode] = useState<ManipulationMode | null>(null)
  // P3.1：调整方式收敛为唯一的「屏幕」Gizmo；外部即使传入历史模式也归一为 screen。
  const rawManipMode = controlledManipMode !== undefined ? controlledManipMode : internalManipMode
  const manipMode = normalizeGizmoMode(rawManipMode)
  const setManipMode = useCallback((mode: ManipulationMode | null) => {
    const next = normalizeGizmoMode(mode)
    if (controlledManipMode === undefined) {
      internalSetManipMode(next)
      return
    }
    onManipModeChange?.(next)
  }, [controlledManipMode, onManipModeChange])
  /** Gizmo 拖动中的只读坐标显示（独立于 heldPose，避免拖动时重建 Gizmo）。 */
  const [gizmoPose, setGizmoPose] = useState<
    { id: string; x: number; y: number; z: number } | null>(null)
  /**
   * Gate VIS-1.2：SCREEN 拖动的三段高度/位移读数。
   * current=按下前业务位姿；target=三维候选（未经 Swept 夹紧）；
   * landing=按目标 X/Y 沉降后的预计落位（只在可可靠计算时给出）。
   * 三者严格分开，绝不把"目标高度"和"预计落位高度"混成一个数字。
   */
  const [gizmoFeedback, setGizmoFeedback] = useState<GizmoFeedback | null>(null)
  /** 探针专用：probe 的注册 effect 不随 gizmoFeedback 重建，必须读实时 ref。 */
  const gizmoFeedbackRef = useRef<GizmoFeedback | null>(null)
  const putGizmoFeedback = useCallback((v: GizmoFeedback | null) => {
    gizmoFeedbackRef.current = v
    setGizmoFeedback(v)
  }, [])
  /**
   * Gate AUTO-PLACE-1.1：释放后原候选不成立时的只读推荐（等待用户确认）。
   *
   * 三种坐标各存各的：`pending.target` 是手柄意图换算值，只展示；
   * `pending.plan.swept` 是真实货物候选 AABB；`candidate.pose` 是 checkPose
   * 通过的推荐落位。推荐期间不写 LabSession、不移动其它货。
   */
  type AutoPending = {
    id: string
    mode: string
    origin: Pose3
    rawTarget: Pose3
    swept: Pose3
    blocked: Array<{ axis: string; dir: number; byId: string | null }>
    plan: AutoPlacementPlan
  }
  const [autoPending, setAutoPending] = useState<AutoPending | null>(null)
  const autoPendingRef = useRef<AutoPending | null>(null)
  const autoCancelRef = useRef(false)
  /** Gizmo 拖动会话：拖动中逐帧只更新预览，松手一次性提交事务。 */
  const gizmoDragRef = useRef<{
    id: string
    mode: 'x' | 'y' | 'z' | 'xy' | 'xz' | 'yz' | 'screen'
    origin: { x: number; y: number; z: number }
    /**
     * 按下瞬间的指针坐标 —— 拖动的**固定起点**。
     *
     * Gate Z7 实测缺陷 V1：旧实现每次只算 `lastPointer → 当前` 的帧间增量，
     * 却把它加到固定的 origin 上。后果是同样 120px 的位移，1 步得 1450mm、
     * 12 步只得 163mm、30 步只剩 65mm —— 位移被指针事件频率除掉了。
     * 现在一律从 originPointer 算「累计位移」，与步数无关。
     */
    originPointer: { clientX: number; clientY: number }
    /** 单轴拖动的固定标尺（按下时快照，全程复用，中途不换算法）。 */
    spec: AxisProjection | null
    lastPointer: { clientX: number; clientY: number }
    /** 未经 Swept 夹紧的原始目标位姿：用来识别"拖到箱外"而不是"贴着内壁停下"。 */
    raw: { x: number; y: number; z: number }
    last: { x: number; y: number; z: number }
    /** 最近一帧预览的 Swept 阻挡：松手时目标已被夹到可达位，必须靠它才看得出"曾受阻"。 */
    lastBlocked: Array<{ axis: 'x' | 'y' | 'z'; dir: number; byId: string | null }>
    moved: boolean
    pointerId: number
    /**
     * STACK-LIFT V1.1 P0-1：拖动期间由高度面板/键盘累积的 Z 偏移（相对 origin.z）。
     * 与指针位移正交叠加：raw.z = origin.z + 指针 dz + heightAdjustMm。
     * 这样下一次 pointermove 从固定 origin 重算时不会把面板高度冲掉（任务书 §3.4）。
     */
    heightAdjustMm: number
    /**
     * STACK-LINK V1.2：目标版本。pointermove / 高度调整都递增，
     * 绿色预测必须携带同一版本才允许写帧对象，防止旧预测覆盖新结果。
     */
    revision: number
  } | null>(null)
  /**
   * Gate VIS-1.1：最近一次 Gizmo 释放的完整判定链（只读探针，不参与判定）。
   * XY-7 的 SCREEN 异常必须靠它区分"坐标映射错 / 没沉降 / 支撑识别错"。
   */
  const lastGizmoRef = useRef<{
    mode: string
    /** STACK-LINK：释放时的目标版本，用于与绿色预览做同版本核对。 */
    revision: number | null
    previewRevision: number | null
    revisionMatches: boolean
    origin: { x: number; y: number; z: number }
    candidate: { x: number; y: number; z: number }
    swept: { x: number; y: number; z: number }
    blocked: Array<{ axis: string; dir: number; byId: string | null }>
    screenProbe: unknown
    settle: { called: boolean; firstContact: { z: number; byId: string | null } | null;
      z: number; byId: string | null } | null
    verdict: { ok: boolean; message: string; unsupported: boolean;
      supportRatio: number; overlaps: string[]; outOfBounds: string[] }
    /** AUTO-PLACE-1.1：只读，记录边界判定用的是真实货物候选 AABB 而非手柄。 */
    autoPlacement?: {
      status: string
      handleBounds: string[]
      cargoBounds: string[]
      checked: number
      elapsedMs: number
      candidates: Array<{ pose: Pose3; distanceMm: number; verticalMm: number;
        supportRatio: number; needsSmartLift: boolean; reason: string }>
    } | null
    outcome: 'COMMITTED' | 'ROLLED_BACK' | 'CANCELLED'
    reason: string
  } | null>(null)
  const [landed, setLanded] = useState<LabPlacement | null>(null)
  const landedRef = useRef<LabPlacement | null>(null)
  /**
   * 最近一次落位**尝试**的结论（含失败后已退回池的那次）。
   *
   * `landed` 是"当前留在布局里的那一件"，失败会立刻被清空；验收要能读到
   * "这次为什么没成"，所以单独留一份。只读，不参与任何判定。
   */
  const lastDropRef = useRef<LabPlacement | null>(null)
  const [busy, setBusy] = useState(false)
  /**
   * PDF 导出进行中。
   *
   * 单独一个状态而不是复用 `busy`：`busy` 管的是落位/校验这类会改布局的操作，
   * 导出是纯只读的。共用会让"导出时不能拖货"这种误伤出现，也会让导出按钮
   * 在落位过程中闪成 loading。
   */
  const [exportingPdf, setExportingPdf] = useState(false)
  /** Gate UI-1：两侧面板折叠（只改布局，不动任何业务状态与拾取）。 */
  const [leftCollapsed, setLeftCollapsed] = useState(false)
  const [rightCollapsed, setRightCollapsed] = useState(false)
  /** 实验元信息（报告名/草稿/来源提醒）折叠。 */
  const [metaCollapsed, setMetaCollapsed] = useState(false)

  /**
   * 柜外操作暂存区几何。
   *
   * Gate 49.3：从 `useMemo` 改成 **state**。暂存区要能按货量自动扩容，扩容结果
   * 必须留在会话里——如果每次渲染都用 `stagingFrameFor()` 重算回小尺寸，下一帧
   * 已暂存的货就会"跑"到区外。
   *
   * 扩容只增不减，且 `originX/originY` 永远不动，所以已暂存货的 `sx/sy`
   * 全程一个数都不变（任务书 §4.1「已有货物不能因为扩容而突然移动」）。
   *
   * 注意它是**另一个坐标系**：暂存货物的 sx/sy 以暂存区左下角为原点，
   * 渲染时才加上 originX/originY。不能拿 sx 直接当柜内 X 用。
   */
  const [stagingFrame, setStagingFrame] = useState<StagingFrame>(() => stagingFrameFor(interior))
  const stagingFrameRef = useRef<StagingFrame>(stagingFrame)
  stagingFrameRef.current = stagingFrame
  /** 本会话扩容次数。探针与验收报告要能证明"确实扩容了"，不靠看截图。 */
  const growCountRef = useRef(0)
  /**
   * 视角：柜内（默认）/ 工作区。
   *
   * 默认柜内——暂存区现在能扩到十几米，把它算进默认取景会把柜子压成一个小方块，
   * 并改掉"画布某比例 = 柜底某处"的既有语义（Gate 49.2 的 4 个回归就是这么来的）。
   */
  const [viewMode, setViewMode] = useState<'container' | 'workspace'>('container')
  const viewModeRef = useRef(viewMode)
  viewModeRef.current = viewMode
  /**
   * 视角是不是"系统自动切过去的"。
   *
   * 用户自己点「工作区」时不能被系统擅自切回柜内；只有"因为货出了柜门才展开、
   * 货又全部回到柜内"这种自动切换才自动收回。
   */
  const autoViewRef = useRef(false)

  /**
   * 货进了暂存区 → 让用户**看得见**它落在哪儿。
   *
   * 柜内视角只框柜体（任务书 §5.1），暂存区整个在画面右下方之外：实测 20GP
   * 下暂存货中心投影到 (1371, 877)，而画布只有 x 621–1158 / y 357–824 ——
   * 既看不见，也点不中（pointerdown 根本没落到 canvas 上，抓取回调不会触发）。
   * 用户看到的是"货拖出柜门就消失了，再也拿不回来"。
   * 所以货第一次进暂存区时自动展开到工作区视角；它全部回到柜内后，如果这次
   * 展开是系统做的，就收回柜内视角。相机只动镜头，不动任何货物坐标。
   */
  const showStagingIfNeeded = useCallback(() => {
    if (viewModeRef.current === 'workspace') return
    autoViewRef.current = true
    setViewMode('workspace')
  }, [])

  /** 暂存区空了：把"系统自动展开"的那次视角收回去（用户手动切的视角不动）。 */
  const restoreViewIfAuto = useCallback(() => {
    if (!autoViewRef.current || viewModeRef.current !== 'workspace') return
    autoViewRef.current = false
    setViewMode('container')
  }, [])
  /** 指针当前是否悬在暂存区上方（拖拽时显示可接收态）。 */
  const [overStaging, setOverStaging] = useState(false)
  const overStagingRef = useRef(false)

  // ---- 业务校验（服务端 Validator，dry-run）--------------------------------
  //
  // 实验里"落地成功"只说明几何与支撑过了。G.W.、层数、客户 HARD 一条都没跑，
  // 所以必须把实验布局送回服务端，用正式 Validator 判一次。三条状态分开显示：
  // 几何 / 物理落地 / 业务可行，任何一个都不能冒充另一个。
  const [business, setBusiness] = useState<LabBusinessVerdict | null>(null)
  const [validating, setValidating] = useState(false)
  const businessEpoch = useRef(0)
  const staleRef = useRef(false)
  const thresholdRef = useRef(1)
  const placementsRef = useRef<LabPlacement[]>([])
  /** 会话整份引用（快照栈长度/撤销可用性只读展示，不参与判定）。 */
  const sessionRef = useRef<LabSession | null>(null)
  const cascadeRef = useRef<CascadeView | null>(null)

  const runBusiness = useCallback(async (placements: LabPlacement[]) => {
    if (!planId) return
    const epoch = ++businessEpoch.current
    setValidating(true)
    try {
      const verdict = await validateLabLayout(planId, {
        slot,
        placements: placements.map((p) => ({
          cargo_id: p.id, x: p.x, y: p.y, z: p.z, rotated: Boolean(p.rotated),
        })),
        expected_plan_hash: planHash,
      })
      if (epoch !== businessEpoch.current) return
      setBusiness(verdict)
      staleRef.current = Boolean(verdict.stale)
      thresholdRef.current = supportThresholdOf(verdict).ratio
    } catch (e) {
      if (epoch !== businessEpoch.current) return
      setBusiness({
        status: 'BUSINESS_UNKNOWN', severity: null,
        reason: 'LAB_VALIDATE_REQUEST_FAILED',
        message: `业务校验请求失败：${(e as Error).message}（结论未知，不等于通过）`,
        hard_error_codes: [], customer_error_codes: [], evidence_codes: [], warning_codes: [],
        findings: [], placed_count: placements.length,
      })
    } finally {
      if (epoch === businessEpoch.current) setValidating(false)
    }
  }, [planId, planHash, slot])

  const interiorLab = useMemo<LabInterior>(() => ({
    length_mm: interior.length_mm, width_mm: interior.width_mm, height_mm: interior.height_mm,
  }), [interior.length_mm, interior.width_mm, interior.height_mm])

  /** P0-3：自由编辑态下柜外视为无限空间（集装箱是唯一边界），正常态沿用 V5.6.1 分区。 */
  const zoneOf = useCallback((frame: StagingFrame, wx: number, wy: number) =>
    freeModeRef.current
      ? unboundedZoneOf(frame, interiorLab, wx, wy)
      : workspaceZoneOf(frame, interiorLab, wx, wy), [interiorLab])

  // ---- Gate V4.1-D: 实验室草稿 -----------------------------------------
  // 草稿是实验室工作副本，不是正式 Plan。每次进入实验拉取该 plan 的草稿列表。
  const refreshDrafts = useCallback(async () => {
    try {
      const res = await listLabDrafts(planId)
      setDrafts(res.drafts ?? [])
    } catch {
      setDrafts([])
    }
  }, [planId])
  useEffect(() => { void refreshDrafts() }, [refreshDrafts])

  const handleSaveDraft = useCallback(async () => {
    setDraftSaving(true)
    setDraftMsg(null)
    try {
      const snap = toDraftSnapshot(session)
      const saved = await saveLabDraft({
        plan_id: planId,
        plan_hash: planHash,
        plan_revision: planRevision ?? null,
        snapshot: snap as unknown as Record<string, unknown>,
        label: draftLabel.trim() || null,
      })
      const identity = saved.identity_at_save
      if (identity && identity.status !== 'CLEAN') {
        setDraftMsg({ kind: 'warn', text: `草稿已存，但源方案身份${
          identity.status === 'CONFLICT' ? '冲突' : '未知'}；恢复将被禁止。${draftConflictMessage(identity)}` })
      } else {
        setDraftMsg({ kind: 'ok', text: `草稿已保存（${saved.updated_at ?? '刚刚'}）。实验草稿不等于正式方案。` })
      }
      setDraftLabel('')
      await refreshDrafts()
    } catch (e) {
      // 保存失败保留当前 session 状态，不覆盖任何操作。
      setDraftMsg({ kind: 'error', text: `草稿保存失败：${(e as Error).message}` })
    } finally {
      setDraftSaving(false)
    }
  }, [session, planId, planHash, planRevision, draftLabel, refreshDrafts])

  const handleRestoreDraft = useCallback(async (draftId: string) => {
    setDraftMsg(null)
    try {
      const res = await restoreLabDraft(draftId)
      if (!res.restore_allowed || !res.snapshot) {
        // 冲突/未知：保留当前 session，只提示，不覆盖。
        setDraftMsg({ kind: 'error', text: draftConflictMessage(res.identity) })
        return
      }
      const restored = fromDraftSnapshot(res.snapshot)
      if (!restored) {
        setDraftMsg({ kind: 'error', text: '草稿快照格式不兼容，未恢复；当前操作已保留。' })
        return
      }
      setSession(restored)
      setDraftMsg({ kind: 'ok', text: `已恢复草稿「${res.label ?? res.id}」。实验草稿不等于正式方案。` })
    } catch (e) {
      setDraftMsg({ kind: 'error', text: `草稿恢复失败：${(e as Error).message}` })
    }
  }, [])

  const handleDeleteDraft = useCallback(async (draftId: string) => {
    try {
      await deleteLabDraft(draftId)
      await refreshDrafts()
    } catch (e) {
      setDraftMsg({ kind: 'error', text: `删除草稿失败：${(e as Error).message}` })
    }
  }, [refreshDrafts])

  // 实验布局指纹：货一挪、柜一换，键就变。空间预检的旧结论必须随之作废，
  // 否则会出现"柜型已切小、预检还说有位置"。
  const layoutSig = useMemo(() => labLayoutSignature({
    code: String(interior.code ?? ''),
    interior: { length_mm: interior.length_mm, width_mm: interior.width_mm, height_mm: interior.height_mm },
    placements: session.placements.map((p) => ({
      id: p.id, x: p.x, y: p.y, z: p.z,
      length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm, rotated: p.rotated,
    })),
  }), [interior.code, interior.length_mm, interior.width_mm, interior.height_mm, session.placements])

  useEffect(() => { placementsRef.current = session.placements }, [session.placements])
  useEffect(() => { sessionRef.current = session }, [session])
  useEffect(() => { cascadeRef.current = cascade }, [cascade])
  useEffect(() => { poolRef.current = session.pool }, [session.pool])
  useEffect(() => { seatRef.current = seatOnDrop }, [seatOnDrop])
  const prevFreeModeRef = useRef(freeMode)
  useEffect(() => {
    freeModeRef.current = freeMode
    if (prevFreeModeRef.current === freeMode) return
    prevFreeModeRef.current = freeMode
    if (freeMode) {
      // 人工自由摆放：默认展示屏幕调整 Gizmo（唯一保留的调整方式）；拖动路径可穿过其他货物，松手校验最终位置。
      setManipMode(SCREEN_MODE)
      setGravityState('MANUAL_FREE')
      setStatus({ tone: 'idle', text: '已切到人工自由摆放：拖动路径可穿过其他货物，松手时校验最终位置；仅显式「重力落位」才执行真实重力' })
    } else {
      // 物理搬运：保留 Swept 路径碰撞、自动对位与重力落位；不静默伪造支撑、不暗改已提交坐标。
      setManipMode(null)
      setGravityState('GRAVITY_SETTLED')
      setStatus({ tone: 'idle', text: '已切到物理搬运模式：拖动路径受 Swept 碰撞约束，松手按自动落位与支撑规则处理' })
    }
  }, [freeMode, setManipMode])
  useEffect(() => { gravityStateRef.current = gravityState }, [gravityState])
  useEffect(() => { manipModeRef.current = manipMode }, [manipMode])
  useEffect(() => { pctRef.current = supportPct }, [supportPct])
  useEffect(() => { landedRef.current = landed }, [landed])

  /**
   * 作废正在进行的释放沉降动画并恢复画面到**已提交会话**（不写 session/历史）。
   * 撤销/重置/清空/取消/失焦/卸载都走这里，避免动画 rAF 在会话已变化后
   * 用旧闭包 `finalize` 提交一次幽灵落位。
   */
  const abortFall = useCallback((reason?: string) => {
    const f = fallRef.current
    if (!f) return false
    fallRef.current = null
    setFallActive(false)
    fallTokenRef.current += 1
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = 0
    }
    const engine = engineRef.current
    const s = sessionRef.current
    if (engine && s) {
      engine.setPlacements(s.placements.map(toRenderable), { showIds: true })
      engine.setStaged(s.staged ?? [])
    }
    if (reason) setStatus({ tone: 'warn', text: `${f.id} ${reason}` })
    return true
  }, [])

  /**
   * 箱单变了就把待装池同步过来。
   *
   * `createLabSession` 只在挂载时读一次 packages。页面上的解析结果会晚到，也
   * 会在「更新箱单列/重新解析」后重新编号 —— 那时池子里已经是新 `package_id`，
   * 会话池里还是旧的，点哪件都回「当前不可取用」。这一步把两边重新对齐。
   */
  const packagesRef = useRef(packages)
  const poolRef = useRef<LabCargo[]>(session.pool)
  /**
   * 箱单指纹：**不能拿数组引用当判据**。上游是
   * `packages={(parsed?.packages ?? [])}`，`?? []` 每次渲染都会造一个新数组，
   * 引用比较会让这个 effect 每帧都跑一遍 setSession（无限重渲染）。
   * 用 id + 三轴拼成的字符串守门，内容真变了才同步。
   */
  const packagesSig = packages.map((raw) => {
    const id = String(raw.package_id ?? raw.cargo_id ?? '')
    return `${id}:${raw.length_mm}x${raw.width_mm}x${raw.height_mm}`
  }).join('|')
  const packagesSigRef = useRef(packagesSig)
  useEffect(() => {
    if (packagesSigRef.current === packagesSig) return
    packagesSigRef.current = packagesSig
    packagesRef.current = packages
    const held = heldRef.current
    setSession((prev) => refreshPool(prev, packages))
    if (!held) {
      setStatus((prev) => (prev.tone === 'bad'
        ? prev
        : { tone: 'idle', text: '箱单已更新，货物池已按最新清单同步', detail: '已放置的货物不受影响' }))
      return
    }
    // 手里那件如果在新箱单里已经不存在，就没法继续摆了：当场取消，不留半个对象。
    const stillThere = packages.some((raw) =>
      String(raw.package_id ?? raw.cargo_id ?? '') === held.box.id)
    if (stillThere) return
    heldRef.current = null
    sceneDragRef.current = false
    engineRef.current?.setDragging(false)
    setGrabOffset(null)
    setHeldPose(null)
    setDragPhase('idle')
    setStatus({ tone: 'warn', text: `${held.box.id} 已不在最新箱单里，本次抓取已取消` })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [packagesSig])

  // 布局一变，之前对某件货"有位置/没位置"的判断就过期了。
  useEffect(() => { setPrechecks({}) }, [layoutSig])

  // 进入实验室先校验一次**初始布局**：正式方案在新柜型下就可能已经不合法，
  // 不能先把违规布局当成合法起点，再让用户在里面继续摆。
  useEffect(() => {
    void runBusiness(placementsRef.current)
    return () => { businessEpoch.current += 1 }
    // 只在进入/换柜/换柜位时重跑；鼠标移动不触发整份校验。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planId, planHash, slot, runBusiness])

  // 引擎生命周期：柜型或柜位变了就重建（换柜子不能沿用旧场景）。
  useEffect(() => {
    const host = hostRef.current
    if (!host) return undefined
    const engine = new SceneEngine(host, {
      length_mm: interior.length_mm,
      width_mm: interior.width_mm,
      height_mm: interior.height_mm,
      door_height_mm: interior.door_height_mm ?? 0,
    } as ContainerInterior)
    engineRef.current = engine
    setEngineSeq((n) => n + 1)
    // 实验场景不画三轴手柄：抓取靠 Pointer 射线，不靠拖箭头。
    engine.setHandles(null)
    // 柜外操作暂存区：只画平台与边框，不产生任何业务对象。
    engine.setStagingFrame(stagingFrameRef.current)
    // 标签模式在**重建引擎时**也要恢复：换柜子会新建引擎，不能掉回"关闭"。
    engine.setLabelMode(labelModeRef.current)
    engine.setVisualAidMode(visualAidModeRef.current)
    return () => {
      fallTokenRef.current += 1
      fallRef.current = null
    setFallActive(false)
      if (rafRef.current) cancelAnimationFrame(rafRef.current)
      engine.dispose()
      engineRef.current = null
    }
  }, [interior.length_mm, interior.width_mm, interior.height_mm, interior.door_height_mm, slot])

  /**
   * 暂存区尺寸变化 → 重画平台。
   *
   * 只重画地面/边框/格线，**不重设取景**（`refit` 默认 false）。扩容后柜子该多大
   * 还是多大，用户想看全貌自己切「工作区视角」。
   */
  useEffect(() => {
    // 只有"工作区视角"下才跟着扩容重新取景：柜内视角必须一动不动，否则
    // 扩容会把柜子缩小，又回到 Gate 49.2 那 4 个回归的老路。
    engineRef.current?.setStagingFrame(stagingFrame, { refit: viewModeRef.current === 'workspace' })
  }, [stagingFrame, engineSeq])

  /** 换柜 / 换柜位：暂存区回到初始尺寸，扩容计数归零。 */
  useEffect(() => {
    setStagingFrame(stagingFrameFor(interior))
    growCountRef.current = 0
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interior.length_mm, interior.width_mm, interior.height_mm, slot])

  /** 视角切换：只动相机，不动任何货物数据。 */
  useEffect(() => {
    const engine = engineRef.current
    if (!engine) return
    if (viewMode === 'workspace') engine.fitWorkspace()
    else engine.fitAll()
  }, [viewMode, engineSeq])

  // 数据 → 场景。拖拽期间不动这里（每帧重建 180 个 Mesh 会卡死），只走 previewMove。
  const renderList = useMemo(() => session.placements.map(toRenderable),
    [session.placements])
  useEffect(() => {
    const engine = engineRef.current
    if (!engine || heldRef.current) return
    engine.setPlacements(renderList, { showIds: true })
  }, [renderList, session.id, engineSeq])

  /**
   * 暂存货物 → 场景。
   *
   * 与 `setPlacements` 分开调用，因为它们属于两个空间：暂存货不能进 cargoGroup，
   * 否则会被 `setPlacements` 的下一次 clear 清掉，也会被柜内统计误算。
   * 拖拽期间（heldRef 有值）不重建，避免手里的货被重置回暂存位。
   */
  useEffect(() => {
    const engine = engineRef.current
    if (!engine || heldRef.current) return
    engine.setStaged(session.staged ?? [])
  }, [session.staged, session.id, engineSeq])

  // 标签模式 / 选中件：只开关显示层，不动数据。
  useEffect(() => {
    labelModeRef.current = labelMode
    engineRef.current?.setLabelMode(labelMode)
  }, [labelMode])
  useEffect(() => {
    engineRef.current?.setLabelSelected(selectedId)
  }, [selectedId, engineSeq])

  const othersOf = useCallback((selfId: string): LabBox[] =>
    session.placements.filter((p) => p.id !== selfId).map(toLabBox), [session.placements])

  /**
   * STACK-LINK V1.2：SCREEN 拖动预览与释放共用的唯一落点裁决。
   *
   * 输入必须是 Swept 后的真实货物候选（g.last），不是 raw 手柄意图；
   * internal 复用 autoPlacement.evaluatePose —— firstContactZ → simulateFall
   * → checkPose 全套与提交 direct 分支逐字相同，不新建第二套算法。
   * checkPose 不通过时返回 landing=null，由调用方隐藏绿色框，绝不画假通过态。
   */
  const resolveScreenPreview = useCallback((
    id: string,
    candidate: { x: number; y: number; z: number },
    rawTarget: { x: number; y: number; z: number },
    revision: number,
  ) => {
    const self = session.placements.find((p) => p.id === id)
    if (!self) return null
    const supportMin = pctRef.current != null
      ? Math.min(1, Math.max(0, pctRef.current as number)) : thresholdRef.current
    const evaluated = evaluatePose(candidate, rawTarget, {
      self: toLabBox(self), others: othersOf(id), interior: interiorLab, supportMin,
    })
    if (!evaluated) {
      return { landing: null as Pose3 | null, valid: false, revision, reason: '落位不成立' }
    }
    return {
      landing: evaluated.finalPose as Pose3,
      valid: true, revision, reason: evaluated.candidate.reason,
    }
  }, [session.placements, othersOf, interiorLab])

  /** 只允许与当前 revision 一致的预测写入帧对象；invalid/过期一律清绿色层。 */
  const paintScreenLanding = useCallback((
    preview: ReturnType<typeof resolveScreenPreview>,
    cargo: LabPlacement,
    target: { x: number; y: number; z: number },
    revision: number,
  ) => {
    const engine = engineRef.current
    if (!engine) return
    if (!preview || preview.revision !== revision || !preview.valid || !preview.landing) {
      engine.clearScreenLanding()
      return
    }
    engine.previewScreenLanding(toRenderable(cargo), target, preview.landing,
      { cargoId: cargo.id, revision })
  }, [])

  // ---- 抓取 ---------------------------------------------------------------

  const beginHold = useCallback((cargo: LabCargo, mode: 'new' | 'move' | 'staging',
    at: { x: number; y: number; z: number }, origin?: LabPlacement,
    opts?: { centerOn?: { x: number; y: number }; fromStaged?: LabStaged }): boolean => {
    const engine = engineRef.current
    if (!engine) return false
    // 上一件刚松手、沉降动画还在跑：等它落定再抓下一件，避免同一时刻两个活动会话。
    if (fallRef.current) {
      message.warning('上一件货物正在下落沉降，请稍候再抓取')
      return false
    }
    const rotated = origin?.rotated ?? false
    const dims = rotated && cargo.canRotate
      ? { l: cargo.width_mm, w: cargo.length_mm }
      : { l: cargo.length_mm, w: cargo.width_mm }
    const box: LabPlacement = {
      id: cargo.id, name: cargo.name,
      x: at.x, y: at.y, z: at.z,
      length_mm: dims.l, width_mm: dims.w, height_mm: cargo.height_mm,
      mass_kg: cargo.mass_kg, rotated,
    }
    // 抓取点有两种来源，语义不能混：
    //   · 场景里抓已放置货物 → 必须用真实射线交点，所以不会"跳到中心"；
    //   · 从货物池拖进来 → 画布上还没有这件货，没有交点可算，直接把按下点
    //     当锚点，让箱子居中跟着光标。
    let grab: { x: number; y: number }
    if (opts?.centerOn) {
      grab = { x: opts.centerOn.x, y: opts.centerOn.y }
    } else {
      // 以**箱底**为基准平面：用户指的位置就是箱底的落点。用几何中心会把
      // 半个箱高的视差带进坐标，叠二层时正好压在边上。
      const hit = engine.rayPointOnBasePlane(toRenderable(box), lastPointer.current)
      grab = hit
        ? { x: hit.x, y: hit.y }
        : { x: box.x + box.length_mm / 2, y: box.y + box.width_mm / 2 }
    }
    autoTopIdRef.current = null
    heldRef.current = {
      mode, cargo, box, origin,
      fromStaged: opts?.fromStaged,
      grab: { x: grab.x, y: grab.y },
      offset: { x: box.x - grab.x, y: box.y - grab.y },
      z: box.z,
      snap: {},
      // 起点是否已经压在别人身上：决定 applyMove 走"分轴 Swept"还是"自由跟随"。
      startOverlapped: mode === 'staging' ? false
        : checkPose({
          cargo_id: box.id, x: box.x, y: box.y, z: box.z,
          length_mm: box.length_mm, width_mm: box.width_mm, height_mm: box.height_mm,
        }, othersOf(box.id).map((b) => ({
          cargo_id: b.id, x: b.x, y: b.y, z: b.z,
          length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
        })), interiorLab).overlaps.length > 0,
    }
    // 新货要先进场景才能 previewMove；已放货物本来就在。
    // 暂存货（mode==='staging'）已经在 stagedGroup 里，previewMove 会直接驱动
    // stagedMeshById 的那份 mesh；绝不能再往 cargoGroup 塞一份没有 staged 标记的
    // 副本，否则松手回到暂存区后会挡住射线、导致后续无法再次抓取拖回。
    if (mode !== 'staging') {
      const list = session.placements.filter((p) => p.id !== box.id).map(toRenderable)
      engine.setPlacements([...list, toRenderable(box)], { showIds: true })
    }
    engine.setDragging(true)
    setLanded(null)
    setHeldPose({ id: box.id, x: box.x, y: box.y, z: box.z })
    setGrabOffset({ x: box.x - grab.x, y: box.y - grab.y })
    setStatus({ tone: 'warn', text: `${box.id} 已抓起：移动鼠标水平位移，Q/E 调高度（滚轮只缩放），松手下落` })
    return true
  }, [session])

  /**
   * 选中一件包装：只改状态与读数，**不建模型、不预检、不找空位**。
   *
   * 这是 Gate8 的分界线：单击 = 看属性；按住并移动超过阈值 = 才开始抓。
   * 以前这两个动作挤在同一个 pointerdown 里，结果是"点一下就被系统自动摆好"。
   */
  const selectById = useCallback((packageId: string) => {
    setSelectedId(packageId)
    setFocusId(packageId)
    motionProbe.recordFeedback('selected')
    motionProbe.recordInteraction('lab-select')
    setSession((prev) => (prev.states[packageId] ? selectCargo(prev, packageId) : prev))
    const placed = session.placements.find((p) => p.id === packageId)
    if (placed) {
      engineRef.current?.highlight(placed.id)
      setStatus({
        tone: 'idle',
        text: `${placed.id} 已放置在实验布局中`,
        detail: `X${Math.round(placed.x)} / Y${Math.round(placed.y)} / Z${Math.round(placed.z)}；按住这一行拖动可重新摆放，或在画布里直接拖它`,
      })
      return
    }
    const cargo = session.pool.find((c) => c.id === packageId)
    setStatus({
      tone: 'idle',
      text: `${packageId} 已选中${cargo ? ` · ${cargo.length_mm}×${cargo.width_mm}×${cargo.height_mm} mm` : ''}`,
      detail: '按住这一行拖动，把它拖进右侧工作台；位置由你决定，系统只做碰撞与落位校验',
    })
  }, [session.placements, session.pool])

  /**
   * 真正开始一次"从货物池拿起"的动作。返回 false 表示没有生成任何活动对象。
   *
   * 与旧 `grabFromPool` 的关键区别：**不再采用空间预检算出来的位置**。
   * 预检仍然跑，但只用来回答"柜里到底还有没有可能放下"（满柜要当场拒绝），
   * 起始位置取光标在地面的投影，之后完全由用户拖动。
   */
  const startHoldFromPool = useCallback((packageId: string, clientX: number, clientY: number): boolean => {
    if (staleRef.current) {
      message.warning('实验会话已过期：方案版本/柜型已变化，请退出实验室重新进入')
      return false
    }
    if (fallRef.current) {
      message.warning('上一件货物正在下落沉降，请稍候再抓取')
      return false
    }
    if (heldRef.current) {
      message.warning('已经有一件货物在手上，先放下再取下一件')
      return false
    }
    const engine = engineRef.current
    if (!engine) return false

    const placed = session.placements.find((p) => p.id === packageId)
    if (placed) {
      // 已放置的货物：用原位姿重新抓起（move 模式），落点失败能回原位。
      const cargo: LabCargo = {
        id: placed.id, name: placed.name ?? placed.id,
        length_mm: placed.length_mm, width_mm: placed.width_mm, height_mm: placed.height_mm,
        mass_kg: placed.mass_kg ?? 0, canRotate: true,
        weight_semantics: placed.weight_semantics ?? 'package_total_unlabelled',
      }
      setFocusId(placed.id)
      engine.highlight(placed.id)
      return beginHold(cargo, 'move', { x: placed.x, y: placed.y, z: placed.z }, placed)
    }

    const cargo = session.pool.find((c) => c.id === packageId)
    if (!cargo) {
      // 池子里有这一行却拿不起来，只可能是"两边不是同一份清单"：
      // 行来自最新箱单，会话池还是挂载时那份（package_id 已被重新编号）。
      const rowShown = packages.some((raw) =>
        String(raw.package_id ?? raw.cargo_id ?? '') === packageId)
      message.warning(rowShown
        ? `${packageId} 与实验会话不同步，请重新进入实验室`
        : `${packageId} 当前不可取用（不在待装清单里）`)
      return false
    }
    if (session.states[packageId] === 'RESERVED' || session.states[packageId] === 'HELD') {
      message.warning(`${packageId} 已被抓起，不能重复取用`)
      return false
    }

    // 空间准入保留：整柜确实放不下时，抓取阶段就拒绝，不制造"能拖起来的假象"。
    const result = precheckSpace({
      cargoId: cargo.id,
      orientations: orientationsOf(cargo),
      others: othersOf(cargo.id),
      interior: interiorLab,
    })
    setPrechecks((prev) => ({ ...prev, [cargo.id]: result }))
    if (result.status !== 'FEASIBLE') {
      setStatus({
        tone: result.status === 'UNKNOWN' ? 'warn' : 'bad',
        text: result.status === 'UNKNOWN'
          ? `${cargo.id}：当前无法确认可用空间，暂不能入柜`
          : `${cargo.id}：当前集装箱没有足够的可用空间容纳该货物`,
        detail: result.detail,
      })
      return false
    }

    const reserved = reserveCargo(session, cargo.id)
    if (reserved.error || !reserved.cargo) {
      message.warning(reserved.error ?? '该货物当前不可取用')
      return false
    }
    setSession(reserved.session)

    // 起始位置：**先按指针算，再在附近找最近可行点**。
    //
    // 旧实现只用"光标在地面的投影"，光标在侧栏（画布外）时投影为 null，
    // 于是固定退到柜中心、z=0。柜中心一旦有货，拖进来第一眼就是红的，而
    // Swept 从重叠态出发会算出 allowed=0，用户往哪拖都卡住——这就是"固定
    // 初始落点"和"红色卡死"的共同根因。
    //
    // Gate 49.3 补一条：**指针不在画布上时，投影结果一律作废**。
    // `pointOnFloor` 只做"射线 × 地坪平面"求交，不判是否落在柜体内。从左侧
    // 货物池按下鼠标时，射线照样会和地坪平面交于柜外某点，夹紧后落进柜内，
    // 一旦那里已经有货，`resolveEntryPose` 就会把这件货直接抬到别人**顶上**
    // （z=800/900）。用户手上是"刚从清单里拿出来的一件货"，屏幕上却是"悬在
    // 半空、只搭住 1% 底面积"的位姿，一松手就被判支撑不足退回池子——这就是
    // v42 C3 / v43 P2 / v50 W1-W2 三例回归的共同根因。
    // 从清单拖出来时用柜内中心（历史口径），货从地面开始，跟着指针走。
    const fp = { fpX: cargo.length_mm, fpY: cargo.width_mm }
    const host = hostRef.current
    const onCanvas = host
      ? (() => {
        const r = host.getBoundingClientRect()
        return clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom
      })()
      : false
    const floor = onCanvas ? engine.pointOnFloor({ clientX, clientY }) : null
    const want = floor
      ? { x: floor.x - fp.fpX / 2, y: floor.y - fp.fpY / 2, z: 0 }
      : {
        x: (interiorLab.length_mm - fp.fpX) / 2,
        y: (interiorLab.width_mm - fp.fpY) / 2,
        z: 0,
      }
    const selfBox = {
      id: cargo.id,
      length_mm: cargo.length_mm, width_mm: cargo.width_mm, height_mm: cargo.height_mm,
    }
    /**
     * 入柜起始位姿：**先在地坪层找，地坪真的满了才允许叠层**。
     *
     * 只调一次不锁层的搜索会在"指针正好压在已有货物上方"时把货抬到别人顶上
     * （z=800/900）进柜——用户手里是刚从清单里拿出来的一件货，屏幕上却是悬空
     * 的，而且那个位姿的 XY 常常只与下方那件货擦一个角，一松手就判支撑不足。
     * 所以第一段锁死在 z=0；只有地坪层完全没有空位（满柜）时才放开换层，
     * 因为那时叠上去是唯一出路。
     */
    const floorEntry = resolveEntryPose({
      self: selfBox, others: othersOf(cargo.id), interior: interiorLab,
      want, budget: 180, sameZ: true,
    })
    const entry = floorEntry.status === 'FEASIBLE_POSITION_FOUND'
      ? floorEntry
      : resolveEntryPose({
        self: selfBox, others: othersOf(cargo.id), interior: interiorLab,
        want, budget: 180,
      })
    const at = entry.pose ?? {
      x: Math.min(Math.max(0, want.x), Math.max(0, interiorLab.length_mm - fp.fpX)),
      y: Math.min(Math.max(0, want.y), Math.max(0, interiorLab.width_mm - fp.fpY)),
      z: 0,
    }
    // 光标在画布外（左侧货物池）时投影点会在柜外，用夹紧后的中心当锚点，
    // 保证"从列表拖出来"的那一刻货物就在光标附近，而不是跳到柜子另一头。
    const started = beginHold(cargo, 'new', at, undefined,
      { centerOn: { x: at.x + fp.fpX / 2, y: at.y + fp.fpY / 2 } })
    if (!started) {
      // 未能进入抓取：撤销本次预留，不留半截 RESERVED 状态。
      setSession(session)
      engineRef.current?.setPlacements(session.placements.map(toRenderable), { showIds: true })
      return false
    }
    if (entry.status !== 'FEASIBLE_POSITION_FOUND') {
      setStatus({
        tone: 'warn',
        text: `${cargo.id} 未能自动找到落点：${entry.reason}`,
        detail: '已按指针位置放置，可继续拖动到可用空间；红色只表示当前重叠，不阻止移动',
      })
    } else if (entry.adjusted) {
      setStatus({
        tone: 'warn',
        text: `${cargo.id}：${entry.reason}`,
        detail: `已检查 ${entry.checked} 个候选；红色只表示当前重叠，不阻止移动`,
      })
    }
    return true
  }, [beginHold, interiorLab, othersOf, packages, session])

  /** 指针是否落在三维工作台上（判定"松开=落位"还是"松开=去点侧栏"）。 */
  const insideCanvas = useCallback((clientX: number, clientY: number): boolean => {
    const el = hostRef.current
    if (!el) return false
    const r = el.getBoundingClientRect()
    return clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom
  }, [])

  /** 指针是否落在待装栏回收区上（拖拽时据此显示"可接收"）。 */
  const insidePool = useCallback((clientX: number, clientY: number): boolean => {
    const el = poolDropRef.current
    if (!el) return false
    const r = el.getBoundingClientRect()
    return clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom
  }, [])

  /**
   * 已装货物移回待装栏 —— **拖拽与详情面板按钮共用这一条路径**。
   *
   * 任务书 §3.5 明确禁止两套 Placement 删除流程：一处删了没同步池子、另一处
   * 同步了没删 Placement，最终就是"同一件货出现两次"或"件数对不上"。
   *
   * 顺序固定为：快照 → 移除 Placement → 归池 → 级联下落 → 服务端校验。
   * 快照放在最前面，因为级联会连带改动别的货物高度，撤销必须回到抽出的那一刻。
   */
  const returnToPool = useCallback((cargoId: string, reason = '已移回待装栏') => {
    const engine = engineRef.current
    heldRef.current = null
    sceneDragRef.current = false
    engine?.setDragging(false)
    setGrabOffset(null)
    setHeldPose(null)
    setSupportHint(null)
    setDragPhase('idle')
    overPoolRef.current = false
    setOverPool(false)

    const placed = session.placements.find((p) => p.id === cargoId)
    if (!placed) {
      // 手里这件本来就还在池里（从池子拖出来又拖回去）：等价于取消，不多记一笔。
      const next = returnCargo(session, cargoId)
      setSession(next)
      engine?.setPlacements(next.placements.map(toRenderable), { showIds: true })
      setStatus({ tone: 'idle', text: `${cargoId} ${reason}` })
      return
    }

    const need = pctRef.current ?? thresholdRef.current
    const base = snapshotOf(session, `抽出 ${cargoId}`)
    const removed = returnCargo(base, cargoId)
    const result = cascadeAfterRemoval(removed.placements, interiorLab, {
      need, removed: { ...placed },
    })
    const placements = applyCascade(removed.placements, result)
    const next: LabSession = {
      ...removed,
      placements,
      log: [...removed.log, { at: Date.now(), text: `抽出 ${cargoId}；${result.note}` }].slice(-50),
    }

    setSession(next)
    setCascade({ removedId: cargoId, result })
    setLanded(null)
    engine?.setPlacements(placements.map(toRenderable), { showIds: true })
    setStatus({
      tone: result.collisions.length ? 'bad' : result.unresolved.length ? 'warn' : 'ok',
      text: `${cargoId} ${reason}；${result.note}`,
      detail: result.moves.length
        ? result.moves
          .map((m) => `${m.id} Z ${Math.round(m.fromZ)}→${Math.round(m.toZ)}（${m.note}）`)
          .join('；')
        : (result.unresolved.length
          ? result.unresolved.map((u) => `${u.id} 支撑 ${(u.supportRatio * 100).toFixed(0)}% · ${u.cause}`).join('；')
          : undefined),
    })
    void runBusiness(placements)
  }, [interiorLab, runBusiness, session])

  /**
   * 柜内 → 柜外操作暂存区。
   *
   * 与 `returnToPool` 共用同一套事务顺序（快照 → 移除 → 级联 → 服务端校验），
   * 唯一区别是终点：`returnToPool` 把货变回待装栏的一行，这里把货留在三维
   * 场景里的暂存区，可以再抓回来。
   *
   * 暂存位置**先按指针算，放不下再就近搜**。搜不到（NO_FEASIBLE）时不动布局：
   * 宁可提示"暂存区满了"，也不能把货塞到看不见的地方或悄悄丢掉。
   */
  const stageToStaging = useCallback((cargoId: string) => {
    const engine = engineRef.current
    const held = heldRef.current
    const frame = stagingFrameRef.current
    const box = held?.box

    heldRef.current = null
    sceneDragRef.current = false
    engine?.setDragging(false)
    setGrabOffset(null)
    setHeldPose(null)
    setSupportHint(null)
    setDragPhase('idle')
    overStagingRef.current = false
    setOverStaging(false)

    const placed = session.placements.find((p) => p.id === cargoId)
    const already = (session.staged ?? []).find((s) => s.id === cargoId)
    const src = box ?? placed ?? (already
      ? { ...already, x: frame.originX + already.sx, y: frame.originY + already.sy, z: 0 }
      : null)
    if (!src) {
      setStatus({ tone: 'bad', text: `${cargoId} 已不在实验布局里，无法移到暂存区` })
      return
    }

    const wantSx = src.x - frame.originX
    const wantSy = src.y - frame.originY
    /**
     * 找位失败就**扩容**再找，而不是当场拒绝。
     *
     * 任务书 §4.1 要的是"不能因为固定小面积而停止落位"。以前这里是硬失败：
     * 暂存区只有 7.5 m²，放十几件就报"暂存区已满"，用户以为系统不让他搬货。
     * `resolveStagingPlacement` 会按已暂存货量把台面等比放大，已有货物的
     * `sx/sy` 一个都不动。
     */
    // P0-3：自由编辑态下柜外为无限空间，货物拖出后固定在实际松手位置，不自动找位/挪位。
    const freeExact = freeModeRef.current ? (() => {
      const others = (session.staged ?? []).filter((s) => s.id !== cargoId)
      const probe = {
        id: cargoId, sx: wantSx, sy: wantSy, sz: Math.max(0, src.z),
        length_mm: src.length_mm, width_mm: src.width_mm, height_mm: src.height_mm,
      }
      return others.some((s) => stagedOverlaps(probe, s))
        ? null
        : { sx: wantSx, sy: wantSy, sz: probe.sz }
    })() : null
    if (freeModeRef.current && !freeExact) {
      setStatus({ tone: 'bad', text: `${cargoId} 柜外目标位置与已有货物重叠，已拒绝`,
        detail: '柜外自由空间保持屏幕投影位置，不自动挪位；请换一处松手' })
      engine?.setPlacements(session.placements.map(toRenderable), { showIds: true })
      engine?.setStaged(session.staged ?? [])
      return
    }
    const resolved = freeExact
      ? {
          frame, grew: false, attempts: 0,
          spot: { status: 'FEASIBLE_POSITION_FOUND' as const, sx: freeExact.sx, sy: freeExact.sy,
            sz: freeExact.sz, adjusted: false, checked: 1, reason: '' },
        }
      : resolveStagingPlacement({
          cargo: {
            length_mm: src.length_mm, width_mm: src.width_mm, height_mm: src.height_mm,
          },
          staged: (session.staged ?? []).filter((s) => s.id !== cargoId),
          frame,
          // 从柜内 / 待装栏拖出来的货，语义是"放到台面上"，不是"保持柜内高度"。
          // 只有暂存区内部的挪动（`settleStaged`）才沿用当前层。
          want: { sx: wantSx, sy: wantSy, sz: 0 },
        })
    const spot = resolved.spot
    if (spot.status !== 'FEASIBLE_POSITION_FOUND') {
      setStatus({
        tone: spot.status === 'UNKNOWN' ? 'warn' : 'bad',
        text: `${cargoId} 未能放入暂存区：${spot.reason}`,
        detail: '布局未改变；可以先挪走暂存区的货，或直接移回待装栏',
      })
      engine?.setPlacements(session.placements.map(toRenderable), { showIds: true })
      engine?.setStaged(session.staged ?? [])
      return
    }
    if (resolved.grew) {
      growCountRef.current += 1
      stagingFrameRef.current = resolved.frame
      // 平台重画交给 stagingFrame 的 effect（它会按当前视角决定是否重新取景）。
      setStagingFrame(resolved.frame)
    }

    const staged: LabStaged = {
      id: cargoId,
      name: src.name ?? placed?.name ?? cargoId,
      sx: spot.sx, sy: spot.sy, sz: spot.sz,
      length_mm: src.length_mm, width_mm: src.width_mm, height_mm: src.height_mm,
      mass_kg: (src as LabPlacement).mass_kg ?? 0,
      rotated: Boolean((src as LabPlacement).rotated),
      at: Date.now(),
      origin_slot_id: session.slot,
    }

    const need = pctRef.current ?? thresholdRef.current
    const base = snapshotOf(session, `移到暂存区 ${cargoId}`)
    const out = stageOut(base, staged)
    // 柜内支撑变化：移出后原位置的上方货物必须重新判支撑，该落的落。
    const result = placed
      ? cascadeAfterRemoval(out.placements, interiorLab, { need, removed: { ...placed } })
      : null
    const placements = result ? applyCascade(out.placements, result) : out.placements
    const next: LabSession = {
      ...out,
      placements,
      log: [...out.log, {
        at: Date.now(),
        text: result ? `抽出 ${cargoId} 并放入暂存区；${result.note}` : `抽出 ${cargoId} 并放入暂存区`,
      }].slice(-50),
    }

    setSession(next)
    setLanded(null)
    if (result) setCascade({ removedId: cargoId, result })
    engine?.setPlacements(placements.map(toRenderable), { showIds: true })
    engine?.setStaged(next.staged ?? [])
    showStagingIfNeeded()
    setStatus({
      tone: result?.collisions.length ? 'bad' : result?.unresolved.length ? 'warn' : 'ok',
      text: `${cargoId} 已移到柜外暂存区${spot.adjusted ? '（已就近调整位置）' : ''}${resolved.grew ? '（暂存区已自动扩容）' : ''}`,
      detail: [
        `暂存位置 X${Math.round(spot.sx)} / Y${Math.round(spot.sy)} mm（暂存局部坐标，不计入柜内件数与利用率）`,
        result?.note,
        result?.moves.length
          ? result.moves.map((m) => `${m.id} Z ${Math.round(m.fromZ)}→${Math.round(m.toZ)}`).join('；')
          : '',
      ].filter(Boolean).join(' · '),
    })
    void runBusiness(placements)
  }, [interiorLab, runBusiness, session, showStagingIfNeeded])

  /** 暂存区内挪动后松手：只更新暂存坐标，不动柜内布局。 */
  const settleStaged = useCallback((cargoId: string) => {
    const engine = engineRef.current
    const held = heldRef.current
    const frame = stagingFrameRef.current
    const box = held?.box
    heldRef.current = null
    sceneDragRef.current = false
    engine?.setDragging(false)
    setGrabOffset(null)
    setHeldPose(null)
    setSupportHint(null)
    setDragPhase('idle')
    overStagingRef.current = false
    setOverStaging(false)
    if (!box) return

    const wantSx = box.x - frame.originX
    const wantSy = box.y - frame.originY
    // P0-3：自由编辑态下柜外挪动保留屏幕投影确定的精确位置，不与其它暂存货重叠即可。
    const freeExact = freeModeRef.current ? (() => {
      const others = (session.staged ?? []).filter((s) => s.id !== cargoId)
      const probe = {
        id: cargoId, sx: wantSx, sy: wantSy, sz: Math.max(0, box.z),
        length_mm: box.length_mm, width_mm: box.width_mm, height_mm: box.height_mm,
      }
      return others.some((s) => stagedOverlaps(probe, s))
        ? null
        : { sx: wantSx, sy: wantSy, sz: probe.sz }
    })() : null
    if (freeModeRef.current && !freeExact) {
      setStatus({ tone: 'bad', text: `${cargoId} 柜外目标位置与已有货物重叠，已拒绝`,
        detail: '柜外自由空间保持屏幕投影位置，不自动挪位' })
      engine?.setStaged(session.staged ?? [])
      return
    }
    const resolved = freeExact
      ? {
          frame, grew: false, attempts: 0,
          spot: { status: 'FEASIBLE_POSITION_FOUND' as const, sx: freeExact.sx, sy: freeExact.sy,
            sz: freeExact.sz, adjusted: false, checked: 1, reason: '' },
        }
      : resolveStagingPlacement({
          cargo: {
            length_mm: box.length_mm, width_mm: box.width_mm, height_mm: box.height_mm,
          },
          staged: (session.staged ?? []).filter((s) => s.id !== cargoId),
          frame,
          // 暂存区内挪动：**保留当前高度层**。用户把货抬到第二层再平移，松手还在
          // 第二层；只有该层放不下才会往下落（`findStagingSpot` 的层序兜底）。
          want: { sx: wantSx, sy: wantSy, sz: box.z },
        })
    const spot = resolved.spot
    if (spot.status !== 'FEASIBLE_POSITION_FOUND') {
      setStatus({ tone: 'bad', text: `${cargoId} 暂存位置不成立：${spot.reason}` })
      engine?.setStaged(session.staged ?? [])
      return
    }
    if (resolved.grew) {
      growCountRef.current += 1
      stagingFrameRef.current = resolved.frame
      // 平台重画交给 stagingFrame 的 effect（它会按当前视角决定是否重新取景）。
      setStagingFrame(resolved.frame)
    }
    const prev = (session.staged ?? []).find((s) => s.id === cargoId)
    if (!prev) return
    const next = moveStaged(snapshotOf(session, `挪动暂存 ${cargoId}`), {
      ...prev, sx: spot.sx, sy: spot.sy, sz: spot.sz, at: Date.now(),
    })
    setSession(next)
    engine?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    engine?.setStaged(next.staged ?? [])
    setStatus({
      tone: 'ok',
      text: `${cargoId} 暂存位置 X${Math.round(spot.sx)} / Y${Math.round(spot.sy)}${spot.sz > 0.5 ? ` / Z${Math.round(spot.sz)}` : ''} mm`,
      detail: '仍在柜外暂存区，可以继续拖动、叠层或拖回柜内',
    })
  }, [session])

  const doUndo = useCallback(() => {
    abortFall()
    const { session: prev, label } = undoSession(session, `lab-${Date.now()}`)
    if (!label) return
    heldRef.current = null
    sceneDragRef.current = false
    engineRef.current?.setDragging(false)
    setGrabOffset(null)
    setHeldPose(null)
    setSupportHint(null)
    setDragPhase('idle')
    setSession(prev)
    setCascade(null)
    setLanded(null)
    engineRef.current?.setPlacements(prev.placements.map(toRenderable), { showIds: true })
    setStatus({
      tone: 'idle',
      text: `已撤销：${label}`,
      detail: `实验布局恢复为 ${prev.placements.length} 件（含级联下落前的全部货物位置）；正式方案未受影响`,
    })
    void runBusiness(prev.placements)
  }, [runBusiness, session, abortFall])

  const doRedo = useCallback(() => {
    abortFall()
    const { session: next, label } = redoSession(session, `lab-${Date.now()}`)
    if (!label) return
    setSession(next)
    setCascade(null)
    setLanded(null)
    setDragPhase('idle')
    heldRef.current = null
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({ tone: 'idle', text: `已恢复：${label}` })
    void runBusiness(next.placements)
  }, [runBusiness, session, abortFall])

  /** 取消抓取：货物原样回池（move 模式则回原位），不留半个活动对象。 */
  const cancelHold = useCallback((reason = '已取消拖拽，货物归还货物池') => {
    // 若正处于释放后的沉降动画中（heldRef 已空），取消必须作废动画并恢复画面。
    const hadFall = abortFall()
    const held = heldRef.current
    heldRef.current = null
    sceneDragRef.current = false
    dragCaptureElRef.current = null
    const engine = engineRef.current
    engine?.setDragging(false)
    setGrabOffset(null)
    setHeldPose(null)
    setSupportHint(null)
    setDragPhase('idle')
    if (!held) {
      if (hadFall) setStatus({ tone: 'warn', text: `${reason}（未提交的下落已取消并恢复）` })
      return
    }
    // 三种来源三种回退：柜内货原地不动、暂存货回暂存原位、池里新货回池。
    const next = held.mode === 'move' || held.mode === 'staging'
      ? session
      : returnCargo(session, held.box.id)
    setSession(next)
    engine?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    if (held.mode === 'staging') engine?.setStaged(next.staged ?? [])
    setStatus({ tone: 'idle', text: `${held.box.id} ${reason}` })
  }, [session, abortFall])

  /** 货物池某一行被按下：只记录起点，等移动超过阈值才真正抓起。 */
  const onRowPointerDown = useCallback((packageId: string,
    e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    selectById(packageId)
    lastPointer.current = { clientX: e.clientX, clientY: e.clientY }
    rowDragRef.current = {
      id: packageId, startX: e.clientX, startY: e.clientY,
      pointerId: e.pointerId, active: false, enteredCanvas: false,
    }
    // 故意**不做** pointer capture：行在拖拽过程中会因为会话状态变化而重渲染，
    // Chrome 在"带 capture 的元素子树被替换"时会直接发 pointercancel，实测第二次
    // 从池子拖同一行必被取消。改用 window 捕获阶段监听（见下方 effect），既不依赖
    // capture，也不会被画布上的冒泡拦截吃掉事件。
  }, [selectById])

  /** 从场景里按下已放置的货物：排除自身，保留原位置作为回退点。 */
  const grabFromScene = useCallback((clientX: number, clientY: number) => {
    const engine = engineRef.current
    if (!engine || heldRef.current) return false
    if (staleRef.current) {
      message.warning('实验会话已过期：方案版本/柜型已变化，请退出实验室重新进入')
      return false
    }
    const hit = engine.pickCargo({ clientX, clientY } as PointerEvent)
    if (!hit) return false

    // 柜外暂存货：同样能抓，但走 staging 模式——它在暂存区里只受"地面平铺 +
    // 不重叠 + 不出界"约束，不进柜内碰撞，也不参与客户规则。
    if ((hit as { staged?: boolean }).staged) {
      const s = (session.staged ?? []).find((x) => x.id === hit.cargo_id)
      if (!s) return false
      const frame = stagingFrameRef.current
      const w = stagedWorldPose(frame, s)
      const cargo = stagedToCargo(s)
      setFocusId(s.id)
      // 抓取暂存货同时选中它：右侧空间信息卡只读显示暂存局部坐标（不显示柜内净空）。
      setSelectedId(s.id)
      engine.highlight(s.id)
      // z 必须带上：暂存货可能叠在别人顶上，从 0 抓会让它先"瞬移"到台面。
      return beginHold(cargo, 'staging', { x: w.x, y: w.y, z: s.sz ?? 0 }, undefined,
        { centerOn: { x: w.x + s.length_mm / 2, y: w.y + s.width_mm / 2 }, fromStaged: s })
    }

    const placed = session.placements.find((p) => p.id === hit.cargo_id)
    if (!placed) return false
    // beginHold 会按 origin.rotated 再交换一次长宽；placed 的占位尺寸已是
    // 旋转后的值，这里必须还原成申报尺寸，否则旋转件一抓起就被二次交换，
    // 暂存再入柜后尺寸与质量/身份不一致（V5.6.2 尺寸守恒红线）。
    const cargo: LabCargo = {
      id: placed.id, name: placed.name ?? placed.id,
      length_mm: placed.rotated ? placed.width_mm : placed.length_mm,
      width_mm: placed.rotated ? placed.length_mm : placed.width_mm,
      height_mm: placed.height_mm,
      mass_kg: placed.mass_kg ?? 0, canRotate: true,
      weight_semantics: placed.weight_semantics ?? 'package_total_unlabelled',
    }
    setFocusId(placed.id)
    setSelectedId(placed.id)
    engine.highlight(placed.id)
    return beginHold(cargo, 'move', { x: placed.x, y: placed.y, z: placed.z }, placed)
  }, [beginHold, session.placements, session.staged])

  // ---- 移动 ---------------------------------------------------------------

  const applyMove = useCallback((clientX: number, clientY: number) => {
    const engine = engineRef.current
    const held = heldRef.current
    if (!engine || !held) return
    const frame = stagingFrameRef.current

    /**
     * 先算"指针在地面上指哪儿"，再决定走哪个空间。
     *
     * 不能用 `rayPointOnBasePlane`（它按箱底 z 求交）——暂存货物贴地 z=0，
     * 柜内货物可能在 800mm 高，同一个屏幕点算出的平面不同，边界处会跳。
     * 统一用地面平面，两个空间用同一套换算。
     */
    const wp = engine.pointOnWorkspaceFloor({ clientX, clientY })
    if (!wp) return

    // ---- 柜外暂存区 ------------------------------------------------------
    /**
     * 用 `workspaceZoneOf` 而不是 `insideStaging`。
     *
     * `insideStaging` 只有"在矩形内 / 不在"两态。柜门到暂存区之间有 700 mm 门缝，
     * 指针落进那道缝时 `insideStaging` 为假，代码就掉到下面的柜内分支，被
     * `clampX` 拽回柜门内侧并标红——用户看到的就是"箱子已经拖出去了却突然弹
     * 回柜里，还显示不合法"。Gate 49.3 把门缝单独判成 `DOOR_GAP`，按暂存处理，
     * 货物从柜门平滑滑上暂存台。
     */
    /**
     * 暂存区里按**当前那一层**求交，不按地面。
     *
     * z=0 时两者完全等价（`rayPointOnBasePlane` 在 box.z=0 时就是地面平面）；
     * 但叠到 800 之后必须按 800 的平面算。用地面平面会让货在 XY 上"滑出去"
     * 一大段——相机是斜视的，同一个屏幕点在不同高度的落点差几百毫米。
     */
    const stPlane = held.box.z > 0.5
      ? engine.rayPointOnBasePlane(toRenderable(held.box), { clientX, clientY })
      : wp
    if (!stPlane) return
    const zone = zoneOf(frame, stPlane.x, stPlane.y)
    if (zone === 'STAGING' || zone === 'DOOR_GAP') {
      // 门缝里 `stPlane.x - originX` 是负数，`clampToStaging` 会把它夹到 0。
      const want = {
        sx: (stPlane.x - frame.originX) - held.box.length_mm / 2,
        sy: (stPlane.y - frame.originY) - held.box.width_mm / 2,
      }
      {
        // P0-3：人工自由编辑下柜外为无限空间，保留屏幕投影确定的位置，不夹紧、不自动找位。
        const c = freeModeRef.current
          ? {
              sx: Math.min(STAGING_HARD_MAX_DEPTH_MM, Math.max(-STAGING_HARD_MAX_DEPTH_MM, want.sx)),
              sy: Math.min(STAGING_HARD_MAX_SPAN_MM, Math.max(-STAGING_HARD_MAX_SPAN_MM, want.sy)),
            }
          : clampToStaging(frame, held.box, want.sx, want.sy)
        const others = (session.staged ?? []).filter((s) => s.id !== held.box.id)
        // 高度由用户决定（Q/E、高度面板），这里只负责不越界、不重叠、不悬空。
        const z = Math.max(0, held.box.z)
        const probe = {
          id: held.box.id, sx: c.sx, sy: c.sy, sz: z,
          length_mm: held.box.length_mm, width_mm: held.box.width_mm,
          height_mm: held.box.height_mm,
        }
        const clash = others.some((s) => stagedOverlaps(probe, s))
        // 悬空 = 这个高度底下没有东西托着。预览仍跟随（不阻断指针），但标红，
        // 松手时 `findStagingSpot` 会把它落到台面或下面那件的顶面。
        const floating = freeModeRef.current
          ? false
          : stagedSupportRatio(probe, others) < 0.999 - 1e-6
        const legal = !clash && !floating
        const wx = frame.originX + c.sx
        const wy = frame.originY + c.sy
        held.box = { ...held.box, x: wx, y: wy, z }
        held.z = z
        engine.previewMove(held.box.id, wx, wy, z, legal)

        overStagingRef.current = true
        setOverStaging(true)
        setSupportHint(null)
        const now = performance.now()
        if (now - poseTickRef.current > 80) {
          poseTickRef.current = now
          setHeldPose({ id: held.box.id, x: wx, y: wy, z })
          setStatus({
            tone: legal ? 'warn' : 'bad',
            text: `${freeModeRef.current ? '柜外自由空间' : '暂存区'} · X${Math.round(c.sx)} / Y${Math.round(c.sy)}${z > 0.5 ? ` / Z${Math.round(z)}` : ''} mm${freeModeRef.current ? '（固定在松手位置）' : '（暂存局部坐标）'}`,
            detail: clash
              ? freeModeRef.current
                ? '与柜外已有货物重叠，松手会拒绝该位置；可继续移动'
                : '与暂存区已有货物重叠，松手会自动就近找空位；也可以继续移动'
              : floating
                ? '这个高度下方没有支撑，松手会自动落到台面或下面那件的顶面'
                : freeModeRef.current
                  ? '松手即固定在此处：不计入柜内件数，外围保持屏幕操纵，可随时再次调整'
                  : '松手即放入暂存区：不计入柜内件数与利用率；Q/E 可逐层叠放',
          })
        }
        return
      }
    }
    overStagingRef.current = false
    setOverStaging(false)

    // ---- 柜内 ------------------------------------------------------------
    const plane = engine.rayPointOnBasePlane(toRenderable(held.box), { clientX, clientY })
    if (!plane) return

    const fp = occupancy(held.box as never)
    const clampX = (v: number) => Math.min(Math.max(0, v), Math.max(0, interiorLab.length_mm - fp.fpX))
    const clampY = (v: number) => Math.min(Math.max(0, v), Math.max(0, interiorLab.width_mm - fp.fpY))
    const wantX = clampX(plane.x + held.offset.x)
    const wantY = clampY(plane.y + held.offset.y)

    /**
     * 自由跟随 vs 分轴 Swept。
     *
     * 走自由跟随（预览严格跟手）的三种情形：
     *   1. 从待装栏拖进来的**新货**：用户要的是"货在我手上"，压到别人身上就
     *      显示红色并继续跟随；若走 Swept，货会被"推"到旁边的空位，用户看到
     *      的是货自己跑开，反而不知道哪里被占。任务书 §7.4 要求的就是这条。
     *   2. 起点已经与别的货重叠 —— Swept 从重叠态出发会算出 allowed=0，
     *      用户往任何方向拖都"卡死"，这正是本轮要修的红色卡死。
     *   3. 从柜外暂存区拖回来 —— 起点在柜外，夹紧到柜内会产生一大段位移，
     *      Swept 会把这件货挡在柜门附近，看起来像"进不去"。
     *
     * 只有"移动已经放好的货物"保留 Swept：贴面滑动是叠二层对齐的关键。
     * 红色预览只是**视觉状态**，永远不写 occupancy、不阻断 Pointer。
     */
    // P1-5：同一次 pointermove 只构建一次 others 列表，避免 4~5 次重复 filter/map。
    const dragOthers = othersOf(held.box.id)
    const dragOthersBoxes = dragOthers.map(toLabBox)
    // V5.6.2：人工自由摆放模式下，暂存入柜与柜内重定位共用同一条自由跟随 +
    // Ghost 预览路径，不受中间货物阻挡；最终目标仍由完整几何校验裁决。
    const manualFree = freeModeRef.current
    const freeFollow = manualFree || held.mode === 'staging' || held.mode === 'new'
      || Boolean(held.startOverlapped)
    let next: LabPlacement
    let blockedCount = 0
    let entryTopLabel = ''
    if (freeFollow) {
      /**
       * 从暂存区拖回柜内：先识别用户指到的柜内货顶面，把它作为目标层。
       *
       * 旧实现一律把 Z 归零，只有 snapCandidates 恰好命中才可能上叠；用户把
       * 暂存货拖到已有货正上方，看到的仍是柜底落点，松手自然"锁在地面"。
       * 这里复用 V3.2 的意图口径：射线命中柜内货 → 取该货顶面 z 与顶面中心，
       * 从第一帧起就按目标层悬浮；没有命中才回柜底。最终仍由 simulateFall
       * 与 checkPose 裁决，Q/E / 高度面板可在进柜后继续调高。
       */
      // 判据用来源语义 held.mode 而非当前 heldZone：暂存货从柜外拖进柜内，
      // 指针经过的每一帧都要重新识别目标层，不能只在"第一次跨进柜门"那一帧
      // 命中。否则先落到空地、再指到货顶时，Z 永远停在 0（用户说的锁地面）。
      const enteringContainer = held.mode === 'staging'
      let baseZ = manualFree ? held.box.z : (enteringContainer ? 0 : held.box.z)
      let targetX = wantX
      let targetY = wantY
      if (manualFree) {
        // V5.6.2：保留用户拖入时确定的 XYZ。不把 Z 归 0、不吸附地坪、
        // 不按射线命中货顶面套层、不执行重力落位；松手后继续处于可编辑态。
        autoTopIdRef.current = null
        held.snap = {}
        entryTopLabel = '人工自由摆放（Z 保留）'
      } else if (enteringContainer) {
        const hit = engine.pickCargo({ clientX, clientY }, held.box.id, true)
        let hitPlaced = hit
          ? session.placements.find((p) => p.id === hit.cargo_id)
          : null
        // 斜视角下"射线擦到前排货顶面"不等于"用户要放到它上面"。
        // 用屏幕距离复核：指针必须落在命中货**顶面投影**的内侧（中心 60%）。
        // 指到顶面中心 → 命中；指到远处空地只是擦过货角 → 按空地处理。
        if (hitPlaced) {
          const topZ = Number(hitPlaced.z ?? 0) + Number(hitPlaced.height_mm ?? 0)
          const center = engine.projectCargoTopCenter(toRenderable(hitPlaced))
          const px0 = Number(hitPlaced.x ?? 0)
          const py0 = Number(hitPlaced.y ?? 0)
          const len = Number(hitPlaced.length_mm ?? 0)
          const wid = Number(hitPlaced.width_mm ?? 0)
          if (center) {
            const corners = [
              engine.projectInteriorMm(px0, py0, topZ),
              engine.projectInteriorMm(px0 + len, py0, topZ),
              engine.projectInteriorMm(px0, py0 + wid, topZ),
              engine.projectInteriorMm(px0 + len, py0 + wid, topZ),
            ].filter(Boolean) as Array<{ x: number; y: number }>
            const radius = Math.max(0, ...corners.map((c) => Math.hypot(c.x - center.x, c.y - center.y)))
            const dist = Math.hypot(clientX - center.x, clientY - center.y)
            if (radius <= 0 || dist > radius * 0.6) hitPlaced = null
          } else {
            hitPlaced = null
          }
        }
        if (hitPlaced) {
          const hitTop = Number(hitPlaced.z ?? 0) + Number(hitPlaced.height_mm ?? 0)
          // 目标货变化时才重新套用顶面高度与居中位置；同一目标货上按 Q/E、
          // 改高度面板或 XY 微调后，不再用它的顶面把用户手动值覆盖掉。
          if (autoTopIdRef.current !== hitPlaced.id) {
            baseZ = hitTop
            targetX = clampX(Number(hitPlaced.x ?? 0) + (Number(hitPlaced.length_mm ?? 0) - fp.fpX) / 2)
            targetY = clampY(Number(hitPlaced.y ?? 0) + (Number(hitPlaced.width_mm ?? 0) - fp.fpY) / 2)
            autoTopIdRef.current = hitPlaced.id
          } else {
            baseZ = held.box.z
          }
          entryTopLabel = `${hitPlaced.id} 顶面 Z${Math.round(hitTop)}`
        } else {
          autoTopIdRef.current = null
        }
        held.snap = {}
      }
      next = { ...held.box, x: targetX, y: targetY, z: baseZ }
    } else {
      const moved = moveWithConstraints(held.box, {
        dx: wantX - held.box.x, dy: wantY - held.box.y, dz: 0,
      }, dragOthers, interiorLab)
      next = { ...held.box, x: moved.x, y: moved.y, z: moved.z }
      blockedCount = moved.blocked.length
    }
    let faces: string[] = []

    let snappedVerdict: ReturnType<typeof checkPose> | ReturnType<typeof manualGeometricVerdict> | null = null
    if (snapOn) {
      // 人工自由摆放态允许 X/Y 面吸附，但绝不自动吸附 Z（柜底/顶面）——
      // Z 只由用户拖动手柄、步进或数值输入决定。
      const cands = snapCandidates(toLabBox(next), dragOthers, interiorLab)
        .filter((c) => !(manualFree && c.axis === 'z'))
      const snapped = resolveSnap(toLabBox(next), cands, held.snap,
        { enterMm: SNAP_ENTER_MM, exitMm: SNAP_EXIT_MM })
      const probe: LabPlacement = { ...next, ...snapped.pose }
      // 吸附是先贴面、再验算：贴上之后如果撞了或出界，这个吸附不成立。
      const probeVerdict = manualFree
        ? manualGeometricVerdict(toLabBox(probe), dragOthersBoxes, interiorLab)
        : checkPose({
          cargo_id: probe.id, x: probe.x, y: probe.y, z: probe.z,
          length_mm: probe.length_mm, width_mm: probe.width_mm, height_mm: probe.height_mm,
        }, dragOthersBoxes.map((b) => ({
          cargo_id: b.id, x: b.x, y: b.y, z: b.z,
          length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
        })), interiorLab)
      if (!probeVerdict.outOfBounds.length && !probeVerdict.overlaps.length) {
        next = probe
        snappedVerdict = probeVerdict
        held.snap = snapped.active
        faces = snapped.faces
      } else {
        held.snap = {}
      }
    }

    held.box = next
    held.z = next.z
    // P1-5：吸附已采纳时复核结论对同一位姿已成立，直接复用，避免每帧重复两次 checkPose。
    const verdict = snappedVerdict ?? (manualFree
      ? manualGeometricVerdict(toLabBox(next), dragOthersBoxes, interiorLab)
      : checkPose({
        cargo_id: next.id, x: next.x, y: next.y, z: next.z,
        length_mm: next.length_mm, width_mm: next.width_mm, height_mm: next.height_mm,
      }, dragOthersBoxes.map((b) => ({
        cargo_id: b.id, x: b.x, y: b.y, z: b.z,
        length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
      })), interiorLab))

    engine.previewMove(next.id, next.x, next.y, next.z, verdict.ok)

    // 每帧改 React state 会让 180 件的工作台每帧重渲染；120ms 更新一次读数足够，
    // WebGL 预览仍由 engine.previewMove 逐帧跟手，不受节流影响。
    const now = performance.now()
    if (now - poseTickRef.current > 120) {
      poseTickRef.current = now
      setHeldPose((prev) => prev && prev.id === next.id
        && Math.abs(prev.x - next.x) < 1 && Math.abs(prev.y - next.y) < 1
        && Math.abs(prev.z - next.z) < 1 ? prev : { id: next.id, x: next.x, y: next.y, z: next.z })
      // 下方支撑：只读几何，告诉用户"一松手会落到谁身上、现在压住了多少"。
      // 这一步与服务端承压判定无关，不写任何状态。
      const sup = supportBelow(toLabBox(next), dragOthers)
      setSupportHint(sup ? { id: sup.id, top: sup.top, ratio: sup.overlapRatio } : null)
      const blockedText = blockedCount
        ? `· 受阻 ${blockedCount} 处（已沿表面滑动）`
        : ''
      setStatus({
        tone: verdict.overlaps.length ? 'bad' : 'warn',
        text: `悬浮中 X${Math.round(next.x)} / Y${Math.round(next.y)} / Z${Math.round(next.z)}${entryTopLabel ? ` · 目标层：${entryTopLabel}` : ''}${faces.length ? ` · 已吸附 ${faces.join('、')}` : ''}`,
        detail: manualFree
          ? (verdict.message
            ? `人工摆放几何不成立：${verdict.message}`
            : `${(verdict as ReturnType<typeof manualGeometricVerdict>).supportNote}；松手保留当前 XYZ，可继续拖动 XYZ 手柄或点「重力落位」`)
          : verdict.message || blockedText || (entryTopLabel
            ? '已按你指到的顶面进入目标层；Q/E 或右侧高度面板可继续调整，松手再按真实支撑结算'
            : sup
              ? `下方支撑 ${sup.id} 顶面 ${Math.round(sup.top)} mm · 当前重叠 ${Math.round(sup.overlapRatio * 100)}%`
              : 'Q/E 或右侧高度面板可调整高度；松手后按真实支撑结算'),
      })
    }
  }, [interiorLab, othersOf, session.placements, session.staged, snapOn])

  // ---- 释放：自由落体 -----------------------------------------------------

  const finalize = useCallback((placed: LabPlacement, byId: string | null,
    held: NonNullable<typeof heldRef.current>, seat?: SeatOutcome) => {
    const others = othersOf(placed.id)
    /**
     * V5.6.2 人工摆放：松手即保留用户拖入时确定的 XYZ（含 Z>0 悬停），
     * 不吸附地坪、不执行重力落位、不锁定编辑态；自动选中并显示 XYZ 操纵器。
     * 几何完整校验（越界/重叠）仍在提交前执行，非法目标一律回滚；
     * 支撑/顶载/业务规则不伪造，继续由 runBusiness 交服务端权威 Validator 裁决。
     */
    if (freeModeRef.current) {
      // P3.1：最终位置判定与路径解耦——拖动过程可穿过其他货物，松手这一刻只认
      // 最终位姿：重叠拒绝、越界拒绝、合法则提交（悬停仍如实标注未落定）。
      const decision = manualReleaseDecision(toLabBox(placed), others.map(toLabBox), interiorLab)
      const verdict = decision.verdict
      const record: LabPlacement = { ...placed, landing: manualLanding(verdict) }
      lastDropRef.current = record
      if (!decision.accepted) {
        setLanded(record)
        setHeldPose(null)
        setSupportHint(null)
        const reasonText = decision.code === 'OVERLAP'
          ? `最终位置与其他货物重叠（${decision.overlapIds.join('、')}），已拒绝`
          : decision.code === 'OUT_OF_BOUNDS'
            ? `最终位置超出柜内 ${decision.outOfBounds.map((a) => a.toUpperCase()).join('/')} 边界，已拒绝`
            : `最终位置既与 ${decision.overlapIds.join('、')} 重叠又超出柜内 ${decision.outOfBounds.map((a) => a.toUpperCase()).join('/')} 边界，已拒绝`
        if (held.mode === 'move' && held.origin) {
          engineRef.current?.previewMove(held.origin.id, held.origin.x, held.origin.y, held.origin.z, true)
          setStatus({ tone: 'bad', text: `${placed.id} 移动被拒绝：${reasonText}`,
            detail: `${decision.message}；已恢复到抓取前的位置，未写历史` })
        } else if (held.mode === 'staging' && held.fromStaged) {
          engineRef.current?.setStaged(session.staged ?? [])
          setStatus({ tone: 'bad', text: `${placed.id} 未能放入柜内：${reasonText}`,
            detail: `${decision.message}；已回到暂存区原位置` })
        } else {
          const returned = returnCargo(session, placed.id)
          setLanded(null)
          setSession(returned)
          engineRef.current?.setPlacements(returned.placements.map(toRenderable), { showIds: true })
          setStatus({ tone: 'bad', text: `${placed.id} 摆放被拒绝：${reasonText}`,
            detail: `${decision.message}；已退回货物池` })
        }
        return
      }
      // 零位移点击仅选中，不写 Undo 历史（与 V5.6 口径一致）。
      if (held.mode === 'move' && held.origin
        && Math.abs(record.x - held.origin.x) < 0.5
        && Math.abs(record.y - held.origin.y) < 0.5
        && Math.abs(record.z - held.origin.z) < 0.5) {
        setLanded(record)
        setHeldPose(null)
        setSupportHint(null)
        selectById(placed.id)
        if (!manipModeRef.current) setManipMode(SCREEN_MODE)
        setStatus({ tone: 'ok', text: `${placed.id} 未移动（仅选中，XYZ 操纵器已显示）`,
          detail: verdict.supportNote })
        return
      }
      const snapBase = snapshotOf(session, held.mode === 'move'
        ? `人工重定位 ${placed.id}` : held.mode === 'staging'
          ? `人工暂存入柜 ${placed.id}` : `人工摆放 ${placed.id}`)
      const committed = held.mode === 'move'
        ? movePlacement(snapBase, record)
        : commitPlacement(snapBase, record)
      setSession(committed)
      setLanded(record)
      landedRef.current = record
      setHeldPose(null)
      setSupportHint(null)
      setGravityState('MANUAL_FREE')
      selectById(placed.id)
      if (!manipModeRef.current) setManipMode(SCREEN_MODE)
      if (held.mode === 'staging') {
        engineRef.current?.setPlacements(committed.placements.map(toRenderable), { showIds: true })
        engineRef.current?.setStaged(committed.staged ?? [])
        if (!(committed.staged ?? []).length) restoreViewIfAuto()
      }
      setStatus({
        tone: 'ok',
        text: `${placed.id} 落点合法，人工摆放已提交（XYZ ${Math.round(record.x)} / ${Math.round(record.y)} / ${Math.round(record.z)}，未执行重力落位）`,
        detail: `${verdict.supportNote}；XYZ 操纵器已显示，可继续调整，或明确点击「重力落位」`,
      })
      void runBusiness(committed.placements)
      return
    }
    const verdict = checkPose({
      cargo_id: placed.id, x: placed.x, y: placed.y, z: placed.z,
      length_mm: placed.length_mm, width_mm: placed.width_mm, height_mm: placed.height_mm,
    }, others.map((b) => ({
      cargo_id: b.id, x: b.x, y: b.y, z: b.z,
      length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
    })), interiorLab)

    const contact = contactsOf(toLabBox(placed), others)
    const onFloor = placed.z <= 0.5
    const supportRatio = onFloor ? 1 : verdict.supportRatio
    // 阈值默认取自服务端（客户档案 / 权威默认），不在前端写死 100%：
    // 写死会让"客户档案下发了 80%"时两边结论对不上。
    // 用户可人工指定一个实验用承载率；一旦人工值 ≠ 客户口径，结论里必须写明
    // "仅实验有效"，否则等于偷偷放宽客户规则。
    const serverNeed = thresholdRef.current
    const manual = pctRef.current != null
    const need = manual ? Math.min(1, Math.max(0, pctRef.current as number)) : serverNeed
    const pct = Math.round(need * 100)
    const seatText = seat?.ok
      ? `已对齐 ${seat.supportId} 顶面（Δx ${Math.round(seat.dx)} / Δy ${Math.round(seat.dy)} mm）`
      : ''
    const manualText = manual && Math.abs(need - serverNeed) > 1e-9
      ? `本次按人工承载率 ${pct}% 判定（客户口径 ${Math.round(serverNeed * 100)}%），仅实验有效`
      : ''

    // 几何先过关，再谈支撑。支撑比例阈值与服务端同一口径（人工设定时另行标注）。
    const note = verdict.outOfBounds.length
      ? `越界：${verdict.outOfBounds.map((a) => a.toUpperCase()).join('/')}`
      : verdict.overlaps.length
        ? `与其他货物重叠：${verdict.overlaps.join('、')}`
        : supportRatio >= need - 1e-6
          ? [seatText,
            onFloor ? '落在柜底'
              : `由 ${(contact.ids.filter((id) => id !== byId).join('、') || byId || '下方货物')} 支撑 ${(supportRatio * 100).toFixed(0)}%`]
              .filter(Boolean).join('；')
          : [seatText,
            `仅 ${(supportRatio * 100).toFixed(0)}% 底面积被支撑（要求 ${pct}%）`]
              .filter(Boolean).join('；')

    const ok = !verdict.outOfBounds.length && !verdict.overlaps.length && supportRatio >= need - 1e-6
    const record: LabPlacement = {
      ...placed,
      landing: {
        contactIds: contact.ids, onFloor, supportRatio,
        status: ok ? 'CANDIDATE' : supportRatio < need - 1e-6 ? 'NO_SUPPORT' : 'GEOMETRY_INVALID',
        note,
      },
    }
    lastDropRef.current = record

    if (ok) {
      /**
       * Gate Z7 §10：**零位移不得写布局历史**。
       *
       * 典型场景：在已落位货物上"按下 → 原地松开"（单击选中）。它走的是
       * 抓取 → 落位（mode='move'），目标位姿与抓取前完全一致，但这里如果
       * 无条件 `snapshotOf(...)`，就会多出一条「移动 xxx」——用户按撤销时
       * 以为撤销的是上一步真实操作，实际只是撤销了一次"点了一下"。
       * 选中 / 切模式 / 改步长 / 相机缩放属于同一类：都不该进布局历史。
       *
       * 判据用 `held.origin`（抓取前位姿）而不是"上一次 session"：吸附对齐
       * （seat）会在落位前把货横向挪几十毫米，那是真实位移，必须照常记一条。
       */
      if (held.mode === 'move' && held.origin
        && Math.abs(record.x - held.origin.x) < 0.5
        && Math.abs(record.y - held.origin.y) < 0.5
        && Math.abs(record.z - held.origin.z) < 0.5) {
        /**
         * 净位姿没变，但**过程可能变过**：把货抬到 600mm 再松手，它自由落体
         * 回到柜底 —— 净位移 0，可这不是"点了一下"。文案必须分开，否则用户
         * 看到"未移动（仅选中）"会以为自己那一抬没被系统接受。
         *
         * 两种情形都不写 Undo：净结果没变，压一条快照只会让 Undo 栈里出现
         * 一个"按了没反应"的空操作。
         */
        const movedDuringHold = Math.abs(held.box.x - held.origin.x) > 0.5
          || Math.abs(held.box.y - held.origin.y) > 0.5
          || Math.abs(held.box.z - held.origin.z) > 0.5
        setLanded(record)
        setHeldPose(null)
        setSupportHint(null)
        /**
         * V7：在场景里单击已落位的货，必须真的**选中**它。
         *
         * 之前 `selectById` 只在货物池的行走 `onRowPointerDown` 时被调用，
         * 场景内的"按下 → 原地松开"走的是抓取 → 落位（净位移 0）这条路，
         * 全程没有人设置 `selectedId`。后果是：Gizmo 只在"已落位 + 被选中"
         * 时绘制，用户在画布里点一件货，手柄永远不出现，看起来像点不动；
         * 而货物池拖出来的那件恰好残留了选中态，于是只有它能用 Z 手柄 ——
         * 这正是性能专项在 20/50/100 件场景全部拿不到手柄的真实原因。
         */
        selectById(placed.id)
        // 不写会话、不压历史、不重跑服务端校验（位置没变，结论不会变）
        setStatus({
          tone: 'ok',
          text: movedDuringHold
            ? `${placed.id} 回到原位（净位移 0）`
            : `${placed.id} 未移动（仅选中）`,
          detail: note,
        })
        return
      }
      // 落位成功前先快照：撤销一次放置/移动要能回到它之前，而不是只把货拖回去。
      const snapBase = snapshotOf(session,
        held.mode === 'move' ? `移动 ${placed.id}`
          : held.mode === 'staging' ? `暂存入柜 ${placed.id}` : `放置 ${placed.id}`)
      const committed = held.mode === 'move'
        ? movePlacement(snapBase, record)
        : commitPlacement(snapBase, record)

      /**
       * 柜内移动也要跑级联 —— 这是第四条"抽走支撑"的路径，之前漏了。
       *
       * `returnToPool`（移回待装栏）与 `stageToStaging`（拖到暂存区）都在提交后调
       * `cascadeAfterRemoval`，唯独"在柜内把货从 A 点挪到 B 点"没有：它走
       * `movePlacement`，只改这一件。于是原来压在它顶面上的货原地悬空，用户必须
       * 再点一下那件悬空的货（点击会触发吸附与重新落位）它才掉下来——实测反馈
       * 就是"下方货物被拖走后，上方的悬空，需要点击一下才下落"。
       *
       * `removed` 传**移动前的几何**，不是新位置：受影响区域是"原先压在它顶面上
       * 的那批货"，与它搬到哪儿无关。它自己在新位置仍是静态障碍，参与别人的首次
       * 接触计算（`affectedRegion` 会按 id 跳过它自己）。
       */
      const gravity = held.mode === 'move' && held.origin
        ? cascadeAfterRemoval(committed.placements, interiorLab, {
          need,
          removed: { ...held.origin },
        })
        : null
      const fell = gravity != null && (gravity.moves.length > 0 || gravity.unresolved.length > 0)
      const next: LabSession = gravity && fell
        ? {
          ...committed,
          placements: applyCascade(committed.placements, gravity),
          log: [...committed.log, {
            at: Date.now(), text: `移动 ${placed.id}；${gravity.note}`,
          }].slice(-50),
        }
        : committed

      setSession(next)
      if (gravity && fell) setCascade({ removedId: placed.id, result: gravity, kind: 'move' })
      setLanded(record)
      setHeldPose(null)
      setSupportHint(null)
      // 暂存货入柜后要从场景里清掉那一份，否则会同时出现在柜内和暂存区。
      if (held.mode === 'staging') {
        engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
        engineRef.current?.setStaged(next.staged ?? [])
        // 暂存区空了：如果"工作区视角"是系统为了让你看见暂存货才展开的，收回柜内。
        if (!(next.staged ?? []).length) restoreViewIfAuto()
      }
      setStatus({
        tone: 'ok',
        text: `${placed.id} 落位成功（实验）：${note}`,
        detail: manualText
          || '几何与支撑成立；业务规则（G.W./层数/客户 HARD）正在提交服务端校验',
      })
      // 落地只证明"站得住"。业务合法性由服务端 Validator 判，异步回来再显示。
      void runBusiness(next.placements)
      return
    }

    // 失败不动会话：气泡里留着"接触过但不可行"的证据，让用户看到原因。
    setLanded(record)
    setHeldPose(null)
    setSupportHint(null)
    if (held.mode === 'move' && held.origin) {
      // 已放置货物：回到原位，不保留非法位置。
      const engine = engineRef.current
      engine?.previewMove(held.origin.id, held.origin.x, held.origin.y, held.origin.z, true)
      setStatus({
        tone: 'bad',
        text: `${placed.id} 落点不成立，已恢复到抓取前的位置`,
        detail: manualText ? `${note}；${manualText}` : note,
      })
      return
    }
    if (held.mode === 'staging' && held.fromStaged) {
      // 暂存货入柜失败：**放回暂存原位**，不删对象、不丢 package_id，
      // 用户可以再抓一次。这里绝不能走 returnCargo（那会把它变成池里的一行）。
      engineRef.current?.setStaged(session.staged ?? [])
      setStatus({
        tone: 'bad',
        text: `${placed.id} 未能放入柜内，已回到暂存区原位置`,
        detail: `${note}；可以重新拖动，或直接移回待装栏`,
      })
      return
    }
    /**
     * 新货落在别人身上 / 越界时：**就近放下**，而不是整件退回待装栏。
     *
     * 为什么改这一条：Gate 49.2 为了让红色预览"跟手不卡死"，把新货改成了自由跟随
     * （`freeFollow`），松手位置就是指针位置。于是"从待装栏拖出来，松手时正压在
     * 已有货上"变成一个高频动作——原来的处理是把货扔回池子，用户看到的是
     * "我明明放进去了，货却没了"。
     *
     * 这里只处理**几何不成立**（越界/重叠）。支撑不足不在此列：那是"放得下但
     * 压不住"，正是用户要看的信息，必须如实拒绝并说明（v42 C4 就锁着这条口径：
     * 只搭住一半底面积时不得"偷偷挪货"）。
     *
     * 两段式，先贴面再搜索：
     *   ① `resolveFlushPose` —— 贴着挡住它的那件货的侧面放下（四边齐平）。
     *      用户推着货靠上去，期待的就是"贴住"，留几十毫米的缝会让后续方向键
     *      微调先走完这段缝，量出来的间隙也不是 0；
     *   ② 贴不进去（那一层真的没有贴面空位）才退回 `resolveEntryPose` 的
     *      由近到远搜索——它保证"只要柜里还有位置就一定找得到"。
     */
    if (held.mode === 'new' && (verdict.overlaps.length || verdict.outOfBounds.length)) {
      const self = {
        id: placed.id,
        length_mm: placed.length_mm, width_mm: placed.width_mm, height_mm: placed.height_mm,
      }
      const want = { x: placed.x, y: placed.y, z: placed.z }
      const flush = resolveFlushPose({ self, others, interior: interiorLab, want })
      const near = flush.status === 'FEASIBLE_POSITION_FOUND' ? flush : resolveEntryPose({
        self,
        others,
        interior: interiorLab,
        want,
        budget: 180,
      })
      if (near.status === 'FEASIBLE_POSITION_FOUND' && near.pose) {
        const cand: LabPlacement = { ...placed, ...near.pose }
        const v2 = checkPose({
          cargo_id: cand.id, x: cand.x, y: cand.y, z: cand.z,
          length_mm: cand.length_mm, width_mm: cand.width_mm, height_mm: cand.height_mm,
        }, others.map((b) => ({
          cargo_id: b.id, x: b.x, y: b.y, z: b.z,
          length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
        })), interiorLab)
        const c2 = contactsOf(toLabBox(cand), others)
        const onFloor2 = cand.z <= 0.5
        const sr2 = onFloor2 ? 1 : v2.supportRatio
        if (!v2.outOfBounds.length && !v2.overlaps.length && sr2 >= need - 1e-6) {
          const note2 = onFloor2 ? '落在柜底' : `由 ${c2.ids.filter((id) => id !== cand.id).join('、')} 支撑 ${(sr2 * 100).toFixed(0)}%`
          const record2: LabPlacement = {
            ...cand,
            landing: {
              contactIds: c2.ids, onFloor: onFloor2, supportRatio: sr2,
              status: 'CANDIDATE', note: `已就近放下：${note2}`,
            },
          }
          const next2 = commitPlacement(snapshotOf(session, `放置 ${cand.id}（就近）`), record2)
          setSession(next2)
          setLanded(record2)
          setHeldPose(null)
          setSupportHint(null)
          engineRef.current?.previewMove(cand.id, cand.x, cand.y, cand.z, true)
          engineRef.current?.setPlacements(next2.placements.map(toRenderable), { showIds: true })
          setStatus({
            tone: 'ok',
            // 文案必须是"落位成功（实验）"，不能只说"已就近放下"：
            // ① 它确实落位成功了（几何成立 + 支撑达标 + 已写进实验会话），
            //    说成别的话会让用户以为失败；
            // ② 已有的真机用例与操作手册都按"落位成功"这条口径判读，
            //    另起一套措辞等于让同一件事在界面和测试里叫两个名字。
            // 挪动过的事实写在正文与 detail 里，不隐藏。
            text: `${cand.id} 落位成功（实验）：已就近放下到 X${Math.round(cand.x)} / Y${Math.round(cand.y)} / Z${Math.round(cand.z)}`,
            detail: `${note} → ${note2}；${near.reason}；业务规则（G.W./层数/客户 HARD）正在提交服务端校验`,
          })
          void runBusiness(next2.placements)
          return
        }
      }
    }

    // 新货落点不成立：直接回池，保持"货物在哪"是确定的。
    // 以前它会卡在 RESERVED（池子里显示"操作中"、又抓不起来），只能靠
    // 「归还货物」按钮救回来——那是个只有开发者知道的状态洞。
    const returned = returnCargo(session, placed.id)
    setLanded(null)
    setSession(returned)
    engineRef.current?.setPlacements(returned.placements.map(toRenderable), { showIds: true })
    setStatus({
      tone: 'bad',
      text: `${placed.id} 落点不成立，已退回货物池`,
      detail: `${note}；重新拖一次并调整位置即可${manualText ? `；${manualText}` : ''}`,
    })
  }, [interiorLab, othersOf, session, runBusiness, restoreViewIfAuto, selectById, setManipMode])

  const release = useCallback(() => {
    const engine = engineRef.current
    const held = heldRef.current
    if (!engine || !held) return
    // 同一时刻只允许一次释放沉降：动画未结束时的重复 pointerup / 事件不再二次提交。
    if (fallRef.current) return
    heldRef.current = null
    sceneDragRef.current = false
    engine.setDragging(false)
    setGrabOffset(null)
    setDragPhase('idle')

    const others = othersOf(held.box.id)
    const from = held.box
    if (freeModeRef.current) {
      // V5.6.2：人工摆放态松手不做贴面、不做自由落体，直接保留用户拖入的 XYZ。
      finalize(from, null, held, undefined)
      return
    }
    /**
     * 落位前先做一次「贴齐下方顶面」。
     *
     * 手在斜视角下把两件同规格的货叠在一起，横向必然差几十毫米；只要差一点，
     * 底面就有悬空，支撑率就不到 100%，落位就会失败。这一步把"能不能对上"
     * 从人眼判断改成几何求解：容差内贴齐（四边齐平）→ 支撑率 100%。
     *
     * 注意顺序：**先对齐再下落**。若先落再对齐，动画会先停在歪的位置上，
     * 最后再横向一弹，看起来就是"穿帮"。
     */
    const seat = seatRef.current
      ? seatOnSupportBelow(toLabBox(from), others, interiorLab, { toleranceMm: SEAT_TOL_MM })
      : null
    const startPose: LabPlacement = seat?.ok ? { ...from, x: seat.x, y: seat.y } : from
    const fall = simulateFall(toLabBox(startPose), others, { stepMs: FALL_STEP_MS })
    const byId = fall.byId
    const target = { ...startPose, z: fall.z }

    // 对齐的那一挪立刻反映到场景里，别等落完再跳。
    if (seat?.ok) engine.previewMove(from.id, startPose.x, startPose.y, startPose.z, true)

    setStatus({
      tone: 'warn',
      text: `${from.id} 下落中（${fall.steps} 步，${Math.round(fall.durationMs)} ms）`,
      detail: seat?.ok ? `${seat.reason}（Δx ${Math.round(seat.dx)} / Δy ${Math.round(seat.dy)} mm）`
        : seat?.reason,
    })

    // 动画只碰 Mesh，不碰数据；落地那一刻才写会话。
    // token 把这次释放绑定到一个沉降会话：取消/撤销/重置/卸载会把 token 作废，
    // 旧 rAF 回调即使被触发也不得提交（一次释放只产生一次有效提交）。
    const durationMs = Math.min(420, Math.max(90, fall.durationMs))
    const started = performance.now()
    const startZ = startPose.z
    const token = fallTokenRef.current + 1
    fallTokenRef.current = token
    const commitFall = () => {
      if (fallRef.current?.token !== token) return
      fallRef.current = null
    setFallActive(false)
      rafRef.current = 0
      engine.previewMove(from.id, startPose.x, startPose.y, fall.z, true)
      try {
        finalize(target, byId, held, seat ?? undefined)
      } catch (err) {
        // 提交链异常：不留半截状态，画面/数据恢复到已提交会话（move 回抓取前原位）。
        const s = sessionRef.current
        if (held.mode === 'move' && held.origin) {
          engine.previewMove(held.origin.id, held.origin.x, held.origin.y, held.origin.z, true)
        } else if (s) {
          engine.setPlacements(s.placements.map(toRenderable), { showIds: true })
          engine.setStaged(s.staged ?? [])
        }
        setHeldPose(null)
        setSupportHint(null)
        setLanded(null)
        setStatus({
          tone: 'bad',
          text: `${from.id} 落位处理异常，已恢复原状（未提交）`,
          detail: String((err as Error)?.message ?? err),
        })
      }
    }
    const step = () => {
      if (fallRef.current?.token !== token) return
      const t = Math.min(1, (performance.now() - started) / durationMs)
      const ease = t * t
      const z = startZ + (fall.z - startZ) * ease
      engine.previewMove(from.id, startPose.x, startPose.y, z, true)
      if (t < 1) { rafRef.current = requestAnimationFrame(step); return }
      commitFall()
    }
    fallRef.current = { token, id: from.id, finish: commitFall }
    setFallActive(true)
    rafRef.current = requestAnimationFrame(step)
  }, [finalize, interiorLab, othersOf])

  // ---- Gate Z3-A：可见 Gizmo 操纵会话 -------------------------------------

  /**
   * 选中已落位货 + 选定操控模式时，画出可见 Gizmo。
   * 通常在抓取（held）态不显示：抓取靠射线跟随，二者不叠加，避免手柄挡住拾取。
   */
  useEffect(() => {
    const engine = engineRef.current
    if (!engine) return
    const target = !heldPose && selectedId
      ? session.placements.find((p) => p.id === selectedId) ?? null
      : null
    // numeric 是面板输入模式，不是 SceneEngine 的 Gizmo 轴向模式。
    // P3.1 收敛：manipMode 只可能是 'screen' | null，直接交给引擎；历史轴向模式不再传入。
    engine.setManipGizmo(target ? toRenderable(target) : null, target ? manipMode : null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [manipMode, selectedId, heldPose, engineSeq, session.placements])

  /**
   * 松手提交：一次拖动 = 一条 Undo 记录（snapshotOf 只压一次）。
   *
   * Gate Z7 实测缺陷 V3（本轮最严重的一条）：旧实现只用 `movePlacement`
   * 把新坐标写进 session，**没有跑 checkPose**。结果是把一件货从柜底沿 Z
   * 拖到 1095mm 松手后，它真的悬在 1 米高空被记成"落定并接触"，状态栏还说
   * "已按 Z 手柄移动"。这直接违反"柜内不存在悬空高度"这条红线，而且
   * Validator 之后也看不出问题（坐标本身不重叠、不越界）。
   *
   * 现在提交阶段与数值输入走**同一条**预检：moveWithConstraints（逐轴 Swept）
   * → checkPose（越界 / 重叠 / 支撑率）→ 通过才落快照。被拒时画面退回原位、
   * 不写历史、并说明原因。
   */
  const commitGizmoDrag = useCallback((id: string, pose: { x: number; y: number; z: number },
                                       mode: string,
                                       previewBlocked: Array<{ axis: 'x' | 'y' | 'z';
                                         dir: number; byId: string | null }> = [],
                                       rawTarget?: { x: number; y: number; z: number },
                                       gizmoOrigin?: { x: number; y: number; z: number },
                                       revision?: number,
                                       previewRevisionAtRelease?: number | null) => {
    const self = session.placements.find((p) => p.id === id)
    if (!self) return
    const manualFree = freeModeRef.current
    // V5.6.2 人工自由摆放：SCREEN 不触发沉降/自动推荐；Z 严格按手柄目标保留。
    const isScreen = !manualFree && mode === 'screen'
    // STACK-LINK V1.2：绿色预览与最终提交必须是同一目标版本。若版本不同，
    // 以最终真实计算为准（绝不静默提交绿框），并把不一致写进决策日志。
    // 释放时反馈已清空，所以优先使用释放前捕获的版本。
    const previewRevision = previewRevisionAtRelease ?? gizmoFeedbackRef.current?.revision ?? null
    const revisionMatches = revision == null || previewRevision === revision
    // VIS-1.2：SCREEN 的三维候选 Z 是真实沉降起点，不能在这里打回原值。
    // 释放后一律沿业务 -Z 找首次合法接触（firstContactZ/simulateFall），
    // 只用沉降后的位姿去 checkPose —— 目标 Z 可自由变化，最终绝不悬空。
    const want = { x: pose.x, y: pose.y, z: pose.z }
    if (Math.abs(want.x - self.x) < 0.5 && Math.abs(want.y - self.y) < 0.5
      && Math.abs(want.z - self.z) < 0.5) {
      // 没有实际位移：不写历史、不动画面。调用方已给出"仅点选"的提示。
      engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
      return
    }
    const others = othersOf(self.id)
    const othersBoxes = others.map(toLabBox)
    // STACK-LINK V1.2：路径合法性已在逐帧 pointermove 中从当前预览位姿增量
    // Swept 验证过；松手时不得再从 session 地面位姿重放整段 X→Y→Z，否则
    // "先抬升后横移"会被按地面高度误判受阻。这里只对最后一次有效预览位姿
    // 做零位移复核，越界/重叠/支撑仍由下面的 checkPose 裁决。
    const swept = manualFree
      ? {
        ...clampManualPose({ ...toLabBox(self), ...pose }, interiorLab),
        blocked: [] as ReturnType<typeof moveWithConstraints>['blocked'],
        slid: true,
      }
      : moveWithConstraints(
        { ...toLabBox(self), ...pose }, { dx: 0, dy: 0, dz: 0 }, othersBoxes, interiorLab)
    // 预览逐帧已经被 Swept 夹到可达位，必须把预览阶段的阻挡一起记下来，
    // 才不会把"被障碍挡住"误报成自由到达。
    const blocked = [...swept.blocked, ...previewBlocked]
    let finalPose = { x: swept.x, y: swept.y, z: swept.z }
    let settle: { called: boolean; firstContact: { z: number; byId: string | null } | null;
      z: number; byId: string | null } | null = null
    if (isScreen) {
      // 与普通平移拖拽同一条物理链：先取真实目标 AABB，沿业务 Z 负方向下沉到
      // firstContact（箱底 floor=0 也是合法接触面），再对最终位姿跑 checkPose。
      const atTarget = toLabBox({ ...self, ...finalPose })
      const contactBefore = firstContactZ(atTarget, othersBoxes, 0)
      const fall = simulateFall(atTarget, othersBoxes, { stepMs: FALL_STEP_MS })
      finalPose = { ...finalPose, z: fall.z }
      settle = { called: true, firstContact: contactBefore, z: fall.z, byId: fall.byId }
    }
    /**
     * AUTO-PLACE-1.1：边界/碰撞/物理只看「真实货物候选 AABB」。
     *
     * `rawTarget` 是手柄位移换算出的操作意图（可能在柜外），只用于展示和触发
     * 搜索；`swept` 才是预览里那件货的真实候选位姿。旧实现用 rawTarget 直接
     * 拒绝，而画面里的货已经被 Swept 夹在箱内——XY-13 的 2722mm 误报即由此而来。
     */
    const autoNeed = pctRef.current != null
      ? Math.min(1, Math.max(0, pctRef.current as number)) : thresholdRef.current
    autoCancelRef.current = false
    // 只在 SCREEN 启用"沉降 + 就近推荐"。XY/XZ/YZ/X/Y/Z 沿用 Z7 既有语义：
    // 用户指定的 Z 就是候选 Z，悬空必须拒绝，不能被自动沉降到柜底冒充成功。
    const rawPose = { ...(rawTarget ?? pose) }
    const sweptPose = { x: swept.x, y: swept.y, z: swept.z }
    const autoPlan: AutoPlacementPlan = isScreen
      ? planAutoPlacement({
        self: toLabBox(self),
        others: othersBoxes,
        interior: interiorLab,
        target: rawPose,
        swept: sweptPose,
        from: { x: self.x, y: self.y, z: self.z },
        supportMin: autoNeed,
        maxCandidates: 3,
        maxChecks: 600,
        timeBudgetMs: 80,
        isCancelled: () => autoCancelRef.current,
      })
      : {
        status: 'DIRECT_PLACEMENT', target: rawPose, swept: sweptPose,
        handleBounds: [], cargoBounds: [], direct: true, best: null, candidates: [],
        checked: 0, elapsedMs: 0,
        reason: '非 SCREEN 模式沿用既有 Z7 / Swept + checkPose 判定',
        method: 'CARGO_CANDIDATE_AABB',
      }
    if (autoPlan.status === 'DIRECT_PLACEMENT' && autoPlan.best) {
      finalPose = { ...autoPlan.best.pose }
    }
    const verdict = manualFree
      ? manualGeometricVerdict({ ...toLabBox(self), ...finalPose }, othersBoxes, interiorLab)
      : checkPose(
        { cargo_id: self.id, ...finalPose,
          length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm },
        othersBoxes.map((b) => ({
          cargo_id: b.id, x: b.x, y: b.y, z: b.z,
          length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
        })),
        interiorLab,
      )
    const autoForLog = {
      status: autoPlan.status,
      handleBounds: autoPlan.handleBounds,
      cargoBounds: autoPlan.cargoBounds,
      checked: autoPlan.checked,
      elapsedMs: autoPlan.elapsedMs,
      candidates: autoPlan.candidates.map((c) => ({
        pose: c.pose, distanceMm: c.distanceMm, verticalMm: c.verticalMm,
        supportRatio: c.supportRatio, needsSmartLift: c.needsSmartLift, reason: c.reason,
      })),
    }
    const decision = (outcome: 'COMMITTED' | 'ROLLED_BACK' | 'CANCELLED', reasonText: string) => {
      const reason = revisionMatches ? reasonText
        : `${reasonText}；绿色预览版本 ${previewRevision} 与释放版本 ${revision} 不一致，已按最终真实计算裁决`
      lastGizmoRef.current = {
        mode,
        revision: revision ?? null,
        previewRevision,
        revisionMatches,
        origin: { ...(gizmoOrigin ?? self) },
        candidate: { ...pose }, swept: { x: swept.x, y: swept.y, z: swept.z },
        blocked: blocked.map((b) => ({ axis: b.axis, dir: b.dir, byId: b.byId })),
        screenProbe: isScreen ? (engineRef.current?.manipDebug() ?? null) : null,
        settle,
        verdict: { ok: verdict.ok, message: verdict.message, unsupported: verdict.unsupported,
          supportRatio: verdict.supportRatio, overlaps: [...verdict.overlaps],
          outOfBounds: [...verdict.outOfBounds] },
        autoPlacement: autoForLog,
        outcome, reason,
      }
    }
    // V5.6.2 人工自由摆放：路径无中间货物阻挡，最终目标做完整几何校验；
    // 不自动沉降、不伪造支撑、不关闭最终碰撞检查。
    if (manualFree) {
      if (!verdict.ok) {
        engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
        const detail = `人工摆放几何不成立：${verdict.message}；位置已恢复，未写历史`
        setStatus({ tone: 'bad', text: `${id} 的 ${mode.toUpperCase()} 拖动被拒绝，货物保持原位`,
          detail })
        decision('ROLLED_BACK', detail)
        return
      }
      const manualVerdict = verdict as ReturnType<typeof manualGeometricVerdict>
      const moved: LabPlacement = { ...self, ...finalPose, landing: manualLanding(manualVerdict) }
      const base = snapshotOf(session, `人工 Gizmo ${mode} ${id}`)
      let next = movePlacement(base, moved)
      setSession(next)
      setLanded(moved)
      landedRef.current = moved
      setGravityState('MANUAL_FREE')
      engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
      setStatus({
        tone: 'ok',
        text: `${id} 已按 ${mode.toUpperCase()} 手柄自由调整（X${Math.round(finalPose.x)} / Y${Math.round(finalPose.y)} / Z${Math.round(finalPose.z)}，未执行重力落位）`,
        detail: `${manualVerdict.supportNote}；一次撤销可回到操作前`,
      })
      decision('COMMITTED', manualVerdict.supportNote)
      void runBusiness(next.placements)
      return
    }
    // 原候选确实站不住：展示推荐，但绝不静默提交（布局保持原样等用户确认）。
    if (autoPlan.status === 'RECOMMENDED_PLACEMENT' && autoPlan.best) {
      engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
      const pending: AutoPending = {
        id, mode, origin: { ...(gizmoOrigin ?? self) },
        rawTarget: { ...(rawTarget ?? pose) },
        swept: { x: swept.x, y: swept.y, z: swept.z },
        blocked, plan: autoPlan,
      }
      setAutoPending(pending)
      autoPendingRef.current = pending
      engineRef.current?.previewRecommendedPlacement(toRenderable(self), autoPlan.best.pose,
        `推荐 1 · ${Math.round(autoPlan.best.distanceMm)}mm`)
      const handleHint = autoPlan.handleBounds.length
        ? `手柄意图越界（仅调试）：${autoPlan.handleBounds.join('；')}；` : ''
      setStatus({
        tone: 'warn',
        text: `${id} 原候选未提交；已找到 ${autoPlan.candidates.length} 个合法邻近位置，请确认`,
        detail: `${handleHint}真实货物候选：${autoPlan.cargoBounds.length ? autoPlan.cargoBounds.join('；') : 'AABB 在箱内但落位不成立'}。${autoPlan.reason}；搜索 ${autoPlan.checked} 个候选 / ${autoPlan.elapsedMs}ms`,
      })
      decision('ROLLED_BACK', `等待用户确认推荐位置；${autoPlan.reason}`)
      return
    }
    if (autoPlan.status !== 'DIRECT_PLACEMENT' || !verdict.ok) {
      // 预览已经画到目标位置了，必须退回去——否则用户看到"货在那"，session 里却在原位。
      engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
      const why = autoPlan.status === 'CANCELLED' || autoPlan.status === 'BUDGET_EXHAUSTED'
        ? autoPlan.reason
        : autoPlan.status === 'NO_VALID_PLACEMENT'
          ? `真实货物候选不成立：${autoPlan.cargoBounds.join('；') || verdict.message || '无合法邻近位置'}；${autoPlan.reason}`
          : verdict.message || '目标位置越界 / 与其它货重叠 / 支撑不足'
      const floating = Math.abs(finalPose.z - self.z) > 0.5 && finalPose.z > 0.5
      const detail = floating
        ? `${why}。柜内不存在悬空高度：只抬高不找支撑面无法提交，可改用智能搬运规划落位。`
        : `${why}。${autoPlan.handleBounds.length ? `（手柄意图越界仅作调试：${autoPlan.handleBounds.join('；')}）` : ''}`
      setStatus({
        tone: 'bad',
        text: `${id} 的 ${mode.toUpperCase()} 拖动被拒绝，货物保持原位`,
        detail: isScreen && blocked.length
          ? `${detail}目标路径存在障碍；需要跨越障碍时请使用智能搬运（Smart Lift）。`
          : detail,
      })
      decision('ROLLED_BACK', detail)
      return
    }
    const reachedAll = isScreen
      ? Math.abs(finalPose.x - want.x) <= 0.5 && Math.abs(finalPose.y - want.y) <= 0.5
      : Math.abs(finalPose.x - want.x) <= 0.5 && Math.abs(finalPose.y - want.y) <= 0.5
        && Math.abs(finalPose.z - want.z) <= 0.5
    const moved: LabPlacement = { ...self, ...finalPose }
    if (isScreen && settle) {
      const contact = contactsOf(toLabBox(moved), othersBoxes)
      const onFloor = finalPose.z <= 0.5
      moved.landing = {
        contactIds: contact.ids, onFloor,
        supportRatio: onFloor ? 1 : verdict.supportRatio,
        status: 'CANDIDATE',
        note: onFloor ? 'SCREEN 落位：识别到柜底支撑'
          : `SCREEN 落位：由 ${settle.byId ?? (contact.ids.join('、') || '下方货物')} 支撑 ${(verdict.supportRatio * 100).toFixed(0)}%`,
      }
    }
    const base = snapshotOf(session, `Gizmo ${mode} ${id}`)
    let next = movePlacement(base, moved)
    const gravity = cascadeAfterRemoval(next.placements, interiorLab, {
      need: (pctRef.current != null ? Math.min(1, Math.max(0, pctRef.current)) : thresholdRef.current),
      removed: { ...self },
    })
    if (gravity && (gravity.moves.length || gravity.unresolved.length)) {
      next = { ...next, placements: applyCascade(next.placements, gravity) }
    }
    setSession(next)
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    /**
     * 必须同步 `landed` —— 它是右侧「已落位货物」读数的**独立**状态源，
     * 不是从 session 派生的。Gate Z7 实测缺陷 V2：只 setSession 不 setLanded，
     * 结果是三维画面和状态栏都说"落点 Z 163"，而右侧坐标框仍显示 Z 0，
     * 用户看到两个互相矛盾的坐标，且 Z 输入框的 key 不刷新、值也不跟着走。
     */
    const committed = next.placements.find((p) => p.id === id)
    if (committed) {
      setLanded(committed)
      landedRef.current = committed
    }
    // 预览阶段被 Swept 夹住时，want 本身就是可达位；仍要明确提示障碍，
    // 不能因为"最终落点 = 目标"就假装路径一路畅通。
    const blockedHint = isScreen && blocked.length
      ? '；路径受阻，跨越障碍请使用智能搬运（Smart Lift）' : ''
    // VIS-1.2：目标高度与最终落位高度分开报。沉降把货落回支撑面是正常路径，
    // 不能因为预览里抬高过就报成"受阻"，也不能默默吞掉这次高度变化。
    const heightHint = isScreen && Math.abs(finalPose.z - want.z) > 0.5
      ? ` · 目标高度 ${Math.round(want.z)} mm → 实际落位 ${Math.round(finalPose.z)} mm` : ''
    const detail = reachedAll
      ? `落点 (${Math.round(finalPose.x)}, ${Math.round(finalPose.y)}, ${Math.round(finalPose.z)}) mm · package_id/尺寸不变${isScreen && settle ? ` · ${moved.landing?.note ?? ''}` : ''}${heightHint}${blockedHint}`
      : `目标 (${Math.round(want.x)}, ${Math.round(want.y)}, ${Math.round(want.z)}) 受阻，停在可达位 (${Math.round(finalPose.x)}, ${Math.round(finalPose.y)}, ${Math.round(finalPose.z)}) mm${heightHint}${blockedHint}`
    setStatus({ tone: reachedAll ? 'ok' : 'warn',
      text: `${id} 已按 ${mode.toUpperCase()} 手柄移动（一次撤销可回到操作前）`,
      detail })
    decision('COMMITTED', detail)
    void runBusiness(next.placements)
  }, [session, interiorLab, othersOf, runBusiness])

  /**
   * AUTO-PLACE-1.1：用户确认某个推荐位姿后一次性提交。
   *
   * 确认前：只有蓝色候选框 + 绿色推荐框，正式 LabSession 未变；
   * 确认后：仍走 snapshotOf → movePlacement → checkPose 已通过的位姿 → 一次撤销
   * 记录。绝不修改其它货物，也不把 Ghost 加进 occupancy。
   */
  const confirmAutoCandidate = useCallback((index: number): boolean => {
    const pending = autoPendingRef.current
    if (!pending) return false
    const candidate: AutoCandidate | undefined = pending.plan.candidates[index]
    const self = session.placements.find((p) => p.id === pending.id)
    if (!candidate || !self) return false
    // 路径硬门槛：普通路径受阻且 Smart Lift 也没找到路径时，禁止"瞬移提交"。
    // 起点已与别人重叠时会出现这种情况——必须先移开，不能靠推荐直接跳过去。
    if (candidate.needsSmartLift && !candidate.pathKind) {
      setStatus({ tone: 'bad', text: `${self.id} 推荐位暂不可提交：路径被阻挡`,
        detail: `${candidate.reason}；请先解除起点重叠或改用智能搬运重新规划，不能瞬移到推荐位。` })
      return false
    }
    const others = othersOf(self.id).map(toLabBox)
    const finalPose = candidate.pose
    // 二次复核：推荐是搜索阶段算出的，提交阶段再跑一次 checkPose，
    // 防止 UI 停留期间会话已被其它操作改动。
    const verdict = checkPose(
      { cargo_id: self.id, ...finalPose,
        length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm },
      others.map((b) => ({ cargo_id: b.id, x: b.x, y: b.y, z: b.z,
        length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm })),
      interiorLab,
    )
    if (!verdict.ok) {
      setStatus({ tone: 'bad', text: `${self.id} 推荐位置已失效，未提交`,
        detail: verdict.message || '会话已变化，请重新拖动后再推荐' })
      return false
    }
    const moved: LabPlacement = { ...self, ...finalPose,
      landing: { contactIds: contactsOf(toLabBox({ id: self.id, ...finalPose,
        length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm }), others).ids,
        onFloor: finalPose.z <= 0.5,
        supportRatio: finalPose.z <= 0.5 ? 1 : verdict.supportRatio,
        status: 'CANDIDATE' as const,
        note: `智能就近落位：${candidate.reason}` } }
    const base = snapshotOf(session, `AUTO-PLACE ${pending.id} 推荐 #${index + 1}`)
    let next = movePlacement(base, moved)
    const gravity = cascadeAfterRemoval(next.placements, interiorLab, {
      need: pctRef.current != null ? Math.min(1, Math.max(0, pctRef.current)) : thresholdRef.current,
      removed: { ...self },
    })
    if (gravity && (gravity.moves.length || gravity.unresolved.length)) {
      next = { ...next, placements: applyCascade(next.placements, gravity) }
    }
    setSession(next)
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
    engineRef.current?.clearRecommendedPlacement()
    engineRef.current?.clearScreenLanding()
    const committed = next.placements.find((p) => p.id === self.id)
    if (committed) { setLanded(committed); landedRef.current = committed }
    autoPendingRef.current = null
    setAutoPending(null)
    autoCancelRef.current = true
    const detail = `推荐 #${index + 1}：X${Math.round(finalPose.x)} / Y${Math.round(finalPose.y)} / Z${Math.round(finalPose.z)} mm；`
      + `距目标 ${Math.round(candidate.distanceMm)}mm / 垂直 ${Math.round(candidate.verticalMm)}mm；`
      + `支撑 ${(candidate.supportRatio * 100).toFixed(0)}%${candidate.needsSmartLift ? '；按 Smart Lift 路径复核' : ''}`
    if (lastGizmoRef.current) {
      lastGizmoRef.current = { ...lastGizmoRef.current, outcome: 'COMMITTED', reason: detail }
    }
    setStatus({ tone: 'ok', text: `${self.id} 已按推荐位置提交（一次撤销可回到操作前）`, detail })
    void runBusiness(next.placements)
    return true
  }, [session, interiorLab, othersOf, runBusiness])

  /** AUTO-PLACE-1.1：取消推荐；正式布局、Undo 栈与件数均不变。 */
  const cancelAutoRecommendation = useCallback(() => {
    const pending = autoPendingRef.current
    if (pending) {
      engineRef.current?.previewMove(pending.id, pending.origin.x, pending.origin.y, pending.origin.z, true)
    }
    engineRef.current?.clearRecommendedPlacement()
    autoPendingRef.current = null
    setAutoPending(null)
    autoCancelRef.current = true
    if (lastGizmoRef.current) {
      lastGizmoRef.current = { ...lastGizmoRef.current, outcome: 'CANCELLED', reason: '用户取消智能推荐，正式布局未改变' }
    }
    setStatus({ tone: 'idle', text: '已取消智能推荐，货物保持原位',
      detail: '未写 LabSession、未产生撤销记录、其它货物未移动' })
  }, [])

  /**
   * 按下瞬间为单轴拖动快照「固定标尺」。
   *
   * 为什么在按下时算、全程不再重算
   * ------------------------------
   * 实测（Gate Z7 02 号）：同一视角下，1000mm 的屏幕投影长度会随货物高度变化
   * ——iso 视角下同一点从 52.7px 涨到 64.5px（+22%），靠边的点可达 +50%。
   * 若每帧都用当前位姿重算，就会形成「位置 → 增益 → 位置」的反馈回路：
   * 越往上拖每像素走的毫米越多，手感忽轻忽重，还可能出现来回振荡。
   * 标尺一固定，位移就是像素的线性函数，可预测、可复现。
   *
   * 返回 null 表示该轴投影不可用（正对镜头/数据无效）。
   */
  const axisSpecAt = useCallback((
    engine: NonNullable<typeof engineRef.current>,
    mode: 'x' | 'y' | 'z',
    at: { x: number; y: number; z: number },
  ): AxisProjection | null => {
    const base = engine.projectInteriorMm(at.x, at.y, at.z)
    const tip = mode === 'x' ? engine.projectInteriorMm(at.x + AXIS_PROBE_MM, at.y, at.z)
      : mode === 'y' ? engine.projectInteriorMm(at.x, at.y + AXIS_PROBE_MM, at.z)
        : engine.projectInteriorMm(at.x, at.y, at.z + AXIS_PROBE_MM)
    if (!base || !tip) return null
    const dx = tip.x - base.x
    const dy = tip.y - base.y
    return classifyAxisProjection(dx, dy, Math.hypot(dx, dy))
  }, [])

  /** Gizmo 按下：命中手柄才接管；否则交回原有射线抓取。 */
  const beginGizmoDrag = useCallback((e: React.PointerEvent): boolean => {
    const engine = engineRef.current
    if (!engine || !manipMode || heldRef.current) return false
    const hit = engine.pickManipHandle(e.nativeEvent)
    if (!hit) return false
    const target = selectedId ? session.placements.find((p) => p.id === selectedId) : null
    if (!target) return false
    // 新的手柄按下即作废上一轮待确认推荐（不写 session，不给旧推荐留幽灵框）。
    if (autoPendingRef.current) {
      autoCancelRef.current = true
      autoPendingRef.current = null
      setAutoPending(null)
      engine.clearRecommendedPlacement()
    }
    // VIS-1.1：SCREEN 的参考平面必须在 pointerdown 这一刻固定；
    // 之后货位预览和相机微动都不能改变它的高度。
    engine.snapshotManipPlane()
    // STACK-LIFT V1.1 P0-1：若该货有未提交的高度预览（面板刚调过），拖动起点
    // 必须继承预览高度，否则面板 adjusted 的高度会在 pointermove 时被 session 值覆盖
    // （Gate A1 真机复现：面板 0→10，拖动 origin 仍为 0）。
    const pend = zPendingRef.current
    const startZ = pend && pend.id === target.id ? pend.z : target.z
    const origin = { x: target.x, y: target.y, z: startZ }
    // Gizmo 接管后清掉该货的面板预览，避免面板与 Gizmo 两份状态并存导致显示矛盾。
    if (pend && pend.id === target.id) {
      zPendingRef.current = null
      setZPending(null)
    }

    // 单轴：先判投影质量。严重退化时**不允许开始**——否则用户按住手柄、
    // 使劲拖、屏幕上什么都没发生，只会认为"手柄坏了"。宁可当场说清并指向
    // 与相机无关的高度面板。
    let spec: AxisProjection | null = null
    if (hit === 'x' || hit === 'y' || hit === 'z') {
      spec = axisSpecAt(engine, hit, origin)
      if (!spec || spec.grade === 'DEGENERATE') {
        const axisName = hit.toUpperCase()
        setStatus({
          tone: 'warn',
          text: `${axisName} 轴在当前视角下投影退化，未开始拖动`,
          detail: hit === 'z'
            ? `${spec ? spec.reason : '投影不可用'}。请用右侧高度面板的滑块/数值输入调高度（与视角无关），或先转动镜头。`
            : `${spec ? spec.reason : '投影不可用'}。请转动镜头后再拖，或用右侧数值输入。`,
        })
        zDegenerateRef.current = true
        // 必须吞掉这次按下：否则会落到射线抓取，把已落位的货抓起来。
        return true
      }
    }

    gizmoDragRef.current = {
      id: target.id, mode: hit, origin,
      originPointer: { clientX: e.clientX, clientY: e.clientY },
      spec,
      lastPointer: { clientX: e.clientX, clientY: e.clientY },
      raw: origin, last: origin, lastBlocked: [], moved: false, pointerId: e.pointerId,
      heightAdjustMm: 0, revision: 0,
    }
    setGizmoActive(true)
    try {
      (e.target as HTMLElement).setPointerCapture?.(e.pointerId)
      dragCaptureElRef.current = e.target as HTMLElement
    } catch { /* ignore */ }
    zDegenerateRef.current = false
    // COARSE 不拦，但必须提前说：能拖，只是做不了毫米级。
    const coarse = spec && spec.grade === 'COARSE'
    setStatus({
      tone: coarse ? 'warn' : 'warn',
      text: `${hit.toUpperCase()} 手柄拖动中${coarse ? '（当前视角较粗）' : ''}`,
      detail: coarse
        ? `${spec!.reason}。松手提交一次事务；中途 Esc 取消。`
        : '松手提交一次事务；中途 Esc 取消',
    })
    return true
  }, [manipMode, selectedId, session.placements, axisSpecAt])

  /** Gizmo 移动：Z2 数学层给增量 → moveWithConstraints 逐帧预览（不写 session）。 */
  const moveGizmoDrag = useCallback((e: React.PointerEvent): boolean => {
    const g = gizmoDragRef.current
    const engine = engineRef.current
    if (!g || !engine || g.pointerId !== e.pointerId) return false
    const pointer = { clientX: e.clientX, clientY: e.clientY }

    /**
     * 三段式取增量 —— 全部是「相对按下点的累计」，不是帧间增量。
     *
     * 旧的实现用 `manipDragDelta(lastPointer, 当前)` 得到帧间增量，再叠到固定
     * origin 上，等价于只保留最后一帧的位移（实测 120px：1步 1450mm / 12步
     * 163mm / 30步 65mm）。改成累计后，位移只取决于指针走了多远。
     */
    let delta: { dx: number; dy: number; dz: number } | null = null
    if (g.mode === 'x' || g.mode === 'y' || g.mode === 'z') {
      // 单轴：用按下时快照的固定标尺，拖动期间不再重算（不换算法、不抖增益）
      const mm = g.spec ? axisDeltaMm(g.spec, g.originPointer, pointer) : null
      if (mm === null) {
        const touchesZ = g.mode === 'z'
        if (touchesZ && !zDegenerateRef.current) {
          zDegenerateRef.current = true
          setStatus({
            tone: 'warn',
            text: '当前视角下 Z 轴投影退化（几乎正对镜头），拖动不再产生位移',
            detail: '这是几何退化，不是故障：请松开手柄，用右侧高度面板的滑块或数值输入调高度（与视角无关）',
          })
        }
        // STACK-LINK V1.2：退化帧不得留下上一帧的绿色预测当作有效结果。
        engine.clearScreenLanding()
        putGizmoFeedback(null)
        g.lastPointer = pointer
        return true
      }
      delta = { dx: g.mode === 'x' ? mm : 0, dy: g.mode === 'y' ? mm : 0, dz: g.mode === 'z' ? mm : 0 }
    } else {
      // 平面 / 屏幕：同一个 `manipDragDelta`，但把**起点固定成按下点**，
      // 于是它返回的是累计位移而不是帧间增量（参考平面在按下时已快照）。
      delta = engine.manipDragDelta(g.originPointer, pointer)
      if (!delta) {
        // VIS-1.2：SCREEN 退化时绝不静默退回 dz=0 的假拖拽；明确告知暂不可用，
        // 并给出可替代的 XY / Z 操纵器。本次不产生预览、不写历史。
        if (g.mode === 'screen') {
          if (!zDegenerateRef.current) {
            zDegenerateRef.current = true
            setStatus({
              tone: 'warn',
              text: '当前视角下 SCREEN 自由拖拽暂不可用，货物保持原位',
              detail: '三维目标无法可靠计算（射线与操纵平面退化）。请转动镜头后重试，或用右侧高度面板 / 数值输入微调。',
            })
          }
        } else {
          const touchesZ = g.mode === 'xz' || g.mode === 'yz'
          if (touchesZ && !zDegenerateRef.current) {
            zDegenerateRef.current = true
            setStatus({
              tone: 'warn',
              text: '当前视角下含 Z 的平面拖动退化，拖动不再产生位移',
              detail: '请松开手柄，用右侧高度面板的滑块或数值输入调高度（与视角无关）',
            })
          }
        }
        // STACK-LINK V1.2：同单轴退化帧，立即清掉陈旧绿色预测。
        engine.clearScreenLanding()
        putGizmoFeedback(null)
        g.lastPointer = pointer
        return true
      }
    }
    g.lastPointer = pointer

    // origin 固定：每次都是"按下点 + 累计位移"，所以不会把误差一帧帧攒起来。
    // STACK-LIFT V1.1 P0-1：z 再叠加 heightAdjustMm（面板/键盘累积的高度调整），
    // 使 pointermove 不会把刚刚调好的高度冲掉（Gate A2 复现缺陷）。
    const raw = {
      x: g.origin.x + delta.dx,
      y: g.origin.y + delta.dy,
      z: g.origin.z + delta.dz + g.heightAdjustMm,
    }
    // 显式锁 Z 的模式仍锁 Z（XY 平面 / 单 X / 单 Y 语义不变）；
    // z / screen / xz / yz 保留高度偏移。
    if (g.mode === 'x') { raw.y = g.origin.y; raw.z = g.origin.z }
    if (g.mode === 'y') { raw.x = g.origin.x; raw.z = g.origin.z }
    if (g.mode === 'z') { raw.x = g.origin.x; raw.y = g.origin.y }
    if (g.mode === 'xy') raw.z = g.origin.z
    // VIS-1.2：SCREEN 保留完整三维候选（含 dz），供预览与释放沉降使用。
    // 只有 XY / 单轴手柄显式锁自己的第三轴；SCREEN 不在这里改任何轴。
    if (g.mode === 'xz') raw.y = g.origin.y
    if (g.mode === 'yz') raw.x = g.origin.x
    const self = session.placements.find((p) => p.id === g.id)
    if (!self) return true
    // STACK-LINK V1.2：必须从**当前预览位姿**做增量扫掠，而不是每帧从 session
    // 里的已提交位姿重放整段位移。旧写法在"先抬升、后横移"时会按地面高度
    // 先扫 X，导致货被底座挡在旁边（用户截图的核心症状）。raw 仍由固定
    // origin + 累计指针位移生成，所以不会因改用 g.last 起点而累积误差。
    // V5.6.2 人工自由摆放：路径不做中间货物拦截（与暂存入柜共用同一 Ghost 预览），
    // 只夹紧柜内边界；重叠/越界在最终提交时完整校验，非法目标回滚。
    const manualFree = freeModeRef.current
    const moved = manualFree
      ? {
        ...clampManualPose({ ...toLabBox(self), ...raw }, interiorLab),
        blocked: [] as ReturnType<typeof moveWithConstraints>['blocked'],
        slid: true,
      }
      : moveWithConstraints(
        { ...toLabBox(self), ...g.last },
        { dx: raw.x - g.last.x, dy: raw.y - g.last.y, dz: raw.z - g.last.z },
        othersOf(self.id), interiorLab)
    const next = { ...self, x: moved.x, y: moved.y, z: moved.z }
    g.raw = { ...raw }
    g.last = { x: next.x, y: next.y, z: next.z }
    g.lastBlocked = moved.blocked.map((b) => ({ axis: b.axis as 'x' | 'y' | 'z', dir: b.dir, byId: b.byId }))
    g.moved = true
    engine.previewMove(next.id, next.x, next.y, next.z,
      manualFree || moved.blocked.length === 0)
    setGizmoPose({ id: next.id, x: next.x, y: next.y, z: next.z })
    // STACK-LINK V1.2：紫色实体(g.last)、蓝色意图(raw)、绿色落点必须同帧同版本。
    // revision 每次目标变化都递增；预测与画帧共用同一 revision，旧结果不得覆盖新结果。
    g.revision += 1
    const revision = g.revision
    const preview = !manualFree && g.mode === 'screen'
      ? resolveScreenPreview(g.id, g.last, raw, revision)
      : null
    putGizmoFeedback({
      id: g.id, mode: g.mode,
      // STACK-LIFT V1.1 P0-1：current 反映"含高度调整的虚拟基准"，
      // 与 heightAdjustMm / 面板显示同源，避免拖动中读数与面板打架。
      current: { ...g.origin, z: g.origin.z + g.heightAdjustMm },
      target: { ...raw }, candidate: { ...g.last },
      delta: { dx: raw.x - g.origin.x, dy: raw.y - g.origin.y, dz: raw.z - g.origin.z },
      landing: preview?.landing ?? null,
      landingValid: preview?.valid ?? false,
      revision,
      blocked: moved.blocked.length > 0,
    })
    paintScreenLanding(preview, self, raw, revision)
    if (preview && !preview.valid) {
      setStatus({ tone: 'warn', text: `${g.id} 当前目标无合法落位，绿色预测已隐藏`,
        detail: '紫色目标仍随鼠标移动；绿色框只在真实 AABB 通过 firstContactZ / checkPose 后出现' })
    }
    return true
  }, [session.placements, othersOf, interiorLab, resolveScreenPreview, paintScreenLanding])

  /** Gizmo 松手：有实际移动才提交事务；仅点击不产生 Undo 记录。 */
  const endGizmoDrag = useCallback((e: React.PointerEvent): boolean => {
    const g = gizmoDragRef.current
    if (!g || g.pointerId !== e.pointerId) return false
    // STACK-LINK V1.2：必须在清空反馈前捕获最后一次绿色预览的版本，
    // 否则 commit 只能读到 null，无法证明"松手目标 == 绿色预览目标"。
    const previewRevisionAtRelease = gizmoFeedbackRef.current?.revision ?? null
    gizmoDragRef.current = null
    setGizmoActive(false)
    try { (e.target as HTMLElement).releasePointerCapture?.(e.pointerId) } catch { /* ignore */ }
    setGizmoPose(null)
    putGizmoFeedback(null)
    engineRef.current?.clearScreenLanding()
    if (g.moved && (Math.abs(g.last.x - g.origin.x) > 0.5
      || Math.abs(g.last.y - g.origin.y) > 0.5 || Math.abs(g.last.z - g.origin.z) > 0.5)) {
      commitGizmoDrag(g.id, g.last, g.mode, g.lastBlocked, g.raw,
        g.origin, g.revision, previewRevisionAtRelease)
    } else {
      // 无位移：仅点击，清理预览、不写历史。
      const engine = engineRef.current
      const self = session.placements.find((p) => p.id === g.id)
      if (engine && self) engine.previewMove(self.id, self.x, self.y, self.z, true)
      // SCREEN 退化已经给出明确提示，不能被"手柄点选"覆盖成正常态。
      if (!(g.mode === 'screen' && zDegenerateRef.current))
        setStatus({ tone: 'idle', text: '手柄点选未改变位置，未产生撤销记录' })
    }
    return true
  }, [commitGizmoDrag, session.placements])

  // ---- 指针与滚轮 ---------------------------------------------------------

  const onPointerMove = useCallback((e: React.PointerEvent) => {
    lastPointer.current = { clientX: e.clientX, clientY: e.clientY }
    if (gizmoDragRef.current) { moveGizmoDrag(e); return }
    if (e.buttons === 0 && !heldRef.current) return
    // 拖到待装栏上方时不再跟手：那一段是"准备归还"，继续算落点会让箱子
    // 贴到柜门/柜尾的夹紧位置，松手前看起来像"货自己跑了"。
    if (heldRef.current && insidePool(e.clientX, e.clientY)) return
    if (sceneDragRef.current && sceneGrabStartRef.current) {
      const dist = Math.hypot(e.clientX - sceneGrabStartRef.current.x,
        e.clientY - sceneGrabStartRef.current.y)
      // 画布点选容差内的抖动只算选中，不产生真实位移（避免重新选中时 Y 漂移）。
      if (dist < SCENE_CLICK_SLOP_PX) return
    }
    applyMove(e.clientX, e.clientY)
  }, [applyMove, insidePool, moveGizmoDrag])

  const onPointerDown = useCallback((e: React.PointerEvent) => {
    if (e.button !== 0) return
    lastPointer.current = { clientX: e.clientX, clientY: e.clientY }
    if (beginGizmoDrag(e)) return
    const engine = engineRef.current
    if (!engine) return
    if (heldRef.current) {
      // 悬浮中（拖拽已在侧栏松手，例如刚改完 Z）：在画布上点一下 = 放在这里。
      // 没有这一条，货物会一直跟着鼠标，用户找不到"确认落位"的动作。
      applyMove(e.clientX, e.clientY)
      sceneDragRef.current = false
      release()
      return
    }
    const grabbed = grabFromScene(e.clientX, e.clientY)
    if (grabbed) {
      sceneGrabStartRef.current = { x: e.clientX, y: e.clientY }
      sceneDragRef.current = true
      setDragPhase('dragging')
      try {
        (e.target as HTMLElement).setPointerCapture?.(e.pointerId)
        dragCaptureElRef.current = e.target as HTMLElement
      } catch { /* ignore */ }
    }
  }, [applyMove, grabFromScene, release, beginGizmoDrag])

  const onPointerUp = useCallback((e: React.PointerEvent) => {
    if (gizmoDragRef.current) { endGizmoDrag(e); return }
    sceneGrabStartRef.current = null
    const held = heldRef.current
    if (!held) return
    // 指针被 canvas 捕获了，松手事件也只会回到 canvas —— 所以"拖到待装栏松手"
    // 必须在这里判一次，否则会被当成"落在柜内"直接落位。
    // 注意：不在这里主动 releasePointerCapture —— 浏览器会在 pointerup 结束后
    // 自动释放；先释放会同步触发 lostpointercapture，被统一取消监听误判为中断。
    if (insidePool(e.clientX, e.clientY)) {
      sceneDragRef.current = false
      setDragPhase('idle')
      returnToPool(held.box.id, '已移回待装栏')
      return
    }
    /**
     * 柜外暂存区：松手落这里。
     *
     * 判定顺序放在"画布外 → 取消"之前：暂存区本来就在柜体外，先判取消会把
     * 每一次暂存都吃掉。但必须**在画布内判定之前**，否则拖到柜门与暂存区
     * 交界处会走落位而不是暂存。
     */
    const frame = stagingFrameRef.current
    const wp = engineRef.current?.pointOnWorkspaceFloor(e)
    // 门缝（DOOR_GAP）也算暂存：在柜门与暂存台之间松手，用户的意图是"放柜外"，
    // 不该被当成"落在柜内"去跑一次必然失败的柜内落位。
    const upZone = wp ? zoneOf(frame, wp.x, wp.y) : 'OUTSIDE'
    if (upZone === 'STAGING' || upZone === 'DOOR_GAP') {
      sceneDragRef.current = false
      if (held.fromStaged) settleStaged(held.box.id)
      else stageToStaging(held.box.id)
      return
    }
    if (sceneDragRef.current && !insideCanvas(e.clientX, e.clientY)) {
      // 拖到柜外又不在待装栏：不得把货留在柜外，恢复抓取前的位置。
      sceneDragRef.current = false
      cancelHold('未落在柜内也未进入待装栏，已恢复抓取前位置')
      return
    }
    sceneDragRef.current = false
    release()
  }, [cancelHold, insideCanvas, insidePool, interiorLab, release, returnToPool, settleStaged, stageToStaging, endGizmoDrag])

  /** 统一的高度调整入口：滚轮/快捷键/数字输入都走这里，绝不直接改坐标。 */
  const shiftHeight = useCallback((dz: number, label = '高度调整') => {
    const held = heldRef.current
    if (!held) return false

    /**
     * 暂存区里的高度调整：**按层跳**，不走柜内的 `moveWithConstraints`。
     *
     * 为什么必须分开：`moveWithConstraints` 拿 `interiorLab` 当边界，把柜高
     * 2350、柜内其他货的碰撞全都算进来。暂存区没有柜壁、没有高度上限，而且
     * 允许叠放——用柜内那套约束去夹，结果是"货刚抬一点就被挡住"，这正是
     * 用户说的"暂存区不能像集装箱内一样调整 Z 轴"。
     *
     * 按层跳（台面 → 第一层顶面 → 第二层顶面）而不是自由加减毫米：暂存区没有
     * 侧壁，自由高度会停在一个没有任何东西托着的位置，松手后要么消失、要么被
     * 强行拽走。按层跳保证每一步都站得住。
     */
    const heldFrame = stagingFrameRef.current
    const heldZone = zoneOf(heldFrame, held.box.x, held.box.y)
    // 判据是货物**当前所在空间**，不是它从哪里拿起来。柜外暂存货已经拖进柜内后，
    // Q/E / 高度面板必须走柜内 moveWithConstraints，否则用户永远调不了柜内高度。
    if (heldZone === 'STAGING' || heldZone === 'DOOR_GAP') {
      const frame = stagingFrameRef.current
      if (freeModeRef.current) {
        // V5.6.2：人工自由摆放态下，暂存抓起时 Q/E 也能直接抬升高度，
        // 拖入柜内后这个 Z 会被完整保留，不再被强制吸附到柜底。
        const fromZ = held.box.z
        const nextZ = Math.min(Math.max(0, fromZ + dz),
          interiorLab.height_mm - held.box.height_mm)
        const next = { ...held.box, z: nextZ }
        held.box = next
        held.z = nextZ
        engineRef.current?.previewMove(next.id, next.x, next.y, next.z, true)
        setHeldPose({ id: next.id, x: next.x, y: next.y, z: next.z })
        zStatusRef.current = { source: label, fromZ, requestedZ: fromZ + dz,
          allowedZ: nextZ, block: null }
        setZStatus(zStatusRef.current)
        setStatus({ tone: 'warn', text: `${label}：人工高度 Z ${Math.round(nextZ)} mm`,
          detail: '拖入柜内后保留此 Z；不会自动吸附地坪或执行重力落位' })
        return true
      }
      const step = stagedLayerStep({
        cargo: {
          id: held.box.id,
          length_mm: held.box.length_mm, width_mm: held.box.width_mm,
          height_mm: held.box.height_mm,
        },
        staged: (session.staged ?? []).filter((s) => s.id !== held.box.id),
        frame,
        at: {
          sx: held.box.x - frame.originX,
          sy: held.box.y - frame.originY,
          sz: held.box.z,
        },
        dir: dz > 0 ? 1 : -1,
      })
      if (!step) {
        setStatus({
          tone: 'warn',
          text: `${label}：${dz > 0 ? '上方没有可放的位置' : '已经在最下层'}`,
          detail: '暂存区按层叠放：每次抬升都落到某个顶面上，不会停在悬空高度',
        })
        return false
      }
      const next = { ...held.box, z: step.sz }
      held.box = next
      held.z = next.z
      engineRef.current?.previewMove(next.id, next.x, next.y, next.z, true)
      setHeldPose({ id: next.id, x: next.x, y: next.y, z: next.z })
      setStatus({
        tone: 'warn',
        text: `${label}：${step.reason}（Z ${Math.round(next.z)} mm）`,
        detail: '暂存区不计入柜内件数与利用率；松手即定在此层',
      })
      zStatusRef.current = {
        source: label, fromZ: held.z, requestedZ: held.z + dz, allowedZ: next.z,
        block: { limit: dz > 0 ? 'TOP' : 'BOTTOM', byId: null },
      }
      setZStatus(zStatusRef.current)
      return true
    }

    // fromZ 必须在写回 held 之前取：写回后 held.z 已经是结果值，
    // 再拿它算"有没有到位/差多少"永远得到 0 位移（旧实现就是这样）。
    const fromZ = held.box.z
    const requestedZ = fromZ + dz
    const moved = freeModeRef.current
      ? { z: clampManualPose({ ...held.box, z: requestedZ }, interiorLab).z,
        blocked: [] as ReturnType<typeof moveWithConstraints>['blocked'] }
      : moveWithConstraints(held.box, { dx: 0, dy: 0, dz },
        othersOf(held.box.id), interiorLab)
    const next = { ...held.box, z: moved.z }
    held.box = next
    held.z = next.z
    engineRef.current?.previewMove(next.id, next.x, next.y, next.z, true)
    setHeldPose({ id: next.id, x: next.x, y: next.y, z: next.z })
    const block = freeModeRef.current ? null : zBlockOf(moved.blocked)
    zStatusRef.current = { source: label, fromZ, requestedZ, allowedZ: next.z, block }
    setZStatus(zStatusRef.current)
    setStatus({
      tone: block ? 'warn' : 'warn',
      text: block
        ? `${label}：被挡，实际 Z ${Math.round(next.z)} mm（目标 ${Math.round(requestedZ)}）`
        : `${label}：Z ${Math.round(next.z)} mm`,
      detail: block
        ? (block.limit === 'CARGO'
          ? `被 ${block.byId ?? '未识别货物'} 挡住，垂直通道受阻；可改用智能搬运`
          : block.limit === 'TOP' ? '已到柜顶，不能再抬' : '已到柜底，不能再降')
        : undefined,
    })
    return Math.abs(next.z - requestedZ) < 0.5
  }, [interiorLab, othersOf, session])

  /**
   * Gate Z2-6 · 统一数值 X/Y 绝对定位。
   *
   * 与 shiftHeight（Z）共用同一套预检：moveWithConstraints 逐轴 Swept →
   * checkPose 复检 → previewMove → 写 held（预览态，不碰 Canonical Plan）。
   * 数值输入**不是**绕过碰撞的特殊入口：被挡时只到达可达位置并给出文字原因；
   * package_id、尺寸、Z 均不变。暂存区不允许数值绝对定位（那里是局部坐标，
   * 走按层跳），保持与 shiftHeight 一致的分工。
   */
  const shiftXYAbsolute = useCallback((axis: 'x' | 'y', value: number) => {
    const held = heldRef.current
    if (!held) return false
    const heldFrame = stagingFrameRef.current
    const heldZone = zoneOf(heldFrame, held.box.x, held.box.y)
    // 判据是货物**当前所在空间**，不是它从哪里抓起。柜外暂存货拖回柜内后，
    // held.mode 仍保留 staging 作为来源语义，但此时 X/Y 数值定位和 Z 一样，
    // 必须走柜内 moveWithConstraints，否则用户会看到"货已经进柜却不能精调"。
    if (heldZone === 'STAGING' || heldZone === 'DOOR_GAP') {
      setStatus({ tone: 'warn', text: '暂存区用局部坐标，数值绝对定位只在柜内可用',
        detail: '请拖到柜内后再输入 X/Y' })
      return false
    }
    const want = axis === 'x' ? value - held.box.x : value - held.box.y
    if (Math.abs(want) < 0.5) return false
    // P3.1：人工自由摆放态下数值 X/Y 同样不做路径拦截，只把目标夹到柜内边界；
    // 松手/提交时仍由最终位置判定（越界/重叠）与 Validator 裁决。物理搬运保持 Swept。
    const manualFree = freeModeRef.current
    const moved = manualFree
      ? { x: axis === 'x' ? Math.min(Math.max(0, value), interiorLab.length_mm - held.box.length_mm) : held.box.x,
          y: axis === 'y' ? Math.min(Math.max(0, value), interiorLab.width_mm - held.box.width_mm) : held.box.y,
          z: held.box.z, blocked: [] as Array<{ axis: 'x' | 'y' | 'z'; dir: number; byId: string | null }> }
      : moveWithConstraints(held.box, {
          dx: axis === 'x' ? want : 0, dy: axis === 'y' ? want : 0, dz: 0,
        }, othersOf(held.box.id), interiorLab)
    const next = { ...held.box, x: moved.x, y: moved.y, z: moved.z }
    const from = { x: held.box.x, y: held.box.y }
    held.box = next
    held.z = next.z
    const finalVerdict = manualFree
      ? manualReleaseDecision(toLabBox(next), othersOf(next.id).map(toLabBox), interiorLab)
      : null
    engineRef.current?.previewMove(next.id, next.x, next.y, next.z,
      finalVerdict ? finalVerdict.accepted : true)
    setHeldPose({ id: next.id, x: next.x, y: next.y, z: next.z })
    const reached = axis === 'x' ? next.x : next.y
    const blocked = moved.blocked.length > 0
    setStatus({
      tone: manualFree && finalVerdict && !finalVerdict.accepted ? 'bad' : 'warn',
      text: `${axis.toUpperCase()} 数值定位：${axis.toUpperCase()} ${Math.round(reached)} mm`,
      detail: manualFree
        ? (finalVerdict && !finalVerdict.accepted
          ? `最终位置不合法：${finalVerdict.message}；松手/确认时将被拒绝`
          : `目标 ${Math.round(value)} mm${Math.abs(reached - value) > 0.5 ? ' 超出柜内边界，已夹紧' : ''}；人工自由摆放允许穿过其他货物`)
        : blocked
          ? (Math.abs(reached - value) > 0.5
            ? `目标 ${Math.round(value)} mm 被${moved.blocked.map((b) => b.byId ?? '柜壁').join('、')}阻挡，停在可达位置`
            : '已到位')
          : undefined,
    })
    return reached !== (axis === 'x' ? from.x : from.y)
  }, [interiorLab, othersOf])

  /**
   * Gate Z3-B · 已落位货 XYZ 数值绝对定位（原子提交）。
   *
   * 三轴一起作为**一个完整候选位姿**做预检：moveWithConstraints 逐轴 Swept
   * （防穿透/越界）→ checkPose 复检（重叠/支撑）→ 一次 snapshotOf 事务提交。
   * 绝不允许"X 改成功、Y 失败"的半更新：任一步失败则整体不改、原位保留。
   * 暂存区货不在 session.placements 中，天然被排除（保持既有规则）。
   */
  const commitNumericXYZ = useCallback((id: string,
    target: { x?: number; y?: number; z?: number }): boolean => {
    const self = session.placements.find((p) => p.id === id)
    if (!self) return false
    const want = {
      x: target.x ?? self.x, y: target.y ?? self.y, z: target.z ?? self.z,
    }
    if (Math.abs(want.x - self.x) < 0.5 && Math.abs(want.y - self.y) < 0.5
      && Math.abs(want.z - self.z) < 0.5) return false
    const manualFree = freeModeRef.current
    const others = othersOf(self.id)
    // V5.6.2 人工自由摆放：数值 XYZ 直接到达用户输入的三轴（含 Z 悬停），
    // 不做 Swept 阻挡、不自动重力落位；最终仍做完整几何校验。
    const pose = manualFree
      ? clampManualPose({ ...toLabBox(self), ...want }, interiorLab)
      : (() => {
        const moved = moveWithConstraints(toLabBox(self), {
          dx: want.x - self.x, dy: want.y - self.y, dz: want.z - self.z,
        }, others, interiorLab)
        return { x: moved.x, y: moved.y, z: moved.z }
      })()
    const verdict = manualFree
      ? manualGeometricVerdict({ ...toLabBox(self), ...pose }, others.map(toLabBox), interiorLab)
      : checkPose(
        { cargo_id: self.id, ...pose,
          length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm },
        others.map((b) => ({ cargo_id: b.id, x: b.x, y: b.y, z: b.z,
          length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm })),
        interiorLab,
      )
    if (!verdict.ok) {
      // 数值/高度预览已经画到目标位姿：被拒必须把画面退回已提交原位，不能只改文字。
      engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
      setStatus({ tone: 'bad', text: `${id} 数值定位被拒绝，货物保持原位`,
        detail: verdict.message || '目标位置越界/重叠/支撑不足' })
      return false
    }
    const reachedAll = Math.abs(pose.x - want.x) <= 0.5
      && Math.abs(pose.y - want.y) <= 0.5 && Math.abs(pose.z - want.z) <= 0.5
    const nextPlaced: LabPlacement = manualFree
      ? { ...self, ...pose, landing: manualLanding(verdict as ReturnType<typeof manualGeometricVerdict>) }
      : { ...self, ...pose }
    const base = snapshotOf(session, manualFree ? `人工数值 XYZ ${id}` : `数值 XYZ ${id}`)
    let next = movePlacement(base, nextPlaced)
    if (!manualFree) {
      const gravity = cascadeAfterRemoval(next.placements, interiorLab, {
        need: (pctRef.current != null ? Math.min(1, Math.max(0, pctRef.current)) : thresholdRef.current),
        removed: { ...self },
      })
      if (gravity && (gravity.moves.length || gravity.unresolved.length)) {
        next = { ...next, placements: applyCascade(next.placements, gravity) }
      }
    }
    setSession(next)
    setLanded(nextPlaced)
    landedRef.current = nextPlaced
    if (manualFree) setGravityState('MANUAL_FREE')
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({ tone: reachedAll ? 'ok' : 'warn',
      text: `${id} 数值定位已提交（一次撤销可回到操作前）${manualFree ? '，未执行重力落位' : ''}`,
      detail: manualFree
        ? `(${Math.round(pose.x)}, ${Math.round(pose.y)}, ${Math.round(pose.z)}) mm · ${(verdict as ReturnType<typeof manualGeometricVerdict>).supportNote}`
        : reachedAll
          ? `(${Math.round(pose.x)}, ${Math.round(pose.y)}, ${Math.round(pose.z)}) mm`
          : `目标 (${Math.round(want.x)}, ${Math.round(want.y)}, ${Math.round(want.z)}) 受阻，停在可达位 (${Math.round(pose.x)}, ${Math.round(pose.y)}, ${Math.round(pose.z)})` })
    void runBusiness(next.placements)
    return true
  }, [session, interiorLab, othersOf, runBusiness])

  /**
   * V5.6.2 · 水平旋转 90°（保持货物身份、质量、高度不变，仅交换占位长宽）。
   * 旋转后仍走同一套最终几何合法性校验，非法朝向直接拒绝并保留原位。
   */
  const rotateSelected90 = useCallback((): boolean => {
    const id = selectedRef.current ?? landedRef.current?.id
    const self = id ? session.placements.find((p) => p.id === id) : null
    if (!id || !self) {
      setStatus({ tone: 'warn', text: '请先选中柜内货物再旋转' })
      return false
    }
    const cargo = session.pool.find((c) => c.id === id)
    const rotatable = cargo?.canRotate ?? (Math.abs(self.length_mm - self.width_mm) > 1)
    if (!rotatable || Math.abs(self.length_mm - self.width_mm) < 1) {
      setStatus({ tone: 'warn', text: `${id} 长宽相同或禁止旋转，无需调整朝向` })
      return false
    }
    const rotated: LabPlacement = {
      ...self, length_mm: self.width_mm, width_mm: self.length_mm, rotated: !self.rotated,
    }
    const pose = clampManualPose(rotated, interiorLab)
    const candidate = { ...rotated, ...pose }
    const others = othersOf(id)
    const verdict = freeModeRef.current
      ? manualGeometricVerdict(candidate, others.map(toLabBox), interiorLab)
      : checkPose(
        { cargo_id: candidate.id, ...pose, length_mm: candidate.length_mm,
          width_mm: candidate.width_mm, height_mm: candidate.height_mm },
        others.map((b) => ({ cargo_id: b.id, x: b.x, y: b.y, z: b.z,
          length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm })),
        interiorLab,
      )
    if (!verdict.ok) {
      setStatus({ tone: 'bad', text: `${id} 旋转 90° 被拒绝，保持原朝向`,
        detail: verdict.message })
      return false
    }
    const placed: LabPlacement = freeModeRef.current
      ? { ...candidate, landing: manualLanding(verdict as ReturnType<typeof manualGeometricVerdict>) }
      : candidate
    const base = snapshotOf(session, `旋转 90° ${id}`)
    let next = movePlacement(base, placed)
    if (!freeModeRef.current) {
      const gravity = cascadeAfterRemoval(next.placements, interiorLab, {
        need: (pctRef.current != null ? Math.min(1, Math.max(0, pctRef.current)) : thresholdRef.current),
        removed: { ...self },
      })
      if (gravity && (gravity.moves.length || gravity.unresolved.length)) {
        next = { ...next, placements: applyCascade(next.placements, gravity) }
      }
    }
    setSession(next)
    setLanded(placed)
    landedRef.current = placed
    selectById(id)
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({ tone: 'ok', text: `${id} 已旋转 90°（一次撤销可回到操作前）`,
      detail: `占位 ${placed.length_mm} × ${placed.width_mm} × ${placed.height_mm} mm；${verdict.message || '几何成立'}` })
    void runBusiness(next.placements)
    return true
  }, [session, interiorLab, othersOf, runBusiness, selectById])

  /**
   * V5.6.2 · 显式「重力落位」：严格由用户点击触发，禁止在拖入/松手/数值编辑时自动执行。
   * 复用现有 simulateFall 物理规则与 checkPose 支撑判定；一次快照支持 Undo/Redo，
   * 落位后仍可继续选中并三维调整。
   */
  const applyGravityDrop = useCallback((): boolean => {
    const id = selectedRef.current ?? landedRef.current?.id
    const self = id ? session.placements.find((p) => p.id === id) : null
    if (!id || !self) {
      setStatus({ tone: 'warn', text: '请先选中柜内货物再执行重力落位' })
      return false
    }
    const others = othersOf(id)
    const othersBoxes = others.map(toLabBox)
    const settled = gravitySettlePose(toLabBox(self), othersBoxes, FALL_STEP_MS)
    const target = { ...toLabBox(self), z: settled.z }
    const verdict = checkPose(
      { cargo_id: id, ...target },
      othersBoxes.map((b) => ({
        cargo_id: b.id, x: b.x, y: b.y, z: b.z,
        length_mm: b.length_mm, width_mm: b.width_mm, height_mm: b.height_mm,
      })),
      interiorLab,
    )
    const need = (pctRef.current != null ? Math.min(1, Math.max(0, pctRef.current)) : thresholdRef.current)
    const onFloor = settled.z <= 0.5
    const supportRatio = onFloor ? 1 : verdict.supportRatio
    if (!verdict.ok || supportRatio < need - 1e-6) {
      setStatus({ tone: 'bad', text: `${id} 重力落位不成立，货物保持原位`,
        detail: `${verdict.message || `支撑 ${(supportRatio * 100).toFixed(0)}% < 要求 ${Math.round(need * 100)}%`}；不伪造支撑证据` })
      return false
    }
    const placed: LabPlacement = {
      ...self, z: settled.z,
      landing: settledLanding({ ...self, z: settled.z }, supportRatio, settled.byId),
    }
    const base = snapshotOf(session, `重力落位 ${id}`)
    let next = movePlacement(base, placed)
    const gravity = cascadeAfterRemoval(next.placements, interiorLab, {
      need, removed: { ...self },
    })
    if (gravity && (gravity.moves.length || gravity.unresolved.length)) {
      next = { ...next, placements: applyCascade(next.placements, gravity) }
    }
    setSession(next)
    setLanded(placed)
    landedRef.current = placed
    setGravityState('GRAVITY_SETTLED')
    selectById(id)
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({
      tone: 'ok',
      text: `${id} 显式重力落位完成：Z ${Math.round(self.z)} → ${Math.round(settled.z)} mm（一次撤销可回到操作前）`,
      detail: placed.landing?.note ?? '按现有物理规则下降与支撑',
    })
    void runBusiness(next.placements)
    return true
  }, [session, interiorLab, othersOf, runBusiness, selectById])

  /**
   * STACK-LIFT V1.1 P0-1：Gizmo 拖动期间的高度调整入口。
   *
   * 高度面板 / 键盘调整在"正在拖动 Gizmo"时必须写入拖动会话的 heightAdjustMm，
   * 而不是 zPendingRef —— 否则下一次 pointermove 从固定 origin 重算 raw 时
   * 会把刚调好的高度冲掉（Gate A2 真机复现的缺陷）。
   *
   * 语义：
   *   - 只作用于允许 Z 的模式（z / screen / xz / yz）；XY / X / Y 显式锁 Z，
   *     返回 false 交回上层按原有"锁定"语义处理。
   *   - 增量受 moveWithConstraints 约束：叠加后从当前 last 位置做一次纯 Z 的
   *     Swept，不合法（穿顶/穿货）时不累加，绝不放宽物理。
   *   - 立即刷新预览与三段读数，让面板数值与三维目标同步。
   */
  const applyGizmoHeightAdjust = useCallback((dz: number, label: string): boolean => {
    const g = gizmoDragRef.current
    if (!g) return false
    // 显式锁 Z 的模式不接受高度调整（XY 平面 / 单 X / 单 Y 语义保持）。
    if (g.mode === 'xy' || g.mode === 'x' || g.mode === 'y') return false
    const self = session.placements.find((p) => p.id === g.id)
    if (!self) return false
    const fromZ = g.last.z
    const requestedZ = fromZ + dz
    // P3.1：人工自由摆放态下 Z 增减只夹到柜内净空，不被中间货物阻挡；
    // 物理搬运保持 moveWithConstraints 的纯 Z Swept。
    const freeZ = freeModeRef.current
    const moved = freeZ
      ? { x: g.last.x, y: g.last.y,
          z: clampManualPose({ ...toLabBox(self), ...g.last, z: requestedZ }, interiorLab).z,
          blocked: [] as Array<{ axis: 'x' | 'y' | 'z'; dir: number; byId: string | null }> }
      : moveWithConstraints(
        { ...toLabBox(self), ...g.last }, { dx: 0, dy: 0, dz },
        othersOf(g.id), interiorLab)
    const applied = moved.z - fromZ
    if (Math.abs(applied) < 0.5) {
      // 被完全挡住：仍给出诚实提示，但不累积“到不了”的高度。
      const block = freeZ ? null : zBlockOf(moved.blocked)
      zStatusRef.current = { source: label, fromZ, requestedZ, allowedZ: moved.z, block }
      setZStatus(zStatusRef.current)
      setStatus({ tone: 'warn',
        text: freeZ
          ? `${label}：已到柜内净空极限，维持 ${Math.round(moved.z)} mm`
          : `${label}：Z 增量被挡，维持 ${Math.round(moved.z)} mm`,
        detail: freeZ
          ? '人工自由摆放只受柜体边界限制，不被其他货物阻挡'
          : block ? `受阻：${block.limit}` : '目标位置无法继续抬升' })
      return true
    }
    g.heightAdjustMm += applied
    const nextLast = { ...g.last, z: moved.z }
    g.last = nextLast
    g.raw = { ...g.raw, z: g.raw.z + applied }
    g.lastBlocked = moved.blocked.map((b) => ({ axis: b.axis as 'x' | 'y' | 'z', dir: b.dir, byId: b.byId }))
    g.moved = true
    engineRef.current?.previewMove(g.id, nextLast.x, nextLast.y, nextLast.z,
      moved.blocked.length === 0)
    setGizmoPose({ id: g.id, ...nextLast })
    const block = freeZ ? null : zBlockOf(moved.blocked)
    zStatusRef.current = { source: label, fromZ, requestedZ, allowedZ: moved.z, block }
    setZStatus(zStatusRef.current)
    // STACK-LINK V1.2：高度调整也是一次目标变更，必须递增版本并重算绿色落点。
    // 旧实现只 previewMove + feedback.landing=null，却留下上一帧绿框继续显示。
    g.revision += 1
    const revision = g.revision
    const preview = g.mode === 'screen'
      ? resolveScreenPreview(g.id, g.last, g.raw, revision)
      : null
    // 同步 Gizmo 三段读数：current=起点+累积调整（虚拟基准），target=含调整的目标。
    putGizmoFeedback({
      id: g.id, mode: g.mode,
      current: { ...g.origin, z: g.origin.z + g.heightAdjustMm },
      target: { ...g.raw }, candidate: { ...g.last },
      delta: { dx: g.raw.x - g.origin.x, dy: g.raw.y - g.origin.y,
        dz: g.raw.z - g.origin.z },
      landing: preview?.landing ?? null,
      landingValid: preview?.valid ?? false,
      revision,
      blocked: moved.blocked.length > 0,
    })
    paintScreenLanding(preview, self, g.raw, revision)
    setStatus({ tone: block ? 'warn' : 'ok',
      text: `${label}：虚拟基准 Z ${Math.round(g.origin.z + g.heightAdjustMm)} mm（松手按重力结算）`,
      detail: preview && !preview.valid
        ? '高度已更新，但当前 X/Y 找不到合法支撑；绿色预测已隐藏'
        : '高度调整已并入拖动基准；移动指针不会再冲掉这次调整' })
    return true
  }, [session.placements, othersOf, interiorLab, resolveScreenPreview, paintScreenLanding])

  /**
   * Gate M1-A · 已落位货物的高度**预览**（不提交）。

   *
   * 为什么不能像抓取态那样直接写 session：已落位的货没有"松手"这个事务边界，
   * 每按一次 +5mm 就提交一次，会留下几十条撤销记录，用户按 Ctrl+Z 要按到手指
   * 抽筋。这里只 previewMove，`zPending` 记下预览位姿，确认时一次
   * commitNumericXYZ 提交（一次撤销回到操作前）。
   *
   * 所有合法性仍由 moveWithConstraints（分轴 Swept）+ commitNumericXYZ 内的
   * checkPose 裁决；本函数只负责"目标 → 实际可达"的换算与展示。
   */
  const previewLandedZ = useCallback((targetZ: number, label: string): boolean => {
    const id = landedRef.current?.id
    if (!id) return false
    const self = session.placements.find((p) => p.id === id)
    if (!self) return false
    const prev = zPendingRef.current
    const base = prev && prev.id === id ? prev.z : self.z
    const dz = targetZ - base
    if (Math.abs(dz) < 0.5) return false
    // 起点必须是**预览高度**，不是 session 里那个已提交高度：预览尚未写入
    // session，若从 self.z 出发，"第二次 +5" 会算出 (0→5) 却把 requestedZ
    // 记成 10，面板就会显示"目标 10 / 可达 5"这种自相矛盾的数字。
    const start = { ...toLabBox(self), z: base }
    // V5.6.2 人工自由摆放：高度面板/步进直达目标 Z，不做 Swept 阻挡、
    // 不自动重力落位；确认时由 commitNumericXYZ 做完整几何校验。
    const moved = freeModeRef.current
      ? { z: clampManualPose({ ...start, z: targetZ }, interiorLab).z, blocked: [] }
      : moveWithConstraints(start, { dx: 0, dy: 0, dz },
        othersOf(id), interiorLab)
    const block = freeModeRef.current ? null : zBlockOf(moved.blocked)
    const next = { ...self, z: moved.z }
    engineRef.current?.previewMove(next.id, next.x, next.y, next.z, true)
    const pending = { id, fromZ: self.z, z: next.z, requestedZ: targetZ, block }
    zPendingRef.current = pending
    setZPending(pending)
    zStatusRef.current = { source: label, fromZ: base, requestedZ: targetZ, allowedZ: next.z, block }
    setZStatus(zStatusRef.current)
    setStatus({
      tone: block ? 'warn' : 'ok',
      text: block
        ? `${label}：被挡，预览 Z ${Math.round(next.z)} mm（目标 ${Math.round(targetZ)}）`
        : `${label}：预览 Z ${Math.round(next.z)} mm`,
      detail: '预览不写入方案：点「确认」才提交一次事务，点「取消」恢复原位',
    })
    return Math.abs(next.z - targetZ) < 0.5
  }, [session.placements, othersOf, interiorLab])

  /** 绝对高度入口（滑块 / 数值 / 长按累计）：抓取态与已落位态共用同一预检。 */
  const zSetAbsolute = useCallback((targetZ: number, label: string): boolean => {
    const held = heldRef.current
    // 暂存区是局部坐标、按层叠放：绝对高度在那里没有意义，只接受层步进
    // （控制器在 staging 态只渲染上一层/下一层两个按钮）。
    if (held) return shiftHeight(targetZ - held.box.z, label)
    // STACK-LIFT V1.1 P0-1：Gizmo 拖动中，绝对高度改为修正拖动基准，
    // 不再走 previewLandedZ（那会与 pointermove 的 origin 重算打架）。
    const g = gizmoDragRef.current
    if (g) {
      const baseZ = g.origin.z + g.heightAdjustMm
      return applyGizmoHeightAdjust(targetZ - baseZ, label)
    }
    return previewLandedZ(targetZ, label)
  }, [previewLandedZ, shiftHeight, applyGizmoHeightAdjust])

  /** 相对位移入口（步进按钮 / 键盘）：与绝对入口共用同一裁决。 */
  const zNudge = useCallback((dz: number, label: string): boolean => {
    const held = heldRef.current
    if (held) return shiftHeight(dz, label)
    // STACK-LIFT V1.1 P0-1：Gizmo 拖动中的高度增量并入拖动基准。
    if (gizmoDragRef.current) return applyGizmoHeightAdjust(dz, label)
    const id = landedRef.current?.id
    if (!id) return false
    const self = session.placements.find((p) => p.id === id)
    if (!self) return false
    const prev = zPendingRef.current
    const base = prev && prev.id === id ? prev.z : self.z
    return previewLandedZ(base + dz, label)
  }, [previewLandedZ, session.placements, shiftHeight, applyGizmoHeightAdjust])

  /** 确认高度预览：一次事务提交（一次撤销回到操作前）。 */
  const zCommitPending = useCallback((): boolean => {
    const p = zPendingRef.current
    if (!p) return false
    zPendingRef.current = null
    setZPending(null)
    return commitNumericXYZ(p.id, { z: p.z })
  }, [commitNumericXYZ])

  /** 取消高度预览：画面回到已提交位姿，不写任何历史。 */
  const zCancelPending = useCallback((): boolean => {
    const p = zPendingRef.current
    if (!p) return false
    zPendingRef.current = null
    setZPending(null)
    const self = session.placements.find((x) => x.id === p.id)
    if (self) engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
    zStatusRef.current = null
    setZStatus(null)
    setStatus({ tone: 'idle', text: '高度调整已取消，货物保持原位' })
    return true
  }, [session.placements])

  const onWheel = useCallback((e: WheelEvent) => {
    /**
     * Gate Z7 §10：滚轮与 Z 轴**彻底解耦**。
     *
     * 历史：Shift+滚轮曾是抬/降货物的入口之一。它的问题是语义重叠——
     * 同一个手势既被 OrbitControls 当缩放、又被实验室当高度，靠"捕获阶段
     * 抢先 preventDefault"才勉强分开。这种设计一旦某层监听顺序变化就会回退
     * 成"又缩放又抬货"，而且用户永远分不清"我这一滚到底动了什么"。
     *
     * 现在：普通滚轮和 Shift+滚轮**都只做相机缩放**，高度一律走
     * Z 手柄 / 高度面板步进 / 滑块 / 数值输入。这里不拦事件、不改坐标，
     * 只在抓取中第一次按 Shift 时提示一次新口径（纯文案，不产生事务）。
     */
    if (!heldRef.current || !e.shiftKey) return
    if (shiftWheelNoticeRef.current) return
    shiftWheelNoticeRef.current = true
    setStatus({
      tone: 'idle',
      text: 'Shift+滚轮已不再调整高度',
      detail: '高度请用 Z 手柄、右侧高度面板的步进/滑块/数值输入；滚轮只负责镜头缩放。',
    })
  }, [])

  // 滚轮必须用**捕获阶段**的原生监听，两个理由缺一不可：
  //
  //   1. React 的 onWheel 挂在 passive 根节点上，preventDefault() 会被忽略；
  //   2. OrbitControls 把自己的 wheel 监听注册在 canvas（`renderer.domElement`）
  //      身上。canvas 是事件 target，target 阶段的监听**先于**任何冒泡到祖先
  //      的监听执行。所以挂在 host 上、冒泡阶段再 stopPropagation 已经晚了：
  //      相机早就缩放完，我们只是事后补一刀。这就是"Shift+滚轮又缩放又抬货"
  //      的真正原因。
  //
  // 捕获阶段是祖先先跑，stopPropagation() 能让事件根本到不了 canvas。
  useEffect(() => {
    const host = hostRef.current
    if (!host) return undefined
    const handler = (e: WheelEvent) => onWheel(e)
    host.addEventListener('wheel', handler, { capture: true, passive: false })
    return () => host.removeEventListener('wheel', handler, { capture: true })
  }, [onWheel])

  // 键盘微调：鼠标只能给到"大概位置"，而"离邻居 5 mm"这种要求必须能精确
  // 落数。方向键 10 mm 一步，按住 Shift 1 mm 一步；照样走同一套碰撞约束，
  // 不会因为"微调"就能挪进别的货里。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const held = heldRef.current
      // 输入框/搜索框里按 Q/E 是打字，不是抬货。
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA'
        || target.isContentEditable)) return
      if (!held) {
        // 已落位货物：PageUp/PageDown 也能按当前步长调高度（同样只是预览，
        // 需在高度面板点「确认」才提交）。没有这个入口，键盘用户就只能用鼠标。
        if ((e.key === 'PageUp' || e.key === 'PageDown') && landedRef.current) {
          e.preventDefault()
          zNudge((e.key === 'PageUp' ? 1 : -1) * zStep,
            e.key === 'PageUp' ? `PageUp 提高 ${zStep}mm` : `PageDown 降低 ${zStep}mm`)
        }
        return
      }
      if (e.key === 'PageUp' || e.key === 'PageDown') {
        e.preventDefault()
        zNudge((e.key === 'PageUp' ? 1 : -1) * zStep,
          e.key === 'PageUp' ? `PageUp 提高 ${zStep}mm` : `PageDown 降低 ${zStep}mm`)
        return
      }
      if (e.key === 'q' || e.key === 'Q') {
        e.preventDefault()
        shiftHeight(-HEIGHT_STEP_MM, 'Q 降低')
        return
      }
      if (e.key === 'e' || e.key === 'E') {
        e.preventDefault()
        shiftHeight(HEIGHT_STEP_MM, 'E 提高')
        return
      }
      const step = e.shiftKey ? 1 : 10
      let dx = 0
      let dy = 0
      if (e.key === 'ArrowLeft') dx = -step
      else if (e.key === 'ArrowRight') dx = step
      else if (e.key === 'ArrowUp') dy = step
      else if (e.key === 'ArrowDown') dy = -step
      else return
      e.preventDefault()
      // P3.1：人工自由摆放态下方向键微调同样只受柜体边界夹紧，不被其他货物挡住；
      // 物理搬运保持 moveWithConstraints 路径碰撞。
      const freeNudge = freeModeRef.current
      const moved = freeNudge
        ? { ...clampManualPose({ ...held.box, x: held.box.x + dx, y: held.box.y + dy }, interiorLab),
            blocked: [] as Array<{ axis: 'x' | 'y' | 'z'; dir: number; byId: string | null }> }
        : moveWithConstraints(held.box, { dx, dy, dz: 0 },
          othersOf(held.box.id), interiorLab)
      const next = { ...held.box, x: moved.x, y: moved.y, z: held.box.z }
      held.box = next
      const nudgeVerdict = freeNudge
        ? manualReleaseDecision(toLabBox(next), othersOf(next.id).map(toLabBox), interiorLab)
        : null
      engineRef.current?.previewMove(next.id, next.x, next.y, next.z,
        nudgeVerdict ? nudgeVerdict.accepted : true)
      setHeldPose({ id: next.id, x: next.x, y: next.y, z: next.z })
      setStatus({
        tone: nudgeVerdict && !nudgeVerdict.accepted ? 'bad' : 'warn',
        text: `微调 X${Math.round(next.x)} / Y${Math.round(next.y)} / Z${Math.round(next.z)}`,
        detail: freeNudge
          ? (nudgeVerdict && !nudgeVerdict.accepted
            ? `最终位置不合法：${nudgeVerdict.message}；松手时将被拒绝`
            : '人工自由摆放：微调可穿过其他货物，松手时校验最终位置')
          : moved.blocked.length ? '该方向已被挡住，微调只保留可走分量' : undefined,
      })
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [interiorLab, othersOf, shiftHeight, zNudge, zStep])

  /**
   * 切换货物 / 撤销 / 重新加载后必须清掉未提交的高度预览。
   *
   * 预览只存在于引擎与 `zPending`，不在 session 里。若 session 被撤销替换而
   * 预览还留着，面板会继续显示一个既不在 session、也不在画面上的"当前 Z"，
   * 用户点确认就会把撤销掉的修改又提交回去。
   */
  useEffect(() => {
    if (!zPendingRef.current) return
    zPendingRef.current = null
    setZPending(null)
  }, [session, landed?.id])

  // 探针要反映"当前这一刻"，而它只挂载一次（deps = engineSeq），
  // 所以可变量必须走 ref。
  useEffect(() => {
    selectedRef.current = selectedId
    dragPhaseRef.current = dragPhase
  }, [selectedId, dragPhase])

  // P3.1：业务状态反馈映射到动效探针（成功脉冲 / 异常抖动 / 校验中），
  // 与真实状态同步；不改变任何业务判定。
  useEffect(() => {
    if (status.tone === 'ok') motionProbe.recordFeedback('success')
    else if (status.tone === 'bad') motionProbe.recordFeedback('error')
    else if (status.tone === 'idle') motionProbe.recordFeedback('idle')
  }, [status])

  // 只读探针：真机用例需要知道"货物在屏幕上的哪儿"，才能点它的边角。
  // 只做投影/命中查询，不参与任何判定，也不写实验状态。
  useEffect(() => {
    const w = window as unknown as { __labProbe?: Record<string, unknown> }
    w.__labProbe = {
      center: (id: string) => {
        const engine = engineRef.current
        const placed = placementsRef.current.find((p) => p.id === id)
        return engine && placed ? engine.projectCargoCenter(toRenderable(placed)) : null
      },
      hit: (clientX: number, clientY: number) => engineRef.current
        ?.pickCargo({ clientX, clientY } as PointerEvent)?.cargo_id ?? null,
      // Z3-A：可见 Gizmo 探针（只读）。
      manipMode: () => engineRef.current?.manipModeString() ?? null,
      manipActive: () => engineRef.current?.hasManipGizmo() ?? false,
      manipHandle: () => engineRef.current?.manipHandleScreen() ?? null,
      // V5.6.2：三轴手柄屏幕坐标 + 自由摆放 / 重力状态 / 真实会话坐标只读探针
      manipAxes: () => engineRef.current?.manipAxisHandles() ?? {},
      // P3.1：搬运模式探针——界面/自动化据此确认当前是自由摆放还是物理搬运。
      transportMode: () => ({
        mode: freeModeRef.current ? 'free' : 'physical',
        label: freeModeRef.current ? '人工自由摆放' : '物理搬运',
        pathCollision: !freeModeRef.current,
        finalPositionCheck: true,
      }),
      // P3.1：渲染层动效只读探针（场景引擎高亮/姿态 tween 数量 + 全局动效探针）。
      motion: () => ({
        engine: engineRef.current?.motionSnapshot?.() ?? null,
        spf: motionProbe.snapshot(),
      }),
      v562: () => ({
        freeMode: freeModeRef.current,
        transportMode: freeModeRef.current ? 'free' : 'physical',
        pathCollision: !freeModeRef.current,
        gravityState: gravityStateRef.current,
        manipMode: manipModeRef.current,
        selectedId: selectedRef.current,
        placements: (sessionRef.current?.placements ?? []).map((p) => ({
          id: p.id, x: p.x, y: p.y, z: p.z,
          length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
          rotated: Boolean(p.rotated), mass_kg: p.mass_kg ?? null,
          landing: p.landing ?? null,
        })),
        pool: (sessionRef.current?.pool ?? []).map((c) => ({
          id: c.id, length_mm: c.length_mm, width_mm: c.width_mm, height_mm: c.height_mm,
          mass_kg: c.mass_kg, canRotate: c.canRotate,
        })),
        staged: (sessionRef.current?.staged ?? []).map((s) => ({
          id: s.id, sx: s.sx, sy: s.sy, sz: s.sz,
          length_mm: s.length_mm, width_mm: s.width_mm, height_mm: s.height_mm,
        })),
        history: {
          undo: sessionRef.current?.history.length ?? 0,
          redo: sessionRef.current?.future.length ?? 0,
          labels: (sessionRef.current?.history ?? []).map((h) => h.label),
        },
      }),
      // 内尺寸（mm）：多件场景要按真柜型算"能摆几件、摆在哪"，不写死数字。
      interior: () => ({
        code: String(sessionRef.current?.code ?? ''),
        length_mm: interiorLab.length_mm,
        width_mm: interiorLab.width_mm,
        height_mm: interiorLab.height_mm,
      }),
      // 柜内坐标 → 屏幕像素：把"我想放到这一格"翻译成真实鼠标落点。
      mmScreen: (x: number, y: number, z: number) => engineRef.current
        ?.projectInteriorMm(x, y, z) ?? null,
      // 模型几何尺寸（不是业务数据）：用来证明"看到的箱子"与"碰撞的箱子"同源。
      meshSize: (id: string) => engineRef.current?.meshSizeMm(id) ?? null,
      // 相机状态：证明"滚轮只缩放、不动货物"必须读真东西，
      // 不能只看状态栏文字。
      camera: () => engineRef.current?.cameraState() ?? null,
      // 切换视角：标签避让必须在斜视角/侧视角下验证，默认 iso 看不出挤压。
      view: (v: string) => engineRef.current?.setView(v as 'iso'),
      // 池子规模与 id：真机用例据此证明"池子列出的行都能拿起"，也方便排查
      // "界面有行、会话没有"这类不同步。
      pool: () => poolRef.current.map((c) => c.id),
      packages: () => packagesRef.current.length,
      holding: () => (heldRef.current
        ? { id: heldRef.current.box.id, mode: heldRef.current.mode }
        : null),
      /**
       * Gate MANIP-1 只读探针：抓取偏移与候选位姿（唯一数据源）。
       * 只暴露 heldRef 里已经在用的 grab / offset / box，不新增任何判定或状态，
       * 供真机用例证明「点击任意位置抓取不跳变」「三段读数同源」。
       */
      grabInfo: () => {
        const h = heldRef.current
        if (!h) return null
        return {
          id: h.box.id, mode: h.mode,
          box: { x: h.box.x, y: h.box.y, z: h.box.z },
          grab: { x: h.grab.x, y: h.grab.y },
          offset: { x: h.offset.x, y: h.offset.y },
          startOverlapped: h.startOverlapped,
        }
      },
      selected: () => selectedRef.current,
      dragPhase: () => dragPhaseRef.current,
      // 承载率口径：真机用例要能证明"人工设定真的进了判定"，而不是只改了界面文字。
      support: () => ({
        need: pctRef.current ?? thresholdRef.current,
        server: thresholdRef.current,
        manual: pctRef.current != null,
        seatOnDrop: seatRef.current,
      }),
      // 某件货顶面中心在屏幕上的位置：叠二层时"该往哪儿放"由它给出，
      // 不再靠人眼估。
      topCenter: (id: string) => {
        const placed = placementsRef.current.find((p) => p.id === id)
        return placed && engineRef.current
          ? engineRef.current.projectCargoTopCenter(toRenderable(placed))
          : null
      },
      // 最近一次落位的真实结论（支撑率/状态/说明），供断言用。
      landing: () => {
        const l = landedRef.current
        if (!l) return null
        return {
          id: l.id, x: l.x, y: l.y, z: l.z,
          supportRatio: l.landing?.supportRatio ?? null,
          status: l.landing?.status ?? null,
          note: l.landing?.note ?? null,
        }
      },
      // 标签：验收要读"画了几张、绑在谁身上、屏幕位置在哪"，不能只看截图。
      labels: () => engineRef.current?.labelSnapshot() ?? null,
      labelMode: () => engineRef.current?.currentLabelMode ?? 'off',
      // 最近一次"抽出 + 级联"的真实结论（含每件下落前/后高度与支撑）。
      cascade: () => cascadeRef.current,
      // Gate M1-A：高度面板的只读状态（预览是否待提交 / 请求与可达高度）。
      // 不进任何判定，只让用例能区分"预览中"和"已提交"。
      zState: () => {
        const pend = zPendingRef.current
        const held = heldRef.current
        const g = gizmoDragRef.current
        return {
          pending: pend ? { id: pend.id, fromZ: pend.fromZ, z: pend.z, requestedZ: pend.requestedZ } : null,
          status: zStatusRef.current,
          held: held ? { id: held.box.id, mode: held.mode, z: held.box.z } : null,
          // STACK-LIFT V1.1：Gizmo 拖动中的虚拟基准 / 高度调整偏移 / 预览位。
          gizmo: g ? {
            id: g.id, mode: g.mode,
            originZ: g.origin.z,
            heightAdjustMm: g.heightAdjustMm,
            baseZ: g.origin.z + g.heightAdjustMm,
            rawZ: g.raw.z, lastZ: g.last.z,
          } : null,
        }
      },
      // 快照栈：证明撤销/恢复真的能回到抽出前，而不是只把一件货放回去。
      history: () => {
        const s = sessionRef.current
        if (!s) return { undo: 0, redo: 0, labels: [] as string[] }
        return {
          undo: s.history.length,
          redo: s.future.length,
          labels: s.history.map((h) => h.label),
        }
      },
      // 会话整体计数：件数守恒（柜内 + 暂存 + 待装 = 箱单件数）用得到。
      counts: () => {
        const s = sessionRef.current
        if (!s) return { placed: 0, staging: 0, pool: 0, total: 0, unique: 0 }
        const z = countZones({ placements: s.placements, staged: s.staged ?? [], pool: s.pool })
        return { placed: z.container, staging: z.staging, pool: z.pool, total: z.total, unique: z.unique }
      },
      /**
       * 柜外暂存区：几何 + 货物清单 + 屏幕矩形。
       *
       * 验收要证明三件事：①暂存区真实存在且有边界；②暂存货有真实坐标（不是
       * 柜内 XYZ 的别名）；③暂存不计入柜内件数。三条都必须读数据，不能看截图。
       */
      staging: () => {
        const s = sessionRef.current
        const frame = stagingFrameRef.current
        const engine = engineRef.current
        return {
          frame,
          area_m2: stagingAreaM2(frame),
          /** 按已暂存货量估算还能再放几件（同平均尺寸）。 */
          free_slots: stagingFreeSlots(frame, s?.staged ?? []),
          /** 本会话扩容次数。>0 即证明"扩容确实发生了"。 */
          grow_count: growCountRef.current,
          view: viewModeRef.current,
          items: (s?.staged ?? []).map((x) => ({
            id: x.id, sx: x.sx, sy: x.sy,
            length_mm: x.length_mm, width_mm: x.width_mm, height_mm: x.height_mm,
            // 离地高度：E2E 要断言"叠层真的叠上去了"，不能只看件数。
            sz: x.sz ?? 0,
            // 世界坐标一并给出，E2E 要把"暂存局部坐标"投影成屏幕点去拖。
            world_x: frame.originX + x.sx,
            world_y: frame.originY + x.sy,
            // 来源柜位：验收用它证明"切柜位不串位"（暂存条目不会跑到别的柜位）。
            origin_slot_id: x.origin_slot_id,
          })),
          count: (s?.staged ?? []).length,
          rendered: engine?.stagedCount ?? 0,
        }
      },
      // VIS-1.1 只读探针：最近一次 Gizmo 释放的完整判定链 + SCREEN 射线/平面快照。
      gizmoDecision: () => lastGizmoRef.current
        ? JSON.parse(JSON.stringify(lastGizmoRef.current)) : null,
      screenProbe: () => engineRef.current?.manipDebug() ?? null,
      /** VIS-1.2 只读探针：拖动中的当前 / 目标 / 预计落位三段读数。 */
      gizmoFeedback: () => gizmoFeedbackRef.current
        ? JSON.parse(JSON.stringify(gizmoFeedbackRef.current)) : null,
      /** VIS-1.2 只读探针：SCREEN 视觉辅助叠层对象数（0 = 未画/已清）。 */
      screenLandingObjects: () => engineRef.current?.screenLandingCount() ?? 0,
      /** STACK-LINK V1.2：蓝/绿帧对象自身的坐标、归属与版本（只读）。 */
      screenLandingSnapshot: () => engineRef.current?.screenLandingSnapshot() ?? [],
      /** STACK-LINK V1.2：紫色实体 mesh 世界中心（只读）。 */
      cargoMeshPose: (id: string) => engineRef.current?.cargoMeshPose(id) ?? null,
      /**
       * STACK-LIFT V1.1 P0-1 只读探针：活动目标一致性。
       * 唯一解析规则：held > selected > landed；三者身份不同时以 held 为准。
       * 供 SL-01~SL-05 断言 Inspector / Gizmo / 预览 / 提交指向同一件货。
       */
      activeTarget: () => {
        const held = heldRef.current?.box.id ?? null
        const sel = selectedRef.current ?? null
        const land = landedRef.current?.id ?? null
        const g = gizmoDragRef.current?.id ?? null
        const pending = zPendingRef.current?.id ?? null
        const active = held ?? sel ?? land
        // STACK-LINK V1.2：gizmo 也必须参与一致性比较，否则紫色实体指向 A、
        // 绿色预测/提交指向 B 时探针仍会报 identitiesConsistent=true。
        const ids = [held, sel, land, g].filter(Boolean) as string[]
        return {
          heldId: held, selectedId: sel, landedId: land,
          gizmoId: g, pendingId: pending,
          activeTargetId: active,
          revision: gizmoDragRef.current?.revision ?? null,
          source: held ? 'held' : sel ? 'selected' : land ? 'landed' : null,
          identitiesConsistent: ids.length === 0 || ids.every((x) => x === ids[0]),
          inspectorMatchesActive: pending == null || pending === active,
        }
      },
      /**
       * STACK-LIFT V1.1 P0-2 只读探针：最近一次虚拟抬升的重力结算轨迹。
       * 读 gizmoDecision.settle（firstContactZ + simulateFall 的真实结果），不重算。
       */
      fallTrace: () => {
        const d = lastGizmoRef.current
        if (!d) return null
        const s = d.settle
        return {
          mode: d.mode,
          virtualTargetZ: d.candidate?.z ?? null,
          supportById: s?.firstContact?.byId ?? s?.byId ?? null,
          supportTopZ: s?.firstContact?.z ?? null,
          firstContact: s?.firstContact ?? null,
          settledZ: s?.z ?? null,
          finalCandidate: d.candidate,
          outcome: d.outcome,
          reason: d.reason,
        }
      },
      /**
       * STACK-LIFT V1.1 只读探针：预览 / 物理结算 / Validator 输入 / 提交 四位置。
       * 这四个位置必须同源；不一致即为状态分裂（SL-16 断言）。
       */
      validatorPreview: () => {
        const g = gizmoFeedbackRef.current
        const d = lastGizmoRef.current
        const s = sessionRef.current
        const focusId = g?.id ?? zPendingRef.current?.id ?? landedRef.current?.id ?? null
        const placed = s?.placements.find((p) => p.id === focusId)
        return {
          previewPose: g ? { ...g.target } : null,
          candidatePose: g ? { ...g.candidate } : null,
          settledPose: d?.candidate ?? null,
          validatorInputPose: placed
            ? { x: placed.x, y: placed.y, z: placed.z } : null,
          committedPose: d?.outcome === 'COMMITTED' && placed
            ? { x: placed.x, y: placed.y, z: placed.z } : null,
          revision: g?.revision ?? d?.revision ?? null,
          previewRevision: d?.previewRevision ?? null,
          revisionMatches: d?.revisionMatches ?? null,
          outcome: d?.outcome ?? null,
        }
      },
      /**
       * AUTO-PLACE-1.1 只读探针：三类坐标严格分开。
       * handle = 手柄/射线交点意图；candidate = Swept 后真实货物 AABB；
       * landing = 沉降 + checkPose 后的最终落位；recommended = 用户待确认推荐。
       */
      poseSources: () => {
        const g = gizmoFeedbackRef.current
        const d = lastGizmoRef.current
        return {
          handle: g ? { ...g.target } : null,
          // STACK-LINK：紫色实体的真实来源是 g.candidate(g.last)，不是 raw。
          candidate: g ? { ...g.candidate } : d ? { ...d.swept } : null,
          landing: g?.landingValid ? g.landing
            : d?.outcome === 'COMMITTED' ? d.candidate : null,
          landingValid: g?.landingValid ?? false,
          revision: g?.revision ?? d?.revision ?? null,
          recommended: autoPendingRef.current?.plan.best?.pose ?? null,
          grabOffset: heldRef.current
            ? { ...heldRef.current.offset, z: heldRef.current.z } : null,
        }
      },
      /** AUTO-PLACE-1.1：最近一次释放的边界口径与候选排序（只读）。 */
      autoPlacement: () => lastGizmoRef.current?.autoPlacement ?? null,
      /** AUTO-PLACE-1.1：当前等待用户确认的推荐（只读，不写 session）。 */
      autoRecommendation: () => {
        const p = autoPendingRef.current
        if (!p) return null
        return JSON.parse(JSON.stringify({
          id: p.id, status: p.plan.status, target: p.plan.target, swept: p.plan.swept,
          handleBounds: p.plan.handleBounds, cargoBounds: p.plan.cargoBounds,
          checked: p.plan.checked, elapsedMs: p.plan.elapsedMs, reason: p.plan.reason,
          candidates: p.plan.candidates,
        }))
      },
      /** 绿色推荐框对象数（0 = 未画/已清）。 */
      recommendedGhostObjects: () => engineRef.current?.recommendedGhostCount() ?? 0,
      /** 切视角（E2E 用）：只动相机，不动货物。 */
      setView: (v: 'container' | 'workspace') => { setViewMode(v); return v },
      /** 暂存局部坐标 → 屏幕像素（E2E 拖拽定位用）。 */
      stagingScreen: (sx: number, sy: number) => {
        const frame = stagingFrameRef.current
        return engineRef.current?.projectInteriorMm(
          frame.originX + sx, frame.originY + sy, 0) ?? null
      },
      // 导出内容本体：验收要核对"导出的 XYZ 与场景一致"，不能只验按钮能点。
      exportPayload: () => {
        const s = sessionRef.current
        if (!s) return null
        return buildLabExport({ planId, planHash, slot, interior, session: s, business })
      },
      // 实景截图探针：E2E 要能证明"PDF 里那张图确实是 WebGL 渲染的 PNG"，
      // 而不是一张空白或后端重绘的矢量图。返回 dataURL 前 32 个字符足够判类型。
      capture: (view: 'iso' | 'top' | 'front' | 'side' | 'workspace') => {
        const data = engineRef.current?.captureView(view) ?? null
        return data ? { prefix: data.slice(0, 32), bytes: data.length } : null
      },
      // 待装栏回收区在屏幕上的矩形：真机用例据此把货拖到"能放回去"的位置。
      poolDropRect: () => {
        const el = poolDropRef.current
        if (!el) return null
        const r = el.getBoundingClientRect()
        return { x: r.x, y: r.y, width: r.width, height: r.height }
      },
      // 最近一次落位**尝试**（含被拒绝并退回池的那次）：验收要读"为什么没成"。
      lastDrop: () => {
        const l = lastDropRef.current
        if (!l) return null
        return {
          id: l.id, x: l.x, y: l.y, z: l.z,
          supportRatio: l.landing?.supportRatio ?? null,
          status: l.landing?.status ?? null,
          note: l.landing?.note ?? null,
        }
      },
      heldOffset: () => (heldRef.current
        ? { x: heldRef.current.offset.x, y: heldRef.current.offset.y,
            z: heldRef.current.z, mode: heldRef.current.mode }
        : null),
      // Stage 2：选中货物空间信息与视觉辅助快照（只读；不参与拾取/物理判定）。
      spatialInfo: () => spatialInfoRef.current,
      visualAid: () => engineRef.current?.visualAidSnapshot() ?? null,
      perf: () => engineRef.current?.perfSnapshot() ?? null,
      resetPerf: () => engineRef.current?.resetPerfCounters(),
      // 手里那件不在 session.placements 里（还没落位），但"现在到底在哪"
      // 才是观察者要看的，所以把 held box 合进来。
      placements: () => {
        const list = placementsRef.current.map((p) => ({
          id: p.id, x: p.x, y: p.y, z: p.z,
          length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
        }))
        const held = heldRef.current
        if (held) {
          const row = {
            id: held.box.id, x: held.box.x, y: held.box.y, z: held.box.z,
            length_mm: held.box.length_mm, width_mm: held.box.width_mm, height_mm: held.box.height_mm,
          }
          const index = list.findIndex((p) => p.id === row.id)
          if (index >= 0) list[index] = row
          else list.push(row)
        }
        return list
      },
    }
    return () => { delete w.__labProbe }
    // planId/planHash/business 也要进依赖：导出快照要把"这一版方案 + 这一次
    // 校验结论"一起写进文件，闭包里拿旧值会让导出内容对不上当前实验。
  }, [engineSeq, interiorLab, planId, planHash, business])

  /**
   * 货物池 → 工作台的真实拖拽。
   *
   * 事件挂在 window 上而不是行上：行被 pointer capture 之后，事件仍然会先
   * 经过 window（捕获/冒泡的兜底），而用户在拖动过程中可能把指针甩到行外、
   * 甚至甩出列表容器。行内监听会漏事件，window 不会。
   */
  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      const drag = rowDragRef.current
      const held = heldRef.current
      if (!drag && !held) return
      lastPointer.current = { clientX: e.clientX, clientY: e.clientY }
      // 待装栏高亮：**只有在真的拖着货时**才亮。
      // 悬浮状态下把鼠标划过待装栏不该亮，否则用户以为"放着就会掉进去"。
      const dragging = Boolean(held && (sceneDragRef.current || drag?.active))
      const over = dragging ? insidePool(e.clientX, e.clientY) : false
      if (over !== overPoolRef.current) {
        overPoolRef.current = over
        setOverPool(over)
      }
      if (!drag) {
        // 场景内拖拽：画布外（柜外/侧栏）不跟手，避免货物被夹到柜壁角落。
        if (insideCanvas(e.clientX, e.clientY)) applyMove(e.clientX, e.clientY)
        return
      }
      if (insideCanvas(e.clientX, e.clientY)) drag.enteredCanvas = true
      if (!drag.active) {
        const dist = Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY)
        if (dist < DRAG_THRESHOLD_PX) return          // 还在"单击"的范围里
        drag.active = true
        if (!startHoldFromPool(drag.id, e.clientX, e.clientY)) {
          rowDragRef.current = null
          setDragPhase('idle')
          return
        }
        setDragPhase('dragging')
      }
      if (!over) applyMove(e.clientX, e.clientY)
    }

    const onUp = (e: PointerEvent) => {
      const drag = rowDragRef.current
      if (!drag) return
      rowDragRef.current = null
      if (!drag.active) {
        // 没越过阈值 = 单击：只保留选中，绝不落位。
        setDragPhase('idle')
        return
      }
      if (insidePool(e.clientX, e.clientY)) {
        setDragPhase('idle')
        // 已放置的货拖回待装栏 = 抽出（触发级联）；还在池里的货拖回原处 = 取消。
        // 两者结论不同，措辞也不能混——否则用户会以为"我没放进去的货被动过"。
        if (session.placements.some((p) => p.id === drag.id)) {
          returnToPool(drag.id, '已移回待装栏')
        } else {
          cancelHold('未拖入工作台，已归还货物池')
        }
        return
      }
      if (insideCanvas(e.clientX, e.clientY)) {
        /**
         * 柜外暂存区判定必须**先于** `release()`。
         *
         * Gate 49.3 之前这里只有"柜内落位 / 悬浮 / 取消"三种结局，于是"从待装栏
         * 直接把货拖到柜外暂存台"会被当成柜内落位，跑出一次必然失败的校验
         * （状态栏报"越界：X"，货被退回待装栏）。这就是"待装货不能直接进暂存区"
         * 的真实原因——不是 UI 不让，是这条分支根本没写暂存。
         */
        const wp = engineRef.current?.pointOnWorkspaceFloor(e)
        const zone = wp
          ? zoneOf(stagingFrameRef.current, wp.x, wp.y)
          : 'OUTSIDE'
        setDragPhase('idle')
        if (zone === 'STAGING' || zone === 'DOOR_GAP') {
          if (heldRef.current?.fromStaged) settleStaged(drag.id)
          else stageToStaging(drag.id)
          return
        }
        release()
        return
      }
      if (!drag.enteredCanvas) {
        // 从没进过工作台就松手：取消，货物原样回池。
        cancelHold('未拖入工作台，已归还货物池')
        return
      }
      // 已经在工作台里、只是在侧栏松手（例如去点 Z 输入框）：保持悬浮。
      // 这里落货会把"改高度"变成"结束操作"，正是本轮要修的病根。
      setDragPhase('floating')
      setStatus({
        tone: 'warn',
        text: '货物已悬浮：继续移动鼠标调整 X/Y；高度用 Q / E、右侧高度面板或 Z 输入（滚轮只缩放）',
        detail: '在画布上点一下就放在当前位置；按 Esc 取消并归还；拖到左侧待装栏松手可收回',
      })
    }

    const onCancel = () => {
      if (!rowDragRef.current) return
      const active = rowDragRef.current.active
      rowDragRef.current = null
      setDragPhase('idle')
      if (active) cancelHold('拖拽已取消，货物归还货物池')
    }

    // 捕获阶段：画布（OrbitControls / 拾取）在 target 阶段跑，冒泡阶段再监听
    // 可能被它们的 stopPropagation 吃掉；捕获阶段是祖先先跑，谁也拦不住。
    const opt = { capture: true } as const
    window.addEventListener('pointermove', onMove, opt)
    window.addEventListener('pointerup', onUp, opt)
    window.addEventListener('pointercancel', onCancel, opt)
    return () => {
      window.removeEventListener('pointermove', onMove, opt)
      window.removeEventListener('pointerup', onUp, opt)
      window.removeEventListener('pointercancel', onCancel, opt)
    }
  }, [applyMove, cancelHold, insideCanvas, insidePool, interiorLab, release, returnToPool,
    session.placements, settleStaged, stageToStaging, startHoldFromPool])

  // 窗口级兜底：画布内拖拽在画布外松手也要有明确结论（不能留一个永远跟着
  // 鼠标的箱子）。三条结局必须分清楚，不许含糊：
  //   · 落在待装栏   → 抽出并归还（触发级联）
  //   · 落在柜内     → 正常落位
  //   · 柜外且非待装栏 → 恢复抓取前的位置（任务书 §3.4：不得把货留在柜外）
  useEffect(() => {
    const up = (e: PointerEvent) => {
      // RC-1：任何指针抬起后，浏览器会自动释放该指针的 capture；先清掉记录，
      // 免得随后的 lostpointercapture 被当成拖拽中断（正常松手不是中断）。
      dragCaptureElRef.current = null
      const held = heldRef.current
      if (!held) return
      // 行拖拽由上面那个 handler 收尾（它会区分单击/悬浮/归还）。
      if (rowDragRef.current) return
      // 关键：只有**真的在从画布拖货**时，落在待装栏才算归还。
      //
      // 否则"手上有货（悬浮）时点一下货物池某一行看看属性"会直接把货送回池子：
      // 用户什么都没拖，货自己没了。悬浮态的单击必须是零副作用。
      if (sceneDragRef.current && insidePool(e.clientX, e.clientY)) {
        sceneDragRef.current = false
        returnToPool(held.box.id, '已移回待装栏')
        return
      }
      if (sceneDragRef.current) {
        sceneDragRef.current = false
        if (!insideCanvas(e.clientX, e.clientY)) {
          cancelHold('未落在柜内也未进入待装栏，已恢复抓取前位置')
          return
        }
        release()
        return
      }
      if (insideCanvas(e.clientX, e.clientY)) release()
    }
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', up)
    return () => {
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', up)
    }
  }, [cancelHold, insideCanvas, insidePool, release, returnToPool])

  /**
   * 统一中断兜底：pointercancel / lostpointercapture / 窗口失焦 / 页面隐藏。
   * 任何仍处于"手上有货 / Gizmo 拖动 / 行拖拽"的会话都必须被取消并恢复原状，
   * 不能留一个跟随指针的幽灵对象或半提交状态。卸载由各清理 effect 负责。
   */
  useEffect(() => {
    const cancelActiveGizmo = (): boolean => {
      const g = gizmoDragRef.current
      if (!g) return false
      gizmoDragRef.current = null
    setGizmoActive(false)
      setGizmoPose(null)
      putGizmoFeedback(null)
      engineRef.current?.clearScreenLanding()
      const self = sessionRef.current?.placements.find((p) => p.id === g.id)
      if (self) engineRef.current?.previewMove(self.id, self.x, self.y, self.z, true)
      setStatus({ tone: 'idle', text: 'Gizmo 拖动已取消，货物保持操作前位置（未产生撤销记录）' })
      return true
    }
    const abort = (reason: string) => {
      cancelActiveGizmo()
      if (rowDragRef.current) {
        const active = rowDragRef.current.active
        rowDragRef.current = null
        setDragPhase('idle')
        if (active) cancelHold(reason)
        return true
      }
      if (heldRef.current) {
        cancelHold(reason)
        return true
      }
      return false
    }
    const isActive = () => Boolean(gizmoDragRef.current || heldRef.current
      || (rowDragRef.current && rowDragRef.current.active))
    const onLost = (e: PointerEvent) => {
      // RC-1 阶段五：只认**拖拽会话自己**持有的那次 pointer capture 丢失。
      // Z 轴按钮为长按自行捕获指针，松手时也会冒泡 lostpointercapture；
      // 它的 target 不是 dragCaptureElRef，绝不能据此取消悬浮中的货物。
      const captured = dragCaptureElRef.current
      if (!captured || e.target !== captured) return
      dragCaptureElRef.current = null
      if (isActive()) abort('失去指针捕获，已取消本次拖拽并恢复原状')
    }
    const onBlur = () => {
      if (isActive()) abort('窗口失去焦点，已取消本次拖拽并恢复原状')
    }
    const onVis = () => {
      if (document.hidden && isActive()) abort('页面隐藏，已取消本次拖拽并恢复原状')
    }
    // MANIP-1 §7/T28：pointercancel 是浏览器在触摸中断/系统手势接管时发出的
    // 权威取消信号，必须同样终止 Gizmo 拖动并恢复原位。此前只有货物池行拖拽
    // （另一个 effect）监听了 pointercancel，Gizmo 只能靠随后丢失 pointer capture
    // 间接取消；当取消与 mouse.up 竞争时会出现"取消后又提交"的半提交。
    const onPointerCancel = () => { if (isActive()) abort('指针操作被系统取消，已恢复原状') }
    window.addEventListener('lostpointercapture', onLost, true)
    window.addEventListener('pointercancel', onPointerCancel, true)
    window.addEventListener('blur', onBlur)
    document.addEventListener('visibilitychange', onVis)
    return () => {
      window.removeEventListener('lostpointercapture', onLost, true)
      window.removeEventListener('pointercancel', onPointerCancel, true)
      window.removeEventListener('blur', onBlur)
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [cancelHold])

  // 撤销 / 恢复：Ctrl+Z、Ctrl+Shift+Z（Mac 上 Cmd 同理）。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== 'z') return
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA'
        || target.isContentEditable)) return
      e.preventDefault()
      if (e.shiftKey) doRedo()
      else doUndo()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [doRedo, doUndo])

  // Esc：放弃当前抓取，货物回池（或回原位），不留半截状态。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      // Z3-A：Gizmo 拖动中按 Esc → 取消并恢复原位，不写历史。
      if (gizmoDragRef.current) {
        e.preventDefault()
        const g = gizmoDragRef.current
        gizmoDragRef.current = null
    setGizmoActive(false)
        setGizmoPose(null)
        putGizmoFeedback(null)
        const engine = engineRef.current
        engine?.clearScreenLanding()
        const self = session.placements.find((p) => p.id === g.id)
        if (engine && self) engine.previewMove(self.id, self.x, self.y, self.z, true)
        setStatus({ tone: 'idle', text: 'Gizmo 拖动已取消，货物保持操作前位置（未产生撤销记录）' })
        return
      }
      // AUTO-PLACE-1.1：待确认推荐优先取消，不能把货物误当"手持"退回池。
      if (autoPendingRef.current) {
        e.preventDefault()
        cancelAutoRecommendation()
        return
      }
      if (!heldRef.current) return
      e.preventDefault()
      cancelHold('已取消，货物归还货物池')
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [cancelAutoRecommendation, cancelHold, session.placements])

  // ---- 会话操作 -----------------------------------------------------------

  const doReset = useCallback(() => {
    abortFall()
    heldRef.current = null
    const next = resetSession(snapshotOf(session, '重置实验'), `lab-${Date.now()}`)
    setSession(next)
    setLanded(null)
    setHeldPose(null)
    setCascade(null)
    setDragPhase('idle')
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({ tone: 'idle', text: '实验已重置到初始布局（可撤销）' })
    void runBusiness(next.placements)
  }, [session, runBusiness, abortFall])

  const doClear = useCallback(() => {
    abortFall()
    heldRef.current = null
    const next = clearSession(snapshotOf(session, '清空实验布局'), `lab-${Date.now()}`)
    setSession(next)
    setLanded(null)
    setHeldPose(null)
    setCascade(null)
    setDragPhase('idle')
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({ tone: 'idle', text: '实验布局已清空，货物全部回到待装池（可撤销）' })
    void runBusiness(next.placements)
  }, [session, runBusiness, abortFall])

  /**
   * Smart Lift & Place · 规划（只读预览）。
   * 只调用纯函数 planLiftAndPlace 写预览 state，绝不改 session/Plan/revision。
   */
  const doPlanLift = useCallback(() => {
    if (!selectedId) {
      setStatus({ tone: 'warn', text: '请先选中一件柜内货物，再规划智能搬运' })
      return
    }
    const self = session.placements.find((p) => p.id === selectedId)
    if (!self) {
      setStatus({ tone: 'warn', text: '选中的货物不在柜内，不能规划搬运' })
      return
    }
    const plan = planLiftAndPlace(toLabBox(self), othersOf(self.id), interiorLab, liftTarget)
    setLiftPlan(plan)
    if (plan.status === 'PATH_FOUND') {
      setStatus({ tone: 'ok', text: `智能搬运路径已生成（${plan.kind}），确认后才提交`,
        detail: `${plan.segments.length} 段路径 · 预计落点 (${plan.finalPose?.x}, ${plan.finalPose?.y}, ${plan.finalPose?.z}) · 支撑 ${(plan.supportRatio * 100).toFixed(0)}%` })
    } else {
      setStatus({ tone: 'bad', text: plan.status === 'BUDGET_EXHAUSTED' ? '路径搜索预算耗尽（未判定为无路径）' : '没有可行搬运路径',
        detail: plan.reason })
    }
  }, [selectedId, session.placements, othersOf, interiorLab, liftTarget])

  /**
   * Gate M1-A · 从高度面板跳转到智能搬运。
   *
   * 直接 Z 被货物挡住时，垂直通道不通，但"抬到顶 → 平移 → 落下"往往可行。
   * 这里用**当前 XY** 作为默认目标先规划一次（等于"原地绕行"），把结果放进
   * 已有的 Smart Lift 预览；用户仍需点「确认搬运」才提交——绝不自动切换路径。
   */
  const planLiftAt = useCallback((target: { x: number; y: number }) => {
    setLiftTarget(target)
    if (!selectedId) {
      setStatus({ tone: 'warn', text: '请先选中一件柜内货物，再规划智能搬运' })
      return
    }
    const self = session.placements.find((p) => p.id === selectedId)
    if (!self) {
      setStatus({ tone: 'warn', text: '选中的货物不在柜内，不能规划搬运' })
      return
    }
    const plan = planLiftAndPlace(toLabBox(self), othersOf(self.id), interiorLab, target)
    setLiftPlan(plan)
    setStatus(plan.status === 'PATH_FOUND'
      ? { tone: 'ok', text: `智能搬运路径已生成（${plan.kind}），确认后才提交`,
        detail: `${plan.segments.length} 段 · 落点 (${plan.finalPose?.x}, ${plan.finalPose?.y}, ${plan.finalPose?.z})` }
      : { tone: 'bad', text: plan.status === 'BUDGET_EXHAUSTED' ? '路径搜索预算耗尽（未判定为无路径）' : '没有可行搬运路径',
        detail: plan.reason })
  }, [selectedId, session.placements, othersOf, interiorLab])

  /**
   * Smart Lift & Place · 确认提交（一个逻辑事务）。
   * 整次搬运只压一次快照：一次 Undo 回到搬运前，而不是逐段回退。
   * 坐标来自纯函数规划结果；package_id/尺寸/柜型不变；业务合法性仍走 runBusiness。
   */
  const doCommitLift = useCallback(() => {
    if (!liftPlan || liftPlan.status !== 'PATH_FOUND' || !liftPlan.finalPose || !selectedId) return
    const self = session.placements.find((p) => p.id === selectedId)
    if (!self) return
    const f = liftPlan.finalPose
    const moved: LabPlacement = {
      ...self, x: f.x, y: f.y, z: f.z,
      landing: {
        contactIds: self.landing?.contactIds ?? [],
        onFloor: f.z <= 0.5,
        supportRatio: liftPlan.supportRatio,
        status: liftPlan.supportRatio >= 0.999 ? 'CANDIDATE' : 'NO_SUPPORT',
        note: `Smart Lift & Place：${liftPlan.reason}`,
      },
    }
    const base = snapshotOf(session, `智能搬运 ${self.id}（${liftPlan.kind}）`)
    let next = movePlacement(base, moved)
    // 与柜内移动一致：搬运走后若上方货失去支撑，级联下落并入同一事务。
    const gravity = cascadeAfterRemoval(next.placements, interiorLab, {
      need: (pctRef.current != null ? Math.min(1, Math.max(0, pctRef.current)) : thresholdRef.current),
      removed: { ...self },
    })
    if (gravity && (gravity.moves.length || gravity.unresolved.length)) {
      next = { ...next, placements: applyCascade(next.placements, gravity) }
      setCascade({ removedId: self.id, result: gravity, kind: 'move' })
    }
    setSession(next)
    setLiftPlan(null)
    engineRef.current?.setPlacements(next.placements.map(toRenderable), { showIds: true })
    setStatus({ tone: 'ok', text: `${self.id} 智能搬运已提交（一次撤销可回到搬运前）`,
      detail: `路径 ${liftPlan.kind} · ${liftPlan.segments.length} 段 · 落点 (${f.x}, ${f.y}, ${f.z})` })
    void runBusiness(next.placements)
  }, [liftPlan, selectedId, session, interiorLab, runBusiness])

  /** 详情面板的备用入口：与拖拽归还共用同一条 `returnToPool` 路径。 */
  const doReturn = useCallback(() => {
    if (!landed) return
    returnToPool(landed.id, '已移回待装栏')
  }, [landed, returnToPool])

  /**
   * 导出当前实验布局。
   *
   * 实验室没有持久化，刷新即丢。这个按钮是用户把手工成果带出浏览器的唯一
   * 通道，因此它只读会话、不写任何状态，导出失败也不会影响实验。
   */
  const doExport = useCallback(() => {
    try {
      const payload = buildLabExport({
        planId, planHash, slot, interior, session, business,
      })
      const name = downloadLabExport(payload)
      setStatus({
        tone: 'ok',
        text: `已导出实验快照 ${name}（${payload.summary.placed_count} 件，`
          + `体积利用率 ${(payload.summary.volume_utilization * 100).toFixed(1)}%）`,
        detail: '文件只是实验会话记录，不是正式方案；可用于归档与算法对照。',
      })
    } catch (err) {
      setStatus({ tone: 'bad', text: `导出失败：${(err as Error).message}` })
    }
  }, [planId, planHash, slot, interior, session, business])

  /**
   * 导出 PDF 装箱报告（含真实 3D 实景图）。
   *
   * 顺序不能颠倒：**先截图，再建快照**。截图会临时改相机并重渲染，如果先
   * 建快照，用户在这几百毫秒里如果还在操作，文件里的件数就可能和画面对不上。
   * 反过来先截后建，快照描述的就是刚刚被拍下来的那一柜。
   *
   * 截图失败**不阻断**导出：`captureView` 返回 null 时只送 snapshot，后端会
   * 出一份"有表格、无实景图"的报告并在页面上明写缺图。宁可少一张照片，也
   * 不能因为渲染环境问题让用户拿不到手工成果。
   */
  const doExportPdf = useCallback(async () => {
    if (exportingPdf) return
    setExportingPdf(true)
    setStatus({ tone: 'idle', text: '正在渲染实景图并生成装箱报告…' })
    try {
      const engine = engineRef.current
      const images: Record<string, string> = {}
      if (engine) {
        // 主图用「工作区」视角：报告要能同时看到柜内与柜外暂存，只框柜体的话
        // 用户手工摆到台面上的货会整批从报告里消失。
        for (const view of ['workspace', 'top', 'front', 'side'] as const) {
          const data = engine.captureView(view)
          if (data) images[view === 'workspace' ? 'iso' : view] = data
        }
      }
      const payload = buildLabExport({ planId, planHash, slot, interior, session, business })
      const request: LabPdfRequest = {
        // 留空时后端回落到快照里的 plan_id 显示、文件名回到 lab-柜型-件数-日期 模板。
        name: reportName,
        snapshot: payload,
        images,
      }
      const { blob, filename } = await exportLabPdf(planId, request)
      const fallback = labPdfFilename(payload)
      downloadBlob(blob, filename ?? fallback)
      setStatus({
        tone: 'ok',
        text: `已导出装箱报告 ${filename ?? fallback}（${payload.summary.placed_count} 件，`
          + `${Object.keys(images).length} 张实景图）`,
        detail: '报告标注 LAB EXPERIMENT：它是本次手工实验的记录，不是正式装柜方案。',
      })
    } catch (err) {
      setStatus({ tone: 'bad', text: `PDF 导出失败：${(err as Error).message}` })
    } finally {
      setExportingPdf(false)
    }
  }, [exportingPdf, planId, planHash, slot, interior, session, business, reportName])

  const selectedPkg = useMemo(() => {
    if (!selectedId) return null
    return packages.find((p) => String(p.package_id ?? p.cargo_id ?? '') === selectedId) ?? null
  }, [packages, selectedId])

  /**
   * Stage 2：选中货物空间信息卡（独立于 held/landed 分支，任何选中态都可见）。
   * 纯读取：已落位取 LabPlacement + interior；暂存取 LabStaged 局部坐标；待装取池行规格。
   * 所有数值来自真实数据/几何公式；不读不写 session，不参与任何判定。
   */
  const spatialInfo = useMemo<SpatialInfo | null>(() => {
    if (!selectedId) return null
    const placed = session.placements.find((p) => p.id === selectedId) ?? null
    const staged = (session.staged ?? []).find((s) => s.id === selectedId) ?? null
    const poolCargo = session.pool.find((c) => c.id === selectedId) ?? null
    const raw = (selectedPkg ?? {}) as Record<string, unknown>
    const zone = placed ? 'PLACED' as const : staged ? 'STAGED' as const : 'POOL' as const
    const numOrNull = (v: unknown): number | null => {
      if (v == null || v === '') return null
      const n = Number(v)
      return Number.isFinite(n) ? n : null
    }
    const cargo = {
      package_id: selectedId,
      cargo_name: String(
        placed?.name ?? poolCargo?.name ?? raw.cargo_name ?? raw.description ?? raw.name ?? ''
      ) || null,
      cargo_type: String(raw.cargo_type_id ?? raw.cargo_type ?? '') || null,
      package_type: String(raw.package_type ?? '') || null,
      length_mm: placed?.length_mm ?? staged?.length_mm ?? poolCargo?.length_mm ?? numOrNull(raw.length_mm),
      width_mm: placed?.width_mm ?? staged?.width_mm ?? poolCargo?.width_mm ?? numOrNull(raw.width_mm),
      height_mm: placed?.height_mm ?? staged?.height_mm ?? poolCargo?.height_mm ?? numOrNull(raw.height_mm),
      // G.W. 只取权威字段；语义未核实由 buildSpatialInfo 单列为规划质量，不冒充毛重。
      gross_weight_kg: placed?.mass_kg ?? staged?.mass_kg ?? poolCargo?.mass_kg
        ?? numOrNull(raw.gross_weight_kg) ?? numOrNull(raw.weight_kg) ?? null,
      weight_semantics: placed?.weight_semantics ?? staged?.weight_semantics ?? poolCargo?.weight_semantics
        ?? (raw.weight_semantics != null ? String(raw.weight_semantics)
          : raw.mass_basis != null ? String(raw.mass_basis) : 'missing'),
    }
    const heldThis = heldPose?.id === selectedId
    const activePlacement = placed && heldThis && heldPose
      ? { ...placed, x: heldPose.x, y: heldPose.y, z: heldPose.z, landing: null }
      : placed
    return buildSpatialInfo({
      zone,
      cargo,
      placement: activePlacement,
      staged,
      interior: interiorLab,
      interaction: {
        dragPhase,
        heldMode: heldThis ? (zone === 'STAGED' ? 'staging' : 'move') : undefined,
        zPending: zPending?.id === selectedId,
        liftPlanStatus: liftPlan ? liftPlan.status : null,
      },
    })
  }, [selectedId, session.placements, session.staged, session.pool, selectedPkg,
      interiorLab, heldPose, dragPhase, zPending, liftPlan])
  spatialInfoRef.current = spatialInfo

  /** 选中/提交/撤销后同步视觉辅助层（标尺/选中环/最近边界）；不属于拾取与物理链。 */
  useEffect(() => {
    const engine = engineRef.current
    if (!engine) return
    engine.setVisualAidMode(visualAidMode)
    const target = selectedId && heldPose?.id !== selectedId
      ? session.placements.find((p) => p.id === selectedId) ?? null
      : null
    engine.setVisualAidSelection(target ? toRenderable(target) : null)
  }, [visualAidMode, selectedId, heldPose, session.placements, engineSeq])

  const placedCount = session.placements.length
  /** 柜外暂存件数：**单独统计**，绝不并入装载件数或利用率。 */
  const stagedCount = (session.staged ?? []).length
  const uniqueCount = useMemo(() => countZones({
    placements: session.placements, staged: session.staged ?? [], pool: session.pool,
  }).unique, [session.placements, session.staged, session.pool])
  const poolLeft = session.pool.length
  const heldCargo = heldPose ? session.pool.find((c) => c.id === heldPose.id) ?? null : null
  const biz = businessDisplay(business, { validating })
  const threshold = supportThresholdOf(business)
  const serverNeed = threshold.ratio
  const needRatio = supportPct == null
    ? serverNeed
    : Math.min(1, Math.max(0, supportPct))
  const manualNeed = supportPct != null && Math.abs(needRatio - serverNeed) > 1e-9

  /**
   * Gate M1-A · 高度面板的输入状态。
   *
   * `zRange` 是**物理包络**（不穿柜底/柜顶），不是"合法高度集合"；
   * `zCurrent` 优先显示未提交的预览高度，这样"我拖到 1200 但被挡在 1140"
   * 时面板不会假装货已经在 1200。
   */
  /**
   * 高度面板形态只由**货物实际所在区域**决定。
   *
   * 旧实现还看了 `overStaging`（指针是否悬在暂存区上方），后果是鼠标从输入框
   * 移向面板按钮、路径掠过暂存区投影时，面板会瞬间从"毫米滑块"变成"按层跳"，
   * 点下去点到的是另一个按钮。Gate Z7 实测在 C2 用例里就撞上了这个：
   * 点击 +10 变成了"暂存区上一层"，既不产生高度结论，也不会报错。
   *
   * 指针悬停本来只用于"拖拽时可接收态"，不该改变操控入口的语义。
   */
  const zStaging = Boolean(heldPose && (session.staged ?? []).some((st) => st.id === heldPose.id))
  const zBoxHeight = heldRef.current?.box.height_mm
    ?? (landed ? session.placements.find((p) => p.id === landed.id)?.height_mm : undefined)
    ?? 0
  const zRange = geometricZRange(interiorLab.height_mm, zBoxHeight)
  // STACK-LIFT V1.1 P0-1：Gizmo 拖动中优先显示"虚拟基准高度"，
  // 与高度面板的调整目标、预览位置保持同源（Gate A 复现：面板 0→10 而 Gizmo 仍 0）。
  const gizmoBaseZ = gizmoDragRef.current
    ? gizmoDragRef.current.origin.z + gizmoDragRef.current.heightAdjustMm
    : null
  const zCurrent = gizmoBaseZ ?? zPending?.z ?? heldPose?.z ?? landed?.z ?? 0

  // V5.6.1：可配置工作台通过持久化 DOM slot 接管四个区域；独立实验室页面为 null，行为完全不变。
  const dockSlots = useDockSlots()
  const withSlot = (key: DockSlotKey, node: ReactNode) =>
    dockSlots?.slots?.[key] ? createPortal(node, dockSlots.slots[key]) : node
  useEffect(() => {
    if (dockSlots?.registerActions) {
      dockSlots.registerActions({ undo: doUndo, redo: doRedo, resetScene: doReset })
    }
  }, [dockSlots?.registerActions, doUndo, doRedo, doReset])

  return (
    <div data-testid="lab-root"
      className={`lab-workstation${embedded ? ' lab-workstation--embedded' : ''}`}
      data-embedded={embedded ? '1' : '0'}
      data-free-mode={freeMode ? '1' : '0'}
      data-transport-mode={freeMode ? 'free' : 'physical'}
      data-gravity-state={gravityState}
      data-manip-mode={manipMode ?? 'off'}
      data-selected-id={selectedId ?? ''}>
      <header className="lab-header">
        <div className="lab-header__brand">
          {embedded ? <>统一三维工作台<em> · 交互草稿层</em></> : <>简易智能装箱<em> · 三维物理实验室</em></>}
        </div>
        <span className="lab-header__status" data-testid="lab-header-status">
          {embedded ? '唯一三维场景' : '实验中'}
        </span>
        <div className="lab-header__center">
          <span className="lab-header__container">{interior.code || 'LAB'}</span>
          <span className="lab-header__dims">{interior.length_mm} × {interior.width_mm} × {interior.height_mm} mm</span>
          <span className="lab-header__dims" style={{ color: '#8b98a9' }}>
            已放 {placedCount} · 待装 {session.pool.length} · 暂存 {stagedCount}
          </span>
        </div>
        <div className="lab-header__right">
          <div className="lab-header__group">
            <span className="lab-header__label">吸附</span>
            <Switch size="small" checked={snapOn} onChange={setSnapOn} data-testid="lab-snap-toggle-header" />
            <Button size="small" data-testid="lab-reset" onClick={doReset}>重置</Button>
            <Button size="small" data-testid="lab-clear" onClick={doClear}>清空实验</Button>
          </div>
          <div className="lab-header__group">
            <button type="button" className="lab-panel-toggle" aria-pressed={metaCollapsed}
              data-testid="lab-meta-toggle"
              onClick={() => setMetaCollapsed((v) => !v)}>
              {metaCollapsed ? '显示实验信息' : '收起实验信息'}
            </button>
            <Button size="small" type="primary" ghost data-testid="lab-export" onClick={doExport}>导出快照</Button>
            <Button size="small" type="primary" data-testid="lab-export-pdf"
              loading={exportingPdf} onClick={() => { void doExportPdf() }}>导出 PDF</Button>
            <Button size="small" data-testid="lab-exit" onClick={onExit}>退出实验</Button>
          </div>
        </div>
      </header>

      {!metaCollapsed && (
        <section className="lab-meta">
          <Alert
            type="warning" showIcon
            message="实验模式：所有操作只在本地实验快照中进行，不会修改正式装柜方案、货物数量或历史版本"
            style={{ marginBottom: 8 }} />
          <div style={{ marginBottom: 8 }}>
            <ReportNameField
              value={reportName} onChange={setReportName}
              fallback={`lab-${interior.code || 'LAB'}-${placedCount}pcs-装箱报告`}
              hint="留空沿用系统名；实验编号不受影响"
              testId="lab-report-name" />
          </div>
      {/* Gate V4.1-D：实验室草稿保存/恢复。草稿≠正式方案，恢复前强制版本校验。 */}
      <Card size="small" title="实验草稿" data-testid="lab-draft-panel" style={{ marginBottom: 10 }}>
        <Space wrap style={{ marginBottom: 8 }}>
          <input
            data-testid="lab-draft-label" placeholder="草稿名称（可选）"
            value={draftLabel} onChange={(e) => setDraftLabel(e.target.value)}
            style={{ padding: '4px 8px', width: 180 }} />
          <Button size="small" data-testid="lab-draft-save" loading={draftSaving}
            onClick={() => { void handleSaveDraft() }}>保存草稿</Button>
          <Button size="small" data-testid="lab-draft-refresh"
            onClick={() => { void refreshDrafts() }}>刷新列表</Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            关联方案 {planId} · rev {planRevision ?? '—'} · hash {planHash.slice(0, 8)}
          </Text>
        </Space>
        {draftMsg && (
          <Alert type={draftMsg.kind === 'ok' ? 'success' : draftMsg.kind === 'warn' ? 'warning' : 'error'}
            showIcon style={{ marginBottom: 8 }} message={draftMsg.text}
            data-testid="lab-draft-message" />
        )}
        {drafts.length === 0 ? (
          <Text type="secondary" data-testid="lab-draft-empty">尚未保存草稿；当前操作未保存，退出即丢弃。</Text>
        ) : (
          <Table
            size="small" rowKey="id" pagination={false} dataSource={drafts}
            data-testid="lab-draft-list"
            columns={[
              { title: '名称', dataIndex: 'label', render: (v, r) => v || r.id },
              { title: '保存时间', dataIndex: 'updated_at',
                render: (v) => v ? new Date(v).toLocaleString() : '—' },
              { title: '版本', key: 'rev', render: (_, r) =>
                `rev ${r.plan_revision ?? '—'} · ${(r.plan_hash ?? '').slice(0, 8)}` },
              { title: '操作', key: 'op', render: (_, r) => (
                <Space size={4}>
                  <Button size="small" data-testid={`lab-draft-restore-${r.id}`}
                    onClick={() => { void handleRestoreDraft(r.id) }}>恢复</Button>
                  <Button size="small" danger data-testid={`lab-draft-delete-${r.id}`}
                    onClick={() => { void handleDeleteDraft(r.id) }}>删除</Button>
                </Space>
              ) },
            ]} />
        )}
        <Paragraph type="secondary" style={{ fontSize: 12, margin: '8px 0 0' }}>
          实验草稿仅是工作副本，不等于正式 Plan；正式应用仍须走后端 preview、生产 Validator 与 confirm。
        </Paragraph>
      </Card>
      {cargoSourceNote && (
        <Alert
          data-testid="lab-cargo-source"
          type="warning" showIcon style={{ marginBottom: 10 }}
          message="实验货物清单与页面解析结果不是同一份"
          description={(
            <div>
              <div data-testid="lab-cargo-source-note">{cargoSourceNote}</div>
              {/*
                这是把清单换成"新箱单"的唯一正确路径：新建一份方案。
                不能做成"把页面的货塞进当前方案"——服务端按 Plan 的 cargo_id
                逐件核对，塞进来的货一律 LAB_CARGO_NOT_IN_PLAN。
              */}
              <div style={{ marginTop: 6 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  下面这个按钮会按页面当前这张箱单新建一份方案，再用新方案重新进入实验室。
                  现在这份实验会被丢弃——它的结论本来就只能是「未知」，没有可保留的部分。
                </Text>
              </div>
              {rebuildBlockedReason ? (
                <div data-testid="lab-rebuild-blocked" style={{ marginTop: 8 }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>{rebuildBlockedReason}</Text>
                </div>
              ) : (
                <Button
                  size="small" type="primary" style={{ marginTop: 8 }}
                  data-testid="lab-rebuild-scope"
                  loading={rebuilding}
                  onClick={() => { void onRebuildFromCurrent?.() }}>
                  用当前箱单新建方案，重新进入实验
                </Button>
              )}
            </div>
          )}
        />
      )}
      {business?.stale && (
        <Alert
          data-testid="lab-stale"
          type="error" showIcon style={{ marginBottom: 10 }}
          message="实验会话已过期"
          description={business.stale_message
            ?? '方案版本或柜型已经变化，本次实验结论不再适用于当前方案。请退出实验室重新进入。'}
        />
      )}
        </section>
      )}

      <div className={`lab-body${leftCollapsed ? ' lab-left-collapsed' : ''}${rightCollapsed ? ' lab-right-collapsed' : ''}`}>
        {withSlot('dock', <aside className="lab-dock lab-dock--left" style={leftCollapsed ? { display: 'none' } : undefined}>
          <div className="lab-dock__head">
            <span className="lab-dock__eyebrow">CARGO DOCK</span>
            <span className="lab-dock__title">待装货物池</span>
            <Tag color="blue" data-testid="lab-pool-total">{session.pool.length + placedCount}</Tag>
            <button type="button" className="lab-panel-toggle" aria-pressed={leftCollapsed}
              data-testid="lab-panel-collapse-left"
              onClick={() => setLeftCollapsed((v) => !v)}>
              {leftCollapsed ? '展开' : '收起'}
            </button>
          </div>
          <div className="lab-dock__stats">
            <div className="lab-dock__stat"><b>{session.pool.length}</b><span>待装</span></div>
            <div className="lab-dock__stat"><b>{placedCount}</b><span>已放</span></div>
            <div className="lab-dock__stat"><b>{stagedCount}</b><span>暂存</span></div>
            <div className="lab-dock__stat"><b>{session.pool.length + placedCount + stagedCount}</b><span>合计</span></div>
          </div>
          {/*
            待装栏同时是"回收目标"：已装货物拖到这里松手就移回待装栏。
            高亮是必要的反馈——没有它，用户不知道这个区域能不能放回去。
          */}
          <div className="lab-dock__scroll">
            {dockExtra && (
              <div className="lab-dock__extra" data-testid="lab-dock-extra">
                {dockExtra}
              </div>
            )}
            <div
              ref={poolDropRef}
              data-testid="lab-pool-drop"
              data-drop-active={overPool ? '1' : '0'}
            >
              {overPool && (
                <Alert
                  data-testid="lab-pool-drop-hint"
                  type="info" showIcon
                  message="松开鼠标即移回待装栏（会记录快照，可撤销）"
                  style={{ marginBottom: 6, padding: '2px 8px' }}
                />
              )}
              <CargoPoolPanel
                packages={packages}
                session={session}
                focusId={focusId}
                selectedId={selectedId}
                onRowPointerDown={onRowPointerDown}
              />
            </div>
          </div>
        </aside>)}

        {withSlot('stage', <section className="lab-stage">
          <div className="lab-stage__info">
            <span className="chip">{interior.code || 'LAB'}</span>
            <span className="chip">{interior.length_mm}×{interior.width_mm}×{interior.height_mm} mm</span>
            <span className="chip">{manipMode ? 'Gizmo · 屏幕调整' : '拾取模式'}</span>
            {/* 侧栏折叠后它自己的按钮也跟着 display:none 了；舞台区给一个始终
                可见的恢复入口，避免操作员把面板收起后只能刷新页面才能展开。 */}
            {leftCollapsed && (
              <button type="button" className="lab-panel-toggle" data-testid="lab-panel-expand-left"
                onClick={() => setLeftCollapsed(false)}>展开左栏</button>
            )}
            {rightCollapsed && (
              <button type="button" className="lab-panel-toggle" data-testid="lab-panel-expand-right"
                onClick={() => setRightCollapsed(false)}>展开右栏</button>
            )}
          </div>
          <div ref={hostRef} data-testid="lab-canvas" className="lab-stage__canvas"
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            style={{ cursor: heldPose ? 'grabbing' : 'grab' }} />
          <div className="lab-stage__feedback">
            <Alert
              data-testid="lab-status"
              type={status.tone === 'ok' ? 'success' : status.tone === 'bad' ? 'error'
                : status.tone === 'warn' ? 'info' : 'info'}
              showIcon message={status.text}
              description={status.detail ? <span style={{ fontSize: 11 }}>{status.detail}</span> : undefined} />
          </div>
        </section>)}

        {withSlot('inspector', <aside className="lab-inspector" style={rightCollapsed ? { display: 'none' } : undefined}>
          <div className="lab-inspector__head">
            <span className="lab-dock__eyebrow">INSPECTOR</span>
            <span className="lab-dock__title">属性与控制</span>
            <button type="button" className="lab-panel-toggle" aria-pressed={rightCollapsed}
              data-testid="lab-panel-collapse-right"
              onClick={() => setRightCollapsed((v) => !v)}>
              {rightCollapsed ? '展开' : '收起'}
            </button>
          </div>
          {/* 右栏内容（属性 + 高度控制 + 智能搬运 + 报告）比视口高，必须让卡片
              自身可滚动：否则折叠线以下的"绝对高度输入/确认/取消"既看不见也点
              不到——真机用例里 scrollIntoViewIfNeeded 都够不着，说明是硬裁切。 */}
          <div className="lab-inspector__scroll" data-testid="lab-props">
            {inspectorExtra && (
              <div className="lab-inspector__extra" data-testid="lab-inspector-extra">
                {inspectorExtra}
              </div>
            )}
            <div className="lab-section">
              <div className="lab-section__head">实验状态总览</div>
              <div className="lab-section__body">
                <div className="lab-triage">
                  <div className={`lab-triage__cell ${landed?.landing?.status === 'GEOMETRY_INVALID' ? 'is-bad' : placedCount > 0 ? 'is-ok' : 'is-unknown'}`}>
                    <div className="lab-triage__label">几何</div>
                    <div className="lab-triage__value" data-testid="lab-triage-geometry">
                      {landed?.landing?.status === 'GEOMETRY_INVALID' ? '不成立' : placedCount > 0 ? '不越界不重叠' : '未验证'}
                    </div>
                  </div>
                  <div className={`lab-triage__cell ${!landed?.landing ? 'is-unknown' : landed.landing.status === 'NO_SUPPORT' ? 'is-warn' : 'is-ok'}`}>
                    <div className="lab-triage__label">物理</div>
                    <div className="lab-triage__value" data-testid="lab-triage-physics">
                      {!landed?.landing ? '未实测' : landed.landing.status === 'NO_SUPPORT' ? '已接触但支撑不足' : '已落定并接触'}
                    </div>
                  </div>
                  <div className={`lab-triage__cell ${biz.status === 'BUSINESS_FEASIBLE' ? 'is-ok' : biz.status === 'BUSINESS_INFEASIBLE' ? 'is-bad' : biz.status === 'BUSINESS_STALE' ? 'is-warn' : 'is-unknown'}`}>
                    <div className="lab-triage__label">业务</div>
                    <div className="lab-triage__value" data-testid="lab-triage-business">{biz.tag}</div>
                  </div>
                </div>
              </div>
            </div>
            {gizmoFeedback && (
              <div className="lab-section" data-testid="lab-manip-feedback">
                <div className="lab-section__head">TRANSFORM MONITOR</div>
                <div className="lab-section__body" style={{ fontSize: 11, lineHeight: 1.7 }}>
                  <div data-testid="lab-manip-feedback-current" className="lab-num">
                    当前 XYZ：X{Math.round(gizmoFeedback.current.x)} / Y{Math.round(gizmoFeedback.current.y)} / Z{Math.round(gizmoFeedback.current.z)} mm
                  </div>
                  <div data-testid="lab-manip-feedback-target" className="lab-num">
                    目标 XYZ：X{Math.round(gizmoFeedback.target.x)} / Y{Math.round(gizmoFeedback.target.y)} / Z{Math.round(gizmoFeedback.target.z)} mm
                    · ΔX{Math.round(gizmoFeedback.delta.dx)} / ΔY{Math.round(gizmoFeedback.delta.dy)} / ΔZ{Math.round(gizmoFeedback.delta.dz)}
                  </div>
                  <div data-testid="lab-manip-feedback-landing" className="lab-num">
                    目标高度 {Math.round(gizmoFeedback.target.z)} mm · 预计落位高度{' '}
                    <span className={gizmoFeedback.landing ? 'is-landing' : gizmoFeedback.blocked ? 'is-warning' : undefined}>
                      {gizmoFeedback.landing
                        ? `${Math.round(gizmoFeedback.landing.z)} mm`
                        : gizmoFeedback.blocked ? '受阻，无法预估' : '当前姿态无法可靠预估'}
                    </span>
                    {gizmoFeedback.blocked ? ' · 跨越障碍请使用智能搬运' : ''}
                  </div>
                  <div data-testid="lab-manip-grab-offset" className="lab-num">
                    抓取偏移：{grabOffset ? `ΔX ${Math.round(grabOffset.x)} / ΔY ${Math.round(grabOffset.y)} mm` : '当前无手持货物'}
                    {' · '}手柄位置只表达意图，越界不直接拒绝货物
                  </div>
                </div>
              </div>
            )}
            {autoPending && (
              <div className="lab-section" data-testid="lab-auto-recommend">
                <div className="lab-section__head">AUTO PLACEMENT · 智能就近落位</div>
                <div className="lab-section__body" style={{ fontSize: 11, lineHeight: 1.7 }}>
                  <div data-testid="lab-auto-summary">
                    原候选未提交。{autoPending.plan.reason}
                    {' · '}搜索 {autoPending.plan.checked} 个候选 / {autoPending.plan.elapsedMs} ms
                  </div>
                  <div data-testid="lab-auto-handle-bounds">
                    手柄意图（仅调试）：{autoPending.plan.handleBounds.join('；') || '未越界'}
                  </div>
                  <div data-testid="lab-auto-cargo-bounds">
                    真实货物 AABB：{autoPending.plan.cargoBounds.join('；') || '箱内但落位不成立'}
                  </div>
                  {autoPending.plan.candidates.map((c, i) => (
                    <div key={`${c.pose.x}-${c.pose.y}-${c.pose.z}`}
                      data-testid={`lab-auto-candidate-${i + 1}`}
                      style={{ padding: '4px 6px', marginTop: 4, border: '1px solid #d9d9d9', borderRadius: 4 }}>
                      <div className="lab-num">
                        推荐 {i + 1}：X{Math.round(c.pose.x)} / Y{Math.round(c.pose.y)} / Z{Math.round(c.pose.z)} mm
                        {' · '}偏移 {Math.round(c.distanceMm)}mm / 垂直 {Math.round(c.verticalMm)}mm
                      </div>
                      <div className="lab-num">
                        支撑 {(c.supportRatio * 100).toFixed(0)}% · {c.reason}
                      </div>
                      <Button size="small" type={i === 0 ? 'primary' : 'default'}
                        data-testid={`lab-auto-confirm-${i + 1}`}
                        disabled={c.needsSmartLift && !c.pathKind}
                        onClick={() => { confirmAutoCandidate(i) }}>
                        {c.needsSmartLift && !c.pathKind ? '路径受阻，不可提交' : '确认落位'}
                      </Button>
                    </div>
                  ))}
                  <Button size="small" data-testid="lab-auto-cancel"
                    style={{ marginTop: 6 }} onClick={cancelAutoRecommendation}>
                    取消推荐，保持原位
                  </Button>
                </div>
              </div>
            )}
            {/*
              Stage 2 空间信息卡：选中态下只读展示真实可取得的空间与物理信息。
              · 已落位取 LabPlacement 最小角 XYZ / 展向 / 顶部高度 / 四向边界 / landing；
              · 暂存只显示暂存局部坐标，不显示柜内净空；待装只显示规格重量；
              · 未核实毛重只标"规划质量（原语义）"，不冒充 G.W.；未知一律「—」。
            */}
            {spatialInfo && (
              <div data-testid="lab-spatial" data-package-id={spatialInfo.package_id}
                data-zone={spatialInfo.zone}
                style={{ fontSize: 11, lineHeight: 1.65, padding: '6px 8px', marginBottom: 10,
                  background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 6 }}>
                <div style={{ fontWeight: 600, marginBottom: 2 }}>
                  空间信息{' '}
                  <Tag color={spatialInfo.zone === 'PLACED' ? 'green'
                    : spatialInfo.zone === 'STAGED' ? 'blue' : 'default'}
                    style={{ marginInlineEnd: 0 }}>{spatialInfo.zone_label}</Tag>
                </div>
                <div data-testid="lab-spatial-id">货物：{spatialInfo.package_id}</div>
                <div data-testid="lab-spatial-name">品名：{spatialInfo.cargo_name || '未知/—'}</div>
                <div data-testid="lab-spatial-zone">当前区域：{spatialInfo.zone_label}</div>
                <div data-testid="lab-spatial-dims">规格：{spatialInfo.fields.dims_spec.value}</div>
                <div data-testid="lab-spatial-occupied">实际展向：{spatialInfo.fields.dims_occupied.value}</div>
                <div data-testid="lab-spatial-volume">体积：{spatialInfo.fields.volume.value}</div>
                {spatialInfo.zone === 'PLACED' && (
                  <>
                    <div data-testid="lab-spatial-xyz">位置：{spatialInfo.fields.xyz.value}</div>
                    <div data-testid="lab-spatial-top">
                      顶部高度：{spatialInfo.fields.top_mm.value} · 距柜顶 {spatialInfo.fields.ceiling_gap_mm.value}
                      {' '}· 距柜底 {spatialInfo.fields.to_floor_mm.value}
                    </div>
                    <div data-testid="lab-spatial-boundary">
                      距箱头 {spatialInfo.fields.head_mm.value} / 箱门 {spatialInfo.fields.door_mm.value}
                      {' '}/ 左壁 {spatialInfo.fields.left_mm.value} / 右壁 {spatialInfo.fields.right_mm.value}
                      {' '}· 最近 {spatialInfo.fields.nearest_boundary.value}
                    </div>
                  </>
                )}
                {spatialInfo.zone === 'STAGED' && (
                  <div data-testid="lab-spatial-staged">
                    暂存局部坐标：{spatialInfo.fields.staged_local.value}（柜外暂存，不计入装载，不显示柜内净空）
                  </div>
                )}
                {spatialInfo.zone === 'POOL' && (
                  <div data-testid="lab-spatial-outside" style={{ color: '#94a3b8' }}>
                    尚未在柜内或暂存区：无柜内 XYZ / 净空信息
                  </div>
                )}
                <div data-testid="lab-spatial-support">
                  接触与支撑：{spatialInfo.fields.support_status.value}
                  {spatialInfo.fields.support_ratio.known ? ` · ${spatialInfo.fields.support_ratio.value}` : ''}
                  {' '}· 接触 {spatialInfo.fields.contacts.value}
                </div>
                <div data-testid="lab-spatial-support-note" style={{ color: '#64748b' }}>
                  说明：{spatialInfo.support.note}
                </div>
                <div data-testid="lab-spatial-weight">重量：{spatialInfo.fields.weight.value}</div>
                <div data-testid="lab-spatial-interaction" style={{ color: '#64748b' }}>
                  交互：{spatialInfo.fields.interaction.value}
                </div>
              </div>
            )}
            <Statistic title="已放入实验" value={placedCount} suffix="件" />
            {/**
             * 三区计数必须分开显示。
             *
             * 把暂存件数并进"已放入实验"是最容易犯的错：用户会以为柜里装得更多，
             * 而实际柜内件数、利用率、客户层数统计都不含暂存货。
             */}
            <div data-testid="lab-zone-counts" style={{ marginTop: 6, fontSize: 11, color: '#475569' }}>
              <div>柜外暂存 <Text strong>{stagedCount}</Text> 件（不计入装载）</div>
              {/**
               * 把暂存台的**实际尺寸**写出来。
               *
               * 台面会随货量自动扩容，但这件事在画面里是隐式的：货放不下才长，
               * 用户第一眼看到的永远是初始那一块。不标尺寸，用户只能凭观感判断
               * "小 / 不小"，反馈就是"还是很小"却说不出多大。这行数字既回答
               * "现在多大"，也用"放不下会自动扩大"提前告知它会变。
               */}
              <div data-testid="lab-staging-size" style={{ color: '#94a3b8' }}>
                暂存台 {(stagingFrame.depthMm / 1000).toFixed(1)} × {(stagingFrame.spanMm / 1000).toFixed(1)} m
                {' '}（{((stagingFrame.depthMm * stagingFrame.spanMm) / 1e6).toFixed(1)} m²）
              </div>
              <div style={{ color: '#94a3b8' }}>
                台面随货量自动扩大，不设实际上限；抓货时 Q/E 可逐层叠放（不受柜高限制）
              </div>
              <div>待装栏 <Text strong>{session.pool.length}</Text> 件</div>
              <div style={{ color: '#94a3b8' }}>
                合计 {placedCount + stagedCount + session.pool.length} 件
                {uniqueCount !== placedCount + stagedCount + session.pool.length
                  ? ` · 唯一 ${uniqueCount} 件（有重复！）`
                  : ''}
              </div>
            </div>
            <Divider style={{ margin: '10px 0' }} />
            {heldPose ? (
              <div data-testid="lab-props-xyz" style={{ fontSize: 12, lineHeight: 1.9 }}>
                <div>货物：<Text strong>{heldPose.id}</Text></div>
                <div>X {Math.round(heldPose.x)} mm</div>
                <div>Y {Math.round(heldPose.y)} mm</div>
                <div>Z {Math.round(heldPose.z)} mm</div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, margin: '2px 0' }}>
                  <span style={{ fontSize: 11 }}>X 精确</span>
                  <InputNumber
                    key={`x-${heldPose.id}`} size="small" data-testid="lab-x-input"
                    min={0} max={interiorLab.length_mm} defaultValue={Math.round(heldPose.x)}
                    style={{ width: 92 }}
                    onChange={(v) => { if (v != null) shiftXYAbsolute('x', Number(v)) }}
                  />
                  <span style={{ fontSize: 10, color: '#94a3b8' }}>mm</span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, margin: '2px 0' }}>
                  <span style={{ fontSize: 11 }}>Y 精确</span>
                  <InputNumber
                    key={`y-${heldPose.id}`} size="small" data-testid="lab-y-input"
                    min={0} max={interiorLab.width_mm} defaultValue={Math.round(heldPose.y)}
                    style={{ width: 92 }}
                    onChange={(v) => { if (v != null) shiftXYAbsolute('y', Number(v)) }}
                  />
                  <span style={{ fontSize: 10, color: '#94a3b8' }}>mm</span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, margin: '2px 0' }}>
                  <span style={{ fontSize: 11 }}>Z 精确</span>
                  <InputNumber
                    key={`z-${heldPose.id}`}
                    size="small"
                    data-testid="lab-z-input"
                    min={0}
                    max={interiorLab.height_mm}
                    defaultValue={Math.round(heldPose.z)}
                    step={10}
                    style={{ width: 92 }}
                    onChange={(v) => {
                      if (v == null) return
                      const current = heldRef.current?.box.z ?? 0
                      const dz = Number(v) - current
                      if (Math.abs(dz) >= 0.5) shiftHeight(dz, 'Z 输入')
                    }}
                  />
                  <span style={{ fontSize: 10, color: '#94a3b8' }}>mm</span>
                </div>
                <div data-testid="lab-numeric-unified" style={{ fontSize: 10, color: '#94a3b8' }}>
                  XYZ 数值与拖拽/Smart Lift 共用 Swept+checkPose 预检；1/5/10/25/50mm 步长可用方向键微调
                </div>
                {heldCargo && <div>重量 {heldCargo.mass_kg} kg</div>}
                {grabOffset && (
                  <div data-testid="lab-grab-offset"
                    data-ox={Math.round(grabOffset.x)} data-oy={Math.round(grabOffset.y)}>
                    抓取点偏移 X{Math.round(grabOffset.x)} / Y{Math.round(grabOffset.y)} mm
                  </div>
                )}
                <div>状态：悬浮中</div>
              </div>
            ) : landed ? (
              <div data-testid="lab-props-xyz" style={{ fontSize: 12, lineHeight: 1.9 }}>
                <div>货物：<Text strong>{landed.id}</Text></div>
                {/* Z3-B：已落位货 XYZ 数值绝对定位（Enter/失焦提交，原子预检） */}
                <div data-testid="lab-landed-numeric" style={{
                  display: 'flex', gap: 4, alignItems: 'center', flexWrap: 'wrap', margin: '2px 0' }}>
                  {(['x', 'y', 'z'] as const).map((axis) => (
                    <Space key={axis} size={2}>
                      <Text style={{ fontSize: 11 }}>{axis.toUpperCase()}</Text>
                      <InputNumber size="small"
                        data-testid={`lab-landed-${axis}`}
                        key={`${landed.id}-${axis}-${Math.round(landed[axis])}`}
                        defaultValue={Math.round(landed[axis])}
                        min={0}
                        max={axis === 'x' ? interiorLab.length_mm
                          : axis === 'y' ? interiorLab.width_mm : interiorLab.height_mm}
                        style={{ width: 78 }}
                        onPressEnter={(e) => {
                          const v = Number((e.target as HTMLInputElement).value)
                          if (Number.isFinite(v)) commitNumericXYZ(landed.id, { [axis]: v })
                        }}
                        onBlur={(e) => {
                          const v = Number(e.target.value)
                          if (Number.isFinite(v)) commitNumericXYZ(landed.id, { [axis]: v })
                        }}
                      />
                    </Space>
                  ))}
                  <Text style={{ fontSize: 10, color: '#94a3b8' }}>mm · Enter 提交</Text>
                </div>
                <div>X {Math.round(landed.x)} / Y {Math.round(landed.y)} / Z {Math.round(landed.z)}</div>
                {/* 方案快照恢复出来的已落位货没有 landing 实测记录：如实写"未实测"，
                    不能把缺失当成"已落定并接触"，也不能让右侧面板整块崩掉。 */}
                <div>支撑 {landed.landing
                  ? `${(landed.landing.supportRatio * 100).toFixed(0)}%` : '未实测'}</div>
                <div>接触 {landed.landing
                  ? (landed.landing.contactIds.join('、') || '柜底') : '未实测'}</div>
                {/* 三件事分开写：几何成立 ≠ 物理停稳 ≠ 业务允许。 */}
                <div data-testid="lab-geometry">
                  几何：<Tag color={landed.landing?.status === 'GEOMETRY_INVALID' ? 'red' : 'green'}
                    style={{ marginInlineEnd: 0 }}>
                    {landed.landing?.status === 'GEOMETRY_INVALID' ? '不成立' : '不越界不重叠'}
                  </Tag>
                </div>
                <div data-testid="lab-physics">
                  物理：<Tag color={landed.landing?.status === 'NO_SUPPORT' ? 'orange' : 'green'}
                    style={{ marginInlineEnd: 0 }}>
                    {!landed.landing ? '未实测'
                      : landed.landing.status === 'NO_SUPPORT'
                        ? (freeMode ? '人工悬停（未重力落位）' : '已接触但支撑不足')
                        : '已落定并接触'}
                  </Tag>
                </div>
                <div>结论：{landed.landing?.note ?? '方案快照恢复，尚无本次落位实测'}</div>
                {landed.landing && landed.landing.status !== 'CANDIDATE' && (
                  <Button size="small" danger data-testid="lab-return" onClick={doReturn}>归还货物</Button>
                )}
              </div>
            ) : selectedPkg ? (
              <div data-testid="lab-selected" data-package-id={selectedId ?? ''}
                style={{ fontSize: 12, lineHeight: 1.85 }}>
                <div style={{ marginBottom: 2 }}>
                  <Tag color="blue" style={{ marginInlineEnd: 6 }}>已选中</Tag>
                  <Text strong>{String(selectedPkg.package_id ?? selectedPkg.cargo_id ?? '')}</Text>
                </div>
                <div>货名：{String(selectedPkg.cargo_name ?? selectedPkg.description ?? '—')}</div>
                <div data-testid="lab-selected-spec">
                  规格：{['length_mm', 'width_mm', 'height_mm'].every((k) => Number(selectedPkg[k]) > 0)
                    ? `${Number(selectedPkg.length_mm)} × ${Number(selectedPkg.width_mm)} × ${Number(selectedPkg.height_mm)} mm`
                    : '尺寸待确认'}
                </div>
                <div>包装：{selectedPkg.package_type ? String(selectedPkg.package_type) : '待确认'}</div>
                <div>G.W.：{selectedPkg.weight_kg != null ? `${Number(selectedPkg.weight_kg)} kg` : '待确认'}</div>
                {session.placements.some((p) => p.id === selectedId) && (
                  <>
                    <Button
                      size="small" danger
                      data-testid="lab-return-selected"
                      style={{ marginTop: 6 }}
                      onClick={() => { if (selectedId) returnToPool(selectedId, '已移回待装栏') }}
                    >
                      移回待装栏
                    </Button>
                  </>
                )}
                <div style={{ color: '#64748b', marginTop: 4 }}>
                  选中不会占用任何位置。按住这一行拖动，超过 4px 才开始抓取。
                </div>
              </div>
            ) : (
              <Paragraph type="secondary" style={{ fontSize: 12 }}>
                单击货物池里的一行 = 只选中（看规格/重量，不落位）；按住并拖动 = 抓起模型跟着鼠标走。
                拖动中：滚轮只缩放镜头，高度用 Q / E 或右侧高度面板，方向键/PageUp/PageDown 微调（Shift 1mm）；
                在画布上松手落位，在侧栏松手保持悬浮（可以去改 Z 输入框），Esc 取消。
              </Paragraph>
            )}

            {/* P3.1 · 搬运模式：人工自由摆放（默认，路径可穿过 + 松手校验最终位姿）/ 物理搬运（Swept 路径碰撞 + 重力落位） */}
            <div data-testid="lab-v562-controls" data-transport-mode={freeMode ? 'free' : 'physical'}
              style={{ marginTop: 8, padding: 8,
                border: `1px solid ${freeMode ? '#bae0ff' : '#ffd591'}`, borderRadius: 6,
                background: freeMode ? '#f0f7ff' : '#fff7e6' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                <Text strong style={{ fontSize: 12 }}>人工自由摆放（默认）</Text>
                <Switch size="small" checked={freeMode} data-testid="lab-free-mode"
                  onChange={(v) => applyFreeMode(v)} />
              </div>
              <div data-testid="lab-transport-mode" data-transport-mode={freeMode ? 'free' : 'physical'}
                style={{ fontSize: 11, marginTop: 4, color: freeMode ? '#1d4ed8' : '#b45309' }}>
                {freeMode
                  ? '搬运模式：人工自由摆放 · 拖动路径可穿过其他货物 · 松手校验最终位置（重叠/越界拒绝）'
                  : '搬运模式：物理搬运 · 路径受 Swept 碰撞阻挡 · 松手自动对位与重力落位'}
              </div>
              <div style={{ fontSize: 10, color: '#64748b', marginTop: 2 }}>
                {freeMode
                  ? '关闭后切到物理搬运：保留路径碰撞约束，松手按自动重力与支撑规则处理；不影响人工自由摆放'
                  : '打开后回到人工自由摆放：允许悬停并保留人工 XYZ，最终位置仍做完整几何校验'}
              </div>
              <div data-testid="lab-gravity-state" data-gravity-state={gravityState}
                style={{ fontSize: 11, marginTop: 4 }}>
                重力状态：<Tag color={gravityState === 'GRAVITY_SETTLED' ? 'green' : 'blue'}
                  data-testid="lab-gravity-tag">
                  {!freeMode ? '正常重力（自动落位）'
                    : gravityState === 'GRAVITY_SETTLED' ? '已显式重力落位' : '人工摆放（未落位）'}
                </Tag>
              </div>
              <Space size={4} style={{ marginTop: 4 }} wrap>
                <Button size="small" type="primary" data-testid="lab-gravity-drop"
                  disabled={!session.placements.some((p) => p.id === (selectedId ?? landed?.id))}
                  onClick={applyGravityDrop}>重力落位</Button>
                <Button size="small" data-testid="lab-rotate-90"
                  disabled={!session.placements.some((p) => p.id === (selectedId ?? landed?.id))}
                  onClick={rotateSelected90}>旋转 90°</Button>
              </Space>
            </div>

            {/* 独立高度面板放在坐标读数**之后**。
                为什么不是最前：这块很高，插在 `lab-props-xyz` 之前会把既有的
                Z 精确输入框挤出首屏，聚焦时整页滚动 → 三维画布跟着上移，
                用户"点一下输入框，模型就跑位了"。放在读数之后，既有输入框
                位置不变，面板本身仍在右栏上部、滚一点就全可见。 */}
            {(heldPose || landed) && (
              <div className="lab-section" data-testid="lab-z-panel-slot">
                <div className="lab-section__head">高度控制（Z 轴精确调整）</div>
                <div className="lab-section__body">
                  <ZAxisController
                    currentZ={zCurrent}
                    range={zRange}
                    step={zStep}
                    onStepChange={setZStep}
                    onNudge={(dz, label) => { zNudge(dz, label) }}
                    onSetAbsolute={(z, label) => { zSetAbsolute(z, label) }}
                    status={zStatus}
                    pending={!!zPending}
                    onCommit={zCommitPending}
                    onCancel={zCancelPending}
                    onSmartLift={selectedId ? () => {
                      const self = session.placements.find((p) => p.id === selectedId)
                      if (self) planLiftAt({ x: Math.round(self.x), y: Math.round(self.y) })
                    } : undefined}
                    staging={zStaging}
                    interiorHeightMm={interiorLab.height_mm}
                    boxHeightMm={zBoxHeight}
                    hint={zStaging
                      ? undefined
                      : '滑块/数值只给目标高度；是否可达由 Swept+checkPose 裁决。三维手柄在退化视角下会拒绝开始，改用本面板即可。'}
                  />
                </div>
              </div>
            )}
            {/* Smart Lift & Place：不依赖 landed/selectedPkg 的分支渲染——
                只要选中的货确实在柜内就可用（刚落位的货 landed 分支也会显示）。 */}
            {selectedId && session.placements.some((p) => p.id === selectedId) && (
              <div data-testid="lab-smart-lift" style={{ marginBottom: 10, padding: 8,
                border: '1px dashed #91caff', borderRadius: 6 }}>
                <div style={{ fontWeight: 600, marginBottom: 4 }}>智能搬运（Smart Lift & Place）</div>
                <Space size={4} wrap>
                  <Text style={{ fontSize: 11 }}>目标 X</Text>
                  <InputNumber size="small" data-testid="lab-lift-x" min={0}
                    max={interiorLab.length_mm} value={liftTarget.x}
                    onChange={(v) => setLiftTarget((t) => ({ ...t, x: Number(v ?? 0) }))} />
                  <Text style={{ fontSize: 11 }}>Y</Text>
                  <InputNumber size="small" data-testid="lab-lift-y" min={0}
                    max={interiorLab.width_mm} value={liftTarget.y}
                    onChange={(v) => setLiftTarget((t) => ({ ...t, y: Number(v ?? 0) }))} />
                  <Button size="small" data-testid="lab-lift-plan" onClick={doPlanLift}>规划路径</Button>
                </Space>
                {liftPlan && (
                  <div data-testid="lab-lift-preview" style={{ marginTop: 6, fontSize: 11,
                    color: liftPlan.status === 'PATH_FOUND' ? '#237804' : '#a8071a' }}>
                    <div>状态：{liftPlan.status} · 路径：{liftPlan.kind ?? '—'} · 段数：{liftPlan.segments.length}</div>
                    {liftPlan.variant && <div data-testid="lab-lift-variant">候选：{liftPlan.variant}</div>}
                    <div data-testid="lab-lift-path">
                      {liftPlan.segments.length
                        ? liftPlan.segments.map((s, i) =>
                            `${i + 1}.${s.axis.toUpperCase()}${s.dir > 0 ? '+' : '−'}${Math.abs(s.actualMm)}mm`).join(' → ')
                        : '—'}
                    </div>
                    {/* Z4-E：逐段路径明细，绑定真实 PathSegment（起终点/轴向/首次接触/阻挡对象） */}
                    {liftPlan.segments.length > 0 && (
                      <div data-testid="lab-lift-segments" style={{ marginTop: 4,
                        paddingLeft: 6, borderLeft: '2px solid #91caff' }}>
                        {liftPlan.segments.map((s, i) => {
                          const blocked = s.blocked.map((b) => b.byId ?? '柜壁').join('、')
                          return (
                            <div key={i} data-testid={`lab-lift-seg-${i}`} style={{ lineHeight: 1.5 }}>
                              <span>{i + 1}. {s.axis.toUpperCase()} {s.dir > 0 ? '正' : '负'}向 ·
                                期望 {Math.abs(s.wantMm)}mm / 实际 {Math.abs(s.actualMm)}mm ·
                                ({Math.round(s.from.x)},{Math.round(s.from.y)},{Math.round(s.from.z)})→
                                ({Math.round(s.to.x)},{Math.round(s.to.y)},{Math.round(s.to.z)})</span>
                              {blocked ? <span style={{ color: '#a8071a' }}> · 阻挡：{blocked}</span> : null}
                            </div>
                          )
                        })}
                      </div>
                    )}
                    <div data-testid="lab-lift-ghost">起点 Ghost → 终点 Ghost：
                      {liftPlan.finalPose && selectedId
                        ? (() => { const p = session.placements.find((x) => x.id === selectedId)
                            return p ? `(${Math.round(p.x)},${Math.round(p.y)},${Math.round(p.z)}) → (${Math.round(liftPlan.finalPose.x)},${Math.round(liftPlan.finalPose.y)},${Math.round(liftPlan.finalPose.z)})` : '—' })()
                        : '—'}
                    </div>
                    <div>落点：{liftPlan.finalPose
                      ? `(${liftPlan.finalPose.x}, ${liftPlan.finalPose.y}, ${liftPlan.finalPose.z})` : '—'}
                      · 支撑：{(liftPlan.supportRatio * 100).toFixed(0)}% · 接触：{liftPlan.contactId ?? '柜底'}</div>
                    <div>{liftPlan.reason}</div>
                    {liftPlan.status === 'PATH_FOUND' && (
                      <Button size="small" type="primary" data-testid="lab-lift-commit"
                        style={{ marginTop: 4 }} onClick={doCommitLift}>确认搬运（可一次撤销）</Button>
                    )}
                  </div>
                )}
              </div>
            )}
            <Divider style={{ margin: '10px 0' }} />
            <div data-testid="lab-stacking">
              <Space size={6} style={{ marginBottom: 4 }}>
                <Text strong style={{ fontSize: 12 }}>叠放与承载</Text>
                <Switch size="small" checked={seatOnDrop} onChange={setSeatOnDrop}
                  data-testid="lab-seat-toggle" />
                <Text style={{ fontSize: 11 }}>落位对齐下方顶面</Text>
              </Space>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 2 }}>
                <span style={{ fontSize: 11 }}>承载率要求</span>
                <InputNumber
                  size="small"
                  data-testid="lab-support-input"
                  min={0}
                  max={100}
                  step={5}
                  style={{ width: 100 }}
                  value={supportPct == null ? null : Math.round(supportPct * 100)}
                  placeholder={`${Math.round(serverNeed * 100)}（客户）`}
                  onChange={(v) => setSupportPct(v == null ? null : Number(v) / 100)}
                />
                <Button size="small" data-testid="lab-support-reset"
                  onClick={() => setSupportPct(null)}>客户口径</Button>
              </div>
              <div
                data-testid="lab-support-effective"
                data-need={needRatio}
                data-server={serverNeed}
                style={{ fontSize: 10, color: manualNeed ? '#b45309' : '#94a3b8' }}
              >
                本次按 {Math.round(needRatio * 100)}% 判定 · 客户口径 {Math.round(serverNeed * 100)}%
                {manualNeed ? ' · 人工设定，仅实验有效，不改客户规则' : ''}
              </div>
              {supportHint && (
                <div data-testid="lab-support-hint"
                  style={{ fontSize: 10, color: '#0f766e', marginTop: 2 }}>
                  下方支撑 {supportHint.id} · 顶面 {Math.round(supportHint.top)} mm · 当前重叠{' '}
                  {Math.round(supportHint.ratio * 100)}%
                </div>
              )}
              <div style={{ fontSize: 10, color: '#94a3b8', marginTop: 2 }}>
                叠二层：先在柜底/下层旁边抓好，按 E 或高度面板把箱底抬过下层顶面，再移过去；
                松手时在 {SEAT_TOL_MM} mm 内会自动贴齐顶面（四边齐平 → 支撑率 100%）。
              </div>
            </div>
            <Divider style={{ margin: '10px 0' }} />
            <div data-testid="lab-business">
              <Space size={4} style={{ marginBottom: 4 }}>
                <Text strong style={{ fontSize: 12 }}>业务校验</Text>
                <Tag color={biz.color} data-testid="lab-business-status"
                  data-business-status={biz.status}>{biz.tag}</Tag>
              </Space>
              <div style={{ fontSize: 11, lineHeight: 1.7 }}
                data-testid="lab-business-headline">{biz.headline}</div>
              {biz.detail && (
                <div style={{ fontSize: 11, color: '#64748b', marginTop: 2 }}>{biz.detail}</div>
              )}
              {biz.violations.length > 0 && (
                <div data-testid="lab-business-violations"
                  style={{ fontSize: 11, color: '#b91c1c', marginTop: 4, lineHeight: 1.6 }}>
                  {biz.violations.map((v, i) => <div key={i}>· {v}</div>)}
                </div>
              )}
              <div data-testid="lab-support-threshold"
                data-support-ratio={threshold.ratio}
                style={{ fontSize: 10, color: '#94a3b8', marginTop: 4 }}>
                支撑阈值 {Math.round(threshold.ratio * 100)}% · {threshold.note}
                {business?.evidence_codes?.length
                  ? ` · 待确认 ${business.evidence_codes.map(codeLabel).join('、')}` : ''}
              </div>
            </div>
            <Divider style={{ margin: '10px 0' }} />
            <div style={{ fontSize: 11, color: '#64748b' }}>
              <div>实验会话 {session.id.slice(-6)}</div>
              <div>最近操作：</div>
              {session.log.slice(-4).reverse().map((l, i) => (
                <div key={i} style={{ marginTop: 2 }}>· {l.text}</div>
              ))}
            </div>
          </div>
        </aside>)}
      </div>

      {withSlot('dockbar', <footer className="lab-dockbar">
        <div className="lab-dockbar__group">
          <span className="lab-dockbar__label">视图</span>
          <Segmented
            size="small"
            data-testid="lab-view-mode"
            value={viewMode}
            onChange={(v) => {
              autoViewRef.current = false
              setViewMode(v as 'container' | 'workspace')
            }}
            options={[
              { label: '柜内', value: 'container' },
              { label: '工作区', value: 'workspace' },
            ]}
          />
        </div>
        <div className="lab-dockbar__group">
          <span className="lab-dockbar__label">货物标签</span>
          <Segmented
            size="small"
            data-testid="lab-label-mode"
            value={labelMode}
            onChange={(v) => setLabelMode(v as LabelMode)}
            options={[
              { label: LABEL_MODE_LABEL.all, value: 'all' },
              { label: LABEL_MODE_LABEL.short, value: 'short' },
              { label: LABEL_MODE_LABEL.selected, value: 'selected' },
              { label: LABEL_MODE_LABEL.off, value: 'off' },
            ]}
          />
        </div>
        <div className="lab-dockbar__group">
          <span className="lab-dockbar__label">空间辅助</span>
          <Segmented
            size="small"
            data-testid="lab-visual-aid-mode"
            value={visualAidMode}
            onChange={(v) => setVisualAidMode(v as 'off' | 'selected' | 'all')}
            options={[
              { label: '关', value: 'off' },
              { label: '选中', value: 'selected' },
              { label: '常显', value: 'all' },
            ]}
          />
        </div>
        <div className="lab-dockbar__group">
          <span className="lab-dockbar__label" data-testid="lab-manip-label">操控 Gizmo</span>
          <Tooltip title={
            <div style={{ fontSize: 11, lineHeight: 1.7 }}>
              <div><b>屏幕</b>：唯一保留的调整方式——按住面朝相机的屏幕手柄，在屏幕平面内自由拖动货物 XYZ；人工自由摆放模式下路径可穿过其他货物，松手校验最终位置，物理搬运模式下保持 Swept 路径碰撞与支撑规则</div>
              <div>高度精调请用右侧高度面板 / PageUp·PageDown；旋转用「旋转 90°」；落位用「重力落位」</div>
            </div>
          }>
          <Segmented
            size="small"
            data-testid="lab-manip-mode"
            value={manipMode ?? 'off'}
            onChange={(v) => {
              const m = v as typeof manipMode | 'off'
              setManipMode(m === 'off' ? null : m)
              gizmoDragRef.current = null
    setGizmoActive(false)
              setGizmoPose(null)
              putGizmoFeedback(null)
              engineRef.current?.clearScreenLanding()
            }}
            options={[
              { label: '关', value: 'off' },
              { label: '屏幕', value: 'screen' },
            ]}
          />
          </Tooltip>
          <Text data-testid="lab-manip-hint" style={{ fontSize: 10, color: '#94a3b8' }}>
            屏幕=随视角自由拖动 XYZ（唯一调整方式）
          </Text>
          {gizmoPose && (
            <Text data-testid="lab-manip-pose" className="lab-num"
              style={{ fontSize: 11, color: '#2f7cf6' }}>
              {gizmoPose.id} · X{Math.round(gizmoPose.x)} / Y{Math.round(gizmoPose.y)} / Z{Math.round(gizmoPose.z)} mm
            </Text>
          )}
        </div>
        <div className="lab-dockbar__group">
          <span className="lab-dockbar__label">吸附</span>
          <Switch size="small" checked={snapOn} onChange={setSnapOn} data-testid="lab-snap-toggle" />
        </div>
        <div className="lab-dockbar__group">
          <span className="lab-dockbar__label" data-testid="lab-transport-label">
            {freeMode ? '自由摆放 · 路径可穿过' : '物理搬运 · 路径碰撞'}
          </span>
          <Switch size="small" checked={freeMode} data-testid="lab-free-mode-dock"
            onChange={(v) => applyFreeMode(v)} />
        </div>
        <div className="lab-dockbar__group">
          <Button size="small" data-testid="lab-undo"
            disabled={!canUndo(session)} onClick={doUndo}>撤销</Button>
          <Button size="small" data-testid="lab-redo"
            disabled={!canRedo(session)} onClick={doRedo}>恢复</Button>
          <Text className="lab-num" style={{ fontSize: 10, color: '#94a3b8' }}>
            快照 {session.history.length} 步 · Ctrl+Z
          </Text>
        </div>
      </footer>)}

      {cascade && (
        <Card
          size="small"
          style={{ marginTop: 10, flex: '0 0 auto', maxHeight: '42vh', overflow: 'auto' }}
          data-testid="lab-cascade"
          title={<Space size={6}>
            <Text strong style={{ fontSize: 12 }}>抽出与下落结果</Text>
            <Tag color="blue">{cascade.kind === 'move' ? '移走' : '抽出'} {cascade.removedId}</Tag>
            <Tag color={cascade.result.moves.length ? 'gold' : 'default'}>
              自动下落 {cascade.result.moves.length} 件
            </Tag>
            {cascade.result.unresolved.length > 0 && (
              <Tag color="orange">待确认 {cascade.result.unresolved.length} 件</Tag>
            )}
            {cascade.result.collisions.length > 0 && (
              <Tag color="red">碰撞 {cascade.result.collisions.length}</Tag>
            )}
          </Space>}
          extra={<Button size="small" onClick={() => setCascade(null)}>收起</Button>}
        >
          <div style={{ fontSize: 11, color: '#475569', marginBottom: 6 }}
            data-testid="lab-cascade-note">
            {cascade.result.note}
            {' · 受影响区域 '}
            {cascade.result.region.length}
            {' 件 · 迭代 '}
            {cascade.result.iterations}
            {' 轮'}
            {cascade.result.truncated ? ' · 已达迭代上限（结果需人工复核）' : ''}
          </div>
          {cascade.result.moves.length > 0 ? (
            <Table
              size="small"
              rowKey="id"
              pagination={false}
              dataSource={cascade.result.moves}
              columns={[
                { title: '货物', dataIndex: 'id', width: 110 },
                {
                  title: '下落前 Z', dataIndex: 'fromZ', width: 90,
                  render: (v: number) => `${Math.round(v)} mm`,
                },
                {
                  title: '下落后 Z', dataIndex: 'toZ', width: 90,
                  render: (v: number) => `${Math.round(v)} mm`,
                },
                {
                  title: '下落距离', dataIndex: 'dropMm', width: 90,
                  render: (v: number) => `${Math.round(v)} mm`,
                },
                {
                  title: '最终支撑', dataIndex: 'supportIds',
                  render: (ids: string[]) => (ids.length ? ids.join('、') : '柜底'),
                },
                {
                  title: '支撑率', dataIndex: 'supportRatio', width: 80,
                  render: (v: number) => `${(v * 100).toFixed(0)}%`,
                },
                {
                  title: '结论', dataIndex: 'status', width: 110,
                  render: (v: CascadeMove['status']) => (
                    <Tag color={v === 'SETTLED' ? 'green' : 'orange'} style={{ marginInlineEnd: 0 }}>
                      {v === 'SETTLED' ? '已落定' : '支撑不足'}
                    </Tag>
                  ),
                },
              ]}
            />
          ) : (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有货物失去支撑" />
          )}
          {cascade.result.unresolved.length > 0 && (
            <Alert
              type="warning" showIcon style={{ marginTop: 8 }}
              data-testid="lab-cascade-unresolved"
              message="以下货物无法确认稳定支撑，已保留在原位并标记待验证（未强行落位）"
              description={<div style={{ fontSize: 11 }}>
                {cascade.result.unresolved.map((u) => (
                  <div key={u.id}>
                    · {u.id} · Z {Math.round(u.z)} mm · 支撑 {(u.supportRatio * 100).toFixed(0)}% · {u.cause}
                  </div>
                ))}
              </div>}
            />
          )}
          <div style={{ fontSize: 10, color: '#94a3b8', marginTop: 6 }}>
            下落只改 Z，X/Y 与朝向保持不变；业务合法性以右侧「业务校验」（服务端 Validator）为准。
            撤销会连带恢复被级联带动的其他货物。
          </div>
        </Card>
      )}
    </div>
  )
}
