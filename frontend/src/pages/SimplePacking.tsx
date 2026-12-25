/**
 * 简易智能装箱 — independent entry, own upload page.
 *
 * Three columns: the cargo list on the left, the 2D views in the middle, the
 * loading statistics on the right.  Everything shown here comes from the
 * server's result; the page never derives a fill rate or a "fits" verdict by
 * itself, and it shows the refusals with their reasons instead of hiding them.
 *
 * Deliberately not a refactor of 智能装柜方案设计: no customer rules, no
 * professional strategy chain, and no 3D view.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  Alert, Button, Card, Col, Descriptions, Divider, Empty, Modal, Row, Segmented, Select, Space,
  Spin, Switch, Table, Tag, Tooltip, Typography, Upload,
} from 'antd'
import type { UploadProps } from 'antd'
import { DownloadOutlined, FilePdfOutlined, InboxOutlined, ReloadOutlined } from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import {
  commitV351DraftBatch, createManualParseSession, createV351Plan, detectSimpleColumns,
  downloadSimpleExport, downloadSimplePdf,
  downloadWorkstationPdf, fetchFullLoadProfiles, fetchSimpleContainers,
  fetchV351History, fetchV351Plan, parseSimpleWorkbook,
  parseSimpleWorkbookWithColumns, previewV351DraftBatch, recordParseAmendment, solveSimple,
  validateV351Plan,
  type DraftBatchOperation, type DraftBatchPayload, type V351PlanRecord,
} from '../api/simplePacking'
import FullLoadPanel from '../components/FullLoadPanel'
import CargoLibraryPanel from '../components/cargo/CargoLibraryPanel'
import ManualLoadingPanel from '../components/manual/ManualLoadingPanel'
import type { Placement3D } from '../components/loading3d/SceneEngine'
import { PACKING_MODE_CARDS, needsModeSwitchConfirmation } from '../components/PackingModes'
import UnifiedWorkbench from '../components/workstation/UnifiedWorkbench'
import ManualCargoPanel from '../components/workstation/ManualCargoPanel'
import CompositeHandoffPanel from '../components/composite/CompositeHandoffPanel'
import { removeHandoff, type CompositeHandoffEntry } from '../components/composite/compositeHandoff'
import V1WorkbenchShell, { type V1SolveMode } from '../components/workstation/V1WorkbenchShell'
import ConfigurableWorkbench from '../components/workstation/v561/ConfigurableWorkbench'
import {
  EMPTY_V1_METRICS, buildBasicMetrics, buildFullLoadMetrics,
  type V1AuthorityMetrics,
} from '../components/workstation/v1Metrics'
import {
  contextFromBasicResult, contextFromV351Plan, draftVersionOf, sessionForContext,
  type SharedLabContext,
} from '../components/workstation/workstationSession'
import type { LabPlacement, LabSession } from '../components/loading3d/lab/labSession'
import type { ManipulationMode } from '../components/loading3d/lab/manipulationModes'
import type {
  DetectedSheet, SimpleContainer, SimpleLayoutMode, SimplePackage, SimpleParseResult, SimpleSolveResult,
} from '../api/simplePacking'
import {
  collectParseAlerts, isBlocked, needsReview, type ParseAlert,
} from './simplePackingAlerts'
import MotionStatusPill from '../components/motion/MotionStatusPill'
// UI V3.2 P1-02：错误统一走三段式业务化描述（真实码与 payload 不变）。
import { describeApiError } from '../api/client'
import { loadSession } from '../api/auth'
import { resetRail, startRailResize } from '../design/railResize'
import { buildDraftBatchOps, stableDraftOperationId, type SharedFormalDiff } from './draftBatchOps'

const { Title, Paragraph, Text } = Typography
const { Dragger } = Upload

const VIEW_OPTIONS = [
  { label: '俯视图', value: 'top' },
  { label: '纵向侧视图', value: 'side' },
  { label: '端面视图', value: 'end' },
]

const CONTAINER_COUNT_OPTIONS = Array.from({ length: 50 }, (_, i) => ({
  value: i + 1, label: `${i + 1} 柜`,
}))

// V3.5.1 Gate 3：专业工作台 Feature Flag。默认开启供内部试用，
// 生产包可用 VITE_V351_PRO=0 关闭；不新增平行一级菜单，仅在简易装箱内增设计算模式。
const V351_PRO_ENABLED = import.meta.env.VITE_V351_PRO !== '0'

const STATUS_COLOUR: Record<string, string> = {
  GEOMETRY_FEASIBLE: 'green',
  CONDITIONAL: 'orange',
  INFEASIBLE: 'red',
  FILL_COMPLETE: 'green',
  UNPLACED: 'orange',
  WEIGHT_BALANCED: 'green',
  BALANCE_THRESHOLD_UNSET: 'blue',
  WEIGHT_IMBALANCED: 'red',
  UNKNOWN_WEIGHT: 'gold',
  STACKING_WEIGHT_LIMIT_OK: 'green',
  STACKING_WEIGHT_LIMIT_BLOCKED: 'red',
}

const STATUS_LABEL: Record<string, string> = {
  GEOMETRY_FEASIBLE: '几何可行',
  CONDITIONAL: '有条件可行',
  INFEASIBLE: '不可行',
  FILL_COMPLETE: '全部装入',
  UNPLACED: '存在未装',
  WEIGHT_BALANCED: '重心在容差内',
  BALANCE_THRESHOLD_UNSET: '未配置重心容差',
  WEIGHT_IMBALANCED: '偏载超容差',
  UNKNOWN_WEIGHT: '重量未知',
  STACKING_WEIGHT_LIMIT_OK: '25kg 规则通过',
  STACKING_WEIGHT_LIMIT_BLOCKED: '25kg 规则不通过',
}

const REASON_LABEL: Record<string, string> = {
  MISSING_DIMENSION: '缺少尺寸',
  MISSING_WEIGHT: '缺少重量',
  NO_SPACE: '柜内放不下',
  TOO_TALL: '超过可用高度',
  TOO_WIDE_FOR_DOOR: '超过门洞宽度',
  OVER_PAYLOAD: '超过最大载重',
  UNKNOWN_WEIGHT: '重量未知',
}

function num(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toFixed(digits)
}

function pct(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${(value * 100).toFixed(2)}%`
}

// ---------------------------------------------------------------------------
// P3.1 · 共享草稿 → 正式人工方案（V351）提交：纯函数差异计算
// ---------------------------------------------------------------------------
function planBinCoordsOf(plan: V351PlanRecord, slot: number): Array<Record<string, unknown>> {
  const snapshot = (plan.snapshot ?? {}) as Record<string, unknown>
  const perBin = Array.isArray(snapshot.per_bin) ? snapshot.per_bin as Array<Record<string, unknown>> : []
  const bin = perBin.find((b, i) => Number(b.slot ?? i) === slot) ?? perBin[slot] ?? {}
  return Array.isArray(bin.coords) ? bin.coords as Array<Record<string, unknown>> : []
}

export type { SharedFormalDiff } from './draftBatchOps'

/** 对比共享草稿会话与正式方案当前柜位快照：新增 / 移动 / 移出各多少项。 */
export function sharedFormalDiff(plan: V351PlanRecord, slot: number, session: LabSession): SharedFormalDiff {
  const coords = planBinCoordsOf(plan, slot)
  const snapshot = (plan.snapshot ?? {}) as Record<string, unknown>
  const perBin = Array.isArray(snapshot.per_bin) ? snapshot.per_bin as Array<Record<string, unknown>> : []
  const planSlot = new Map(coords.map((c) => [String(c.cargo_id ?? ''), c]))
  const sessionMap = new Map(session.placements.map((p) => [p.id, p]))
  const otherSlotIds = new Set<string>()
  perBin.forEach((b, i) => {
    if (Number(b.slot ?? i) === slot) return
    const list = Array.isArray(b.coords) ? b.coords as Array<Record<string, unknown>> : []
    for (const c of list) otherSlotIds.add(String(c.cargo_id ?? ''))
  })
  const crossSlot = session.placements.filter((p) => !planSlot.has(p.id) && otherSlotIds.has(p.id))
  const removals = coords.map((c) => String(c.cargo_id ?? '')).filter((id) => id && !sessionMap.has(id))
  const adds = session.placements.filter((p) => !planSlot.has(p.id) && !otherSlotIds.has(p.id))
  const moves = session.placements.filter((p) => {
    const c = planSlot.get(p.id)
    if (!c) return false
    return Math.abs(Number(c.x ?? 0) - p.x) > 0.01
      || Math.abs(Number(c.y ?? 0) - p.y) > 0.01
      || Math.abs(Number(c.z ?? 0) - p.z) > 0.01
      || Boolean(c.rotated) !== Boolean(p.rotated)
  })
  const pendingExport = session.staged?.length ? `；暂存区 ${session.staged.length} 件不参与正式方案（提交前请放回柜内或货物池）` : ''
  let blockedReason: string | null = null
  if (plan.state === 'ARCHIVED_PLAN') blockedReason = '该方案已归档（ARCHIVED_PLAN），不能提交改动'
  else if (crossSlot.length) {
    blockedReason = `草稿中有 ${crossSlot.length} 件货物来自其他柜位（${crossSlot.slice(0, 3).map((p) => p.id).join('、')}），此入口不支持跨柜转移，请在人工面板逐件处理`
  }
  return { removals, adds, moves, count: removals.length + adds.length + moves.length + (session.staged?.length ?? 0), blockedReason: blockedReason ?? (pendingExport ? '暂存区还有货物未处理：请先放回柜内或货物池，再提交正式方案' : null) }
}

