/**
 * V2.1 满载寻优面板（Shadow）。
 *
 * 独立模式：选择客户规则档案、核对柜型柜量、运行规则驱动配垛，
 * 展示堆叠关系、承托链、多柜分配、逐件坐标与失败原因。不改动基础装箱流程。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, Button, Card, Collapse, Col, Descriptions, Empty, Input, InputNumber, Modal, Popconfirm, Row,
  Select, Space, Statistic, Switch, Table, Tabs, Tag, Tooltip, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  archiveV351Plan, confirmPlacement, confirmV351Plan, createV351Plan, moveV351Placement,
  downloadFullLoadPdf, downloadLoadingGuidePdf, downloadV351EngineeringReport,
  fetchContainerLibrary, fetchFullLoadProfiles, fetchV351History, fetchV351Plan, redoV351Plan,
  restoreV351Plan, saveContainerLibrary, searchPlacement, solveFullLoad,
  undoV351Plan, validateV351Plan,
  type V351PlanRecord,
} from '../api/simplePacking'
import { describeApiError } from '../api/client'
import { resetRail, startRailResize } from '../design/railResize'
import type { DragCandidate, WorkbenchHandle } from './loading3d/LoadingWorkbench3D'
import type {
  ContainerLibrary, ContainerLibraryItem, FullLoadProfile, FullLoadResult,
  FullLoadStackGroup, FullLoadStackMember, MultiPlanCandidate,
} from '../api/simplePacking'
import MultiPlanCompare from './MultiPlanCompare'
import { v351SnapshotFromResult } from '../api/fullLoadSnapshot'
import ReportNameField from './ReportNameField'

const { Text, Paragraph } = Typography

/**
 * Gate 1R / N-3：历史版本显示具体操作类型。
 *
 * 只显示 revision+state+hash 时，同一状态的两个版本看起来一模一样，用户
 * 分不清"人工落位"和"撤销"。这里把服务端写入 row.op 的业务含义翻译出来。
 * 新操作类型只有在后端真正写入后才加入本表，不预置未实现的项。
 */
const OP_LABEL: Record<string, string> = {
  AUTO: '自动求解',
  DRAFT: '人工草稿',
  PLACE: '人工落位',
  MOVE: '移动货物',
  ROTATE: '旋转货物',
  UNDO: '撤销',
  REDO: '重做',
  VALIDATE: '独立校验',
  CONFIRM: '员工确认',
  ARCHIVE: '归档',
  RESTORE: '恢复版本',
}

function opLabel(op: unknown): string {
  const key = String(op ?? '')
  return OP_LABEL[key] ?? (key || '未标注')
}

/** 一行 = 一种柜型 + 柜量；按顺序展开成逐柜 slots。value 为内置 code 或 custom:<id>。 */
type ContainerLine = { key: string; value: string; count: number }
type ResolvedSlot = { code: string; label: string; overrides: Record<string, unknown>; valid: boolean }

const COUNT_OPTIONS = Array.from({ length: 50 }, (_, i) => ({ value: i + 1, label: `${i + 1} 柜` }))
const LIB_FIELDS: Array<{ key: string; label: string; unit: string }> = [
  { key: 'internal_length_mm', label: '内部长度', unit: 'mm' },
  { key: 'internal_width_mm', label: '内部宽度', unit: 'mm' },
  { key: 'internal_height_mm', label: '内部高度', unit: 'mm' },
  { key: 'door_width_mm', label: '门洞宽度', unit: 'mm' },
  { key: 'door_height_mm', label: '门洞高度', unit: 'mm' },
  { key: 'max_payload_kg', label: '最大载重', unit: 'kg' },
]

function resolveLine(value: string, library: ContainerLibrary | null): ResolvedSlot {
  if (value.startsWith('custom:')) {
    const custom = library?.customs.find((c) => c.id === value.slice(7))
    if (custom) {
      return { code: custom.code, label: custom.name, overrides: custom.overrides,
               valid: custom.valid !== false }
    }
    return { code: '20GP', label: '自定义柜型已删除（请重新选择）', overrides: {}, valid: false }
  }
  const builtin = library?.builtins.find((b) => b.code === value)
  return { code: value, label: builtin?.name ?? value, overrides: {}, valid: true }
}

interface Props {
  packages: Record<string, unknown>[]
  containers: Array<{ code: string; name: string }>
  detectedCompany?: string | null
  rows?: Record<string, unknown>[]
  fileName?: string
  /** V3.5.1 Gate 3：专业满载寻优工作台模式（独立状态区，共用底层求解与 3D 组件）。 */
  professional?: boolean
  /** V3.7 P0-6：本次货物来自哪一次服务端解析。带上它服务端才能核对
   *  求解输入没有被浏览器改动；为空则只能标记为未锚定。 */
  parseSessionId?: string | null
  /** 解析后人工改过货物（改重量/尺寸）时由上层置 true。 */
  editedAfterParse?: boolean
  /** V3.7 质量门禁结论：必须让操作员看见，不能只躺在 JSON 里。 */
  qualityGate?: {
    verdict: 'READY' | 'CONDITIONAL' | 'BLOCKED'
    summary: string
    blocking_count: number
    conditional_count: number
    implied_count_packages: number
  } | null
  /** 工作站共享会话：把当前 AUTO_PLAN 与柜位交给上层，切换模式时继续复用同一份草稿。 */
  onPlanChange?: (plan: V351PlanRecord | null, slot: number) => void
  onOpenSharedAdjustment?: (plan: V351PlanRecord, slot: number) => void
  /** UI V1：唯一求解入口在顶部任务头；本面板只隐藏重复执行按钮，底层 run() 不变。 */
  uiV1?: boolean
  /** UI V1：顶部「运行求解」触发令牌，变化时调用既有 run()。 */
  solveTrigger?: number
  /** UI V1：只读上报求解进行态，供顶部主按钮显示 loading。 */
  onSolveStateChange?: (loading: boolean) => void
  /** UI V1：把权威结果只读上报给顶部指标栏；不参与任何业务判定。 */
  onAuthorityReport?: (report: {
    result: FullLoadResult | null
    planRecord: V351PlanRecord | null
    codes: string[]
    ruleLabel: string
  }) => void
  /** UI V1：把既有导出函数句柄注册给统一「报告与交付」弹层，不复制导出逻辑。 */
  onRegisterExportActions?: (actions: {
    clientReport?: () => void
    internalReport?: () => void
    guide?: () => void
    fullLoadPdf?: () => void
  }) => void
  /** V5.6.2 纠偏：柜型配置由主工作台单一权威源提供，避免顶部标签与实际求解分叉。 */
  lines?: ContainerLine[]
  onLinesChange?: (lines: ContainerLine[]) => void
  /** 与柜型/柜量同组的规则档案权威源。 */
  profileId?: string
  onProfileIdChange?: (id: string) => void
  /** 外部切换柜型/规则时清空旧求解结果/只读方案。 */
  invalidateToken?: number
}

type Coord = NonNullable<NonNullable<FullLoadResult['result']['per_bin'][number]['coords']>[number]>

/** 依据 V2.2 取证：配对阶段覆盖全部货物，落位阶段失败属空间/底位饱和。 */
/**
 * 未装原因：优先用服务端逐件明细（`unplaced_detail`），没有才回落到启发式。
 *
 * 后端从 Gate 10 起就把 Solver 的 code/reason 逐件带出来了，但界面一直只显示
 * 两句写死的话，用户无法区分"规则不允许"和"地坪饱和"，也无法判断该改柜型
 * 还是该补重量证据。这里只做展示，不改变任何判定。
 */
function unplacedReason(cargoId: string, singles: string[],
                        detail?: Map<string, { code?: string | null; reason?: string | null }>): string {
  const hit = detail?.get(cargoId)
  if (hit && (hit.code || hit.reason)) {
    return hit.code ? `${hit.code} · ${hit.reason ?? ''}`.trim() : String(hit.reason)
  }
  if (singles.includes(cargoId)) return '规则配对失败（无合法同组伙伴）'
  return '三维落位失败（柜内空间/底位饱和，非硬规则无解）'
}