export default function SimplePacking({
  onNavigate,
}: { onNavigate?: (page: string) => void } = {}) {
  const [containers, setContainers] = useState<SimpleContainer[]>([])
  const [tolerance, setTolerance] = useState(25)
  const [containerCode, setContainerCode] = useState('40GP')
  const [containerCount, setContainerCount] = useState(1)
  /** 柜型配置单一权威源：顶部箱型选择与专业满载柜位行共享同一份状态。 */
  const [containerLines, setContainerLines] = useState<Array<{ key: string; value: string; count: number }>>([
    { key: 'line-1', value: '40GP', count: 1 },
  ])
  /** 顶部切换箱型后递增，通知 FullLoadPanel 清空旧求解结果与只读方案。 */
  const [containerInvalidateToken, setContainerInvalidateToken] = useState(0)
  const [containerNotice, setContainerNotice] = useState<string | null>(null)
  /** 与柜型/柜量同组的规则档案权威源（从服务端规则档案加载）。 */
  const [ruleId, setRuleId] = useState('generic')
  const [ruleProfiles, setRuleProfiles] = useState<Array<{ profile_id: string; name: string; source?: string }>>([])
  useEffect(() => {
    let alive = true
    fetchFullLoadProfiles().then((list) => {
      if (alive) setRuleProfiles(list.map((p) => ({ profile_id: p.profile_id, name: p.name, source: p.source })))
    }).catch(() => { /* 规则档案不可用时保持通用规则 */ })
    return () => { alive = false }
  }, [])
  const [allowStacking, setAllowStacking] = useState(true)
  const [layoutMode, setLayoutMode] = useState<SimpleLayoutMode>('stack')
  // 人工装柜是长会话：刷新页面后应回到同一个页签，而不是掉回「基础装箱」。
  // 只持久化页签选择，不缓存任何业务数据。
  const [calcMode, setCalcMode] = useState<'basic' | 'full' | 'manual' | 'library' | 'pro'>(
    () => {
      try {
        const saved = window.localStorage.getItem('v37.calcMode')
        if (saved === 'manual' || saved === 'full' || saved === 'library'
            || saved === 'pro' || saved === 'basic') return saved
      } catch { /* private mode */ }
      return 'basic'
    })
  useEffect(() => {
    try { window.localStorage.setItem('v37.calcMode', calcMode) } catch { /* ignore */ }
  }, [calcMode])

  // UI V1：单一常驻工作台，撤除四工作区与四模式卡，仅保留业务路径状态。
  const [immersive, setImmersive] = useState(false)
  const [leftCollapsed, setLeftCollapsed] = useState(false)
  const [rightCollapsed, setRightCollapsed] = useState(false)
  // 顶部求解档位必须与 calcMode 实际执行的求解路径一致，避免显示「专业满载」却跑基础装箱。
  const [solveMode, setSolveMode] = useState<V1SolveMode>(() => {
    try {
      const saved = window.localStorage.getItem('v37.calcMode')
      if (saved === 'pro' || saved === 'full') return 'pro'
      if (saved === 'basic') return 'basic'
    } catch { /* private mode */ }
    return 'basic'
  })
  const [solveTrigger, setSolveTrigger] = useState(0)
  const [revealModeToken, setRevealModeToken] = useState(0)
  const [pendingProSolve, setPendingProSolve] = useState(false)
  const [metrics, setMetrics] = useState<V1AuthorityMetrics>(EMPTY_V1_METRICS)
  const [fullLoadAuthority, setFullLoadAuthority] = useState<{
    result: import('../api/simplePacking').FullLoadResult | null
    planRecord: V351PlanRecord | null
    codes: string[]
    ruleLabel: string
  } | null>(null)
  const [inspectionOpen, setInspectionOpen] = useState(false)
  const [issuesOpen, setIssuesOpen] = useState(false)
  const MODE_LABEL: Record<typeof calcMode, string> = {
    basic: '基础装箱', full: '满载寻优', pro: '专业满载',
    manual: '人工调整 · 空柜起步', library: '货物类型库',
  }

  // M 模式的本地人工草稿只在 ManualLoadingPanel 内存在。切换模式会卸载该组件，
  // 因此父组件必须知道是否有未提交草稿，不能静默丢弃人工布局。
  const [manualDirty, setManualDirty] = useState(false)
  const [takeoverNote, setTakeoverNote] = useState<string | null>(null)

  // 四模式共享的物理实验室会话：上下文按 plan+slot 稳定，模式切换只换上层页面，
  // 不卸载底部这一层。manipMode 也在这里统一管理，避免各面板各存一份。
  const [sharedContext, setSharedContext] = useState<SharedLabContext | null>(null)
  const [sharedSessionWrap, setSharedSessionWrap] = useState<
    { key: string; session: LabSession } | null>(null)
  /** 逐柜保存工作区草稿：切柜只换当前上下文，不丢其他柜的草稿历史。 */
  const [sessionStore, setSessionStore] = useState<
    Array<{ key: string; session: LabSession }>>([])
  /**
   * V5.6.2：最新共享上下文 key 的 ref。
   * onSessionChange 可能被实验室回调的旧闭包持有（回调依赖不含 onSessionChange），
   * 若从闭包读 sharedContext?.key，可能在附着上下文之前为 undefined，
   * 导致 sessionStore 未更新、随后 attachSharedContext 的 effect 把已提交布局回退。
   * 用 ref 读实时 key，保证每次提交都写回正确的逐柜草稿项。
   */
  const sharedContextKeyRef = useRef<string | null>(null)
  sharedContextKeyRef.current = sharedContext?.key ?? sharedSessionWrap?.key ?? null
  /** 当前共享工作区锚定的正式/人工方案；柜位切换只换 slot，不换方案。 */
  const [sharedPlan, setSharedPlan] = useState<V351PlanRecord | null>(null)
  // P3.1：调整方式收敛为屏幕 Gizmo；进入共享三维默认即屏幕调整。
  const [sharedManipMode, setSharedManipMode] = useState<ManipulationMode | null>('screen')
  const [sharedLabOpen, setSharedLabOpen] = useState(false)
  /** 选中货物也属于共享工作区状态，模式切换不得把选中货物丢掉。 */
  const [sharedSelectedId, setSharedSelectedId] = useState<string | null>(null)
  /** 拖拽/Gizmo/沉降事务中；此时切模式必须先安全取消当前操作。 */
  const [sharedLabActive, setSharedLabActive] = useState(false)
  /** M 面板注册的“按当前箱单重建实验”动作，交给共享覆盖层的黄条按钮。 */
  const [sharedRebuild, setSharedRebuild] = useState<(() => Promise<void>) | null>(null)
  /** P3.1：共享草稿 → 正式人工方案提交状态（预览/提交互斥、结果可见）。 */
  const [formalBusy, setFormalBusy] = useState<'preview' | 'commit' | null>(null)
  const [formalNotice, setFormalNotice] = useState<{ kind: 'ok' | 'warn' | 'error' | 'info'; text: string } | null>(null)
  // P3.1：组合编辑器交接的物理组合单元（UNITIZED_LOAD）加入待装清单时的忙碌态与结果提示。
  const [handoffBusy, setHandoffBusy] = useState(false)
  const [handoffNotice, setHandoffNotice] = useState<{ kind: 'ok' | 'warn' | 'error' | 'info'; text: string } | null>(null)
  /** 提交后通知人工面板刷新到最新版本 head（版本链 append-only，id 会变化）。 */
  const [manualRefresh, setManualRefresh] = useState<{ planId: string; nonce: number } | null>(null)
  /** B / B+ 最近一次 AUTO_PLAN；A/B/B+ → M 时据此接管完整摆放状态。 */
  const [autoPlanRef, setAutoPlanRef] = useState<
    { plan: V351PlanRecord; slot: number } | null>(null)
  /** P0-1：基础求解完成后自动把真实结果锚定到唯一三维场景（在定义前由回调引用，避免 TDZ）。 */
  const anchorBasicResultRef = useRef<(data: SimpleSolveResult) => Promise<void>>(async () => {})

  const [fileName, setFileName] = useState('')
  const [parsed, setParsed] = useState<SimpleParseResult | null>(null)
  /** 当前 parse 的身份 digest；与方案 anchor 不等即表示货物已变、候选需重新验证。 */
  const [parseDigest, setParseDigest] = useState<string | null>(null)
  useEffect(() => {
    setParseDigest(parsed?.package_digest ?? null)
  }, [parsed?.package_digest])
  // V4 A2：NEEDS_REVIEW 告警的确认集合（按稳定 key）。换箱单后清空，避免跨文件复用确认。
  const [acknowledgedAlerts, setAcknowledgedAlerts] = useState<Set<string>>(new Set())
  const parseAlerts = useMemo<ParseAlert[]>(() => collectParseAlerts(parsed), [parsed])
  const parseBlocked = isBlocked(parseAlerts)
  const pendingReview = parseAlerts.filter(
    (a) => a.severity === 'NEEDS_REVIEW' && !acknowledgedAlerts.has(a.key))
  const [result, setResult] = useState<SimpleSolveResult | null>(null)
  /** 已进入正式/当前落位的货物不允许在手动面板里编辑或删除。 */
  const submittedCargoIds = useMemo(() => new Set<string>([
    ...(result?.placements ?? []).map((p) => p.cargo_id),
    ...(sharedContext?.coords ?? []).map((c) => String(c.cargo_id ?? '')),
  ].filter(Boolean)), [result, sharedContext])
  const [view, setView] = useState('top')
  const [viewContainer, setViewContainer] = useState(0)

  // V2.1 导入页列识别：上传后先识别四列，用户确认后再按映射解析。
  const [detected, setDetected] = useState<DetectedSheet[]>([])
  const [detectedCompany, setDetectedCompany] = useState<string | null>(null)
  const [selectedSheet, setSelectedSheet] = useState<string | null>(null)
  const [columnChoice, setColumnChoice] = useState<Record<string, string>>({})
  const [detecting, setDetecting] = useState(false)
  const [uploadedFile, setUploadedFile] = useState<File | null>(null)
  /**
   * 四列映射区是否展开。
   *
   * 解析成功后默认收起：这一块加上传面板在首屏占了近 300px，把下面的 3D 画布
   * 整块挤出视口（1080×620 的窗口里画布顶部在 y=832，一个像素都看不到），用户
   * 往"柜子里"拖货时拖到的其实是面板区域，drop 根本不触发。已解析的箱单不需要
   * 一直占着这么高，收成一行摘要即可，要看列映射再点开。
   */
  const [showColumns, setShowColumns] = useState(false)

  const [uploading, setUploading] = useState(false)
  const [solving, setSolving] = useState(false)
  const [fullLoadSolving, setFullLoadSolving] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [exportingPdf, setExportingPdf] = useState(false)
  const [exportingWorkstationPdf, setExportingWorkstationPdf] = useState(false)
  // UI V3.2 P1-01：统一导出中心（入口聚合；底层导出函数完全复用，不删任何能力）。
  const [exportCenterOpen, setExportCenterOpen] = useState(false)
  const [exportActions, setExportActions] = useState<{
    clientReport?: () => void
    internalReport?: () => void
    guide?: () => void
    fullLoadPdf?: () => void
  }>({})
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    fetchSimpleContainers()
      .then((data) => {
        if (cancelled) return
        setContainers(data.containers)
        setTolerance(data.upper_load_tolerance_kg)
      })
      .catch((err: Error) => { if (!cancelled) setError(err.message) })
    return () => { cancelled = true }
  }, [])

  const uploadProps: UploadProps = {
    accept: '.xlsx,.xlsm',
    showUploadList: false,
    disabled: uploading || solving,
    customRequest: async ({ file, onError, onSuccess }) => {
      setError(null)
      setUploading(true)
      const f = file as File
      try {
        // 先识别四列（名称/尺寸/毛重/数量），失败不阻断默认解析。
        setDetecting(true)
        try {
          const det = await detectSimpleColumns(f)
          setDetected(det.sheets)
          setDetectedCompany(det.detected_company ?? null)
          if (det.sheets.length) {
            const first = det.sheets[0]
            setSelectedSheet(first.sheet)
            const choice: Record<string, string> = {}
            ;(['name', 'size', 'weight', 'quantity'] as const).forEach((k) => {
              const c = first.four_columns[k]?.[0]
              if (c) choice[k] = c.column
            })
            setColumnChoice(choice)
          }
        } catch (detErr) {
          setDetected([])
        } finally {
          setDetecting(false)
        }
        const data = await parseSimpleWorkbook(f)
        setParsed(data)
        setAcknowledgedAlerts(new Set())
        setShowColumns(false)
        setUploadedFile(f)
        setFileName(data.file_name || f.name)
        setResult(null)
        onSuccess?.(data)
      } catch (err) {
        setError(describeApiError(err))
        onError?.(err as Error)
      } finally {
        setUploading(false)
      }
    },
  }

  // 用户确认四列映射后，按映射重新解析。
  const reparseWithColumns = useCallback(async () => {
    if (!uploadedFile || Object.keys(columnChoice).length === 0) return
    setError(null)
    setUploading(true)
    try {
      const data = await parseSimpleWorkbookWithColumns(
        uploadedFile, columnChoice, selectedSheet)
      setParsed(data)
      setAcknowledgedAlerts(new Set())
      setResult(null)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setUploading(false)
    }
  }, [uploadedFile, columnChoice, selectedSheet])

  const payload = useMemo(() => ({
    packages: parsed?.packages ?? [],
    container_code: containerCode,
    container_count: containerCount,
    allow_stacking: allowStacking && layoutMode === 'stack',
    layout_mode: layoutMode,
    // 求解与导出必须引用同一次解析会话；手动录入/修改货物后 digest 变化，
    // 旧结果不能用无锚点请求“洗白”成当前货物的方案。
    parse_session_id: parsed?.parse_session_id ?? null,
  }), [parsed, containerCode, containerCount, allowStacking, layoutMode])

  // 分层满铺模式下地板率与多层数是核心结果，用一段简短说明告诉用户算法在做什么。
  const layoutHint: Record<SimpleLayoutMode, string> = {
    stack: '允许叠放（先成垛，地板率可能偏低）',
    flat: '单层，不叠放',
    layer: '优先铺满柜底，剩余逐层叠放',
    shared: '大底面货可跨放多件同高顶面，按接触面积分摊并逐件校验 25 kg（条件可行）',
  }

  const solve = useCallback(async () => {
    if (!parsed || parsed.packages.length === 0) return
    // V4 A2：BLOCKING 或尚未确认的 NEEDS_REVIEW 不得求解。
    // 这里的拦截只是操作体验；后端质量门禁仍是最终裁决，前端确认无法绕过它。
    if (parseBlocked) {
      setError('箱单存在阻断性问题，必须先修正后重新上传，不能求解。')
      return
    }
    if (pendingReview.length > 0) {
      setError(`还有 ${pendingReview.length} 项需要人工确认的解析告警，请先确认后再求解。`)
      return
    }
    setError(null)
    setSolving(true)
    try {
      const data = await solveSimple({ ...payload, include_views: true })
      setResult(data)
      setViewContainer(0)
      setContainerNotice(null)
      // P0-1：求解结果直接载入唯一三维场景，不再要求用户点击「人工调整」才挂载 Three.js。
      await anchorBasicResultRef.current(data)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSolving(false)
    }
  }, [parsed, payload, parseBlocked, pendingReview])

  const exportResult = useCallback(async () => {
    if (!result) return
    setError(null)
    setExporting(true)
    try {
      await downloadSimpleExport({ ...payload, include_views: false })
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setExporting(false)
    }
  }, [result, payload])

  const exportPdf = useCallback(async () => {
    if (!result) return
    setError(null)
    setExportingPdf(true)
    try {
      // The report prints the box currently drawn in the middle column, and
      // asks the server for that box's views so the PDF cannot show a different
      // diagram from the one on screen.
      await downloadSimplePdf({
        ...payload,
        include_views: true,
        view_container_index: viewContainer,
      })
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setExportingPdf(false)
    }
  }, [result, payload, viewContainer])

  const workstationPlanId = sharedContext?.planId ?? autoPlanRef?.plan.id ?? null
  const exportWorkstationPdf = useCallback(async () => {
    if (!workstationPlanId) return
    setError(null)
    setExportingWorkstationPdf(true)
    try {
      // 只提交方案身份；服务端从权威 Plan 快照逐柜展开。未确认方案会得到
      // 明确标注 PREVIEW 的预览 PDF，不会伪装成正式报告。
      await downloadWorkstationPdf({
        plan_id: workstationPlanId,
        file_name: fileName,
        report_name: fileName,
        allow_preview: true,
      })
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setExportingWorkstationPdf(false)
    }
  }, [workstationPlanId, fileName])

  /**
   * Switching the drawn box re-asks the server for that box's views.
   *
   * Only the views are replaced: the plan, the numbers and the status stay the
   * ones already computed, so a view change can never quietly become a
   * re-solve that disagrees with the table beside it.
   */
  const changeViewContainer = useCallback(async (index: number) => {
    if (!parsed || !result) return
    setViewContainer(index)
    try {
      const data = await solveSimple({
        ...payload, include_views: true, view_container_index: index,
      })
      setResult((previous) => (previous
        ? { ...previous, views: data.views, views_container_index: index }
        : data))
    } catch (err) {
      setError((err as Error).message)
    }
  }, [parsed, result, payload])

  const packages = parsed?.packages ?? []
  const placedIds = useMemo(
    () => new Set((result?.placements ?? []).map((item) => item.cargo_id)),
    [result],
  )

  // A 模式也进入同一个三维工作空间：这里只把服务端返回的试排坐标映射成
  // SceneEngine 的只读 placements，不重新计算尺寸/可行性，也不写正式 Plan。
  const basic3DPlacements = useMemo<Placement3D[]>(() => {
    if (!result) return []
    const byId = new Map(packages.map((p) => [p.package_id, p]))
    return result.placements
      .filter((p) => p.container_index === viewContainer)
      .map((p) => {
        const source = byId.get(p.cargo_id)
        return {
          cargo_id: p.cargo_id,
          cargo_name: source?.cargo_name,
          x: p.x, y: p.y, z: p.z,
          length_mm: p.length_mm,
          width_mm: p.width_mm,
          height_mm: p.height_mm,
          rotated: p.rotated,
          tier: p.tier,
          support_below: p.support_below,
          validation_status: p.validated ? 'VALIDATED' : 'UNVERIFIED',
        }
      })
  }, [result, packages, viewContainer])

  const basicInterior = useMemo(() => {
    const selected = containers.find((c) => c.code === containerCode)
    return {
      code: containerCode,
      length_mm: selected?.internal_length_mm ?? 0,
      width_mm: selected?.internal_width_mm ?? 0,
      height_mm: selected?.internal_height_mm ?? 0,
      door_height_mm: selected?.door_height_mm,
    }
  }, [containers, containerCode])

  const packageColumns: ColumnsType<SimplePackage> = [
    {
      title: '货物编号', dataIndex: 'package_id', width: 92, fixed: 'left',
      render: (value: string) => <Text style={{ fontSize: 12 }}>{value}</Text>,
    },
    {
      title: '商品名称', dataIndex: 'cargo_name', width: 120, ellipsis: true,
      render: (value: string) => <span title={value}>{value}</span>,
    },
    {
      title: '件数', dataIndex: 'quantity', width: 56, align: 'right',
      render: (value: number | null) => num(value),
    },
    {
      title: '尺寸 (mm)', width: 132,
      render: (_, row) => (row.has_geometry
        ? `${num(row.length_mm)}×${num(row.width_mm)}×${num(row.height_mm)}`
        : <Text type="danger">缺少尺寸</Text>),
    },
    {
      title: '重量 (kg)', dataIndex: 'weight_kg', width: 84, align: 'right',
      render: (value: number | null, row) => (row.weight_known
        ? num(value, 1)
        : <Tooltip title="箱单未给出可用重量，系统不会估算"><Text type="danger">未知</Text></Tooltip>),
    },
    {
      title: '体积 (m³)', dataIndex: 'volume_m3', width: 74, align: 'right',
      render: (value: number | null) => num(value, 3),
    },
    {
      title: '已分配', width: 68, align: 'center',
      render: (_, row) => (result
        ? (placedIds.has(row.package_id)
          ? <Tag color="green">已装</Tag>
          : <Tag color="orange">未装</Tag>)
        : <Text type="secondary">—</Text>),
    },
  ]

  const unplacedColumns: ColumnsType<SimpleSolveResult['unplaced'][number]> = [
    { title: '货物编号', dataIndex: 'package_id', width: 96 },
    {
      title: '原因', dataIndex: 'reason', width: 110,
      render: (value: string, row) => (
        <Space direction="vertical" size={2}>
          <Tag color="orange">{REASON_LABEL[value] || value}</Tag>
          {row.reason_category && (
            <Text type="secondary" style={{ fontSize: 11 }}>{row.reason_category}</Text>
          )}
        </Space>
      ),
    },
    {
      title: '说明与处理建议', dataIndex: 'message', ellipsis: true,
      render: (value: string, row) => (
        <Space direction="vertical" size={2}>
          <span>{value}</span>
          {row.reason_category_label && (
            <Text type="secondary" style={{ fontSize: 11 }}>{row.reason_category_label}</Text>
          )}
          {row.suggestion && (
            <Text style={{ fontSize: 11 }}>建议：{row.suggestion}</Text>
          )}
        </Space>
      ),
    },
  ]

  const stackColumns: ColumnsType<SimpleSolveResult['stacks'][number]> = [
    { title: '垛号', dataIndex: 'stack_id', width: 64 },
    {
      title: '底层 → 上层', width: 210, ellipsis: true,
      render: (_, row) => (
        <Text style={{ fontSize: 12 }}>
          {row.base_package_id}
          {row.upper_package_ids.length > 0 && ` → ${row.upper_package_ids.join(' / ')}`}
        </Text>
      ),
    },
    {
      title: '上方累计 / 自身', width: 128, align: 'right',
      render: (_, row) => (
        <span>
          {num(row.upper_total_weight_kg, 1)} / {num(row.lower_weight_kg, 1)}
        </span>
      ),
    },
    {
      title: '重量差', dataIndex: 'weight_difference_kg', width: 82, align: 'right',
      render: (value: number | null) => (value === null ? '—' : `${value > 0 ? '+' : ''}${num(value, 2)}`),
    },
    {
      title: '余量', dataIndex: 'weight_margin_kg', width: 74, align: 'right',
      render: (value: number | null) => num(value, 2),
    },
  ]

  const multiStacks = (result?.stacks ?? []).filter((item) => item.package_count > 1)
  const viewSvg = result?.views?.[view as 'top' | 'side' | 'end']

  // 上传与四列识别对两种模式共用；此前只有基础模式渲染，满载寻优找不到入口。
  const importCard = (
    <Card size="small" className="section-gap">
      {parsed && !detecting ? (
        /* 已解析：收成一行。上传面板 + 四列映射在首屏占近 300px，会把 3D 画布
           整块推到视口之外（小屏下画布顶部 y=832、可视高度 0），用户"往柜里拖"
           时落点落在面板上，drop 不触发，看起来就是"拖不进去"。 */
        <Space wrap size={10} align="center">
          <Text strong style={{ fontSize: 13 }}>已读取 {packages.length} 件</Text>
          <Text type="secondary" style={{ fontSize: 12 }}>{fileName}</Text>
          <Upload {...uploadProps} showUploadList={false}>
            <Button size="small" icon={<ReloadOutlined />} loading={uploading}>更换箱单</Button>
          </Upload>
          {detected.length > 0 && (
            <Button size="small" type="link" style={{ padding: 0 }}
              onClick={() => setShowColumns((v) => !v)}>
              {showColumns ? '收起列设置' : '重新指定列'}
            </Button>
          )}
          <Text type="secondary" style={{ fontSize: 11 }}>仅读取，不修改源文件</Text>
        </Space>
      ) : (
      <div className="sp-upload-compact">
        <div className="sp-upload-compact__drop">
          <Dragger {...uploadProps} className="sp-upload-compact__dragger">
            <Space size={8} align="center">
              <span className="sp-upload-compact__icon">
                {uploading ? <Spin size="small" /> : <InboxOutlined />}
              </span>
              <span>
                <span className="sp-upload-compact__title">
                  {fileName || '点击或拖拽上传 Excel 箱单'}
                </span>
                <span className="sp-upload-compact__hint">仅读取，不修改源文件 · XLSX / XLSM</span>
              </span>
            </Space>
          </Dragger>
        </div>
        {calcMode === 'full' && (
          <Text type="secondary" style={{ fontSize: 11 }}>
            {detectedCompany ? `识别客户：${detectedCompany}` : '未识别到客户名，可手动选择规则档案'}
          </Text>
        )}
      </div>
      )}
      {detected.length > 0 && showColumns && (
        <Alert
          style={{ marginTop: 12 }}
          type="info"
          showIcon
          message="已识别表头四列（名称 / 尺寸 / 毛重 / 数量）"
          description={
            <div>
              <Space wrap style={{ marginBottom: 8 }}>
                {detected.map((s) => (
                  <Tag
                    key={s.sheet}
                    color={selectedSheet === s.sheet ? 'blue' : undefined}
                    onClick={() => {
                      setSelectedSheet(s.sheet)
                      const choice: Record<string, string> = {}
                      ;(['name', 'size', 'weight', 'quantity'] as const).forEach((k) => {
                        const c = s.four_columns[k]?.[0]
                        if (c) choice[k] = c.column
                      })
                      setColumnChoice(choice)
                    }}
                    style={{ cursor: 'pointer' }}
                  >
                    {s.sheet} · 第 {s.header_row ?? '?'} 行
                  </Tag>
                ))}
              </Space>
              <Row gutter={[12, 8]}>
                {(['name', 'size', 'weight', 'quantity'] as const).map((k) => {
                  const labelMap = { name: '名称', size: '尺寸', weight: '毛重', quantity: '数量' }
                  const cands = detected.find((s) => s.sheet === selectedSheet)?.four_columns[k] ?? []
                  return (
                    <Col xs={12} sm={6} key={k}>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {labelMap[k]}
                      </Text>
                      <Select
                        size="small"
                        style={{ width: '100%' }}
                        value={columnChoice[k]}
                        placeholder="选择列"
                        onChange={(v) => setColumnChoice((prev) => ({ ...prev, [k]: v }))}
                        options={cands.map((c) => ({
                          value: c.column,
                          label: `${c.column} · ${c.header || c.field}（${c.confidence}）`,
                        }))}
                      />
                    </Col>
                  )
                })}
              </Row>
              <Button
                size="small"
                type="link"
                style={{ paddingLeft: 0, marginTop: 6 }}
                loading={uploading}
                onClick={() => { void reparseWithColumns() }}
              >
                按上述四列重新解析
              </Button>
            </div>
          }
        />
      )}
      {error && (
        <Alert style={{ marginTop: 12 }} type="error" showIcon message={error} />
      )}
    </Card>
  )

  /** 服务端 amendment 返回的 packages 是唯一新真相；前端只替换同一个 parsed 状态。 */
  const applyManualPackages = useCallback((
    nextPackages: SimplePackage[], digest: string, sessionIdFromServer?: string | null,
  ) => {
    // 无 Excel 首次录货时，服务端刚创建的 parse session id 只存在于这次响应里。
    // 若仍取旧的 parsed（此时为 null），后续 amendment 会打空会话，手动模式因此报废。
    const sessionId = sessionIdFromServer ?? parsed?.parse_session_id ?? null
    setParsed((prev) => {
      if (prev) {
        return {
          ...prev,
          packages: nextPackages,
          package_digest: digest,
          parse_session_id: sessionId ?? prev.parse_session_id,
          quality_gate: null,
          summary: {
            ...prev.summary,
            total_packages: nextPackages.length,
            total_weight_kg: nextPackages.reduce(
              (sum, p) => sum + Number(p.weight_kg ?? 0), 0),
          },
        }
      }
      return {
        module: 'simple-packing',
        rule_version: 'MANUAL_ENTRY',
        file_name: '手动录入货物',
        parse_session_id: sessionId,
        package_digest: digest,
        parse_status: 'READY',
        packages: nextPackages,
        summary: {
          total_packages: nextPackages.length,
          total_weight_kg: nextPackages.reduce((sum, p) => sum + Number(p.weight_kg ?? 0), 0),
          unknown_weight_packages: 0,
          unverified_weight_semantics_packages: 0,
          missing_dimension_packages: 0,
        },
        blocking_reasons: [],
        warnings: [],
        quality_gate: null,
      } as SimpleParseResult
    })
    setParseDigest(digest)
    // 货物清单变了，旧结果不再是当前货物的结果；显式清空，避免旧坐标冒充新方案。
    setResult(null)
  }, [parsed?.parse_session_id])

  /**
   * P3.1：把组合编辑器交接的 UNITIZED_LOAD（物理组合单元，单一实体）作为
   * 1 件普通物理货物写入当前待装清单。走服务端 parse-session amendment，
   * 由服务端归一化后回到同一个 parsed；不在前端自造坐标或体积。
   */
  const adoptHandoff = useCallback(async (entry: CompositeHandoffEntry) => {
    if (handoffBusy) return
    if (entry.composite_kind !== 'UNITIZED_LOAD') {
      setHandoffNotice({ kind: 'warn', text: '只有物理组合单元（UNITIZED_LOAD）能作为固定实体加入待装清单；虚拟货组请先在组合编辑器中转为物理单元。' })
      return
    }
    const spec = (entry.unitized_spec ?? {}) as Record<string, unknown>
    const env = (entry.envelope ?? {}) as Record<string, unknown>
    const len = Number(spec.outer_length_mm ?? env.outer_length_mm ?? 0)
    const wid = Number(spec.outer_width_mm ?? env.outer_width_mm ?? 0)
    const hgt = Number(spec.outer_height_mm ?? env.outer_height_mm ?? 0)
    const gross = Number(spec.gross_weight_kg ?? entry.total_weight_kg ?? 0)
    if (!(len > 0 && wid > 0 && hgt > 0) || !(gross > 0)) {
      setHandoffNotice({ kind: 'error', text: `组合「${entry.name || entry.id}」缺少有效外廓或毛重，不能加入待装清单。` })
      return
    }
    setHandoffBusy(true)
    try {
      let operator = 'composite-handoff'
      try {
        const stored = window.localStorage.getItem('v37.manualCargo.operator')?.trim()
        const session = loadSession()
        operator = stored || session?.display_name?.trim() || session?.username?.trim() || operator
      } catch { /* private mode */ }
      const packageId = `COMP-${entry.id.replace(/[^A-Za-z0-9]/g, '').slice(0, 10).toUpperCase()}-${Date.now().toString(36).toUpperCase().slice(-4)}`
      const row = {
        package_id: packageId,
        cargo_name: entry.name || '物理组合单元',
        length_mm: len,
        width_mm: wid,
        height_mm: hgt,
        weight_kg: gross,
        quantity: 1,
        pieces: 1,
        weight_semantics: 'gross',
        package_count_basis: 'EXPLICIT',
        can_rotate_90: true,
      }
      const sid = parsed?.parse_session_id ?? null
      if (sid) {
        const rec = await recordParseAmendment(sid, {
          package_id: packageId, op: 'add', changes: row, operator,
          reason: `组合货物 ${entry.id} 作为 1 件物理单元加入待装`,
        })
        applyManualPackages(rec.packages, rec.current_digest)
      } else {
        const created = await createManualParseSession({
          packages: [row], operator,
          reason: '组合货物作为 1 件物理单元加入待装并创建解析会话',
        })
        applyManualPackages(created.packages, created.current_digest, created.parse_session_id)
      }
      removeHandoff(entry.id)
      setHandoffNotice({
        kind: 'ok',
        text: `已把「${entry.name || entry.id}」作为 1 件物理货物（${Math.round(len)}×${Math.round(wid)}×${Math.round(hgt)} mm · ${gross.toFixed(1)} kg）写入待装清单，package_id=${packageId}。`,
      })
    } catch (e) {
      setHandoffNotice({ kind: 'error', text: `加入待装失败：${describeApiError(e)}` })
    } finally {
      setHandoffBusy(false)
    }
  }, [handoffBusy, parsed?.parse_session_id, applyManualPackages])

  const activePlanDigest = sharedContext?.planDigest
    ?? ((autoPlanRef?.plan.snapshot as Record<string, unknown> | undefined)
      ?.solve_anchor as Record<string, unknown> | undefined)?.client_digest as string | undefined
    ?? null
  const cargoStale = Boolean(parseDigest && activePlanDigest && parseDigest !== activePlanDigest)

  /**
   * 四模式共用的待装货物区。手动录入只写服务端 parse-session amendment，
   * 返回的 packages 写回同一个 parsed；A/B/B+/M 随后都从这里取货物。
   */
  const manualCargoCard = (
    <div data-testid="shared-manual-cargo">
      {cargoStale && (
        <Alert
          style={{ marginBottom: 8 }}
          type="warning"
          showIcon
          message="货物清单已变更，当前方案锚点失效"
          description="现有坐标/验证结论只描述旧货物，不能作为当前箱单的正式结果。请重新求解或重新人工落位，并经 Validator 复核后再进入正式方案。"
        />
      )}
      <ManualCargoPanel
        packages={parsed?.packages ?? []}
        parseSessionId={parsed?.parse_session_id ?? null}
        lockedIds={submittedCargoIds}
        compact={Boolean(sharedLabOpen && sharedContext && sharedSessionWrap)}
        onPackagesChange={applyManualPackages}
        onOpenComposite={(intent) => {
          try { window.localStorage.setItem('spf.composite.intent', intent) } catch { /* ignore */ }
          onNavigate?.('composite')
        }}
      />
    </div>
  )

  const attachSharedContext = useCallback((context: SharedLabContext) => {
    if (sharedContext?.key !== context.key) {
      setSharedSelectedId(null)
      setSharedManipMode('screen')
    }
    const wrap = sessionForContext(
      context, sessionStore.find((item) => item.key === context.key) ?? null)
    setSharedContext(context)
    setSharedSessionWrap(wrap)
    setSessionStore((prev) => {
      const hit = prev.findIndex((item) => item.key === wrap.key)
      if (hit < 0) return [...prev, wrap]
      const next = [...prev]
      next[hit] = wrap
      return next
    })
    setSharedLabOpen(true)
  }, [sharedContext, sessionStore])

  // B / B+ / M：从当前正式 Plan 快照接管完整摆放状态（含箱号、坐标、旋转）。
  const openSharedAdjustment = useCallback((plan: V351PlanRecord, slot: number, mode: 'B' | 'B+' | 'M') => {
    const context = contextFromV351Plan({
      plan,
      slot,
      mode,
      containers,
      fallbackPackages: (parsed?.packages ?? []) as unknown as Array<Record<string, unknown>>,
    })
    setSharedPlan(plan)
    setFormalNotice(null)
    attachSharedContext(context)
  }, [containers, parsed, attachSharedContext])

  // A：把服务端基础结果锚定成独立 Plan，再把真实坐标交给同一共享工作区。
  const openBasicAdjustment = useCallback(async (data: SimpleSolveResult) => {
    if (!parsed?.parse_session_id) {
      setError('请先上传箱单并完成基础装箱，再进入共享调整。')
      return
    }
    const slots = Array.from({ length: containerCount }, () => ({ code: containerCode }))
    const snapshot = {
      algorithm: 'SIMPLE_PACKING_BASIC + WORKSTATION_DRAFT',
      plan_id: data.result_id,
      cargo_count: data.summary.total_packages,
      per_bin: data.containers.map((bin) => ({
        slot: bin.index,
        code: containerCode,
        coords: data.placements.filter((p) => p.container_index === bin.index),
        unplaced: data.unplaced.filter((u) => u.container_index === bin.index).map((u) => u.package_id),
      })),
    }
    const caseKey = `A:${data.result_id}`
    let created: V351PlanRecord
    try {
      created = await createV351Plan({
        case_key: caseKey,
        snapshot,
        packages: parsed.packages as unknown as Array<Record<string, unknown>>,
        slots,
        algorithm: 'SIMPLE_PACKING_BASIC',
        rule_version: data.rule_version,
        container_version: 'container_specs.py:_PROFILES',
        parse_session_id: parsed.parse_session_id,
        note: 'A 基础装箱进入共享三维调整；原始求解结果保持不变',
      })
    } catch (e) {
      if ((e as { code?: string }).code !== 'AUTO_PLAN_EXISTS') throw e
      const hist = await fetchV351History(caseKey)
      const autoId = String(hist.versions.find((v) => v.state === 'AUTO_PLAN')?.id ?? '')
      if (!autoId) throw e
      created = await fetchV351Plan(autoId)
    }
    setAutoPlanRef({ plan: created, slot: 0 })
    setSharedPlan(created)
    const context = contextFromBasicResult({
      plan: created,
      result: data,
      slot: 0,
      code: containerCode,
      containers,
      parsedPackages: parsed.packages,
    })
    attachSharedContext(context)
  }, [parsed, containerCount, containerCode, containers, attachSharedContext])
  anchorBasicResultRef.current = openBasicAdjustment

  /** 共享工作区柜位清单来自方案快照，不用前端另存一份货物/柜位实体。 */
  const sharedContainerOptions = useMemo(() => {
    const bins = ((sharedPlan?.snapshot as Record<string, unknown> | undefined)?.per_bin
      ?? []) as Array<Record<string, unknown>>
    return bins.map((bin, index) => {
      const slot = Number(bin.slot ?? index)
      const coords = Array.isArray(bin.coords) ? bin.coords.length : 0
      const code = String(bin.code ?? '')
      return {
        slot,
        label: `C${slot + 1} · ${code || '柜型未提供'}（${coords} 件）`,
        count: coords,
      }
    })
  }, [sharedPlan])

  const switchSharedContainer = useCallback((slot: number) => {
    if (!sharedPlan || slot === sharedContext?.slot) return
    const context = contextFromV351Plan({
      plan: sharedPlan,
      slot,
      mode: sharedContext?.sourceMode ?? 'A',
      containers,
      fallbackPackages: (parsed?.packages ?? []) as unknown as Array<Record<string, unknown>>,
    })
    attachSharedContext(context)
  }, [sharedPlan, sharedContext, containers, parsed, attachSharedContext])

  /**
   * P3.1 · 共享三维草稿 → 正式人工方案（V351）的唯一提交入口。
   *
   * PC 与小程序共用服务端 draft-batch：preview / commit 运行同一套顺序模拟，
   * commit 在单个数据库事务内追加 1 个新版本，expected_plan_hash 防并发覆盖，
   * 稳定 operation_id 支持幂等重放；任一步失败整批回滚（零写入）。
   */
  const submitSharedDraft = useCallback(async (kind: 'preview' | 'commit') => {
    if (!sharedContext || !sharedSessionWrap || !sharedPlan) return
    if (formalBusy) return
    if (sharedContext.sourceMode !== 'M') {
      setFormalNotice({ kind: 'warn', text: '当前上下文不是人工方案（M 模式）；共享草稿只读，请切到「人工调整」接管后再提交。' })
      return
    }
    setFormalBusy(kind)
    setFormalNotice({ kind: 'info', text: kind === 'preview' ? '正在做服务端只读预览校验（不写版本）…' : '正在写入正式人工方案并做服务端复验…' })
    try {
      const fresh = await fetchV351Plan(sharedContext.planId)
      const diff = sharedFormalDiff(fresh, sharedContext.slot, sharedSessionWrap.session)
      if (diff.blockedReason) {
        setFormalNotice({ kind: 'warn', text: diff.blockedReason })
        return
      }
      const ops = buildDraftBatchOps(diff, sharedContext.slot)
      if (ops.length === 0) {
        setFormalNotice({ kind: 'info', text: '共享草稿与正式方案一致，没有待提交的改动。' })
        return
      }
      const payload: DraftBatchPayload = {
        operation_id: stableDraftOperationId(fresh.id, fresh.plan_hash, ops),
        expected_plan_hash: fresh.plan_hash,
        operations: ops,
        note: 'P3.1 共享草稿提交（PC/小程序统一原子批次）',
      }
      if (kind === 'preview') {
        try {
          const res = await previewV351DraftBatch(fresh.id, payload)
          setFormalNotice({
            kind: 'ok',
            text: `只读预览通过：${ops.length} 项顺序操作（移出 ${diff.removals.length} · 新增 ${diff.adds.length} · 移动 ${diff.moves.length}）在服务端顺序模拟与 Validator 下均合法，候选 hash ${String(res.candidate_plan_hash).slice(0, 10)}…；未写入任何版本，可提交。`,
          })
        } catch (e) {
          setFormalNotice({ kind: 'warn', text: `只读预览未通过（整批零写入）：${describeApiError(e)}` })
        }
        return
      }
      // ---- commit（单事务原子批次） ----
      const committed = await commitV351DraftBatch(fresh.id, payload)
      let finalRecord = committed as unknown as V351PlanRecord
      let validateError: string | null = null
      try {
        finalRecord = await validateV351Plan(finalRecord.id)
      } catch (e) {
        validateError = describeApiError(e)
      }
      const v = (finalRecord.validation ?? null) as Record<string, unknown> | null
      const verdictStatus = v ? String(v.status ?? 'UNKNOWN') : '—'
      setSharedPlan(finalRecord)
      setSharedContext((prev) => prev ? {
        ...prev,
        planId: finalRecord.id,
        planHash: finalRecord.plan_hash,
        planRevision: finalRecord.revision ?? prev.planRevision,
      } : prev)
      setManualRefresh((prev) => ({ planId: finalRecord.id, nonce: (prev?.nonce ?? 0) + 1 }))
      try { window.localStorage.setItem('v37.manual.lastPlan', finalRecord.id) } catch { /* ignore */ }
      setFormalNotice({
        kind: validateError ? 'warn' : (verdictStatus === 'INFEASIBLE' ? 'warn' : 'ok'),
        text: `已原子提交到正式方案 v${finalRecord.revision}（hash ${String(finalRecord.plan_hash).slice(0, 10)}…，${ops.length} 项操作${committed.replayed ? '，幂等重放' : ''}）`
          + (validateError
            ? `；服务端复验请求失败：${validateError}（提交已落库，结论未知）`
            : `；服务端复验结论：${verdictStatus}${v && v.delivery_eligible === false ? '（不可出运）' : v && v.delivery_eligible === true ? '（可出运）' : ''}`),
      })
    } catch (e) {
      setFormalNotice({ kind: 'error', text: `原子提交在服务端被拒绝，整批回滚（零写入）：${describeApiError(e)}` })
    } finally {
      setFormalBusy(null)
    }
  }, [sharedContext, sharedSessionWrap, sharedPlan, formalBusy])

  // V3：四模式共用同一份货物区，作为产品壳层的明确左栏（不再靠 CSS 从孙节点提取）。
  const cargoRail = (
    <div data-sp-zone="cargo" className="sp-cargo-zone" data-testid="wb3-cargo-content">
      {importCard}
      {manualCargoCard}
      {handoffNotice && (
        <Alert
          style={{ marginBottom: 8 }}
          type={handoffNotice.kind === 'ok' ? 'success' : handoffNotice.kind === 'error' ? 'error' : handoffNotice.kind === 'warn' ? 'warning' : 'info'}
          showIcon closable onClose={() => setHandoffNotice(null)}
          data-testid="cargo-handoff-notice"
          message={handoffNotice.text}
        />
      )}
      <CompositeHandoffPanel busy={handoffBusy} onAdopt={adoptHandoff} />
    </div>
  )

  /** UI V1：顶部唯一求解主操作，转发到既有基础/专业求解链。 */
  /** 档位切换同时切换配置视图，右侧配置与即将执行的求解档位保持一致。 */
  const handleSolveModeChange = (mode: V1SolveMode) => {
    setSolveMode(mode)
    requestModeChange(mode === 'pro' ? 'pro' : 'basic')
  }

  // 专业满载模式明细（FullLoadPanel）收纳在 V5.6.1 诊断面板中；诊断面板默认隐藏时
  // 该组件未挂载，直接递增 solveTrigger 会空转。先请求工作台展开诊断并切到「模式明细」，
  // 待挂载完成后再递增触发，保证顶部唯一「运行求解」入口真实执行求解。
  const triggerProSolve = useCallback(() => {
    setRevealModeToken((n) => n + 1)
    window.setTimeout(() => setSolveTrigger((n) => n + 1), 300)
  }, [])

  const handleRunSolve = () => {
    const target: 'basic' | 'pro' = solveMode === 'pro' && V351_PRO_ENABLED ? 'pro' : 'basic'
    if (calcMode === target) {
      if (calcMode === 'basic') void solve()
      else triggerProSolve()
      return
    }
    // 当前在非求解页签（空柜起步 / 货物类型库）或档位未同步：先切到显示的档位，再执行求解。
    setPendingProSolve(true)
    requestModeChange(target)
  }

  useEffect(() => {
    if (!pendingProSolve) return
    const target: 'basic' | 'pro' = solveMode === 'pro' && V351_PRO_ENABLED ? 'pro' : 'basic'
    if (calcMode !== target) return
    setPendingProSolve(false)
    if (calcMode === 'basic') void solve()
    else triggerProSolve()
  }, [pendingProSolve, calcMode, solveMode, solve, triggerProSolve])

  /** UI V1：人工调整双路径 —— 接管已有方案 / 从空柜开始。 */
  const handleTakeoverPlan = () => {
    // 基础装箱结果尚未锚定 V351 Plan：先按既有流程锚定，再接管完整摆放状态。
    if (!autoPlanRef && result && calcMode === 'basic') {
      void openBasicAdjustment(result)
      return
    }
    // P3.1：没有任何已求解方案时，「人工调整」= 从空柜开始人工方案
    // （此前按钮被禁用，导致未求解时根本进不了人工自由摆放）。
    if (!autoPlanRef && !result && !sharedContext) {
      handleStartEmpty()
      return
    }
    requestModeChange('manual')
  }
  const handleStartEmpty = () => {
    const proceed = () => {
      setTakeoverNote(null)
      setSharedLabOpen(false)
      setSharedContext(null)
      setSharedPlan(null)
      setSharedManipMode('screen')
      setFullLoadAuthority(null)
      setFormalNotice(null)
      setCalcMode('manual')
    }
    if (sharedLabActive || manualDirty) {
      Modal.confirm({
        title: '有未提交的人工布局',
        content: '从空柜开始会丢弃本地未提交的草稿；服务端正式方案不受影响。是否继续？',
        okText: '丢弃草稿并从空柜开始',
        cancelText: '留在当前模式',
        onOk: () => { setManualDirty(false); setSharedLabActive(false); proceed() },
      })
      return
    }
    proceed()
  }

  const handleExitManual = () => {
    requestModeChange(solveMode === 'basic' ? 'basic' : 'pro')
  }

  /**
   * P0-4：箱型切换必须同步三维容器、求解输入与校验上下文；
   * 已求解结果一律显式失效，不得静默沿用旧坐标配新柜型。
   */
  const invalidateSolvedForContainer = useCallback((notice: string) => {
    const hasSolved = Boolean(result || autoPlanRef || sharedContext || sharedPlan || fullLoadAuthority)
    setContainerInvalidateToken((n) => n + 1)
    if (!hasSolved) return
    setResult(null)
    setAutoPlanRef(null)
    setSharedContext(null)
    setSharedSessionWrap(null)
    setSessionStore([])
    setSharedPlan(null)
    setSharedLabOpen(false)
    setSharedManipMode(null)
    setSharedSelectedId(null)
    setSharedLabActive(false)
    setFullLoadAuthority(null)
    setTakeoverNote(null)
    setContainerNotice(`${notice}：原有求解结果已经失效，请重新求解。`)
  }, [result, autoPlanRef, sharedContext, sharedPlan, fullLoadAuthority])

  const handleToolbarContainerChange = useCallback((code: string) => {
    if (!code || code === containerCode) return
    setContainerCode(code)
    setContainerLines([{ key: 'line-1', value: code, count: containerCount }])
    invalidateSolvedForContainer(`箱型已切换为 ${code}`)
  }, [containerCode, containerCount, invalidateSolvedForContainer])

  const handleToolbarContainerCountChange = useCallback((count: number) => {
    if (!Number.isFinite(count) || count < 1 || count === containerCount) return
    setContainerCount(count)
    setContainerLines([{ key: 'line-1', value: containerCode, count }])
    invalidateSolvedForContainer(`柜量已切换为 ${count} 柜`)
  }, [containerCode, containerCount, invalidateSolvedForContainer])

  const handleFullLoadLinesChange = useCallback((next: typeof containerLines) => {
    setContainerLines(next)
    const first = next[0]?.value ?? '40GP'
    const primary = first.startsWith('custom:')
      ? (containers.find((c) => c.code === first)?.code ?? '40GP')
      : first
    const totalCount = next.reduce((sum, l) => sum + (Number(l.count) || 1), 0)
    if (primary !== containerCode || totalCount !== containerCount) {
      setContainerCode(primary)
      setContainerCount(totalCount)
      invalidateSolvedForContainer(primary !== containerCode
        ? `箱型已切换为 ${primary}`
        : `柜量已切换为 ${totalCount} 柜`)
    }
  }, [containerCode, containerCount, containers, invalidateSolvedForContainer])

  const toolbarContainerOptions = useMemo(() => {
    const fromAuthority = containers
      .filter((c) => ['20GP', '40GP', '40HC'].includes(c.code))
      .map((c) => ({ value: c.code, label: `${c.code} · ${c.name || ''}`.trim() }))
    return fromAuthority.length
      ? fromAuthority
      : ['20GP', '40GP', '40HC'].map((code) => ({ value: code, label: code }))
  }, [containers])

  const toolbarRuleOptions = useMemo(() => {
    // 服务端可能同时存在同名「文件档案」与「数据库已启用档案」；
    // 数据库档案优先排在前面并标注来源，避免用户误选非启用规则。
    const named = ruleProfiles.filter((p) => p.profile_id !== 'generic')
    const dbFirst = [...named].sort((a, b) => {
      const ad = a.source?.startsWith('db:') ? 0 : 1
      const bd = b.source?.startsWith('db:') ? 0 : 1
      return ad - bd
    })
    const seen = new Map<string, number>()
    return [
      { value: 'generic', label: '通用规则' },
      ...dbFirst.map((p) => {
        const n = seen.get(p.name) ?? 0
        seen.set(p.name, n + 1)
        return {
          value: p.profile_id,
          label: n === 0
            ? p.name
            : `${p.name} · ${p.source?.startsWith('db:') ? '数据库档案' : '文件档案'}`,
        }
      }),
    ]
  }, [ruleProfiles])

  const handleRuleChange = useCallback((id: string) => {
    if (!id || id === ruleId) return
    setRuleId(id)
    const name = toolbarRuleOptions.find((o) => o.value === id)?.label ?? id
    invalidateSolvedForContainer(`规则已切换为 ${name}`)
  }, [ruleId, toolbarRuleOptions, invalidateSolvedForContainer])

  const handleImmersiveChange = (v: boolean) => {
    setImmersive(v)
    setLeftCollapsed(v)
    setRightCollapsed(v)
  }

  const handleAuthorityReport = useCallback((
    report: typeof fullLoadAuthority,
  ) => setFullLoadAuthority(report), [])
  const handleRegisterExportActions = useCallback((
    actions: typeof exportActions,
  ) => setExportActions(actions), [])
  const handleSolveStateChange = useCallback((v: boolean) => {
    setFullLoadSolving(v)
  }, [])

  const computedMetrics: V1AuthorityMetrics = (() => {
    const selectedRuleLabel = ruleId === 'generic' ? '通用规则'
      : (ruleProfiles.find((p) => p.profile_id === ruleId)?.name ?? ruleId)
    const ruleLabel = fullLoadAuthority?.ruleLabel ?? selectedRuleLabel
    if (calcMode === 'basic' || (!['pro', 'full'].includes(calcMode) && result)) {
      return buildBasicMetrics({
        result,
        contextLabel: `${containerCode} × ${containerCount}`,
        fileName, ruleLabel,
      })
    }
    if (fullLoadAuthority) {
      const payloadLimit = fullLoadAuthority.codes.reduce((sum, code) => {
        const spec = containers.find((c) => c.code === code) as
          (SimpleContainer & { max_payload_kg?: number }) | undefined
        return sum + Number(spec?.max_payload_kg ?? 0)
      }, 0)
      return buildFullLoadMetrics({
        result: fullLoadAuthority.result,
        planValidation: fullLoadAuthority.planRecord?.validation ?? null,
        payloadLimitKg: (fullLoadAuthority.result || fullLoadAuthority.planRecord?.validation)
          && payloadLimit > 0 ? payloadLimit : null,
        contextLabel: fullLoadAuthority.codes.join(' + ') || `${containerCode} × ${containerCount}`,
        fileName, ruleLabel,
      })
    }
    return {
      ...EMPTY_V1_METRICS,
      contextLabel: `${containerCode} × ${containerCount}`,
      fileName, ruleLabel,
    }
  })()

  // V4.1：右 Inspector 顶部注入「集装箱配置 / 求解参数 / 规则 / 质量关卡」摘要，
  // 真实状态来自当前页面状态，方便在唯一三维场景里直接核对上下文。
  const unifiedInspectorExtra = (
    <div className="p31-inspector-panel" data-testid="unified-inspector-params">
      <div className="p31-inspector-panel__head">
        <span className="p31-inspector-panel__title">方案上下文</span>
        <Tag bordered={false} color="blue" className="p31-inspector-panel__tag">{MODE_LABEL[calcMode]}</Tag>
      </div>
      <dl className="p31-kv">
        <div><dt>柜型</dt><dd className="ds-num">{containerCode} × {containerCount}</dd></div>
        <div><dt>求解档位</dt><dd>{solveMode === 'pro' ? '专业满载' : '基础装箱'}</dd></div>
        <div><dt>排列方式</dt><dd>{layoutMode}</dd></div>
        <div><dt>规则</dt><dd>{fullLoadAuthority?.ruleLabel ?? (ruleId === 'generic' ? '通用规则' : (ruleProfiles.find((p) => p.profile_id === ruleId)?.name ?? ruleId))}</dd></div>
        <div className="is-wide"><dt>箱单</dt><dd title={fileName || '未上传'}>{fileName || '未上传'}</dd></div>
      </dl>
      <div className="p31-inspector-actions">
        <Button size="small" data-testid="unified-open-inspection" onClick={() => setInspectionOpen(true)}>
          质量关卡 / Validator
        </Button>
        <Button size="small" data-testid="unified-open-issues" onClick={() => setIssuesOpen(true)}>
          未装明细
        </Button>
        <Button size="small" data-testid="unified-open-rules" onClick={() => onNavigate?.('customer-rules')}>
          规则中心
        </Button>
        <Button size="small" data-testid="unified-open-hybrid" onClick={() => onNavigate?.('hybrid-lab')}>
          Hybrid 求解实验
        </Button>
      </div>
      <p className="p31-inspector-note">
        只读汇总；修改柜型 / 柜量 / 规则请在顶部「装箱配置」切换后重新求解。三维区只编辑交互草稿，提交由服务端 preview / Validator / confirm 裁决。
      </p>
    </div>
  )

  const renderWithSharedLab = (children: ReactNode, rail: ReactNode = null) => {
    const sceneOpen = Boolean(sharedLabOpen && sharedContext && sharedSessionWrap)
    const sharedDiff = calcMode === 'manual' && sharedPlan && sharedContext && sharedSessionWrap
      ? sharedFormalDiff(sharedPlan, sharedContext.slot, sharedSessionWrap.session)
      : null
    const formalBlocked = sharedContext?.sourceMode !== 'M'
      ? '当前不是人工方案（M 模式）'
      : (sharedDiff?.blockedReason ?? null)
    const canFormal = Boolean(sharedContext && sharedContext.sourceMode === 'M' && sharedDiff
      && sharedDiff.count > 0 && !formalBlocked)
    const formalBar = sceneOpen ? (
      <div className="p31-formalbar" data-testid="shared-formal-bar"
        data-dirty-count={sharedDiff?.count ?? 0} data-busy={formalBusy ?? 'idle'}
        data-available={sharedContext?.sourceMode === 'M' ? '1' : '0'}>
        <span className="p31-formalbar__badge">正式方案提交</span>
        <span className="p31-formalbar__state" data-testid="shared-formal-state">
          {sharedContext?.sourceMode !== 'M'
            ? `当前为 ${sharedContext?.sourceMode ?? '只读'} 只读上下文：切到人工调整后才能提交`
            : formalBlocked
              ? formalBlocked
              : sharedDiff && sharedDiff.count > 0
                ? `共享草稿有 ${sharedDiff.count} 项改动待提交（新增 ${sharedDiff.adds.length} · 移动 ${sharedDiff.moves.length} · 移出 ${sharedDiff.removals.length}）`
                : '共享草稿与正式方案一致'}
        </span>
        <Space size={6} wrap>
          <Button size="small" data-testid="shared-preview-formal" disabled={!canFormal || formalBusy !== null}
            loading={formalBusy === 'preview'} onClick={() => { void submitSharedDraft('preview') }}>
            预览校验（只读）
          </Button>
          <Button size="small" type="primary" data-testid="shared-submit-formal" disabled={!canFormal || formalBusy !== null}
            loading={formalBusy === 'commit'} onClick={() => { void submitSharedDraft('commit') }}>
            提交到正式方案
          </Button>
          <Button size="small" data-testid="shared-refresh-formal" disabled={formalBusy !== null || !sharedContext}
            onClick={() => {
              if (!sharedContext) return
              void (async () => {
                try {
                  const fresh = await fetchV351Plan(sharedContext.planId)
                  setSharedPlan(fresh)
                  setSharedContext((prev) => prev ? {
                    ...prev, planId: fresh.id, planHash: fresh.plan_hash,
                    planRevision: fresh.revision ?? prev.planRevision,
                  } : prev)
                  setFormalNotice({ kind: 'info', text: `已刷新正式方案 v${fresh.revision}（状态 ${fresh.state}）` })
                } catch (e) {
                  setFormalNotice({ kind: 'error', text: `刷新方案失败：${describeApiError(e)}` })
                }
              })()
            }}>
            刷新方案
          </Button>
        </Space>
        {formalNotice && (
          <div className={`p31-formalbar__notice is-${formalNotice.kind}`} data-testid="shared-formal-notice"
            data-kind={formalNotice.kind} role="status">{formalNotice.text}</div>
        )}
      </div>
    ) : null
    // M 模式无场景时：人工方案创建 / 状态 / 提交面板占据中央区域（不再藏在默认隐藏的诊断页里）。
    const manualStage = calcMode === 'manual' && !sceneOpen ? (
      <div className="p31-manual-stage" data-testid="manual-stage-panel">
        <ManualLoadingPanel
          containers={containers}
          packages={(parsed?.packages ?? []) as unknown as Record<string, unknown>[]}
          parseSessionId={parsed?.parse_session_id ?? null}
          fileName={fileName}
          detectedCompany={detectedCompany}
          defaultContainerCode={containerCode}
          refreshSignal={manualRefresh}
          onDirtyChange={(dirty) => {
            setManualDirty(dirty || Boolean(sharedSessionWrap?.session.history.length))
          }}
          onOpenSharedLab={(plan, slot) => openSharedAdjustment(plan, slot, 'M')}
          onRegisterSharedRebuild={registerSharedRebuild}
        />
      </div>
    ) : undefined
    const unifiedProps = {
      headless: true,
      open: sharedLabOpen,
      context: sharedContext,
      sessionWrap: sharedSessionWrap,
      manipMode: sharedManipMode,
      selectedId: sharedSelectedId,
      active: sharedLabActive,
      draftVersion: sharedSessionWrap ? draftVersionOf(sharedSessionWrap.session) : 0,
      cargoStale,
      rebuildBlockedReason: cargoStale
        ? '货物清单已变更：当前共享草稿锚定的是旧货物，不能重建/提交为当前箱单的正式方案。请重新求解或重新人工落位。'
        : null,
      onSessionChange: (session: LabSession) => {
        setSharedSessionWrap((prev) => prev ? { ...prev, session } : null)
        const activeKey = sharedContextKeyRef.current ?? sharedContext?.key
        setSessionStore((prev) => prev.map((item) => (
          item.key === activeKey ? { ...item, session } : item)))
        if (sharedContext?.sourceMode === 'M') setManualDirty(session.history.length > 0)
      },
      onManipModeChange: setSharedManipMode,
      onSelectedIdChange: setSharedSelectedId,
      onActiveChange: setSharedLabActive,
      onClose: () => {
        setSharedLabOpen(false)
        setSharedManipMode(null)
        setSharedLabActive(false)
      },
      rebuilding: false,
      onRebuildFromCurrent: sharedRebuild ? () => sharedRebuild() : undefined,
      containerOptions: sharedContainerOptions,
      onSwitchContainer: switchSharedContainer,
      cargoDock: rail ?? cargoRail,
      inspectorExtra: unifiedInspectorExtra,
      emptyStageContent: manualStage,
      modeLabel: MODE_LABEL[calcMode],
      emptyTitle: calcMode === 'manual'
        ? '从空柜创建人工方案后，将在此进入唯一三维场景'
        : '尚无已锚定的三维方案',
      emptyHint: calcMode === 'manual'
        ? '在下方「空柜人工装载」区域创建空柜方案后，三维场景会自动加载；之后可在左侧待装货物池抓取、拖拽、旋转、暂存与重力落位，并经服务端 Validator 复核。'
        : '在左侧上传箱单并点击顶部「运行求解」；求解结果锚定为方案后会自动载入这里。也可用顶部「人工调整」接管已有方案或从空柜开始。',
    }

    // V5.6.1：统一可配置 Dockview 工作台；Diagnostics 收纳模式明细，中央 3D 保持最大面积。
    return (
      <ConfigurableWorkbench
        metrics={computedMetrics}
        notices={notices}
        modeLabel={MODE_LABEL[calcMode]}
        solveMode={solveMode}
        onSolveModeChange={handleSolveModeChange}
        containerCode={containerCode}
        containerOptions={toolbarContainerOptions}
        onContainerCodeChange={handleToolbarContainerChange}
        containerCount={containerCount}
        onContainerCountChange={handleToolbarContainerCountChange}
        ruleId={ruleId}
        ruleOptions={toolbarRuleOptions}
        onRuleChange={handleRuleChange}
        onRunSolve={handleRunSolve}
        revealModeToken={revealModeToken}
        solveDisabledReason={solveMode === 'basic' ? basicRunDisabledReason
          : (packages.length === 0 ? '请先上传 Excel 箱单或手动添加货物' : '')}
        solving={solving || fullLoadSolving}
        onTakeoverPlan={handleTakeoverPlan}
        onStartEmpty={handleStartEmpty}
        takeoverDisabledReason={(!autoPlanRef && !result && !sharedContext && packages.length === 0)
          ? '请先上传箱单或手动添加货物，再进入人工调整' : ''}
        emptyDisabledReason=""
        emptyStageContent={manualStage}
        formalBar={formalBar}
        manualActive={calcMode === 'manual'}
        onExitManual={handleExitManual}
        onOpenReport={() => setExportCenterOpen(true)}
        onOpenInspection={() => setInspectionOpen(true)}
        onOpenIssues={() => setIssuesOpen(true)}
        reportModal={reportModal}
        inspectionDrawer={inspectionDrawer}
        issuesDrawer={issuesDrawer}
        onOpenLibrary={() => requestModeChange('library')}
        onNavigate={onNavigate}
        unplacedRows={unplacedRows}
        parseAlerts={parseAlerts}
        runRecord={result?.run_record}
        authorityVal={authorityVal as Record<string, unknown> | null}
        modeContent={children}
        userIdentity={loadSession()?.username || 'anonymous'}
        unifiedProps={unifiedProps as never}
        renderEngine={() => (
          <div className="wb3-unified-page" data-testid="unified-workbench-page">
            <UnifiedWorkbench {...unifiedProps} />
          </div>
        )}
      />
    )
  }

  const onAutoPlanChange = useCallback((plan: V351PlanRecord | null, slot: number) => {
    setAutoPlanRef((prev) => {
      if (!plan) return null
      if (prev?.plan.id === plan.id && prev.slot === slot) return prev
      return { plan, slot }
    })
    if (!plan) return
    const key = `${plan.id}:${slot}`
    if (sharedContext?.key === key) return
    // V4.1：正式 Solver 产生的方案自动载入唯一三维场景（只读上下文 -> 可交互草稿层）。
    openSharedAdjustment(plan, slot, calcMode === 'pro' ? 'B+' : 'B')
  }, [calcMode, sharedContext, openSharedAdjustment])

  const registerSharedRebuild = useCallback((handler: (() => Promise<void>) | null) => {
    setSharedRebuild(() => handler)
  }, [])

  const commitModeChange = useCallback((next: typeof calcMode) => {
    if (next === 'manual' && calcMode !== 'manual') {
      const from = calcMode === 'pro' ? 'B+' : calcMode === 'full' ? 'B' : 'A'
      // 接管的是完整摆放状态（箱号 + 坐标 + 旋转 + 草稿历史），不是只有货物清单。
      if (autoPlanRef) openSharedAdjustment(autoPlanRef.plan, autoPlanRef.slot, 'M')
      else if (sharedContext) {
        setSharedContext((prev) => prev ? { ...prev, sourceMode: 'M' } : prev)
      }
      setTakeoverNote(`已从 ${from} 模式接管当前箱单与完整摆放草稿（${fileName || '未命名箱单'}，${packages.length} 件）。自动求解坐标不会未经确认覆盖人工布局。`)
    } else {
      setTakeoverNote(null)
      if (sharedContext) {
        const code = next === 'pro' ? 'B+' : next === 'full' ? 'B' : next === 'basic' ? 'A' : null
        if (code) setSharedContext((prev) => prev ? { ...prev, sourceMode: code } : prev)
      }
    }
    setCalcMode(next)
  }, [calcMode, fileName, packages.length, autoPlanRef, sharedContext, openSharedAdjustment])

  const requestModeChange = useCallback((next: typeof calcMode) => {
    const proceed = () => {
      if (needsModeSwitchConfirmation(
        calcMode === 'library' ? 'basic' : calcMode,
        next === 'library' ? 'basic' : next,
        manualDirty,
      )) {
        Modal.confirm({
          title: '有未提交的人工布局',
          content: 'M 模式的本地草稿还没有确认提交。切换模式会丢弃这些草稿；服务端正式方案不受影响。是否继续？',
          okText: '保存草稿后离开',
          cancelText: '留在 M 模式',
          onOk: () => { setManualDirty(false); commitModeChange(next) },
        })
        return
      }
      commitModeChange(next)
    }
    if (sharedLabActive) {
      Modal.confirm({
        title: '三维操作仍在进行',
        content: '当前有拖拽、Gizmo 调整或重力沉降未完成。继续切换会安全取消这次操作；已提交的草稿会保留。',
        okText: '取消操作并切换',
        cancelText: '留在当前模式',
        onOk: () => {
          setSharedLabActive(false)
          setSharedLabOpen(false)
          proceed()
        },
      })
      return
    }
    proceed()
  }, [calcMode, manualDirty, commitModeChange, sharedLabActive])

  // UI V1：错误与接管提示（不新增业务状态）
  const notices = (
    <>
      <div style={{ marginBottom: 8 }}>
        <MotionStatusPill
          state={solving || fullLoadSolving ? 'solving' : error ? 'error' : (result || fullLoadAuthority) ? 'success' : 'idle'}
          label={solving || fullLoadSolving ? '求解运行中…' : error ? '求解异常' : (result || fullLoadAuthority) ? '求解完成 · 待 Validator 复核' : '求解待命'}
          testId="sp-solve-motion"
        />
      </div>
      {takeoverNote && (
        <Alert
          type="info" showIcon closable onClose={() => setTakeoverNote(null)}
          message="已接管到人工调整 · 已有方案路径"
          description={takeoverNote}
        />
      )}
      {containerNotice && (
        <Alert type="warning" showIcon closable onClose={() => setContainerNotice(null)}
          message="箱型已变更" description={containerNotice} data-testid="v561-container-stale-notice" />
      )}
      {error && <Alert type="error" showIcon closable onClose={() => setError(null)} message={error} />}
    </>
  )

  const proDeliveryEligible = fullLoadAuthority?.planRecord?.validation?.delivery_eligible
    ?? fullLoadAuthority?.result?.delivery_eligible ?? false
  const proConfirmed = fullLoadAuthority?.planRecord?.state === 'CONFIRMED_PLAN'

  // UI V1：报告与交付 Modal —— 客户交付导出与内部诊断导出严格分离，互不连坐。
  const reportModal = (
    <Modal open={exportCenterOpen} onCancel={() => setExportCenterOpen(false)}
      footer={null} title="报告与交付" width={520} data-testid="export-center-modal">
      <Paragraph type="secondary" style={{ fontSize: 12 }}>
        客户交付与内部排查分列。内部诊断导出不受 <code>delivery_eligible=false</code> 阻断，但不得作为出运依据。
      </Paragraph>
      <div className="sp-export-group" data-testid="ui1-export-client">
        <Text strong>客户交付导出</Text>
        <Paragraph type="secondary" style={{ fontSize: 11, margin: '4px 0 6px' }}>
          仅当交付资格成立且满足既有确认链时可导出，不改变任何真实交付判定。
        </Paragraph>
        <Button size="small" data-testid="export-center-client-report"
          icon={<FilePdfOutlined />}
          disabled={!proConfirmed || !proDeliveryEligible || !exportActions.clientReport}
          onClick={() => exportActions.clientReport?.()}>
          导出 PDF 工程报告 · 客户展示版
        </Button>
      </div>
      <Divider style={{ margin: '12px 0' }} />
      <div className="sp-export-group" data-testid="ui1-export-internal">
        <Text strong>内部诊断导出（不可交付时仍可用）</Text>
        <Paragraph type="secondary" style={{ fontSize: 11, margin: '4px 0 6px' }}>
          仅供内部排查与复核，<strong>不可作为客户出运文件</strong>；既有确认链门槛原样保留。
        </Paragraph>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Button size="small" data-testid="export-center-internal-report"
            icon={<FilePdfOutlined />}
            disabled={!proConfirmed || !exportActions.internalReport}
            onClick={() => exportActions.internalReport?.()}>
            导出 PDF 工程报告 · 内部工程版
          </Button>
          <Button size="small" loading={exporting} onClick={() => { void exportResult() }}>
            导出 Excel 箱单
          </Button>
          <Button size="small" loading={exportingPdf} onClick={() => { void exportPdf() }}>
            导出 PDF 报告
          </Button>
          <Button size="small" disabled={!exportActions.guide} onClick={() => exportActions.guide?.()}>
            导出装柜指导
          </Button>
          <Button size="small" disabled={!exportActions.fullLoadPdf} onClick={() => exportActions.fullLoadPdf?.()}>
            导出满载寻优 PDF 报告
          </Button>
          <Button size="small" data-testid="export-center-workstation-pdf"
            icon={<FilePdfOutlined />} loading={exportingWorkstationPdf}
            disabled={!workstationPlanId}
            onClick={() => { void exportWorkstationPdf() }}>
            智能装箱方案 PDF（单柜 / 多柜自动适配）
          </Button>
        </div>
        <Paragraph type="secondary" style={{ fontSize: 11, margin: '8px 0 0' }}>
          装柜指导、逐件坐标、多方案比较与 Shadow 候选的原有入口均保留在下方数据区，未删除。
        </Paragraph>
      </div>
    </Modal>
  )

  // UI V1：方案检查 / 问题详情抽屉（只展示权威字段与原始机器码，不生成新判定）
  const authorityVal = fullLoadAuthority?.planRecord?.validation ?? null
  const unplacedRows = (result?.unplaced ?? []).map((u) => ({
    key: `${u.package_id}-${u.reason}`,
    cargo_id: u.package_id,
    code: String((u as { reason_category?: string }).reason_category ?? u.reason ?? 'UNIDENTIFIED'),
    reason: u.message ?? u.reason ?? '',
    category_label: (u as { reason_category_label?: string }).reason_category_label,
    suggestion: (u as { suggestion?: string }).suggestion,
  }))
  const inspectionDrawer = (
    <Space direction="vertical" size={10} style={{ width: '100%' }}>
      <Descriptions column={1} size="small" bordered>
        <Descriptions.Item label="交付资格">
          {metrics.deliveryEligible === null ? '—（未判定）'
            : metrics.deliveryEligible ? '可交付' : '不可交付'}
        </Descriptions.Item>
        <Descriptions.Item label="Validator 状态">
          {metrics.validatorStatus ?? '未执行'}
        </Descriptions.Item>
        <Descriptions.Item label="硬规则违规码">
          {((authorityVal?.hard_error_codes as string[] | undefined) ?? []).join('、') || '—'}
        </Descriptions.Item>
        <Descriptions.Item label="客户规则违规码">
          {((authorityVal?.customer_error_codes as string[] | undefined) ?? []).join('、') || '—'}
        </Descriptions.Item>
        <Descriptions.Item label="证据码">
          {((authorityVal?.evidence_codes as string[] | undefined) ?? []).join('、') || '—'}
        </Descriptions.Item>
        <Descriptions.Item label="地坪诊断">
          {metrics.floorSaturationBasis ?? metrics.floorDiagnosisMessage ?? '无权威饱和诊断'}
        </Descriptions.Item>
      </Descriptions>
      <Paragraph type="secondary" style={{ fontSize: 11, margin: 0 }}>
        逐件坐标、俯视图、多方案比较、Shadow 候选、两版 V351 工程报告与装柜指导按钮均保留在主屏下方数据区，不随抽屉卸载。
      </Paragraph>
    </Space>
  )
  const issuesDrawer = (
    <Table size="small" rowKey="key" dataSource={unplacedRows} pagination={{ pageSize: 10 }}
      columns={[
        { title: '货物', dataIndex: 'cargo_id', width: 110 },
        { title: 'A–I 分类 / 机器码', dataIndex: 'code', width: 180 },
        { title: '原始原因', dataIndex: 'reason' },
      ]} />
  )

  // 首页主操作的禁用原因：按钮旁直接显示 + Tooltip，避免"按钮灰了却不知道下一步做什么"。
  const basicRunDisabledReason = packages.length === 0
    ? '请先上传 Excel 箱单，或在「手动添加货物」中录入至少一件货物'
    : parseBlocked
      ? '箱单存在阻断性问题，需先修正并重新上传'
      : pendingReview.length > 0
        ? `请先确认 ${pendingReview.length} 项需复核告警`
        : ''
  const basicLabDisabledReason = !result
    ? '请先运行自动装箱，生成可查看的落位方案'
    : !parsed?.parse_session_id
      ? '当前箱单缺少锚定解析会话，无法进入三维工作区'
      : ''

  // V3.5.1 专业满载寻优：与基础装箱状态隔离，共用上传入口、求解接口、3D 组件与 Validator。
  if (calcMode === 'pro' && V351_PRO_ENABLED) {
    return renderWithSharedLab((
      <FullLoadPanel
        professional
        uiV1
        solveTrigger={solveTrigger}
        lines={containerLines}
        onLinesChange={handleFullLoadLinesChange}
        profileId={ruleId}
        onProfileIdChange={setRuleId}
        invalidateToken={containerInvalidateToken}
        onSolveStateChange={handleSolveStateChange}
        onAuthorityReport={handleAuthorityReport}
        onRegisterExportActions={handleRegisterExportActions}
        packages={(parsed?.packages ?? []) as unknown as Record<string, unknown>[]}
        containers={containers}
        detectedCompany={detectedCompany}
        rows={[]}
        fileName={fileName}
        parseSessionId={parsed?.parse_session_id ?? null}
        qualityGate={parsed?.quality_gate ?? null}
        onPlanChange={onAutoPlanChange}
        onOpenSharedAdjustment={(plan, slot) => openSharedAdjustment(plan, slot, 'B+')}
      />
    ), cargoRail)
  }

  // V3.7 人工自主装柜：从空柜起步，不经过求解器；共用上传入口与 3D 组件。
  if (calcMode === 'manual') {
    // P3.1：人工方案面板直接呈现在中央区域（见 renderWithSharedLab 的 emptyStageContent），
    // 诊断面板不再重复挂载第二份，避免重复 testid 与状态分叉。
    return renderWithSharedLab(
      <div className="p31-diag-hint" data-testid="manual-diagnostics-hint">
        人工方案创建、确认与提交面板已在中央工作区提供；服务端复验结论显示在该面板与顶部「正式方案提交」条。
      </div>,
      cargoRail,
    )
  }

  // P1 货物类型库：独立的类型/模板管理视图，不触碰装箱求解状态。
  if (calcMode === 'library') {
    return renderWithSharedLab(<CargoLibraryPanel />, cargoRail)
  }

  // V2.1 满载寻优独立模式：不复用基础装箱的状态与导出流程，但共用上传入口。
  if (calcMode === 'full') {
    return renderWithSharedLab((
      <FullLoadPanel
        uiV1
        solveTrigger={solveTrigger}
        lines={containerLines}
        onLinesChange={handleFullLoadLinesChange}
        profileId={ruleId}
        onProfileIdChange={setRuleId}
        invalidateToken={containerInvalidateToken}
        onSolveStateChange={handleSolveStateChange}
        onAuthorityReport={handleAuthorityReport}
        onRegisterExportActions={handleRegisterExportActions}
        packages={(parsed?.packages ?? []) as unknown as Record<string, unknown>[]}
        containers={containers}
        detectedCompany={detectedCompany}
        rows={[]}
        fileName={fileName}
        parseSessionId={parsed?.parse_session_id ?? null}
        qualityGate={parsed?.quality_gate ?? null}
        onPlanChange={onAutoPlanChange}
        onOpenSharedAdjustment={(plan, slot) => openSharedAdjustment(plan, slot, 'B')}
      />
    ), cargoRail)
  }

  return renderWithSharedLab((
    <div className="wb3-main__frame">
      <div
        className="wb3-splitter wb3-splitter--right"
        data-testid="wb3-splitter-right"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整属性栏宽度"
        title="拖拽调整属性栏宽度，双击复位"
        onPointerDown={(e) => startRailResize(e, 'right')}
        onDoubleClick={(e) => resetRail(e, 'right')}
      />
      <div className="wb3-main__inspector">
      {/* UI V3.2 P0-01：A 模式同样提供唯一上下文 Inspector 插槽（只读查看，
          Portal 进来的对象信息卡在 A 模式只用于查看，不产生编辑入口）。 */}
      <div id="wb3-object-slot" data-testid="inspector-object-slot" />
      <Card size="small" className="section-gap sp-config-card">
        <div className="sp-config-grid">
          <section className="sp-config-panel">
            <div className="sp-config-panel__title">装箱环境</div>
            <Row gutter={[16, 10]} align="middle">
              <Col xs={24} sm={14}>
                <div><Text type="secondary" style={{ fontSize: 12 }}>柜型</Text></div>
                <div data-testid="container-code-select">
                  <Select
                    style={{ width: '100%' }}
                    value={containerCode}
                    onChange={setContainerCode}
                    options={containers.map((item) => ({
                      value: item.code,
                      // 估算口径的柜子必须自己说出来：20GP/40GP/40HC 是业务确认过的，
                      // 40HQ/45HQ/OT/RF/FR 还只是行业常见值。两者长得一样，用户就会
                      // 拿未核实的尺寸当承诺。
                      label: item.provenance === 'default_estimate'
                        ? `${item.code} · ${item.name} · 未核实尺寸`
                        : `${item.code} · ${item.name}`,
                    }))}
                    placeholder="选择柜型"
                    // 清单为空时不能只是"点开没东西"：Select 会照样把默认值 40GP
                    // 显示成一个已经选好的柜型，看上去像"系统只支持 40GP"。真正
                    // 原因是柜型接口没回来（公网严格模式下 token 失效、或网络失败）。
                    disabled={!containers.length}
                    notFoundContent={containers.length ? undefined : '柜型清单未加载'}
                  />
                </div>
                {/* 尺寸只显示服务端返回值，页面不复述任何数字。 */}
                {containers.length === 0 ? (
                  <div data-testid="container-spec-hint"
                    style={{ fontSize: 11, color: '#cf1322', lineHeight: 1.5 }}>
                    柜型清单未加载（接口无数据），请刷新重试
                  </div>
                ) : (() => {
                  const c = containers.find((x) => x.code === containerCode)
                  if (!c) return null
                  return (
                    <div data-testid="container-spec-hint" style={{ fontSize: 11, color: '#64748b', lineHeight: 1.5 }}>
                      <div>内 {c.internal_length_mm}×{c.internal_width_mm}×{c.internal_height_mm} mm</div>
                      <div>门 {c.door_width_mm}×{c.door_height_mm} mm</div>
                    </div>
                  )
                })()}
              </Col>
              <Col xs={24} sm={10}>
                <div><Text type="secondary" style={{ fontSize: 12 }}>柜量</Text></div>
                <Select
                  style={{ width: '100%' }}
                  value={containerCount}
                  onChange={(value) => setContainerCount(Number(value) || 1)}
                  options={CONTAINER_COUNT_OPTIONS}
                />
              </Col>
            </Row>
          </section>
          <section className="sp-config-panel">
            <div className="sp-config-panel__title">装箱偏好</div>
            <div><Text type="secondary" style={{ fontSize: 12 }}>排列方式</Text></div>
            <Segmented
              size="small"
              block
              value={layoutMode}
              onChange={(value) => setLayoutMode(value as SimpleLayoutMode)}
              options={[
                { label: '成垛叠放', value: 'stack' },
                { label: '平铺排列', value: 'flat' },
                { label: '分层满铺', value: 'layer' },
                { label: '共同承压', value: 'shared' },
              ]}
            />
            <div style={{ marginTop: 6 }}>
              <Switch
                size="small"
                checked={layoutMode === 'layer' || (allowStacking && layoutMode === 'stack')}
                disabled={layoutMode !== 'stack'}
                onChange={setAllowStacking}
              />
              <Text type="secondary" style={{ fontSize: 11, marginLeft: 6 }}>
                {layoutHint[layoutMode]}
              </Text>
            </div>
          </section>
        </div>
        <div className="sp-primary-bar">
          <div className="sp-primary-bar__lead">
            <Text type="secondary" style={{ fontSize: 12 }}>
              {basicRunDisabledReason || `已读取 ${packages.length} 件 · 请在顶部「运行求解」执行基础装箱`}
            </Text>
          </div>
          <Space wrap className="sp-primary-bar__actions">
            <Button
              icon={<DownloadOutlined />}
              loading={exporting}
              disabled={!result}
              onClick={() => { void exportResult() }}
            >
              导出 Excel
            </Button>
            <Button
              icon={<FilePdfOutlined />}
              loading={exportingPdf}
              disabled={!result}
              onClick={() => { void exportPdf() }}
            >
              导出 PDF
            </Button>
          </Space>
        </div>

        {parseAlerts.length > 0 && (
          <Alert
            style={{ marginTop: 12 }}
            type={parseBlocked ? 'error' : (pendingReview.length > 0 ? 'warning' : 'info')}
            showIcon
            message={`箱单检查结果：${parseAlerts.length} 项${parseBlocked ? '（存在阻断项，不能求解）' : ''}`}
            description={
              <Space direction="vertical" size={4} style={{ width: '100%' }}>
                {parseAlerts.map((a) => (
                  <div key={a.key} style={{ fontSize: 12 }}>
                    <Tag color={a.severity === 'BLOCKING' ? 'red'
                      : a.severity === 'NEEDS_REVIEW' ? 'orange'
                      : a.severity === 'WARNING' ? 'gold' : 'blue'}>{a.severity}</Tag>
                    <Text code>{a.code}</Text>
                    {a.packageId && <Text type="secondary"> · {a.packageId}</Text>}
                    <div style={{ marginTop: 2 }}>{a.message}</div>
                  </div>
                ))}
                {pendingReview.length > 0 && (
                  <Button
                    size="small"
                    type="primary"
                    onClick={() => setAcknowledgedAlerts((prev) => {
                      const next = new Set(prev)
                      parseAlerts.filter((x) => x.severity === 'NEEDS_REVIEW')
                        .forEach((x) => next.add(x.key))
                      return next
                    })}
                  >
                    我已查看并确认以上 {pendingReview.length} 项告警
                  </Button>
                )}
                {!parseBlocked && pendingReview.length === 0
                  && acknowledgedAlerts.size > 0 && (
                  <Text type="secondary">告警已确认，可以求解。</Text>
                )}
              </Space>
            }
          />
        )}
        {parsed && parsed.summary.unknown_weight_packages > 0 && (
          <Alert
            style={{ marginTop: 8 }}
            type="warning"
            showIcon
            message={`${parsed.summary.unknown_weight_packages} 件货物没有可用重量`}
            description="这些货物可以试排，但不会参与配重与承压判断，系统不会用估算值替代；结果不会给出「已平衡」结论。"
          />
        )}
        {parsed && parsed.summary.unverified_weight_semantics_packages > 0 && (
          <Alert
            style={{ marginTop: 8 }}
            type="warning"
            showIcon
            message={`${parsed.summary.unverified_weight_semantics_packages} 件货物的重量口径不是已确认毛重`}
            description="例如只给出净重、或组毛重未按件拆分。这些货物按现有口径参与试排，载重与重心结论只能视为暂定。"
          />
        )}
        {(result?.layout_mode === 'flat' || result?.layout_mode === 'layer'
          || result?.layout_mode === 'shared') && result.floor_diagnosis && (
          <Alert
            style={{ marginTop: 12 }}
            type={(result.layout_mode === 'flat' && result.floor_diagnosis.floor_area_exceeded)
              ? 'warning' : 'info'}
            showIcon
            message={`${result.layout_mode === 'shared' ? '共同承压分层满铺'
              : result.layout_mode === 'layer' ? '分层满铺' : '平铺'}底面积诊断：`
              + `需 ${num(result.floor_diagnosis.required_floor_m2, 2)} 平方米，`
              + `可用 ${num(result.floor_diagnosis.available_floor_m2, 2)} 平方米`}
            description={result.floor_diagnosis.message}
          />
        )}
      </Card>
      </div>
      {/* 结果区：三视图 / 只读三维查看 / 统计明细。 */}
      <div className="wb3-main__stage">
      <Row gutter={16}>
        <Col xs={24} xl={7}>
          <Card
            size="small"
            title="货物清单"
            extra={<Text type="secondary" style={{ fontSize: 12 }}>{packages.length} 件</Text>}
          >
            {packages.length === 0
              ? <Empty description="上传箱单后显示" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              : (
                <Table
                  size="small"
                  rowKey="package_id"
                  columns={packageColumns}
                  dataSource={packages}
                  pagination={{ pageSize: 12, size: 'small', showSizeChanger: false }}
                  scroll={{ x: 620, y: 460 }}
                />
              )}
          </Card>
        </Col>

        <Col xs={24} xl={10}>
          <Card
            size="small"
            title="装箱方案三视图"
            extra={(
              <Space size={8}>
                {result && (result.summary.containers_used > 1) && (
                  <Select
                    size="small"
                    style={{ width: 110 }}
                    value={viewContainer}
                    onChange={(value) => { void changeViewContainer(Number(value)) }}
                    options={result.containers.map((item) => ({
                      value: item.index,
                      label: `第 ${item.index + 1} 柜`,
                    }))}
                  />
                )}
                <Segmented
                  size="small"
                  value={view}
                  onChange={(value) => setView(String(value))}
                  options={VIEW_OPTIONS}
                />
              </Space>
            )}
          >
            {!result && (
              <Empty
                description={solving ? '正在计算装载位置…' : '点击「自动装箱」后显示三视图'}
                image={Empty.PRESENTED_IMAGE_SIMPLE}
              />
            )}
            {result && !viewSvg && (
              <Empty description="没有可绘制的位置数据" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            )}
            {result && viewSvg && (
              <div
                style={{ overflow: 'auto', background: '#fff', border: '1px solid #eef2f7', borderRadius: 8 }}
                dangerouslySetInnerHTML={{ __html: viewSvg }}
              />
            )}
            {result && (
              <Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 8 }}>
                图示为试排草稿；箱头在左、箱门在右，坐标为 mm，重心标记为估算值。
              </Text>
            )}
          </Card>

          {result && (
            <Card
              size="small"
              title="三维交互入口"
              extra={<Tag color="blue">唯一场景 · 上方</Tag>}
              style={{ marginTop: 12 }}
            >
              <Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>
                页面只保留上方一个正式三维场景（统一三维工作台）。求解完成后会自动锚定到该场景；
                若需重新载入当前结果，可点击右侧按钮，不会改写原始求解结果。
              </Text>
              <Button
                size="small" type="primary"
                data-testid="basic-open-unified-workbench"
                loading={solving}
                onClick={() => { void openBasicAdjustment(result) }}>
                将本次求解结果载入统一三维工作台
              </Button>
            </Card>
          )}

          {result && (
            <Card
              size="small"
              title={`逐件位置清单（${result.placements.length} 件）`}
              style={{ marginTop: 12 }}
            >
              <Table
                size="small"
                rowKey={(row) => `${row.container_index}-${row.cargo_id}`}
                dataSource={result.placements}
                pagination={{ pageSize: 8, size: 'small', showSizeChanger: false }}
                columns={[
                  {
                    title: '柜', width: 40, align: 'center',
                    render: (_, row) => row.container_index + 1,
                  },
                  { title: '垛号', dataIndex: 'stack_id', width: 62 },
                  { title: '层', dataIndex: 'tier', width: 40, align: 'center' },
                  { title: '货物编号', dataIndex: 'cargo_id', width: 96 },
                  {
                    title: 'X / Y / Z (mm)', width: 150, align: 'right',
                    render: (_, row) => `${num(row.x)} / ${num(row.y)} / ${num(row.z)}`,
                  },
                  {
                    title: '旋转', dataIndex: 'rotated', width: 50, align: 'center',
                    render: (value: boolean) => (value ? '是' : '否'),
                  },
                  {
                    title: '承托件', width: 96,
                    render: (_, row) => row.support_below.join('、') || '柜底',
                  },
                ]}
              />
            </Card>
          )}

          {result && (
            <Card
              size="small"
              title={`一件承托多件关系（${multiStacks.length} 个多件垛）`}
              style={{ marginTop: 12 }}
            >
              {multiStacks.length === 0
                ? <Empty description="本次没有叠放组合" image={Empty.PRESENTED_IMAGE_SIMPLE} />
                : (
                  <Table
                    size="small"
                    rowKey="stack_id"
                    columns={stackColumns}
                    dataSource={multiStacks}
                    pagination={{ pageSize: 6, size: 'small', showSizeChanger: false }}
                  />
                )}
            </Card>
          )}
        </Col>

        <Col xs={24} xl={7}>
          <Card size="small" title="装载统计">
            {!result
              ? <Empty description="尚无计算结果" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              : (
                <>
                  <Space wrap size={4} style={{ marginBottom: 10 }}>
                    <Tag color={STATUS_COLOUR[result.status.primary] || 'default'}>
                      {STATUS_LABEL[result.status.primary] || result.status.primary}
                    </Tag>
                    <Tag color={STATUS_COLOUR[result.status.fill] || 'default'}>
                      {STATUS_LABEL[result.status.fill] || result.status.fill}
                    </Tag>
                    <Tag color={STATUS_COLOUR[result.status.balance] || 'default'}>
                      {STATUS_LABEL[result.status.balance] || result.status.balance}
                    </Tag>
                    <Tag color={STATUS_COLOUR[result.status.stacking_weight] || 'default'}>
                      {STATUS_LABEL[result.status.stacking_weight] || result.status.stacking_weight}
                    </Tag>
                  </Space>

                  <Descriptions column={1} size="small" bordered labelStyle={{ width: 104 }}>
                    <Descriptions.Item label="件数">
                      {result.summary.total_packages} / {result.summary.placed_packages} / {result.summary.unplaced_packages}
                    </Descriptions.Item>
                    <Descriptions.Item label="装入率">
                      {pct(result.summary.package_fill_rate)}
                    </Descriptions.Item>
                    <Descriptions.Item label="重量 kg">
                      {num(result.summary.total_weight_kg, 1)} / {num(result.summary.placed_weight_kg, 1)} kg
                    </Descriptions.Item>
                    <Descriptions.Item label="体积率">{pct(result.summary.volume_utilization)}</Descriptions.Item>
                    <Descriptions.Item label="底板率">{pct(result.summary.floor_utilization)}</Descriptions.Item>
                    <Descriptions.Item label="垛位">
                      {result.summary.stack_count} 个（多件垛 {result.summary.multi_package_stack_count}）
                    </Descriptions.Item>
                    <Descriptions.Item label="最大层数">{result.summary.max_layer_count}</Descriptions.Item>
                    <Descriptions.Item label="柜量">
                      用 {result.summary.containers_used} / 申请 {result.summary.containers_requested}
                    </Descriptions.Item>
                    <Descriptions.Item label="承压证据">
                      {result.status.flags.TOP_LOAD_UNVERIFIED
                        ? <Tag color="gold">箱单未声明允许顶载 · 承压未知</Tag>
                        : <Text style={{ fontSize: 12 }}>箱单已声明允许顶载</Text>}
                    </Descriptions.Item>
                    <Descriptions.Item label="几何校验">
                      {result.verification.geometry_violations.length === 0
                        ? <Tag color="green">独立复算通过</Tag>
                        : <Tag color="red">{result.verification.geometry_violations.length} 项违规</Tag>}
                    </Descriptions.Item>
                  </Descriptions>

                  {result.containers.map((item) => (
                    <div key={item.index} style={{ marginTop: 10 }}>
                      <Text strong style={{ fontSize: 12 }}>
                        第 {item.index + 1} 柜 · {num(item.mass_kg, 1)} kg · 体积 {pct(item.volume_utilization)}
                      </Text>
                      <Descriptions column={1} size="small" bordered labelStyle={{ width: 104 }} style={{ marginTop: 4 }}>
                        <Descriptions.Item label="重心 x">
                          {num(item.balance.cg_x_mm, 1)} mm（偏移 {num(item.balance.offset_x_from_mid_mm, 1)} mm）
                        </Descriptions.Item>
                        <Descriptions.Item label="重心 y">
                          {num(item.balance.cg_y_mm, 1)} mm（偏移 {num(item.balance.offset_y_from_centre_mm, 1)} mm）
                        </Descriptions.Item>
                        <Descriptions.Item label="左右分配">
                          左 {num(item.balance.left_mass_kg, 1)} / 右 {num(item.balance.right_mass_kg, 1)} kg
                          （差 {num(item.balance.left_right_difference_kg, 1)} kg）
                        </Descriptions.Item>
                        <Descriptions.Item label="前后分配">
                          前 {num(item.balance.front_half_mass_kg, 1)} / 后 {num(item.balance.back_half_mass_kg, 1)} kg
                        </Descriptions.Item>
                        <Descriptions.Item label="平衡判定">
                          <Tag color={STATUS_COLOUR[item.balance_status] || 'default'}>
                            {STATUS_LABEL[item.balance_status] || item.balance_status}
                          </Tag>
                        </Descriptions.Item>
                      </Descriptions>
                    </div>
                  ))}

                  {result.status.messages.length > 0 && (
                    <div style={{ marginTop: 12 }}>
                      {result.status.messages.map((message) => (
                        <Alert
                          key={message.code + message.message}
                          style={{ marginBottom: 6 }}
                          type={message.level === 'error' ? 'error' : message.level === 'warning' ? 'warning' : 'info'}
                          showIcon
                          message={message.message}
                        />
                      ))}
                    </div>
                  )}
                </>
              )}
          </Card>

          {result && result.stacking_rejections.length > 0 && (
            <Card
              size="small"
              title={`叠放重量拒绝记录（${result.stacking_rejections.length} 组）`}
              style={{ marginTop: 12 }}
            >
              <Table
                size="small"
                rowKey={(row) => `${row.package_id}-${row.candidate_support}`}
                pagination={{ pageSize: 6, size: 'small', showSizeChanger: false }}
                dataSource={result.stacking_rejections}
                columns={[
                  { title: '上层货物', dataIndex: 'package_id', width: 92 },
                  { title: '拟放承托件', dataIndex: 'candidate_support', width: 100 },
                  {
                    title: '上方累计 / 上限 (kg)', width: 140, align: 'right',
                    render: (_, row) => `${num(row.upper_total_weight_kg, 2)} / ${num(row.limit_kg, 2)}`,
                  },
                ]}
              />
              <Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 6 }}>
                这些组合几何上放得下，但违反了「上方累计 ≤ 下层自重 + 25 kg」，已改为单独成垛。
              </Text>
            </Card>
          )}

          {result && result.shared_loads.length > 0 && (
            <Card
              size="small"
              title={`共同承压明细（${result.shared_loads.length} 件）`}
              style={{ marginTop: 12 }}
            >
              {result.shared_loads.map((bridge) => (
                <div key={bridge.package_id} style={{ marginBottom: 12 }}>
                  <Space size={6} wrap>
                    <Text strong style={{ fontSize: 12 }}>{bridge.package_id}</Text>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      底面 {num(bridge.placement.length_mm, 0)}×{num(bridge.placement.width_mm, 0)} mm
                      {' · '}z={num(bridge.placement.z, 0)} mm
                      {' · '}{num(bridge.weight_kg, 1)} kg
                      {' · '}第 {bridge.container_index + 1} 柜
                    </Text>
                  </Space>
                  {bridge.lift && (
                    <div style={{ fontSize: 11, color: '#ad6800', marginTop: 2 }}>
                      垫高：{bridge.lift.package_id} 从地面移到 {bridge.lift.rested_on} 顶面
                      z={num(bridge.lift.to.z, 0)} mm，与
                      {bridge.lift.aligned_with.join('、')} 齐平形成承托面
                    </div>
                  )}
                  <Table
                    size="small"
                    rowKey="package_id"
                    pagination={false}
                    style={{ marginTop: 4 }}
                    dataSource={bridge.support_split}
                    columns={[
                      { title: '承托件', dataIndex: 'package_id', width: 100 },
                      {
                        title: '接触面积 m²', dataIndex: 'contact_m2', width: 100, align: 'right',
                        render: (value: number) => num(value, 3),
                      },
                      {
                        title: '分摊重量 kg', dataIndex: 'share_kg', width: 100, align: 'right',
                        render: (value: number) => num(value, 2),
                      },
                      {
                        title: '占比', dataIndex: 'contact_ratio', width: 80, align: 'right',
                        render: (value: number | null) => pct(value ?? 0),
                      },
                    ]}
                  />
                </div>
              ))}
              <Text type="secondary" style={{ fontSize: 11, display: 'block' }}>
                按接触面积分摊重量，并逐件复核「上方累计 ≤ 下层自重 + 25 kg」；
                多件共同受力、包装承压与现场绑扎仍需人工确认，结论为条件可行。
              </Text>
            </Card>
          )}

          {result && result.unplaced.length > 0 && (
            <Card
              size="small"
              title={`未装货物（${result.unplaced.length} 件）`}
              style={{ marginTop: 12 }}
            >
              <Table
                size="small"
                rowKey={(row) => `${row.package_id}-${row.reason}`}
                columns={unplacedColumns}
                dataSource={result.unplaced}
                pagination={{ pageSize: 8, size: 'small', showSizeChanger: false }}
              />
            </Card>
          )}

          {result?.run_record && (
            <Card size="small" title="运行诊断与追踪（脱敏）" style={{ marginTop: 12 }}
              data-testid="simple-run-record">
              <Descriptions size="small" column={1} bordered style={{ wordBreak: 'break-all' }}>
                <Descriptions.Item label="求解版本">
                  {result.run_record.algorithm_version} · 指纹规范 {result.run_record.fingerprint_version}
                </Descriptions.Item>
                <Descriptions.Item label="输入指纹">
                  {result.run_record.input_fingerprint}
                </Descriptions.Item>
                <Descriptions.Item label="约束指纹">
                  {result.run_record.constraints_fingerprint}
                </Descriptions.Item>
                <Descriptions.Item label="规则来源 / 版本">
                  {result.run_record.rules_source} / {result.run_record.rules_version || '—'}
                </Descriptions.Item>
                <Descriptions.Item label="Validator 状态 / 交付资格">
                  {result.run_record.validator_status || '未知'} /{' '}
                  {result.run_record.delivery_eligible === null
                    ? '未判定（正式确认另行裁决）'
                    : String(result.run_record.delivery_eligible)}
                </Descriptions.Item>
                <Descriptions.Item label="未装原因分布">
                  {Object.entries(result.run_record.unplaced_reason_distribution || {}).length
                    ? Object.entries(result.run_record.unplaced_reason_distribution)
                      .map(([k, v]) => `${k}: ${v}`).join('；')
                    : '无'}
                </Descriptions.Item>
                <Descriptions.Item label="请求 ID">
                  {result.run_record.request_id || '—'}
                </Descriptions.Item>
              </Descriptions>
            </Card>
          )}

          {result && (
            <Card size="small" title="候选方案比较（装满优先）" style={{ marginTop: 12 }}>
              <Table
                size="small"
                rowKey="variant"
                pagination={false}
                dataSource={result.candidate_variants}
                columns={[
                  {
                    title: '排序策略', dataIndex: 'variant',
                    render: (value: string, row) => (
                      <Space size={4}>
                        <span>{value}</span>
                        {row.selected && <Tag color="green">采用</Tag>}
                      </Space>
                    ),
                  },
                  { title: '装入件数', dataIndex: 'placed_package_count', align: 'right', width: 84 },
                  {
                    title: '平衡指标（越小越好）', width: 150, align: 'right',
                    render: (_, row) => `${row.balance_key[0].toFixed(4)} / ${row.balance_key[1].toFixed(4)}`,
                  },
                ]}
              />
              <Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 6 }}>
                先比较装入件数，件数相同时再比较左右差与纵向重心偏移；该指标仅用于候选排序，不构成合格判定。
              </Text>
            </Card>
          )}
        </Col>
      </Row>

      {result && (
        <Card size="small" title="结果说明与限制" style={{ marginTop: 16 }}>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {result.notes.map((note) => (
              <li key={note}><Text style={{ fontSize: 12 }}>{note}</Text></li>
            ))}
            <li>
              <Text style={{ fontSize: 12 }}>
                规则版本 {result.rule_version} · 结果编号 {result.result_id} · 可用高度上限{' '}
                {num(result.container.height_limit_mm)} mm（内高与门高取小）
              </Text>
            </li>
          </ul>
        </Card>
      )}
      </div>
      </div>
    ), cargoRail)
  }