/** 俯视图直接从 Solver 实际坐标绘制，不重算、不补点。 */
function FloorPlan({ bins }: { bins: FullLoadResult['result']['per_bin'] }) {
  const all = bins.flatMap((b) => b.coords ?? [])
  if (!all.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本柜无落位坐标" />
  const maxX = Math.max(...all.map((c) => c.x + c.length_mm), 1)
  const maxY = Math.max(...all.map((c) => c.y + c.width_mm), 1)
  const colors = ['#2f6fbf', '#c2410c', '#0f766e', '#7c3aed', '#b45309']
  return (
    <svg viewBox="0 0 1200 420" style={{ width: '100%', height: 240, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
      <rect x="20" y="20" width="1160" height="380" fill="#ffffff" stroke="#94a3b8" />
      <text x="30" y="38" fontSize="14" fill="#475569">箱头</text>
      <text x="1090" y="38" fontSize="14" fill="#475569">柜门 →</text>
      {all.map((c: Coord) => {
        const x = 20 + ((c.x) / maxX) * 1150
        const y = 30 + ((c.y) / maxY) * 350
        const w = Math.max(2, (c.length_mm / maxX) * 1150)
        const h = Math.max(2, (c.width_mm / maxY) * 350)
        const fill = colors[c.tier % colors.length]
        return (
          <g key={`${c.cargo_id}-${c.x}-${c.y}`}>
            <rect x={x} y={y} width={w} height={h} fill={fill} fillOpacity={0.72} stroke={fill} />
            {w > 34 && h > 14 && (
              <text x={x + 3} y={y + 13} fontSize="11" fill="#ffffff">{c.cargo_id}</text>
            )}
          </g>
        )
      })}
    </svg>
  )
}

export default function FullLoadPanel({ packages, containers, detectedCompany, rows, fileName, professional = false, parseSessionId = null, editedAfterParse = false, qualityGate = null, onPlanChange, onOpenSharedAdjustment, uiV1 = false, solveTrigger = 0, onAuthorityReport, onRegisterExportActions, onSolveStateChange, lines: controlledLines, onLinesChange,
  profileId: controlledProfileId, onProfileIdChange, invalidateToken = 0 }: Props) {
  // 专业工作台策略：只作为求解策略选择的展示与任务级标签，不覆盖生产默认规则。
  const [proStrategy, setProStrategy] = useState<'strict' | 'maxload' | 'exception'>('strict')
  const [profiles, setProfiles] = useState<FullLoadProfile[]>([])
  const [internalProfileId, setInternalProfileId] = useState('generic')
  const profileId = controlledProfileId ?? internalProfileId
  const setProfileId = useCallback((id: string) => {
    setInternalProfileId(id)
    onProfileIdChange?.(id)
  }, [onProfileIdChange])
  // 柜位清单：每行 = 柜型单选 + 柜量下拉，可按顺序新增多行实现不同柜型搭配。
  const [internalLines, setInternalLines] = useState<ContainerLine[]>([
    { key: 'line-1', value: '40GP', count: 1 },
  ])
  const lines = controlledLines ?? internalLines
  const setLines = useCallback((updater: ContainerLine[] | ((prev: ContainerLine[]) => ContainerLine[])) => {
    const next = typeof updater === 'function' ? updater(lines) : updater
    setInternalLines(next)
    onLinesChange?.(next)
  }, [lines, onLinesChange])
  const [library, setLibrary] = useState<ContainerLibrary | null>(null)
  const [libOpen, setLibOpen] = useState(false)
  const [draft, setDraft] = useState<ContainerLibraryItem | null>(null)
  const [savingLib, setSavingLib] = useState(false)
  const [libError, setLibError] = useState<string | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [loading, setLoading] = useState(false)
  const [pdfLoading, setPdfLoading] = useState(false)
  /** 用户自填的报告名：满载寻优 / 装柜指导 / 两版工程报告共用这一个。 */
  const [reportName, setReportName] = useState('')
  /**
   * 每个柜位各自的 3D 工作台句柄（按 slot 存）。
   *
   * 柜位是 Tab：切走再切回会重建组件，所以不能只存"最后一个"。用一个 map，
   * 导出时按**当前正在看的那个柜位**取句柄——用户眼前的柜子才是要印进报告的
   * 那一个。某柜位从未被打开过时这里没有条目，报告只会有其余数据、没有它的照片。
   */
  const wbHandles = useRef<Record<number, WorkbenchHandle | null>>({})
  const [sameNameFirst, setSameNameFirst] = useState(true)
  // 奇数件消化策略：默认关闭（pair_only 历史行为）；开启后允许三件垛 + 落单件消化。
  const [oddGroups, setOddGroups] = useState(false)
  const [result, setResult] = useState<FullLoadResult | null>(null)
  /** Gate Z6：当前载入的是哪条多方案候选（仅用于 UI 标记，不参与计算）。 */
  const [appliedCandidateId, setAppliedCandidateId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Gate 5：正式 Plan 版本只由后端 append-only 状态机产生；前端保存返回的 ID/Hash。
  const [planRecord, setPlanRecord] = useState<V351PlanRecord | null>(null)
  const [planHistory, setPlanHistory] = useState<Array<Record<string, unknown>>>([])
  const [planBusy, setPlanBusy] = useState(false)
  // 只保留写入：Gate 1 起校验结论由服务端产生，前端不再据此拼 validation。
  const [, setLastValidator] = useState<Record<string, unknown> | null>(null)
  const [restoreTarget, setRestoreTarget] = useState('')
  const [planDrafts, setPlanDrafts] = useState<Array<Record<string, unknown>>>([])
  const [v351CaseKey, setV351CaseKey] = useState('')
  const [selectedGroup, setSelectedGroup] = useState<string | null>(null)
  // P4 3D 工作台：选择要观察的柜位（每柜独立场景）。
  const [workbenchSlot, setWorkbenchSlot] = useState(0)
  // 默认保留算法寻位；打开后未装货池可直接拖到鼠标位置，服务端仍逐次复核。
  const [manualPlace, setManualPlace] = useState(false)

  useEffect(() => {
    let alive = true
    fetchFullLoadProfiles()
      .then((data) => {
        if (!alive) return
        setProfiles(data)
        // 上传识别到客户时自动选中对应档案；用户之后仍可手动切换。
        if (detectedCompany) {
          const hit = data.find((p) =>
            (p.aliases ?? []).some((a) => a && detectedCompany.includes(a))
            || (p.name && detectedCompany.includes(p.name)))
          if (hit) setProfileId(hit.profile_id)
        }
      })
      .catch((err: Error) => setError(err.message))
    return () => { alive = false }
  }, [detectedCompany])

  // 柜型库不存在时仍可用内置柜型，不阻塞满载寻优。
  useEffect(() => {
    let alive = true
    fetchContainerLibrary()
      .then((data) => { if (alive) setLibrary(data) })
      .catch(() => { /* 库读取失败时保持内置柜型可用 */ })
    return () => { alive = false }
  }, [])

  const slots = useMemo(
    () => lines.flatMap((line) => {
      const spec = resolveLine(line.value, library)
      return Array.from({ length: line.count }, () => ({
        code: spec.code, label: spec.label, overrides: spec.overrides,
      }))
    }),
    [lines, library])
  const codes = useMemo(() => slots.map((s) => s.code), [slots])
  const linesValid = lines.every((line) => resolveLine(line.value, library).valid)

  const currentProfile = useMemo(
    () => profiles.find((p) => p.profile_id === profileId), [profiles, profileId])

  const mismatch = useMemo(() =>
    result?.warnings?.find((w) => w.code === 'CUSTOMER_PROFILE_MISMATCH'), [result])

  const v351Snapshot = useCallback((data: FullLoadResult) => v351SnapshotFromResult(
    data, { slots, codes, detectedCompany, professional, planDrafts }),
  [slots, codes, detectedCompany, professional, planDrafts])

  const run = useCallback(async () => {
    if (!packages.length) return
    setError(null)
    setLoading(true)
    try {
      const data = await solveFullLoad({
        packages, profile_id: profileId, container_codes: codes, slots,
        detected_company: detectedCompany, profile_confirmed: confirmed,
        rows: rows ?? [],
        options: {
          multistart_starts: 3, alns_iterations: 12, alns_seconds: 10,
          time_budget_seconds: 35, prefer_same_container_same_name: sameNameFirst,
          odd_group_mode: oddGroups ? 'triple_first' : 'pair_only',
        },
      })
      setResult(data)
      setSelectedGroup(null)
      setPlanRecord(null)
      setPlanHistory([])
      setPlanDrafts([])
      // 自动方案立即写入 append-only 表并只读保留；后续人工编辑只能从它分支。
      if (professional) {
        const caseKey = `V351:${data.result_id}`
        let auto: V351PlanRecord | null = null
        try {
          // F-01: 只把 profile_id 当提示；服务端用 load_profile 重新取权威
          // 规则档案并写入 snapshot.rule_snapshot，不信任浏览器里的规则内容。
          const ruleProfileId = (data.rule_snapshot as unknown as
            { profile_id?: string } | undefined)?.profile_id ?? profileId
          const body = {
            case_key: caseKey,
            snapshot: v351Snapshot(data),
            // Gate 1：货物清单与柜位配置随快照一起入库（进入 Hash），
            // 服务端确认落位时只认这份权威数据，不再信任浏览器拼的 placements。
            packages,
            slots,
            algorithm: 'SIMPLE_PACKING_FULL_LOAD', solver_version: 'V3.5.1',
            rule_version: data.rule_snapshot?.version ?? 'unknown',
            profile_id: ruleProfileId,
            container_version: 'container_specs.py:_PROFILES',
            note: '自动求解原始方案（只读保留）',
            // P0-6：把求解锚定到服务端记录的解析。服务端会重算摘要，
            // 件数/尺寸被改动会以 PARSE_DIGEST_MISMATCH 拒绝，而不是收下。
            parse_session_id: parseSessionId,
            edited_after_parse: editedAfterParse,
          }
          auto = await createV351Plan(body)
        } catch (e) {
          if ((e as { code?: string }).code !== 'AUTO_PLAN_EXISTS') throw e
          const hist = await fetchV351History(caseKey)
          // history 按 revision 升序返回。Gate 1 之后同一 case 可能存在两条
          // AUTO_PLAN（旧版没有货物主数据，新代码在链上追加了一条补齐的），
          // 必须取最新那条，否则会退回无法服务端重算的旧方案。
          const autos = hist.versions.filter((v) => v.state === 'AUTO_PLAN')
          const autoId = String(autos[autos.length - 1]?.id ?? '')
          if (autoId) auto = await fetchV351Plan(autoId)
        }
        setPlanRecord(auto)
        setV351CaseKey(caseKey)
        const hist = await fetchV351History(caseKey)
        setPlanHistory(hist.versions)
      }
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: { warnings?: Array<{ message: string }>; message?: string } } } })
      const w = detail?.response?.data?.detail?.warnings
      setError(w?.map((x) => x.message).join('；') || (err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [packages, profileId, codes, slots, confirmed, detectedCompany, rows, sameNameFirst,
      professional, v351Snapshot])

  // UI V1：只读上报求解进行态。
  useEffect(() => {
    onSolveStateChange?.(loading)
  }, [loading, onSolveStateChange])

  // UI V1：顶部唯一执行入口转发到既有 run()，不改变求解参数与生命周期。
  useEffect(() => {
    if (uiV1 && solveTrigger > 0) void run()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [uiV1, solveTrigger])

  // UI V1：只读上报权威结果供顶部指标栏显示；不修改任何业务状态。
  useEffect(() => {
    if (!uiV1 || !onAuthorityReport) return
    onAuthorityReport({
      result, planRecord, codes,
      ruleLabel: currentProfile?.name ?? result?.profile?.name ?? '通用规则',
    })
  }, [uiV1, onAuthorityReport, result, planRecord, codes, currentProfile])

  /**
   * 导出 PDF 前先从**当前柜位**的 3D 场景截四张图。
   *
   * 为什么在导出时截、而不是在渲染时缓存：报告要的是"我现在看到的这一柜"。
   * 用户可能刚转过相机、刚切过柜位、刚拖完一件货，任何早于点击的截图都可能
   * 与屏幕不一致；而 PNG 缓存又会让内存随柜位数线性涨。
   *
   * 截图失败（离屏上下文丢失、无 GPU 的无头环境）只返回空对象，**不阻断导出**：
   * 后端会印一页"缺实景图"并写明原因，而不是静默少一页。
   */
  const captureViews = useCallback((slot: number): Record<string, string> => {
    const handle = wbHandles.current[slot]
    if (!handle) return {}
    const images: Record<string, string> = {}
    for (const view of ['iso', 'top', 'front', 'side'] as const) {
      const data = handle.captureView(view)
      if (data) images[view] = data
    }
    return images
  }, [])

  /**
   * 所有**挂载过**的柜位各取四视角，供多柜报告（工程报告）使用。
   *
   * 柜位是 Tabs：antd 只挂当前那一页，所以 `wbHandles` 里只有用户打开过的柜位。
   * 没打开过的柜位不硬截——后台把 N 个画布挂起来渲染，耗时与内存都不可控；
   * 报告里对应柜位会明写"本次没有实景图"，而不是拿矢量图冒充。
   */
  const captureAll = useCallback((): Record<string, Record<string, string>> => {
    const out: Record<string, Record<string, string>> = {}
    Object.entries(wbHandles.current).forEach(([slot, handle]) => {
      if (!handle) return
      const views = captureViews(Number(slot))
      if (Object.keys(views).length) out[String(slot)] = views
    })
    return out
  }, [captureViews])

  const exportPdf = useCallback(async () => {
    if (!result || result.stopped) return
    setPdfLoading(true)
    try {
      const images = captureViews(workbenchSlot)
      await downloadFullLoadPdf(result, fileName, { images, slot: workbenchSlot }, reportName)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setPdfLoading(false)
    }
  }, [result, fileName, workbenchSlot, captureViews, reportName])

  const exportGuide = useCallback(async () => {
    if (!result || result.stopped) return
    setPdfLoading(true)
    try {
      await downloadLoadingGuidePdf(result, fileName, reportName)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setPdfLoading(false)
    }
  }, [result, fileName, reportName])

  const containerOptions = useMemo(() => [
    ...(library?.builtins ?? []).map((b) => ({
      value: b.code, label: `${b.code} · ${b.name}`,
    })),
    ...(library?.customs ?? []).map((c) => ({
      value: `custom:${c.id}`, label: `${c.name}（自定义 · 基于 ${c.code}）`,
    })),
  ], [library])

  /**
   * 柜型/柜量一旦被用户改动，旧求解结果就不能继续展示。
   *
   * 过去只改 lines 而不清 result：页面左侧写着"40GP×2"，右侧仍是上一轮
   * "20GP×1" 的装载表与 3D，"导出报告"会把旧方案的坐标配新方案的柜型打印
   * 出去。清空比自动重解安全：重解要用户显式点击，避免误触发长时间求解。
   * 只在**用户手动改动**时清；程序性载入候选（adoptCandidate）不走这里，
   * 否则刚载入的方案会被自己的 setLines 清掉。
   */
  const invalidateSolved = () => {
    setResult(null)
    setPlanRecord(null)
    setPlanHistory([])
    setAppliedCandidateId(null)
  }

  // 外部（主工作台顶部箱型切换）使旧求解结果失效，绝不能沿用旧坐标配新柜型。
  const lastInvalidateRef = useRef(invalidateToken)
  useEffect(() => {
    if (invalidateToken !== lastInvalidateRef.current) {
      lastInvalidateRef.current = invalidateToken
      invalidateSolved()
    }
  }, [invalidateToken])

  const updateLine = (key: string, patch: Partial<ContainerLine>) => {
    invalidateSolved()
    setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)))
  }

  const addLine = () => {
    invalidateSolved()
    setLines((prev) => [
      ...prev, { key: `line-${Date.now()}-${prev.length}`, value: '20GP', count: 1 },
    ])
  }

  const removeLine = (key: string) => {
    invalidateSolved()
    setLines((prev) => (prev.length > 1 ? prev.filter((l) => l.key !== key) : prev))
  }

  /** 保存后刷新库，并把已删除的自定义柜型行重置为内置柜，避免把失效 id 送进求解。 */
  const persistLibrary = async (items: ContainerLibraryItem[]) => {
    setSavingLib(true)
    setLibError(null)
    try {
      await saveContainerLibrary(items)
      const fresh = await fetchContainerLibrary()
      setLibrary(fresh)
      setLines((prev) => prev.map((l) =>
        l.value.startsWith('custom:') && !fresh.customs.some((c) => `custom:${c.id}` === l.value)
          ? { ...l, value: '20GP' } : l))
      return true
    } catch (err) {
      setLibError((err as Error).message)
      return false
    } finally {
      setSavingLib(false)
    }
  }

  const saveDraft = async () => {
    if (!draft) return
    if (!draft.name.trim()) { setLibError('请填写柜型名称'); return }
    const others = (library?.customs ?? []).filter((c) => c.id !== draft.id)
    if (await persistLibrary([...others, draft])) setDraft(null)
  }

  const deleteCustom = async (id: string) => {
    await persistLibrary((library?.customs ?? []).filter((c) => c.id !== id))
  }

  const openNewDraft = () => setDraft({
    id: `custom-${Date.now().toString(36)}`,
    name: '', code: library?.builtins[0]?.code ?? '20GP', overrides: {},
  })

  const updateDraft = (patch: Partial<ContainerLibraryItem>) =>
    setDraft((prev) => (prev ? { ...prev, ...patch } : prev))

  const updateDraftField = (key: string, value: number | null) =>
    setDraft((prev) => {
      if (!prev) return prev
      const overrides = { ...prev.overrides }
      if (value === null || value === undefined || Number.isNaN(value)) delete overrides[key]
      else overrides[key] = value
      return { ...prev, overrides }
    })

  const groupColumns: ColumnsType<FullLoadStackGroup> = [
    { title: '堆叠组', dataIndex: 'stack_group_id', width: 96 },
    { title: '层数', dataIndex: 'layer_count', width: 58 },
    { title: '高度(mm)', dataIndex: 'height_mm', width: 90 },
    {
      title: '底货', dataIndex: 'bottom_cargo_ids',
      render: (v: string[]) => v.join(', '),
    },
    {
      title: '上层货', dataIndex: 'upper_cargo_ids',
      render: (v: string[]) => v.join(', ') || '—',
    },
    {
      title: '规则', dataIndex: 'rule_ids',
      render: (v: string[]) => v.length ? v.map((x) => <Tag key={x}>{x}</Tag>) : '—',
    },
    {
      title: '验证', dataIndex: 'verification', width: 140,
      render: (v: string) => <Tag color={v === 'RULE_STRUCTURE_PASS' ? 'green' : 'default'}>{v}</Tag>,
    },
  ]

  const memberColumns: ColumnsType<FullLoadStackMember> = [
    { title: '货物', dataIndex: 'cargo_id', width: 90 },
    { title: '层', dataIndex: 'layer', width: 50 },
    { title: '类别', dataIndex: 'category', width: 70 },
    {
      title: '直接承托', dataIndex: 'support_below',
      render: (v: string[]) => v.join(', ') || '地面',
    },
    {
      title: '所承托上层', dataIndex: 'supports_above',
      render: (v: string[]) => v.join(', ') || '—',
    },
    {
      title: '累计顶载(kg)', dataIndex: 'accumulated_load_kg', width: 110,
      render: (v: number) => v.toFixed(2),
    },
    {
      title: '接触面积(mm²)', dataIndex: 'contact_area_mm2',
      render: (v: Record<string, number>) =>
        Object.entries(v).map(([k, a]) => `${k}:${a}`).join(' / ') || '—',
    },
  ]

  const coordColumns: ColumnsType<Coord> = [
    { title: '柜位', dataIndex: 'slot', width: 60 },
    { title: '货物', dataIndex: 'cargo_id', width: 90 },
    { title: '层', dataIndex: 'tier', width: 48 },
    { title: 'X(mm)', dataIndex: 'x', width: 82, render: (v: number) => v.toFixed(0) },
    { title: 'Y(mm)', dataIndex: 'y', width: 82, render: (v: number) => v.toFixed(0) },
    { title: 'Z(mm)', dataIndex: 'z', width: 82, render: (v: number) => v.toFixed(0) },
    {
      title: '尺寸(mm)', key: 'size',
      render: (_, c) => `${c.length_mm.toFixed(0)}×${c.width_mm.toFixed(0)}×${c.height_mm.toFixed(0)}`
        + (c.rotated ? '（转）' : ''),
    },
    { title: '重量(kg)', dataIndex: 'mass_kg', width: 84,
      render: (v: number | null) => v === null ? '—' : v.toFixed(1) },
    { title: '承托', dataIndex: 'support_below',
      render: (v: string[]) => v.join(', ') || '地面' },
  ]

  const activeGroup = result?.combos.groups.find((g) => g.stack_group_id === selectedGroup)
  /** 逐件未装明细：服务端给的 code/reason，按 cargo_id 索引（跨柜取第一条）。 */
  const unplacedDetail = useMemo(() => {
    const map = new Map<string, { code?: string | null; reason?: string | null }>()
    for (const b of result?.result.per_bin ?? []) {
      for (const d of (b.unplaced_detail ?? []) as Array<{
        cargo_id: string; code?: string | null; reason?: string | null }>) {
        if (!map.has(d.cargo_id)) map.set(d.cargo_id, { code: d.code, reason: d.reason })
      }
    }
    return map
  }, [result])

  const unplaced = (result?.result.per_bin ?? []).flatMap((b) =>
    (b.unplaced ?? []).map((id) => ({
      key: `${b.slot}-${id}`, cargo_id: id, slot: b.slot,
      reason: unplacedReason(id, result?.combos.singles ?? [], unplacedDetail),
    })))
  const coords = (result?.result.per_bin ?? []).flatMap((b) =>
    (b.coords ?? []).map((c) => ({ ...c, slot: b.slot, key: `${b.slot}-${c.cargo_id}-${c.x}` })))
  /**
   * Gate 1R-A：一旦存在服务端 Plan，落位就以 Plan 快照为准。
   *
   * 求解结果是"服务端给过一次的答案"，Plan 快照是"现在的答案"。人工落位/跨柜
   * MOVE 之后快照会往前走，而求解结果不会重跑，若仍读 result，3D 会一直显示
   * 旧位置——用户看到"点了没反应"，其实服务端早就写进去了。
   */
  const liveBins = useMemo(() => {
    const snap = (planRecord?.snapshot as { per_bin?: FullLoadResult['result']['per_bin'] } | undefined)
    if (professional && Array.isArray(snap?.per_bin) && snap.per_bin.length) return snap.per_bin
    return result?.result.per_bin ?? []
  }, [professional, planRecord, result])
  const binsWithCoords = liveBins.map((b) => ({
    ...b, coords: (b.coords ?? []).map((c) => ({ ...c, slot: b.slot, key: `${b.slot}-${c.cargo_id}-${c.x}` })),
  }))
  const arrangementItems = result?.arrangement?.items ?? []
  const exceptions = result?.arrangement?.exceptions ?? []
  const ruleExceptions = exceptions.filter((e) => e.severity === 'customer_rule')
  const prefExceptions = exceptions.filter((e) => e.severity !== 'customer_rule')
  const spaceBins = result?.space?.per_bin ?? []
  const emptyBoxes: Record<string, any>[] = spaceBins.flatMap((b) =>
    (b.continuous_empty_boxes ?? []).map((box) => ({ ...box, slot: b.slot,
      key: `${b.slot}-${box.envelope_id ?? ''}` })))
  const fitItems: Record<string, any>[] = spaceBins.flatMap((b) =>
    (b.unplaced_geometric_fit ?? []).map((f) => ({ ...f, slot: b.slot,
      key: `${b.slot}-${f.cargo_id}` })))

  // ---- P4 3D 工作台数据：全部来自后端正式结果，前端不另造空间数据 ----
  const currentSpaceBin = spaceBins.find((b) => b.slot === workbenchSlot) ?? spaceBins[0]
  const wbDim = currentSpaceBin?.container_dimensions_mm ?? {}
  const wbInterior = {
    code: currentSpaceBin?.container_code ?? slots[workbenchSlot]?.label,
    length_mm: Number(wbDim.length_mm ?? wbDim.internal_length_mm ?? 5850),
    width_mm: Number(wbDim.width_mm ?? wbDim.internal_width_mm ?? 2350),
    height_mm: Number(wbDim.height_mm ?? wbDim.internal_height_mm ?? 2350),
    door_height_mm: Number(wbDim.door_height_mm ?? wbDim.door_opening_height_mm ?? 2250),
  }
  const wbArrangement = arrangementItems.filter((i) => i.slot === workbenchSlot)
  const nameById = new Map((packages ?? []).map((p: any) => [
    String(p.package_id ?? p.cargo_id ?? ''), String(p.cargo_name ?? p.description ?? ''),
  ]))
  const wbPlacements = (binsWithCoords.find((b) => b.slot === workbenchSlot)?.coords ?? []).map((c: any) => {
    const meta = wbArrangement.find((a) => a.cargo_id === c.cargo_id)
    const pkg = (packages ?? []).find((p: any) => String(p.package_id ?? p.cargo_id) === c.cargo_id) as any
    return {
      cargo_id: c.cargo_id,
      cargo_name: meta?.cargo_name || nameById.get(c.cargo_id) || c.cargo_id,
      cargo_type_id: pkg?.cargo_type_id ?? 'box',
      geometry_capability: pkg?.geometry_capability ?? 'EXACT',
      x: c.x, y: c.y, z: c.z,
      length_mm: c.length_mm, width_mm: c.width_mm, height_mm: c.height_mm,
      rotated: c.rotated, tier: c.tier, support_below: c.support_below,
      color_group: meta?.color_group ?? pkg?.color_group ?? null,
      exception_codes: meta?.exception_codes ?? [],
    }
  })
  const wbEmptyBoxes = (currentSpaceBin?.continuous_empty_boxes ?? []).map((box: any) => ({
    x: Number(box.x_mm ?? box.x ?? 0), y: Number(box.y_mm ?? box.y ?? 0),
    z: Number(box.z_mm ?? box.z ?? 0),
    length_mm: Number(box.length_mm ?? 0), width_mm: Number(box.width_mm ?? 0),
    height_mm: Number(box.height_mm ?? 0), envelope_id: box.envelope_id,
  }))

  // ---- Gate 4：当前柜未装货物池（来自正式结果，不另造数据）----
  const wbUnplacedPool = (binsWithCoords.find((b) => b.slot === workbenchSlot)?.unplaced ?? [])
    .map((id: string) => {
      const pkg = (packages ?? []).find((p: any) =>
        String(p.package_id ?? p.cargo_id) === id) as any
      return {
        cargo_id: id,
        cargo_name: String(pkg?.cargo_name ?? pkg?.description ?? ''),
        length_mm: Number(pkg?.length_mm ?? 0), width_mm: Number(pkg?.width_mm ?? 0),
        height_mm: Number(pkg?.height_mm ?? 0),
        gross_weight_kg: Number(pkg?.weight_kg ?? 0) || undefined,
        volume_m3: Number(pkg?.volume_m3 ?? 0) || undefined,
        can_rotate_90: pkg?.can_rotate_90 !== false,
        reason: unplacedReason(id, result?.combos.singles ?? []),
      }
    })
  // Gate 4：拖放补装——主动位置搜索（鼠标仅偏好，坐标来自真实求解）
  const handleDropSearch = useCallback(async (
    cargoId: string, preferred: [number, number, number]): Promise<DragCandidate> => {
    if (!result) return { status: 'REJECTED', cargo_id: cargoId, detail: '无求解结果' }
    const currentIds = (binsWithCoords.find((b) => b.slot === workbenchSlot)?.coords ?? [])
      .map((c: any) => c.cargo_id)
    const poolIds = (binsWithCoords.find((b) => b.slot === workbenchSlot)?.unplaced ?? [])
    const ids = [...currentIds, ...poolIds.filter((x: string) => x !== cargoId), cargoId]
    const byId = new Map((packages ?? []).map((p: any) =>
      [String(p.package_id ?? p.cargo_id), p]))
    const pkgs = ids.map((cid) => byId.get(cid)).filter(Boolean)
    const data = await searchPlacement({
      packages: pkgs as Record<string, unknown>[],
      cargo_id: cargoId, slot: workbenchSlot,
      profile_id: profileId, container_codes: [codes[workbenchSlot] ?? '20GP'],
      rows: rows ?? [], detected_company: detectedCompany, profile_confirmed: confirmed,
      preferred_point: preferred,
    })
    setLastValidator((data.validator as Record<string, unknown> | undefined) ?? null)
    return {
      status: data.status === 'LEGAL' || data.status === 'EXCEPTION' ? data.status : 'REJECTED',
      cargo_id: cargoId, detail: data.detail ?? data.reason,
      candidates: data.candidates,
      validator: data.validator,
    }
  }, [result, workbenchSlot, binsWithCoords, packages, profileId, codes, rows, detectedCompany, confirmed])

  // Gate 4/5 + V3.6 Gate 1：确认候选由服务端重算。
  // 前端只提交「哪件货 + 哪个柜 + 目标位姿 + 方向」，不再拼 snapshot；
  // 服务端从权威 Plan 快照读货物尺寸/重量，自行推导支撑与层数，再跑独立 Validator。
  // 校验不通过时后端不写任何版本，这里只把原因显示出来。
  const handleConfirmPlacement = useCallback(async (
    cargoId: string, cand: NonNullable<DragCandidate['candidates']>[number]) => {
    if (!planRecord) return { ok: false, message: '请先运行求解并保存 AUTO_PLAN' }
    const operationId = (typeof crypto !== 'undefined' && 'randomUUID' in crypto)
      ? `op-${crypto.randomUUID()}`
      : `op-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    try {
      const rec = await confirmPlacement(planRecord.id, {
        operation_id: operationId,
        expected_plan_hash: planRecord.plan_hash,
        cargo_id: cargoId,
        slot: workbenchSlot,
        x: cand.x, y: cand.y, z: cand.z,
        rotated: Boolean(cand.rotated),
        note: `人工拖放补装 ${cargoId} → 柜${workbenchSlot + 1}（服务端重算并校验）`,
      })
      setPlanRecord(rec)
      const hist = await fetchV351History(v351CaseKey)
      setPlanHistory(hist.versions)
      setPlanDrafts((d) => [...d, {
        draft_id: rec.id, cargo_id: cargoId, slot: workbenchSlot,
      }])
      return {
        ok: true,
        message: `服务端已校验并生成 ${rec.state} ${rec.id.slice(0, 8)}`
          + `（Hash ${rec.plan_hash.slice(0, 12)}）`,
      }
    } catch (err) {
      // Gate 1R / N-4：拒绝原因来自结构化错误（code + hard/customer codes），
      // 不再只把一句 "服务端独立校验未通过" 丢给用户。
      return { ok: false, message: describeApiError(err) }
    }
  }, [planRecord, workbenchSlot, v351CaseKey])

  /**
   * 人工直接摆放：鼠标位置就是目标位姿，不再调用位置搜索。
   *
   * 仍然复用 `handleConfirmPlacement` → `confirmPlacement`，所以服务端会从
   * 权威 Plan 读货物、重算支撑并跑同一个 Validator；前端不拼 snapshot、不写
   * 正式数据。与算法寻位共用同一条提交链，只是候选来源不同。
   */
  const handleDropManual = useCallback(async (
    cargoId: string, at: [number, number, number],
    opts?: { rotated?: boolean; length_mm?: number; width_mm?: number },
  ): Promise<{ ok: boolean; message?: string }> => {
    const src = wbUnplacedPool.find((c) => c.cargo_id === cargoId)
    if (!src) return { ok: false, message: `${cargoId} 不在当前柜的未装货池里` }
    const rotated = Boolean(opts?.rotated)
    // 旋转后的占位尺寸由工作台传入（已按 90° 交换）；未旋转时用原始尺寸。
    // 服务端从权威快照重算支撑/层数，这里只声明朝向与占位，不拼 snapshot。
    return handleConfirmPlacement(cargoId, {
      x: Math.round(at[0]), y: Math.round(at[1]), z: Math.round(at[2]),
      length_mm: opts?.length_mm ?? src.length_mm,
      width_mm: opts?.width_mm ?? src.width_mm,
      height_mm: src.height_mm,
      rotated, tier: 0, distance_to_preferred_mm: 0,
    })
  }, [wbUnplacedPool, handleConfirmPlacement])

  /**
   * Gate 1R-A：把一个已落位货物搬到目标柜位/新位姿，由服务端原子写入。
   *
   * 与 confirm 分开是刻意的：confirm 是"这件还没被放进任何柜"，move 是"这件
   * 已经在某个柜里"。两者都读权威快照、都跑同一个 Validator，但 move 必须
   * 先从原柜移除再插入目标柜，否则会同时存在两份落位。
   */
  const handleMoveCargo = useCallback(async (args: {
    cargoId: string; toSlot: number; x: number; y: number; z: number; rotated: boolean
  }) => {
    if (!planRecord) return { ok: false, message: '请先运行求解并保存 AUTO_PLAN' }
    const fromSlot = liveBins.find((b) => (b.coords ?? []).some(
      (c) => c.cargo_id === args.cargoId))?.slot
    if (fromSlot === undefined) {
      return { ok: false, message: '该货物不在任何柜位中，无法移动（应使用落位确认）' }
    }
    const operationId = (typeof crypto !== 'undefined' && 'randomUUID' in crypto)
      ? `op-${crypto.randomUUID()}`
      : `op-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    try {
      const rec = await moveV351Placement(planRecord.id, {
        operation_id: operationId,
        expected_plan_hash: planRecord.plan_hash,
        cargo_id: args.cargoId,
        from_slot: fromSlot,
        to_slot: args.toSlot,
        x: args.x, y: args.y, z: args.z,
        rotated: args.rotated,
        note: `人工移动 ${args.cargoId}：柜${fromSlot + 1} → 柜${args.toSlot + 1}`
          + `（服务端重算支撑并独立校验）`,
      })
      setPlanRecord(rec)
      const hist = await fetchV351History(v351CaseKey)
      setPlanHistory(hist.versions)
      return {
        ok: true,
        message: `服务端已复核并生成 ${rec.state}（Hash ${rec.plan_hash.slice(0, 12)}）`,
      }
    } catch (err) {
      return { ok: false, message: describeApiError(err) }
    }
  }, [planRecord, liveBins, v351CaseKey])

  const proMassKg = coords.reduce((s, c) => s + Number(c.mass_kg ?? 0), 0)
  const proVolumeM3 = coords.reduce(
    (s, c) => s + Number(c.length_mm) * Number(c.width_mm) * Number(c.height_mm) / 1e9, 0)

  // Gate 6：两版报告只使用后端 CONFIRMED_PLAN 的快照/Hash/验证结论。
  const buildV351Frozen = useCallback(() => {
    if (!planRecord || planRecord.state !== 'CONFIRMED_PLAN') return {}
    return {
      plan_id: planRecord.id,
      plan_hash: planRecord.plan_hash,
      plan_snapshot: planRecord.snapshot,
      validation: planRecord.validation ?? {},
      rule_version: String(planRecord.snapshot?.rule_version ?? result?.rule_snapshot?.version ?? 'unknown'),
      container_version: String(planRecord.snapshot?.container_version ?? 'container_specs.py:_PROFILES'),
    }
  }, [planRecord, result])

  // UI V1：统一「报告与交付」弹层复用既有导出函数，不复制任何导出/冻结逻辑。
  useEffect(() => {
    if (!uiV1 || !onRegisterExportActions) return
    onRegisterExportActions({
      clientReport: () => {
        void downloadV351EngineeringReport(
          buildV351Frozen(), 'client', fileName, captureAll(), reportName)
      },
      internalReport: () => {
        void downloadV351EngineeringReport(
          buildV351Frozen(), 'internal', fileName, captureAll(), reportName)
      },
      guide: () => { void exportGuide() },
      fullLoadPdf: () => { void exportPdf() },
    })
  }, [uiV1, onRegisterExportActions, buildV351Frozen, captureAll, fileName, reportName, exportGuide, exportPdf])

  const applyPlan = useCallback((rec: V351PlanRecord) => {
    setPlanRecord(rec)
    setPlanDrafts((d) => [...d, { draft_id: rec.id }])
  }, [])

  // 上层只拿引用，不复制/改写快照；模式切换时据此接管同一份 Plan。
  useEffect(() => {
    onPlanChange?.(planRecord, workbenchSlot)
  }, [planRecord, workbenchSlot, onPlanChange])

  const refreshPlanHistory = useCallback(async (caseKey: string) => {
    const hist = await fetchV351History(caseKey)
    setPlanHistory(hist.versions)
  }, [])

  /**
   * Gate Z6：把选中的多方案候选载入为**当前工作方案**。
   *
   * 三件事必须同时做，否则会出现"页面显示方案 A、报告导出方案 B"：
   *  1. 把候选快照（服务端算出的 per_bin/coords/space）设为当前 result；
   *  2. 把柜位配置行改成候选的柜型组合，否则 3D 与导出的柜数与页面不符；
   *  3. 用候选自己的 result_id 建一条独立 AUTO_PLAN（append-only），
   *     使它与原方案并列而不覆盖。
   * 这里不写任何坐标：per_bin 全部来自服务端候选 payload。
   */
  const adoptCandidate = useCallback(async (cand: MultiPlanCandidate) => {
    if (!cand.payload) return
    const data = cand.payload as unknown as FullLoadResult
    const candCodes = cand.composition.codes
    const candSlots = candCodes.map((code) => (
      slots.find((s) => s.code === code) ?? { code, label: code, overrides: {} }))
    setError(null)
    setResult(data)
    setSelectedGroup(null)
    setPlanRecord(null)
    setPlanHistory([])
    setPlanDrafts([])
    setAppliedCandidateId(cand.candidate_id)
    // 让柜型/柜量输入区与候选一致：这是用户显式选择的结果，不是自动改配置。
    setLines(candCodes.map((code, index) => ({
      key: `cand-${index}-${code}`, value: code, count: 1,
    })))
    if (!professional) return
    const caseKey = `V351:${data.result_id}`
    try {
      // F-01: 与单次求解一致，只传 profile_id 提示，规则内容由服务端权威重载。
      const ruleProfileId = (data.rule_snapshot as unknown as
        { profile_id?: string } | undefined)?.profile_id ?? profileId
      const body = {
        case_key: caseKey,
        snapshot: v351SnapshotFromResult(data, {
          slots: candSlots, codes: candCodes, detectedCompany, professional, planDrafts: [],
        }),
        packages,
        slots: candSlots,
        algorithm: 'SIMPLE_PACKING_FULL_LOAD',
        solver_version: 'V3.5.1+Z6',
        rule_version: data.rule_snapshot?.version ?? 'unknown',
        profile_id: ruleProfileId,
        container_version: 'container_specs.py:_PROFILES',
        note: `多方案候选 ${cand.candidate_id ?? '—'}（${cand.composition.label}）自动方案（只读保留）`,
        parse_session_id: parseSessionId,
        edited_after_parse: editedAfterParse,
      }
      const auto = await createV351Plan(body)
      setPlanRecord(auto)
      setV351CaseKey(caseKey)
      await refreshPlanHistory(caseKey)
    } catch (err) {
      setError(`候选方案已载入，但正式 Plan 创建失败：${describeApiError(err)}`)
    }
  }, [slots, professional, detectedCompany, packages, parseSessionId,
      editedAfterParse, refreshPlanHistory, v351Snapshot])

  return (
    <div className="wb3-main__frame">
      {/* 顶部整宽条：模式统计。业务状态与按钮全部原样保留。 */}
      <div className="wb3-main__top">
      {professional && (
        <Card size="small" data-testid="v351-pro-header" style={{ marginBottom: 12,
          background: '#F8FAFC', border: '1px solid #D5DDE6' }}
          title={<Text strong>专业满载寻优 · 工作台</Text>}
          extra={<Tag color="blue">Shadow · 不影响基础装箱</Tag>}>
          {/* V3.7 质量门禁：结论必须当场说清楚，别让操作员在算法报错里找原因。 */}
          {qualityGate && qualityGate.verdict !== 'READY' && (
            <Alert
              data-testid="quality-gate-alert"
              type={qualityGate.verdict === 'BLOCKED' ? 'error' : 'warning'}
              showIcon
              style={{ marginBottom: 10 }}
              message={qualityGate.verdict === 'BLOCKED'
                ? '货物数据不完整，无法求解'
                : '可以求解，但结论有条件'}
              description={qualityGate.summary}
            />
          )}
          <Row gutter={[12, 10]} align="middle">
            <Col xs={24} md={6}>
              <div style={{ fontSize: 12, color: '#64748B' }}>求解策略</div>
              <Select data-testid="v351-pro-strategy" size="small" style={{ width: '100%' }}
                value={proStrategy} onChange={setProStrategy}
                options={[
                  { value: 'strict', label: '严格规则优先' },
                  { value: 'maxload', label: '满载优先（Shadow）' },
                  { value: 'exception', label: '逐件授权例外' },
                ]} />
            </Col>
            <Col xs={24} md={3}><div data-testid="v351-pro-placed"><Statistic
              title="已装 / 总件" value={coords.length} suffix={`/ ${packages.length}`} /></div></Col>
            <Col xs={24} md={3}><Statistic title="未装" value={unplaced.length} /></Col>
            <Col xs={24} md={4}><Statistic title="总 G.W.(kg)" precision={1} value={proMassKg} /></Col>
            <Col xs={24} md={4}><Statistic title="装入体积(m³)" precision={2} value={proVolumeM3} /></Col>
            <Col xs={24} md={4}>
              <div style={{ fontSize: 12, color: '#64748B' }}>Plan 状态</div>
              <Space size={4} wrap>
                <Tag data-testid="v351-plan-state" color={planRecord ? 'blue' : 'default'}>
                  {planRecord?.state ?? 'NO_PLAN'}
                </Tag>
                <Tag color="purple">rev {planRecord?.revision ?? 0}</Tag>
                <Tag color="red">未获出运资格</Tag>
              </Space>
            </Col>
          </Row>
          <Alert style={{ marginTop: 8 }} type="warning" showIcon
            message="策略选择仅作任务级标签；全局客户规则关闭数为 0，逐件例外须单独授权；VALIDATED 需员工显式确认，且不等于出运资格。" />
          <Space style={{ marginTop: 10 }} wrap>
            <Button data-testid="v351-plan-validate" size="small" loading={planBusy}
              disabled={!planRecord || !['AUTO_PLAN', 'DRAFT_PLAN'].includes(planRecord.state)}
              onClick={async () => {
                if (!planRecord) return
                setPlanBusy(true)
                try {
                  // Gate 1：校验结论由服务端独立 Validator 重算，前端不再上传结论。
                  const rec = await validateV351Plan(planRecord.id)
                  applyPlan(rec)
                  await refreshPlanHistory(v351CaseKey)
                } catch (e) { setError((e as Error).message) }
                finally { setPlanBusy(false) }
              }}>提交独立验证</Button>
            <Popconfirm title="确认将该 VALIDATED 方案转为正式方案？" okText="确认" cancelText="取消"
              onConfirm={async () => {
                if (!planRecord) return
                setPlanBusy(true)
                try {
                  const rec = await confirmV351Plan(planRecord.id, {
                    note: '员工在专业工作台显式确认',
                  })
                  applyPlan(rec)
                  await refreshPlanHistory(v351CaseKey)
                } catch (e) { setError((e as Error).message) }
                finally { setPlanBusy(false) }
              }}>
              <Button data-testid="v351-plan-confirm" size="small" loading={planBusy}
                disabled={planRecord?.state !== 'VALIDATED_PLAN'}>员工正式确认</Button>
            </Popconfirm>
            <Button data-testid="v351-plan-undo" size="small" loading={planBusy}
              disabled={!planRecord || planRecord.can_undo === false}
              onClick={async () => {
                if (!planRecord) return
                setPlanBusy(true)
                try {
                  const rec = await undoV351Plan(planRecord.id)
                  applyPlan(rec)
                  await refreshPlanHistory(v351CaseKey)
                } catch (e) { setError((e as Error).message) }
                finally { setPlanBusy(false) }
              }}>撤销</Button>
            <Button data-testid="v351-plan-redo" size="small" loading={planBusy}
              disabled={!planRecord || planRecord.can_redo !== true}
              onClick={async () => {
                if (!planRecord) return
                setPlanBusy(true)
                try {
                  const rec = await redoV351Plan(planRecord.id)
                  applyPlan(rec)
                  await refreshPlanHistory(v351CaseKey)
                } catch (e) { setError((e as Error).message) }
                finally { setPlanBusy(false) }
              }}>重做</Button>
            <Select data-testid="v351-plan-restore-select" size="small" style={{ width: 190 }}
              placeholder="选择历史版本" value={restoreTarget || undefined}
              onChange={setRestoreTarget}
              options={planHistory.map((v) => ({
                value: String(v.id ?? ''),
                label: `rev${v.revision ?? '?'} ${opLabel(v.op)} ${v.state ?? ''} ${String(v.plan_hash ?? '').slice(0, 8)}`,
              }))} />
            <Button data-testid="v351-plan-restore" size="small" loading={planBusy}
              disabled={!restoreTarget}
              onClick={async () => {
                setPlanBusy(true)
                try {
                  const rec = await restoreV351Plan(restoreTarget)
                  applyPlan(rec)
                  await refreshPlanHistory(v351CaseKey)
                } catch (e) { setError((e as Error).message) }
                finally { setPlanBusy(false) }
              }}>恢复</Button>
            <Button data-testid="v351-plan-archive" size="small" loading={planBusy}
              disabled={!planRecord || planRecord.state === 'ARCHIVED_PLAN'}
              onClick={async () => {
                if (!planRecord) return
                setPlanBusy(true)
                try {
                  const rec = await archiveV351Plan(planRecord.id)
                  applyPlan(rec)
                  await refreshPlanHistory(v351CaseKey)
                } catch (e) { setError((e as Error).message) }
                finally { setPlanBusy(false) }
              }}>归档</Button>
          </Space>
          <div style={{ marginTop: 10 }}>
            <ReportNameField
              value={reportName} onChange={setReportName}
              fallback="装柜工程报告_客户展示版"
              hint="两版工程报告与下面满载寻优共用这个名字"
              testId="v351-report-name" />
          </div>
          <Space style={{ marginTop: 10 }} wrap>
            <Button data-testid="v351-report-client" size="small"
              disabled={planRecord?.state !== 'CONFIRMED_PLAN'}
              onClick={async () => {
                setPdfLoading(true); setError(null)
                try {
                  await downloadV351EngineeringReport(
                    buildV351Frozen(), 'client', fileName, captureAll(), reportName)
                } catch (e) { setError((e as Error).message) }
                finally { setPdfLoading(false) }
              }}>导出 PDF 工程报告 · 客户展示版</Button>
            <Button data-testid="v351-report-internal" size="small"
              disabled={planRecord?.state !== 'CONFIRMED_PLAN'}
              onClick={async () => {
                setPdfLoading(true); setError(null)
                try {
                  await downloadV351EngineeringReport(
                    buildV351Frozen(), 'internal', fileName, captureAll(), reportName)
                } catch (e) { setError((e as Error).message) }
                finally { setPdfLoading(false) }
              }}>导出 PDF 工程报告 · 内部工程版</Button>
          </Space>
        </Card>
      )}
      </div>
      {/* UI V3.3：右侧属性栏宽度可拖拽，双击复位。业务状态与回调全部原样保留。 */}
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
      {/* 右侧属性栏：装箱配置 + 求解摘要 + Shadow 候选。业务状态与回调全部原样保留。 */}
      <div className="wb3-main__inspector">
      {/* UI V3.2 P0-01：唯一上下文 Inspector 插槽。三维工作台把对象信息/待放置/
          编辑卡 Portal 到这里，用户只需关注右侧一个属性区域；无选中时不渲染任何卡。 */}
      <div id="wb3-object-slot" data-testid="inspector-object-slot" />
      <Card size="small" className="sp-config-card"
        title={<Space size={8}><span>装箱配置</span>
          <Text type="secondary" style={{ fontSize: 11, fontWeight: 400 }}>装箱环境 · 装箱偏好</Text>
        </Space>}>
        <Row gutter={[12, 10]} align="middle">
          <Col xs={24} md={7}>
            <div className="sp-config-panel__title">装箱环境</div>
            <div><Text type="secondary" style={{ fontSize: 12 }}>客户规则档案</Text></div>
            <Select
              style={{ width: '100%' }}
              data-testid="full-load-profile-select"
              value={profileId}
              onChange={setProfileId}
              options={profiles.map((p) => ({
                value: p.profile_id,
                label: (
                  <Tooltip title={p.summary || p.scope}>
                    <span>{p.name} · v{p.version}</span>
                  </Tooltip>
                ),
              }))}
            />
            {currentProfile && (
              <Text type="secondary" style={{ fontSize: 11 }}>
                {currentProfile.rule_ids?.length
                  ? `${currentProfile.rule_ids.length} 条规则 · ${currentProfile.rule_ids.join(' / ')}`
                  : '无专用堆叠规则（按通用 25 kg 承托上限）'}
              </Text>
            )}
          </Col>
          <Col xs={24} md={11}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text type="secondary" style={{ fontSize: 12 }}>柜位清单（按顺序，可新增多行）</Text>
              <Space size={8}>
                <Button type="link" size="small" style={{ padding: 0 }} onClick={addLine}>
                  + 新增一行
                </Button>
                <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setLibOpen(true)}>
                  管理柜型库
                </Button>
              </Space>
            </div>
            <Space direction="vertical" size={4} style={{ width: '100%' }}>
              {lines.map((line, index) => {
                const spec = resolveLine(line.value, library)
                return (
                  <Row gutter={6} key={line.key} align="middle">
                    <Col flex="auto">
                      <Select
                        data-testid={`container-line-code-${index}`}
                        size="small" style={{ width: '100%' }}
                        value={line.value} onChange={(v) => updateLine(line.key, { value: v })}
                        options={containerOptions.length ? containerOptions
                          : containers.map((c) => ({ value: c.code, label: `${c.code} · ${c.name}` }))}
                        status={spec.valid ? undefined : 'error'}
                        // 两条来源都空时，下拉只剩默认那一行 40GP，点开还没有任何
                        // 选项——看上去像"只能装 40GP"。明确禁用并说清原因。
                        disabled={!containerOptions.length && !containers.length}
                        notFoundContent={containerOptions.length || containers.length
                          ? undefined : '柜型清单未加载'}
                      />
                    </Col>
                    <Col flex="72px">
                      <Select data-testid={`container-line-count-${index}`}
                        size="small" style={{ width: '100%' }} value={line.count}
                        onChange={(v) => updateLine(line.key, { count: Number(v) || 1 })}
                        options={COUNT_OPTIONS} />
                    </Col>
                    <Col flex="30px">
                      <Tooltip title={index === 0 ? '至少保留一行' : '删除此行'}>
                        <Button type="text" size="small" danger disabled={lines.length <= 1}
                          onClick={() => removeLine(line.key)}>删</Button>
                      </Tooltip>
                    </Col>
                  </Row>
                )
              })}
            </Space>
            {!linesValid && (
              <Text type="danger" style={{ fontSize: 11, display: 'block' }}>
                存在已失效的自定义柜型，请重新选择或到柜型库恢复
              </Text>
            )}
            <Text type="secondary" style={{ fontSize: 11, display: 'block' }}>
              共 {slots.length} 个柜位 · {lines.map((l) =>
                `${resolveLine(l.value, library).label}×${l.count}`).join(' + ')}
            </Text>
          </Col>
          <Col xs={24} md={9}>
            <Space direction="vertical" size={4} style={{ width: '100%' }}>
              {!uiV1 && (
                <Button type="primary" loading={loading} disabled={!packages.length || !codes.length || !linesValid}
                  onClick={() => { void run() }}>
                  运行满载寻优
                </Button>
              )}
              {!uiV1 && (
                <Tooltip title="接管当前柜位的正式快照到共享三维草稿；不会写回 Plan，提交须经 Validator 与人工确认">
                  <Button data-testid="full-load-shared-lab-open" size="small" disabled={!planRecord}
                    onClick={() => { if (planRecord) onOpenSharedAdjustment?.(planRecord, workbenchSlot) }}>
                    进入共享三维调整
                  </Button>
                </Tooltip>
              )}
              <div className="sp-config-panel__title" style={{ marginTop: 2 }}>装箱偏好</div>
              <div>
                <Switch size="small" checked={sameNameFirst} onChange={setSameNameFirst} />
                <Text style={{ fontSize: 11, marginLeft: 8 }}>
                  同箱同品名优先，同名货优先叠放
                </Text>
              </div>
              <div>
                <Switch size="small" checked={oddGroups} onChange={setOddGroups} />
                <Text style={{ fontSize: 11, marginLeft: 8 }}>
                  三件垛 / 落单消化（奇数件配平，不改客户规则）
                </Text>
              </div>
              <Text type="secondary" style={{ fontSize: 11 }}>
                求解策略（严格 / 满载 / 例外）见专业工作台区 · 不改正式方案 · 搜索预算 35s
              </Text>
            </Space>
          </Col>
        </Row>
        {detectedCompany && profileId !== 'generic' && (
          <Alert style={{ marginTop: 10 }} type="warning" showIcon
            message={`上传识别客户为「${detectedCompany}」，所选为「${currentProfile?.name ?? profileId}」`}
            description="本次为手动指定规则，不会把上传资料改成该客户数据。请先核对规则后勾选确认。"
            action={
              <Button size="small" type={confirmed ? 'primary' : 'default'}
                onClick={() => setConfirmed((v) => !v)}>
                {confirmed ? '已确认' : '确认继续'}
              </Button>
            }
          />
        )}
        {error && <Alert style={{ marginTop: 10 }} type="error" showIcon message={error} />}
      </Card>

      {/* Gate Z6：多方案比较。只在专业模式下出现；它自己不改 Plan，
          选中后走 adoptCandidate → 既有正式 Plan 流程。 */}
      {professional && (
        <MultiPlanCompare
          packages={packages}
          fixedCodes={codes}
          allowedOptions={(library?.builtins ?? []).map((b) => ({ code: b.code, name: b.name }))}
          profileId={profileId}
          detectedCompany={detectedCompany}
          confirmed={confirmed}
          rows={rows ?? []}
          appliedId={appliedCandidateId}
          onApply={adoptCandidate}
        />
      )}

      {result && !result.stopped && (
        <>
          <Card size="small" style={{ marginTop: 12 }}
            title={<Text strong>求解摘要</Text>}
            extra={<Space size={4}>
              <Button size="small" loading={pdfLoading} onClick={() => { void exportGuide() }}>
                导出装柜指导
              </Button>
              <Button size="small" type="primary" loading={pdfLoading}
                data-testid="full-load-export-pdf"
                onClick={() => { void exportPdf() }}>
                导出 PDF 报告
              </Button>
            </Space>}>
            <div style={{ marginBottom: 10 }}>
              <ReportNameField
                value={reportName} onChange={setReportName}
                fallback={`满载寻优_${result.result_id || 'report'}`}
                hint="导出装柜指导与 PDF 报告都按这个名字存"
                testId="full-load-report-name" />
            </div>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="规则档案">{result.profile.name}</Descriptions.Item>
              <Descriptions.Item label="规则版本">{result.rule_snapshot.version}</Descriptions.Item>
              <Descriptions.Item label="规则SHA256">
                {result.rule_snapshot.sha256?.slice(0, 16) ?? '通用规则'}
              </Descriptions.Item>
              <Descriptions.Item label="装入 / 总数">
                {result.result.placed} / {result.result.total}
                <Text type={result.result.placed < result.result.total ? 'warning' : 'success'}>
                  {` （未装 ${result.result.total - result.result.placed}）`}
                </Text>
              </Descriptions.Item>
              <Descriptions.Item label="装入体积">{result.result.occupy_m3} m³</Descriptions.Item>
              <Descriptions.Item label="规划总重(kg)">
                {result.result.total_mass_kg?.toFixed(1) ?? '—'}
              </Descriptions.Item>
              <Descriptions.Item label="硬规则违规">{result.result.violations}</Descriptions.Item>
              <Descriptions.Item label="可出运">
                <Tag color={result.delivery_eligible ? 'green' : 'red'}>
                  {result.delivery_eligible ? '是' : '否（Shadow）'}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="柜型柜量">
                {slots.map((s, i) => `${i + 1}:${s.label}`).join(' + ')}
              </Descriptions.Item>
              <Descriptions.Item label="耗时">{result.elapsed_seconds}s</Descriptions.Item>
            </Descriptions>
            {mismatch && (
              <Alert style={{ marginTop: 8 }} type="warning" showIcon message={mismatch.message} />
            )}
            {currentProfile?.summary && (
              <Paragraph type="secondary" style={{ fontSize: 11, marginTop: 8, marginBottom: 0 }}>
                规则说明：{currentProfile.summary}
              </Paragraph>
            )}
          </Card>

          {/* Gate 10：多策略 Shadow 候选。只做并列对比，不改变上面 production 的结论，
              也不写 Plan。候选按"配垛组不拆"分区：严格候选在上，拆组候选单独提示。 */}
          {result.shadow?.enabled && !result.shadow.failed && (
            <Card size="small" style={{ marginTop: 12 }}
              data-testid="gate10-shadow-card"
              title={
                <Space size={8}>
                  <span>多策略候选（Shadow）</span>
                  <Tag color="blue">
                    {(result.shadow.portfolio_candidates ?? []).length} 条
                  </Tag>
                  <Tag color="default">{result.shadow.elapsed_seconds ?? 0}s</Tag>
                </Space>
              }>
              <Alert
                type="info" showIcon style={{ marginBottom: 10 }}
                message="并列对比，不覆盖生产结果"
                description={
                  <span style={{ fontSize: 12 }}>
                    「生产结果」仍是本面板上方那份；下面只是同一批货在别的搜索控制下算出的
                    候选，都没有写入正式 Plan。带 <Tag color="volcano">拆组</Tag> 的候选把
                    配垛组拆到了不同柜，只作对照，不宜作为优选方案。
                  </span>
                }
              />
              {(() => {
                const cands = result.shadow.portfolio_candidates ?? []
                const strict = cands.filter((c) => c.integrity !== 'GROUP_SPLIT')
                const split = cands.filter((c) => c.integrity === 'GROUP_SPLIT')
                const base = result.shadow.baseline_result
                const columns: ColumnsType<(typeof cands)[number]> = [
                  {
                    title: '策略', dataIndex: 'strategy_id', width: 230,
                    render: (v: string, row) => (
                      <Space direction="vertical" size={0}>
                        <Text style={{ fontSize: 12 }}>{v}</Text>
                        <Text type="secondary" style={{ fontSize: 11 }}>
                          {row.slot_mode === 'production'
                            ? '生产口径'
                            : `seed=${row.seed ?? '默认'} · ${row.slot_mode} · ${
                              row.allocation_source === 'package_level' ? '件级分配' : '组级分配'}${
                              row.fill_mode === 'largest_first' ? ' · 大柜优先' : ''}`}
                        </Text>
                      </Space>
                    ),
                  },
                  {
                    title: '装入', width: 96,
                    render: (_, row) => (
                      <Text strong={row.placed > (base?.placed ?? 0)}
                        type={row.placed > (base?.placed ?? 0) ? 'success' : undefined}>
                        {row.placed}/{row.total}
                      </Text>
                    ),
                  },
                  {
                    title: '各柜件数', width: 110,
                    render: (_, row) => row.per_bin.map((b) => b.placed).join(' / '),
                  },
                  {
                    title: '最低柜利用率', width: 120,
                    render: (_, row) => (row.lowest_utilization == null
                      ? '—'
                      : `${(row.lowest_utilization * 100).toFixed(2)}%`),
                  },
                  {
                    title: '体积 m³', width: 90,
                    render: (_, row) => row.volume_m3?.toFixed(2),
                  },
                  {
                    title: '校验', width: 190,
                    render: (_, row) => (
                      <Space size={4} wrap>
                        {row.integrity === 'GROUP_SPLIT'
                          ? <Tag color="volcano">拆组 {row.group_integrity?.split_count}</Tag>
                          : <Tag color="green">组完整</Tag>}
                        {row.blocking_violations > 0
                          ? <Tag color="orange">blocking {row.blocking_violations}</Tag>
                          : null}
                        {row.hard_error_codes?.length
                          ? <Tag color="red">硬错 {row.hard_error_codes.length}</Tag>
                          : null}
                        <Tag color={row.delivery_eligible ? 'green' : 'default'}>
                          {row.delivery_eligible ? '可出运' : '不可出运'}
                        </Tag>
                      </Space>
                    ),
                  },
                  {
                    title: '未装原因', width: 220,
                    render: (_, row) => (row.unplaced_detail?.length
                      ? row.unplaced_detail.slice(0, 2).map((u) => (
                        <div key={u.cargo_id} style={{ fontSize: 11 }}>
                          {u.cargo_id}：{u.reason ?? u.code ?? '未给原因'}
                        </div>
                      ))
                      : <Text type="secondary" style={{ fontSize: 11 }}>无</Text>),
                  },
                ]
                return (
                  <>
                    <Table
                      size="small" rowKey="strategy_id" pagination={false}
                      dataSource={strict} columns={columns}
                      data-testid="gate10-shadow-table"
                      locale={{ emptyText: '本次没有任何严格候选（组级策略都与生产结果同一布局）' }}
                    />
                    {split.length > 0 && (
                      <Alert
                        type="warning" showIcon style={{ marginTop: 10 }}
                        data-testid="gate10-shadow-split-alert"
                        message={`另有 ${split.length} 条候选把配垛组拆到了不同柜（不入优选）`}
                        description={
                          <div style={{ fontSize: 12 }}>
                            {split.map((c) => (
                              <div key={c.strategy_id}>
                                {c.strategy_id}：{c.placed}/{c.total} 件，拆开
                                {' '}{c.group_integrity?.split_count} 组（
                                {(c.group_integrity?.split_groups ?? [])
                                  .map((g) => g.cargo_ids.join('+')).join('、')}）
                              </div>
                            ))}
                          </div>
                        }
                      />
                    )}
                    <Paragraph type="secondary" style={{ fontSize: 11, marginTop: 8, marginBottom: 0 }}>
                      说明：件数高不等于方案更好。拆组会破坏整组不可拆的配垛前提；
                      本面板的"生产结果"与正式 Plan 均未被这些候选改动。
                    </Paragraph>
                  </>
                )
              })()}
            </Card>
          )}

          {result.shadow?.failed && (
            <Alert
              data-testid="gate10-shadow-failed"
              style={{ marginTop: 12 }} type="warning" showIcon
              message="多策略候选未完成（生产结果不受影响）"
              description={result.shadow.reason}
            />
          )}
        </>
      )}
      </div>
      {/* 中央三维舞台：页面视觉中心，业务坐标与交互完全原样保留。 */}
      <div className="wb3-main__stage">
      {result && !result.stopped && (
        <>
          <Card size="small" style={{ marginTop: 12 }} className="sp-3d-stage"
            title="3D 装载观察与编辑工作台"
            extra={
              <Space size={6}>
                <Text type="secondary" style={{ fontSize: 11 }}>未装货放置</Text>
                <span data-testid="workbench-manual-place-switch">
                  <Switch size="small" checked={manualPlace}
                    onChange={(v) => setManualPlace(Boolean(v))}
                    checkedChildren="人工直摆" unCheckedChildren="算法寻位" />
                </span>
              </Space>
            }>
            {/* 三柜汇总栏：总装载 / 剩余 / 总体积；纯展示，不触发求解 */}
            {result.result.per_bin.length > 1 && (
              <Row gutter={16} style={{ marginBottom: 10, padding: '8px 12px',
                background: '#f5f7fa', borderRadius: 6 }}>
                <Col span={8}>
                  <Statistic title="总装载件数" value={result.result.placed}
                    suffix={`/ ${result.result.total}`} valueStyle={{ fontSize: 18 }} />
                </Col>
                <Col span={8}>
                  <Statistic title="未装件数" value={
                    result.result.per_bin.reduce((n, b) => n + (b.unplaced?.length ?? 0), 0)}
                    valueStyle={{ fontSize: 18, color: '#cf1322' }} />
                </Col>
                <Col span={8}>
                  <Statistic title="已装体积 m³" value={
                    Number(result.space?.totals?.occupied_cargo_volume_m3 ?? 0).toFixed(2)}
                    valueStyle={{ fontSize: 18 }} />
                </Col>
              </Row>
            )}
            {/* Gate 3：柜位页签（原为下拉框）。切换只改前端 workbenchSlot，
                不重新求解、不改坐标、不改 Plan ID/Hash。 */}
            <Tabs
              size="small"
              activeKey={String(workbenchSlot)}
              onChange={(k) => setWorkbenchSlot(Number(k))}
              items={binsWithCoords.map((b) => {
                const slotInfo = spaceBins.find((s) => s.slot === b.slot)
                const placedCount = (b.coords ?? []).length
                const remain = b.unplaced?.length ?? 0
                const metrics: Record<string, unknown> =
                  (slotInfo?.metrics as Record<string, unknown> | undefined) ?? {}
                const vol = Number(
                  metrics.occupied_cargo_volume_m3 ?? metrics.occupied_m3 ?? 0)
                const mass = (b.coords ?? []).reduce((m, c: any) =>
                  m + Number(c.mass_kg ?? 0), 0)
                const util = metrics.volume_utilization ?? metrics.utilization
                return {
                  key: String(b.slot),
                  label: `柜 ${b.slot + 1}（已装 ${placedCount} / ${placedCount + remain}）`,
                  children: (
                    <div data-testid={`cabinet-tab-${b.slot}`}>
                      <div style={{ fontSize: 11, color: '#64748b', marginBottom: 6 }}>
                        {slots[b.slot]?.label ?? codes[b.slot] ?? ''}
                        {' · '}剩余 {remain} 件
                        {' · '}已装体积 {vol.toFixed(2)} m³
                        {' · '}重量 {mass.toFixed(1)} kg
                        {util != null && ` · 利用率 ${(Number(util) * 100).toFixed(1)}%`}
                      </div>
                      {wbPlacements.length ? (
                        <Card size="small" data-testid="full-load-unified-scene-notice"
                          bodyStyle={{ padding: 12 }}>
                          <Alert type="info" showIcon
                            message="三维观察/调整已统一到页面上方「唯一正式三维场景」"
                            description="本区保留柜位统计与未装明细；拖拽、人工直摆、旋转、暂存、重力落位与人工确认统一在唯一三维场景进行，合法性仍以服务端 Validator 为准。"
                            style={{ marginBottom: 8 }} />
                          <Button size="small" type="primary"
                            data-testid="full-load-open-unified-scene"
                            onClick={() => { if (planRecord) onOpenSharedAdjustment?.(planRecord, workbenchSlot) }}>
                            在统一三维场景中打开当前柜位
                          </Button>
                        </Card>
                      ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该柜位无落位数据" />}
                    </div>
                  ),
                }
              })}
            />
          </Card>
        </>
      )}
      </div>
      {/* 高级数据与工程诊断：收纳到独立数据区，工作台视图不挤占三维面积。 */}
      <div className="wb3-main__data">
      {result && !result.stopped && (
        <>
          {/* UI V3.1 P1-02：面向货代操作人员的交付摘要——先回答「装了几件、什么柜、多重、
              多少方、有没有未装、能不能确认」，工程诊断表折叠在下方。读现有数据，零新增数据源。 */}
          <Card size="small" className="sp-data-long" title="方案摘要" style={{ marginTop: 12 }}
            data-testid="sp-delivery-summary">
            <Row gutter={[12, 10]}>
              <Col xs={12} sm={8} md={6}><Statistic title="柜型 / 柜数"
                value={slots.length ? `${slots[0]?.label ?? codes[0] ?? '—'}` : '—'}
                suffix={`/ ${slots.length} 柜`} /></Col>
              <Col xs={12} sm={8} md={5}><Statistic title="已装 / 总件"
                value={coords.length} suffix={`/ ${packages.length}`} /></Col>
              <Col xs={12} sm={8} md={5}><Statistic title="未装件数"
                value={unplaced.length} valueStyle={{ color: unplaced.length ? '#cf1322' : '#3f8600' }} /></Col>
              <Col xs={12} sm={8} md={4}><Statistic title="总重量(kg)" precision={1} value={proMassKg} /></Col>
              <Col xs={12} sm={8} md={4}><Statistic title="总体积(m³)" precision={2} value={proVolumeM3} /></Col>
            </Row>
            <Alert style={{ marginTop: 10 }} type={unplaced.length ? 'warning' : 'success'} showIcon
              message={unplaced.length
                ? `本方案已装 ${coords.length} 件，仍有 ${unplaced.length} 件未装入`
                : `本方案 ${packages.length} 件全部装入`}
              description="这份摘要反映当前求解结果；能否正式出运须以权威校验结论为准，工程诊断明细见下方。" />
          </Card>
          <Card size="small" className="sp-data-long" title="多柜分配与占用" style={{ marginTop: 12 }}>
            <Table
              size="small" rowKey="slot" pagination={false}
              dataSource={result.result.per_bin}
              columns={[
                { title: '柜位', dataIndex: 'slot', width: 60 },
                { title: '柜型', key: 'code', width: 90,
                  render: (_, b) => slots[b.slot]?.label ?? codes[b.slot] ?? '—' },
                { title: '装入 / 本柜件数', key: 'count', width: 130,
                  render: (_, b) => `${b.placed} / ${b.count}` },
                { title: '体积(m³)', dataIndex: 'volume_m3', width: 90 },
                { title: '未装', key: 'unplaced', width: 80,
                  render: (_, b) => (b.unplaced?.length ?? 0) || '—' },
                { title: '硬错误', key: 'hard', width: 80,
                  render: (_, b) => (b.hard_errors?.length ?? 0) || '—' },
                { title: '客户规则错误', key: 'cust',
                  render: (_, b) => b.customer_errors?.join(' / ') || '—' },
              ]}
            />
          </Card>

          <Card size="small" className="sp-data-long" style={{ marginTop: 12 }}
            title="空间利用率与连续剩余空间"
            extra={<Text type="secondary" style={{ fontSize: 11 }}>
              {result.space?.note}
            </Text>}>
            <Descriptions size="small" column={4} bordered style={{ marginBottom: 10 }}>
              <Descriptions.Item label="总柜内容积">
                {result.space?.totals?.container_volume_m3 ?? '—'} m³
              </Descriptions.Item>
              <Descriptions.Item label="货物占用">
                {result.space?.totals?.occupied_cargo_volume_m3 ?? '—'} m³
              </Descriptions.Item>
              <Descriptions.Item label="连续剩余（互斥）">
                {result.space?.totals?.residual_volume_m3 ?? '—'} m³
              </Descriptions.Item>
              <Descriptions.Item label="总体积利用率">
                {result.space?.totals?.volume_utilization ?? '—'}
              </Descriptions.Item>
            </Descriptions>
            <Table size="small" rowKey="slot" pagination={false} dataSource={spaceBins}
              columns={[
                { title: '柜位', dataIndex: 'slot', width: 56 },
                { title: '柜型', dataIndex: 'container_code', width: 72 },
                { title: '体积利用率', key: 'util', width: 100,
                  render: (_, b) => String(b.metrics?.volume_utilization ?? '—') },
                { title: '剩余体积(m³)', key: 'residual', width: 110,
                  render: (_, b) => String(b.metrics?.residual_volume_m3 ?? '—') },
                { title: '连续空腔数', dataIndex: 'envelope_count', width: 96 },
                { title: '最大空腔(m³)', key: 'biggest', width: 110,
                  render: (_, b) => {
                    const boxes = b.continuous_empty_boxes ?? []
                    return boxes.length
                      ? Math.max(...boxes.map((x) => Number(x.volume_m3) || 0)).toFixed(3)
                      : '—'
                  } },
                { title: '分析错误', key: 'err',
                  render: (_, b) => b.errors?.join('；') || '—' },
              ]} />
            <Paragraph strong style={{ marginTop: 12, marginBottom: 4 }}>
              最大连续空余长方体（按体积降序，候选可重叠、不可相加）
            </Paragraph>
            <Table size="small" rowKey="key" pagination={{ pageSize: 10 }}
              dataSource={emptyBoxes}
              columns={[
                { title: '柜位', dataIndex: 'slot', width: 56 },
                { title: '空腔ID', dataIndex: 'envelope_id', width: 80 },
                { title: '起点 X/Y/Z (mm)', key: 'origin', width: 170,
                  render: (_, b) => `${b.x_mm?.toFixed(0)} / ${b.y_mm?.toFixed(0)} / ${b.z_mm?.toFixed(0)}` },
                { title: '长×宽×高 (mm)', key: 'dims', width: 180,
                  render: (_, b) => `${b.length_mm?.toFixed(0)}×${b.width_mm?.toFixed(0)}×${b.height_mm?.toFixed(0)}` },
                { title: '体积(m³)', key: 'volume', width: 90,
                  render: (_, b) => Number(b.volume_m3 ?? 0).toFixed(3) },
              ]} />
            <Paragraph strong style={{ marginTop: 12, marginBottom: 4 }}>
              未装货物几何试放（仅空腔几何，不是 Solver 落位，也不是承压结论）
            </Paragraph>
            {fitItems.length ? (
              <Table size="small" rowKey="key" pagination={false} dataSource={fitItems}
                columns={[
                  { title: '柜位', dataIndex: 'slot', width: 56 },
                  { title: '件号', dataIndex: 'cargo_id', width: 110 },
                  { title: '空腔', key: 'env', width: 80,
                    render: (_, f) => f.best?.envelope_id ?? '—' },
                  { title: '试放起点(mm)', key: 'pos', width: 170,
                    render: (_, f) => f.best
                      ? `${f.best.x_mm?.toFixed(0)} / ${f.best.y_mm?.toFixed(0)} / ${f.best.z_mm?.toFixed(0)}`
                      : '无可放空腔' },
                  { title: '候选数', dataIndex: 'matched_envelope_count', width: 80 },
                  { title: '性质', dataIndex: 'status', width: 150 },
                ]} />
            ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无未装货物或无可用空腔" />}
          </Card>

          <Card size="small" className="sp-data-long" style={{ marginTop: 12 }}
            title={`逐件搭配（${arrangementItems.length} 件）`}
            extra={<Text type="secondary" style={{ fontSize: 11 }}>
              同箱同名 {result.result.cohesion?.same_bin_name_pairs ?? 0} 对 ·
              同名叠放 {result.result.cohesion?.same_name_stack_pairs ?? 0} 对 ·
              跨柜拆散 {result.result.cohesion?.split_name_count ?? 0} 个品名
            </Text>}>
            <Table size="small" rowKey={(r) => `${r.slot}-${r.cargo_id}`}
              pagination={{ pageSize: 30 }} dataSource={arrangementItems}
              columns={[
                { title: '柜位', dataIndex: 'slot', width: 56 },
                { title: '件号', dataIndex: 'cargo_id', width: 104 },
                { title: '品名', dataIndex: 'cargo_name', width: 150 },
                { title: '垛ID', dataIndex: 'stack_id', width: 130 },
                { title: '层/位', key: 'layer', width: 70,
                  render: (_, r) => `${r.stack_layers}/${r.position_in_stack ?? '—'}` },
                { title: '坐标 X/Y/Z', key: 'xyz', width: 150,
                  render: (_, r) => `${r.x?.toFixed(0)}/${r.y?.toFixed(0)}/${r.z?.toFixed(0)}` },
                { title: '承托件', key: 'support', width: 120,
                  render: (_, r) => r.support_below?.join(', ') || '地面' },
                { title: '同名同柜', dataIndex: 'same_name_in_bin', width: 86 },
                { title: '同名叠放', key: 'stacked', width: 86,
                  render: (_, r) => r.stacked_with_same_name
                    ? <Tag color="green">是</Tag> : <Tag>否</Tag> },
                { title: '例外', key: 'exc',
                  render: (_, r) => r.exception_codes?.length
                    ? r.exception_codes.map((c) => <Tag key={c} color="orange">{c}</Tag>)
                    : '—' },
              ]} scroll={{ x: 1100 }} />
          </Card>

          <Card size="small" className="sp-data-long" style={{ marginTop: 12 }}
            title={`例外：违反规则但已落位（${ruleExceptions.length} 条）`}>
            {ruleExceptions.length ? (
              <Table size="small" rowKey={(r) => `${r.slot}-${r.cargo_id}-${r.code}`}
                pagination={{ pageSize: 20 }} dataSource={ruleExceptions}
                columns={[
                  { title: '代码', dataIndex: 'code', width: 210 },
                  { title: '件号', dataIndex: 'cargo_id', width: 110 },
                  { title: '柜位', dataIndex: 'slot', width: 60 },
                  { title: '说明', dataIndex: 'message' },
                ]} />
            ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未检出规则违规落位" />}
            <Paragraph strong style={{ marginTop: 12, marginBottom: 4 }}>
              排版偏好偏差（{prefExceptions.length} 条：同色同柜 / 同名同箱 / 同名叠放）
            </Paragraph>
            <Table size="small" rowKey={(r) => `${r.slot}-${r.cargo_id}-${r.code}`}
              pagination={{ pageSize: 20 }} dataSource={prefExceptions}
              columns={[
                { title: '代码', dataIndex: 'code', width: 220 },
                { title: '件号', dataIndex: 'cargo_id', width: 110 },
                { title: '柜位', dataIndex: 'slot', width: 60 },
                { title: '说明', dataIndex: 'message' },
              ]} />
          </Card>

          <Card size="small" className="sp-data-long" title={`未装货物（${unplaced.length} 件）`} style={{ marginTop: 12 }}>
            {unplaced.length ? (
              <Table size="small" rowKey="key" pagination={false} dataSource={unplaced}
                columns={[
                  { title: '柜位', dataIndex: 'slot', width: 60 },
                  { title: '货物', dataIndex: 'cargo_id', width: 100 },
                  { title: '失败原因', dataIndex: 'reason' },
                ]} />
            ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="全部装入" />}
          </Card>

          <Card size="small" className="sp-data-long" title="逐件落位坐标（Solver 实际结果）" style={{ marginTop: 12 }}>
            <Table size="small" rowKey="key" pagination={{ pageSize: 30 }} dataSource={coords}
              columns={coordColumns} scroll={{ y: 360 }} />
          </Card>

          <Card size="small" className="sp-data-long" title="柜内俯视图（按实际坐标）" style={{ marginTop: 12 }}>
            <Row gutter={[12, 12]}>
              {binsWithCoords.map((b) => (
                <Col xs={24} md={12} key={b.slot}>
                  <Text strong>{`柜位 ${b.slot} · ${slots[b.slot]?.label ?? codes[b.slot] ?? ''}`}</Text>
                  <FloorPlan bins={[b]} />
                </Col>
              ))}
            </Row>
          </Card>

          <Card size="small" className="sp-data-long" title="堆叠关系明细（点击行查看承托链）" style={{ marginTop: 12 }}>
            <Table
              size="small" rowKey="stack_group_id" pagination={false}
              dataSource={result.combos.groups}
              columns={groupColumns}
              onRow={(record) => ({
                onClick: () => setSelectedGroup(record.stack_group_id),
                style: { cursor: 'pointer' },
              })}
            />
            {activeGroup && (
              <div style={{ marginTop: 12 }}>
                <Paragraph strong>
                  堆叠组 {activeGroup.stack_group_id} · 逐件承托关系（高亮此组）
                </Paragraph>
                {activeGroup.failures?.length > 0 && (
                  <Alert type="warning" showIcon style={{ marginBottom: 8 }}
                    message={activeGroup.failures.join('；')} />
                )}
                <Table size="small" rowKey="cargo_id" pagination={false}
                  dataSource={activeGroup.members} columns={memberColumns} />
              </div>
            )}
          </Card>

          <Collapse ghost style={{ marginTop: 12 }}
            items={[{
              key: 'search-debug',
              label: <Text type="secondary" style={{ fontSize: 12 }}>工程诊断 · 搜索过程（仅供排障，非交付内容）</Text>,
              children: (
                <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap', margin: 0 }}>
                  {JSON.stringify(result.allocation.search_report, null, 2)}
                </pre>
              ),
            }]} />

          {result.combos.singles.length > 0 && (
            <Alert style={{ marginTop: 12 }} type="warning" showIcon
              message={`${result.combos.singles.length} 件无可配对货（规则配对失败，不等于未装）`}
              description={result.combos.singles.join(', ')} />
          )}
        </>
      )}
      </div>
      {/* 求解失败 / 尚未识别到货物：中央舞台内的空状态与错误反馈。 */}
      <div className="wb3-main__stage wb3-main__stage--notice">
      {result?.stopped && (
        <Alert style={{ marginTop: 12 }} type="error" showIcon
          message={result.reason ?? '未生成方案'}
          description={result.warnings?.map((w) => w.message).join('；')} />
      )}
      {!result && !packages.length && (
        <Alert style={{ marginTop: 12 }} type="info" showIcon
          message="尚未识别到货物"
          description="请在上方上传 Excel 箱单并确认名称/尺寸/毛重/数量四列，然后运行满载寻优。" />
      )}
      </div>
      {fileName && (
        <Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 8 }}>
          当前箱单：{fileName} · 识别到 {packages.length} 件
        </Text>
      )}

      <Modal
        open={libOpen} title="柜型管理库" width={880}
        onCancel={() => setLibOpen(false)}
        footer={<Button onClick={() => setLibOpen(false)}>关闭</Button>}
      >
        <Alert type="info" showIcon style={{ marginBottom: 10 }}
          message="内置标准柜型是系统唯一权威规格，只读不可改。"
          description="自定义柜型以内置柜型为基座，仅覆盖填写的字段；覆盖值作为逐柜 user_override 传入求解器并记录在方案快照中。" />
        {libError && <Alert type="error" showIcon style={{ marginBottom: 10 }} message={libError} />}
        <Paragraph strong>内置柜型（只读）</Paragraph>
        <Table size="small" rowKey="code" pagination={false} dataSource={library?.builtins ?? []}
          columns={[
            { title: '柜型', dataIndex: 'code', width: 70 },
            { title: '名称', dataIndex: 'name' },
            { title: '内长', dataIndex: 'internal_length_mm', width: 78, render: (v: number) => `${v}mm` },
            { title: '内宽', dataIndex: 'internal_width_mm', width: 78, render: (v: number) => `${v}mm` },
            { title: '内高', dataIndex: 'internal_height_mm', width: 78, render: (v: number) => `${v}mm` },
            { title: '门高', dataIndex: 'door_height_mm', width: 78, render: (v: number) => `${v}mm` },
            { title: '载重', dataIndex: 'max_payload_kg', width: 88, render: (v: number) => `${v}kg` },
          ]} />
        <div style={{ marginTop: 14, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Paragraph strong style={{ marginBottom: 0 }}>自定义柜型（可编辑）</Paragraph>
          <Button size="small" type="primary" onClick={openNewDraft}>+ 新增柜型</Button>
        </div>
        <Table size="small" rowKey="id" pagination={false} style={{ marginTop: 6 }}
          dataSource={library?.customs ?? []}
          locale={{ emptyText: '尚未建立自定义柜型' }}
          columns={[
            { title: '名称', dataIndex: 'name' },
            { title: '基于柜型', dataIndex: 'code', width: 90 },
            {
              title: '实际规格', key: 'spec',
              render: (_, c: ContainerLibraryItem) => LIB_FIELDS
                .filter((f) => c.overrides?.[f.key] != null && c.resolved?.[f.key] != null)
                .map((f) => `${f.label} ${c.resolved?.[f.key]}${f.unit}`).join(' / ')
                || '全部沿用内置规格',
            },
            {
              title: '操作', key: 'op', width: 130,
              render: (_, c: ContainerLibraryItem) => (
                <Space size={2}>
                  <Button size="small" type="link" onClick={() => setDraft(c)}>编辑</Button>
                  <Popconfirm title="删除该柜型？使用它的柜位行会自动切回 20GP。"
                    onConfirm={() => { void deleteCustom(c.id) }}>
                    <Button size="small" type="link" danger>删除</Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]} />
      </Modal>

      <Modal
        open={!!draft}
        title={(library?.customs ?? []).some((c) => c.id === draft?.id) ? '编辑自定义柜型' : '新增自定义柜型'}
        width={560} confirmLoading={savingLib}
        onCancel={() => setDraft(null)}
        footer={[
          <Button key="cancel" onClick={() => setDraft(null)}>取消</Button>,
          <Button key="save" type="primary" loading={savingLib} onClick={() => { void saveDraft() }}>保存</Button>,
        ]}
      >
        {draft && (
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>柜型名称</Text>
              <Input value={draft.name} placeholder="例如：20GP 实测加长"
                onChange={(e) => updateDraft({ name: e.target.value })} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>基于内置柜型</Text>
              <Select style={{ width: '100%' }} value={draft.code}
                onChange={(v) => updateDraft({ code: v })}
                options={(library?.builtins ?? []).map((b) => ({
                  value: b.code, label: `${b.code} · ${b.name}`,
                }))} />
            </div>
            <Row gutter={[10, 10]}>
              {LIB_FIELDS.map((f) => {
                const base = (library?.builtins ?? []).find((b) => b.code === draft.code) as
                  unknown as Record<string, unknown> | undefined
                const baseValue = base?.[f.key]
                return (
                  <Col span={12} key={f.key}>
                    <Text type="secondary" style={{ fontSize: 12 }}>{f.label}（{f.unit}）</Text>
                    <InputNumber style={{ width: '100%' }} min={1}
                      value={Number(draft.overrides?.[f.key] ?? baseValue ?? 0) || null}
                      onChange={(v) => updateDraftField(f.key, v as number | null)} />
                  </Col>
                )
              })}
            </Row>
            <Text type="secondary" style={{ fontSize: 11 }}>
              空白表示沿用内置柜型对应规格；只有填写的字段作为覆盖项生效。最大载重与门高会参与硬约束校验。
            </Text>
          </Space>
        )}
      </Modal>
    </div>
  )
}
