/**
 * V3.7 — 人工自主装柜工作台（不依赖自动装箱算法）。
 *
 * 设计红线（任务书 §十）：
 *  · 不复制 3D 引擎，全部复用 `components/loading3d/LoadingWorkbench3D`；
 *  · 不做算法自动寻位冒充用户拖拽：落点就是鼠标落点，服务端只负责判定；
 *  · 位置先写本地草稿，点「确认」才提交服务端（服务端仍是唯一权威）；
 *  · 撤销/重做走服务端 append-only 版本链，不是本地数组假装的历史；
 *  · 每个数字都来自服务端快照，前端不自己算装载率或可行性。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, Button, Card, Col, Collapse, Divider, Empty, Input, InputNumber, Modal, Row, Select, Space,
  Spin, Statistic, Tag, Tooltip, Typography, message,
} from 'antd'
import {
  CheckCircleOutlined, CloseCircleOutlined, DownloadOutlined, RedoOutlined,
  ReloadOutlined, SafetyCertificateOutlined, UndoOutlined,
} from '@ant-design/icons'
import { labRebuildBlocker, resolveLabCargoSource } from '../loading3d/lab/labCargoSource'
import type { UnplacedCargo } from '../loading3d/LoadingWorkbench3D'
import ReportNameField from '../ReportNameField'
import type { Placement3D } from '../loading3d/SceneEngine'
import {
  confirmPlacement, createManualV351Plan, downloadV351Manual3DReport, editPlanContainerSlot,
  fetchFullLoadProfiles, fetchV351Plan, moveV351Placement, previewContainerSwitch,
  redoV351Plan, switchContainerType, undoV351Plan, unplaceV351Cargo, validateV351Plan,
} from '../../api/simplePacking'
import type { FullLoadProfile, SimpleContainer, V351PlanRecord } from '../../api/simplePacking'
import {
  binRows, binStatusLabel, deliveryBlockReason, fillCounts, isFillIncomplete, stateTag,
  verdictHeadline, verdictMeta, verdictStatusOf,
} from './manualVerdict'

const { Text, Paragraph } = Typography

type Pose = { x: number; y: number; z: number; rotated: boolean }

type Props = {
  containers: SimpleContainer[]
  /** 本次解析得到的物理包装（服务端同一份主数据）。 */
  packages: Record<string, unknown>[]
  parseSessionId: string | null
  fileName: string
  detectedCompany: string | null
  defaultContainerCode?: string
  /** 工作站模式切换保护：父组件据此阻止静默丢弃未提交的本地人工草稿。 */
  onDirtyChange?: (dirty: boolean) => void
  /** 工作站共享实验室：传入后不再开面板内部的第二份 LabSession。 */
  onOpenSharedLab?: (plan: V351PlanRecord, slot: number) => void
  /** 把“按当前箱单重建实验”的动作注册给共享实验室覆盖层。 */
  onRegisterSharedRebuild?: (handler: (() => Promise<void>) | null) => void
  /** P3.1：共享三维 → 正式方案提交后通知本面板切到最新版本 head 并刷新。 */
  refreshSignal?: { planId: string; nonce: number } | null
}

type SnapshotBin = {
  slot: number
  code: string
  coords: Record<string, unknown>[]
  unplaced: string[]
}

/** 服务端快照 -> 3D 组件需要的 placements（尺寸/坐标全部来自快照）。 */
function toPlacements(coords: Record<string, unknown>[]): Placement3D[] {
  return coords.map((c) => ({
    cargo_id: String(c.cargo_id ?? ''),
    cargo_name: String(c.cargo_name ?? c.description ?? ''),
    cargo_type_id: String(c.cargo_type_id ?? ''),
    x: Number(c.x ?? 0), y: Number(c.y ?? 0), z: Number(c.z ?? 0),
    length_mm: Number(c.length_mm ?? 0),
    width_mm: Number(c.width_mm ?? 0),
    height_mm: Number(c.height_mm ?? 0),
    rotated: Boolean(c.rotated),
    tier: Number(c.tier ?? 0),
    support_below: (c.support_below as string[] | undefined) ?? [],
  }))
}

function newOperationId(): string {
  // crypto.randomUUID 在 http 内网也未必可用，这里退化成时间戳+随机。
  const rnd = Math.random().toString(36).slice(2, 10)
  return `man-${Date.now().toString(36)}-${rnd}`
}

/**
 * 上一次人工方案的 id（浏览器本地）。
 *
 * 人工装柜是长会话作业：摆到一半刷新页面、或者误关标签，如果一切归零，
 * 用户会以为方案丢了。这里只记一个 id —— 数据仍然只有服务端那份，
 * 本地不缓存任何坐标，恢复时向服务端重新取快照。
 */
const LAST_PLAN_KEY = 'v37.manual.lastPlan'

export default function ManualLoadingPanel({
  containers, packages, parseSessionId, fileName, detectedCompany,
  defaultContainerCode = '40GP', onDirtyChange, onOpenSharedLab, onRegisterSharedRebuild,
  refreshSignal,
}: Props) {
  const [profiles, setProfiles] = useState<FullLoadProfile[]>([])
  /** 三维物理操控实验室是否打开（实验会话，独立于正式方案）。 */
  const [labOpen, setLabOpen] = useState(false)
  /** 正在按页面当前箱单新建方案（实验室黄条上的按钮 loading）。 */
  const [rebuildingLab, setRebuildingLab] = useState(false)
  const [profileId, setProfileId] = useState('generic')
  const [slotCodes, setSlotCodes] = useState<string[]>([defaultContainerCode])
  const [newSlotCode, setNewSlotCode] = useState(defaultContainerCode)
  const [operator, setOperator] = useState(() => {
    try { return window.localStorage.getItem('v37.manualCargo.operator') ?? '' } catch { return '' }
  })
  const [creating, setCreating] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  /** 用户自填的报告名：只作用于「导出 3D PDF」，不改方案、不进快照。 */
  const [reportName, setReportName] = useState('')
  const [error, setError] = useState<string | null>(null)

  // 新增柜位默认沿用当前末柜柜型，而不是永远回到 40GP。
  // 用户在「新增柜型」下拉里显式改动后，slotCodes 不变，这里不会覆盖他的选择。
  useEffect(() => {
    const last = slotCodes[slotCodes.length - 1]
    if (last) setNewSlotCode(last)
  }, [slotCodes])

  const [plan, setPlan] = useState<V351PlanRecord | null>(null)
  const [slot, setSlot] = useState(0)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  /** 跨柜移动的目标柜位：默认跟随当前柜，切换后走服务端原子移动。 */
  const [moveTargetSlot, setMoveTargetSlot] = useState(0)
  /** 未提交的本地改动：cargo_id -> 目标位姿。确认前一个字都不写服务端。 */
  const [draft, setDraft] = useState<Record<string, Pose>>({})
  const [verdict, setVerdict] = useState<Record<string, unknown> | null>(null)

  useEffect(() => {
    fetchFullLoadProfiles().then((rows) => {      setProfiles(rows)
      const hit = detectedCompany
        ? rows.find((p) => (p.aliases ?? []).includes(detectedCompany)
            || p.name?.includes(detectedCompany) || p.customer_id === detectedCompany)
        : undefined
      if (hit) setProfileId(hit.profile_id)
    }).catch(() => setProfiles([]))
  }, [detectedCompany])

  /**
   * 刷新后恢复上一次的人工方案（M8「页面刷新后恢复」）。
   *
   * 只恢复 id，快照仍然从服务端取：本地绝不缓存坐标，否则页面上的位置
   * 和服务端版本可能对不上，而用户会以为看到的就是存下的。
   * 方案已被删除或归档时清掉标记，不留下一个永远打不开的入口。
   */
  useEffect(() => {
    if (plan) return
    let alive = true
    const cached = (() => {
      try { return window.localStorage.getItem(LAST_PLAN_KEY) } catch { return null }
    })()
    if (!cached) return
    void (async () => {
      try {
        const restored = await fetchV351Plan(cached)
        if (!alive) return
        setPlan(restored)
        const slots = (restored.snapshot?.container_slots as Array<Record<string, unknown>> | undefined) ?? []
        const codes = slots.map((s) => String(s.code ?? '')).filter(Boolean)
        if (codes.length) setSlotCodes(codes)
        setSlot(0)
        message.info(`已恢复上次的人工方案 v${restored.revision}（共 ${restored.summary?.placed_packages ?? 0} 件已落位）`)
      } catch {
        try { window.localStorage.removeItem(LAST_PLAN_KEY) } catch { /* ignore */ }
      }
    })()
    return () => { alive = false }
    // 只在首次挂载时尝试一次；之后由用户主动新建/刷新控制。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // P3.1：共享三维草稿提交到正式方案后，版本链 head 的 id 会变化；按提交结果刷新到新 head。
  useEffect(() => {
    if (!refreshSignal) return
    let alive = true
    void (async () => {
      try {
        const fresh = await fetchV351Plan(refreshSignal.planId)
        if (!alive) return
        setPlan(fresh)
        setDraft({})
        setVerdict((fresh.validation as Record<string, unknown> | null) ?? null)
        setSlot(0)
        try { window.localStorage.setItem(LAST_PLAN_KEY, fresh.id) } catch { /* ignore */ }
      } catch { /* 保留当前面板状态，错误已由提交条说明 */ }
    })()
    return () => { alive = false }
  }, [refreshSignal?.nonce, refreshSignal?.planId])

  const master = useMemo(() => {
    const rows = (plan?.snapshot?.cargo_packages as Record<string, unknown>[] | undefined) ?? []
    const byId = new Map<string, Record<string, unknown>>()
    rows.forEach((r) => byId.set(String(r.cargo_id ?? r.package_id ?? ''), r))
    return byId
  }, [plan])

  const bins = useMemo<SnapshotBin[]>(() => {
    const rows = (plan?.snapshot?.per_bin as SnapshotBin[] | undefined) ?? []
    return [...rows].sort((a, b) => a.slot - b.slot)
  }, [plan])

  /** 柜内尺寸唯一来源：服务端快照的 container_slots（不是前端写死的柜型表）。 */
  const interior = useMemo(() => {
    const slots = (plan?.snapshot?.container_slots as Array<Record<string, unknown>> | undefined) ?? []
    const row = slots.find((s) => Number(s.slot) === slot) ?? slots[0]
    const box = (row?.interior as Record<string, number> | undefined) ?? {}
    return {
      code: String(row?.code ?? ''),
      length_mm: Number(box.length_mm ?? 0),
      width_mm: Number(box.width_mm ?? 0),
      height_mm: Number(box.height_mm ?? 0),
      door_height_mm: Number(box.door_height_mm ?? 0),
    }
  }, [plan, slot])

  const currentBin = bins.find((b) => b.slot === slot) ?? bins[0]

  /**
   * 实验室的货物清单**必须与 Plan 同源**。
   *
   * 页面上的 `packages` 是"当前解析结果"，可能是另一份 Excel；直接喂给实验室，
   * 里面摆的货在服务端就是"不在该 Plan 的货物清单里"，整份实验结论只能是未知
   * （实测：Plan 来自 新白.xlsx 的 XY 系列，页面解析的是 绿.xlsx 的 ZY 系列，
   * 25 件零交集）。规则与文案都在 `resolveLabCargoSource` 里，这里只取结果。
   */
  const labCargo = useMemo(() => resolveLabCargoSource({
    planPackages: (plan?.snapshot?.cargo_packages as Record<string, unknown>[] | undefined) ?? [],
    parsePackages: packages,
    parseLabel: fileName,
  }), [plan, packages, fileName])

  /** 实验室黄条上那个"按当前箱单重建"按钮能不能点；null = 可以。 */
  const rebuildBlockedReason = useMemo(() => labRebuildBlocker({
    parseSessionId, parseCount: labCargo.parse_count,
  }), [parseSessionId, labCargo.parse_count])

  /** 服务端坐标 + 本地草稿覆盖；草稿优先，但绝不写回 plan。 */
  const placements = useMemo<Placement3D[]>(() => {
    if (!currentBin) return []
    const base = toPlacements(currentBin.coords)
    const out = base.map((p) => {
      const d = draft[p.cargo_id]
      if (!d) return p
      const row = master.get(p.cargo_id)
      const canRotate = row ? row.can_rotate_90 !== false : true
      const rotated = canRotate ? d.rotated : p.rotated
      const len = Number(row?.length_mm ?? p.length_mm)
      const wid = Number(row?.width_mm ?? p.width_mm)
      return {
        ...p, x: d.x, y: d.y, z: d.z, rotated,
        length_mm: rotated ? wid : len, width_mm: rotated ? len : wid,
      }
    })
    // 草稿里新拖进来、服务端还没有的货：画成候选箱体，让用户看见它会落在哪。
    Object.entries(draft).forEach(([id, d]) => {
      if (out.some((p) => p.cargo_id === id)) return
      const row = master.get(id)
      if (!row) return
      const len = Number(row.length_mm ?? 0)
      const wid = Number(row.width_mm ?? 0)
      const hei = Number(row.height_mm ?? 0)
      if (!len || !wid || !hei) return
      out.push({
        cargo_id: id, cargo_name: String(row.cargo_name ?? row.description ?? ''),
        cargo_type_id: String(row.cargo_type_id ?? ''),
        x: d.x, y: d.y, z: d.z,
        length_mm: d.rotated ? wid : len, width_mm: d.rotated ? len : wid, height_mm: hei,
        rotated: d.rotated, tier: 0, support_below: [],
        validation_status: 'DRAFT_ONLY',
      })
    })
    return out
  }, [currentBin, draft, master])

  /** 左栏货物池：服务端 summary.unplaced_packages 是唯一真值。 */
  const pool = useMemo<UnplacedCargo[]>(() => {
    if (!plan?.summary) return []
    return plan.summary.unplaced_packages.map((id) => {
      const row = master.get(id) ?? {}
      return {
        cargo_id: id,
        cargo_name: String(row.cargo_name ?? row.description ?? ''),
        length_mm: Number(row.length_mm ?? 0),
        width_mm: Number(row.width_mm ?? 0),
        height_mm: Number(row.height_mm ?? 0),
        gross_weight_kg: Number(row.gross_weight_kg ?? row.weight_kg ?? 0) || undefined,
        can_rotate_90: row.can_rotate_90 !== false,
        reason: (plan.snapshot?.unplaceable as Array<{ cargo_id: string; reason: string }>
          | undefined)?.find((u) => u.cargo_id === id)?.reason,
      }
    })
  }, [plan, master])

  const selected = placements.find((p) => p.cargo_id === selectedId) ?? null
  const effectiveTargetSlot = bins.some((b) => b.slot === moveTargetSlot) ? moveTargetSlot : slot
  useEffect(() => { setMoveTargetSlot(slot) }, [slot])
  const dirtyIds = Object.keys(draft)
  useEffect(() => {
    onDirtyChange?.(dirtyIds.length > 0)
    return () => { onDirtyChange?.(false) }
  }, [dirtyIds.length, onDirtyChange])
  const placedCount = plan?.summary?.placed_packages ?? 0
  const totalCount = plan?.summary?.total_packages ?? 0

  /**
   * 记住「当前最新版本」的 id，而不是创建时那个 id。
   *
   * v351 是 append-only 版本链：每次 confirm / move / undo / redo 都追加一个
   * 新版本，新版本有自己的 id，创建时那个 id 永远停在 v1。只记创建 id 的话，
   * 用户干了十件事再刷新，恢复回来的是 v1 的空快照——界面显示"一件都没装"，
   * 而库里明明有十年工作，这种"看起来数据丢了"最伤信任。
   */
  useEffect(() => {
    if (!plan?.id) return
    try { window.localStorage.setItem(LAST_PLAN_KEY, plan.id) } catch { /* ignore */ }
  }, [plan?.id])

  /**
   * 小屏进入人工装柜后，把 3D 工作台滚到视口顶部。
   *
   * 3D 卡片的顺序是「标题 → 提示条 → 工具栏 → 拖拽平面 → 场景控制 → 剖切 →
   * 画布」，而画布是固定高度。在 1080×620 这种笔记本窗口里（1080p @150% 缩放
   * 就是它），画布顶部实测落在 y=606~832，**可见高度 0~14px**：用户看到的
   * "3D 工作台"只有一排面板，往那里拖货时落点不在 canvas 上，`drop` 根本不
   * 触发，于是"拖不进去、已装 0 件"。
   *
   * 与其把控件顺序大改（会动到 E2E 依赖的工具栏/吸附下拉位置），不如在进入
   * 这一屏时把工作台本身滚到眼前：滚动后画布顶部约 y=110，整块 322px 可见，
   * 左边货池也同处一屏，拖放路径恢复成"看得见就能拖"。
   *
   * 只在小屏做，且每次挂载只做一次——不抢用户在页面里的滚动。
   */
  const autoScrolled = useRef(false)
  useEffect(() => {
    if (!plan?.id || autoScrolled.current) return
    autoScrolled.current = true
    if (typeof window === 'undefined' || window.innerHeight >= 820) return
    const t = window.setTimeout(() => {
      document.querySelector('.wb-3d-card')
        ?.scrollIntoView({ block: 'start', behavior: 'smooth' })
    }, 350)
    return () => window.clearTimeout(t)
  }, [plan?.id])

  // -- 创建空柜人工方案 ----------------------------------------------------
  // 返回是否真的建成：调用方（比如实验室里的"按当前箱单重建"）要据此决定
  // 能不能继续往下走，不能靠"看界面有没有报错"来猜。
  const createPlan = useCallback(async (note?: string): Promise<V351PlanRecord | null> => {
    if (!parseSessionId) { message.error('缺少解析会话，请先在「基础装箱」上传箱单'); return null }
    setCreating(true); setError(null)
    try {
      const caseKey = `${fileName || 'MANUAL'}@${parseSessionId.slice(0, 10)}`
      const created = await createManualV351Plan({
        case_key: caseKey,
        parse_session_id: parseSessionId,
        slots: slotCodes.map((code) => ({ code })),
        profile_id: profileId,
        note: note ?? `人工装柜（空柜起步）· ${slotCodes.join('+')}`,
      })
      setPlan(created)
      setSlot(0)
      setDraft({})
      setSelectedId(null)
      setVerdict(null)
      message.success(`已创建空柜方案 v${created.revision}：${created.manual.summary.total_packages} 件全部待装`)
      // P3.1：空柜方案建立后直接进入统一三维场景（共享草稿层），在左侧货物池抓取/摆放；
      // 退出三维场景时本面板会按 LAST_PLAN_KEY 从服务端恢复同一方案。
      if (onOpenSharedLab) onOpenSharedLab(created, 0)
      return created
    } catch (e) {
      setError((e as Error).message)
      return null
    } finally {
      setCreating(false)
    }
  }, [parseSessionId, fileName, slotCodes, profileId, onOpenSharedLab])

  /**
   * 「用当前箱单新建方案，重新进入实验」（Gate 49.5 · 方案 A）。
   *
   * 换箱单只改了**页面解析结果**，方案本身没换，而实验室的池子只认方案快照，
   * 所以池子不会跟着变——这是上一轮把清单钉到方案上的必然结果，不是新 bug。
   * 要让实验对象真的换成新箱单，唯一正确路径是新建一份方案：实验结论最终要
   * 交给服务端按 Plan 校验，方案不换，怎么装都只能判「未知」。
   *
   * 这里把「退出实验室 → 换文件 → 新建方案 → 再进实验室」压成一次点击：
   * 新方案落库后 `plan.id` 变化，实验室按 plan.id 设了 key，会整体重挂载，
   * 于是池子来自新方案、柜子是空柜，旧实验随之丢弃（它本来也无效）。
   */
  const rebuildLabFromCurrent = useCallback(async () => {
    setRebuildingLab(true)
    try {
      const created = await createPlan(`人工装柜（按当前箱单重建）· ${slotCodes.join('+')}`)
      if (!created) return
      if (onOpenSharedLab) onOpenSharedLab(created, 0)
      else setLabOpen(true)
    } finally {
      setRebuildingLab(false)
    }
  }, [createPlan, slotCodes, onOpenSharedLab])

  useEffect(() => {
    if (!onRegisterSharedRebuild) return undefined
    onRegisterSharedRebuild(() => rebuildLabFromCurrent())
    return () => { onRegisterSharedRebuild(null) }
  }, [onRegisterSharedRebuild, rebuildLabFromCurrent])

  const refresh = useCallback(async (planId: string) => {
    const fresh = await fetchV351Plan(planId)
    try { window.localStorage.setItem(LAST_PLAN_KEY, fresh.id) } catch { /* ignore */ }
    setPlan(fresh)
    // 刷新回来的是服务端那份；本地暂存的旧结论必须一起换掉，
    // 否则界面会拿上一版的结论去配这一版的快照。
    setVerdict((fresh.validation as Record<string, unknown> | null) ?? null)
    return fresh
  }, [])

  const onDraftPoseChange = useCallback((cargoId: string, pose: { x: number; y: number; z: number }) => {
    setDraft((prev) => ({
      ...prev,
      [cargoId]: { ...pose, rotated: prev[cargoId]?.rotated ?? false },
    }))
    setVerdict(null)
  }, [])

  const onDropManual = useCallback(async (cargoId: string,
    at: [number, number, number]): Promise<{ ok: boolean; message?: string }> => {
    const row = master.get(cargoId)
    if (!row) return { ok: false, message: `${cargoId} 不在本次货物主数据里` }
    if (!Number(row.length_mm) || !Number(row.width_mm) || !Number(row.height_mm)) {
      return { ok: false, message: `${cargoId} 缺少三维尺寸，无法落位` }
    }
    setDraft((prev) => ({
      ...prev,
      [cargoId]: { x: at[0], y: at[1], z: at[2], rotated: prev[cargoId]?.rotated ?? false },
    }))
    setSelectedId(cargoId)
    setVerdict(null)
    return { ok: true }
  }, [master])

  const patchSelected = useCallback((patch: Partial<Pose>) => {
    if (!selected) return
    const cur = draft[selected.cargo_id]
      ?? { x: selected.x, y: selected.y, z: selected.z, rotated: Boolean(selected.rotated) }
    onDraftPoseChange(selected.cargo_id, {
      x: patch.x ?? cur.x, y: patch.y ?? cur.y, z: patch.z ?? cur.z,
    })
    if (patch.rotated !== undefined) {
      setDraft((prev) => ({
        ...prev,
        [selected.cargo_id]: { ...cur, ...patch } as Pose,
      }))
    }
  }, [selected, draft, onDraftPoseChange])

  const rotateSelected = useCallback(() => {
    if (!selected) return
    const row = master.get(selected.cargo_id)
    if (row && row.can_rotate_90 === false) {
      message.warning('该货物在源箱单里标注为不可旋转 90°')
      return
    }
    const cur = draft[selected.cargo_id]
      ?? { x: selected.x, y: selected.y, z: selected.z, rotated: Boolean(selected.rotated) }
    setDraft((prev) => ({ ...prev, [selected.cargo_id]: { ...cur, rotated: !cur.rotated } }))
    setVerdict(null)
  }, [selected, draft, master])

  /**
   * 确认：把草稿里的改动逐件提交服务端。
   *
   * 每件都是一次独立的原子写（PLACE 或 MOVE），服务端自己从主数据重算尺寸、
   * 推导支撑、跑独立 Validator。任何一件被拒绝就停下并指出是哪一件——
   * 不静默跳过，也不把剩下的当成"部分成功"混过去。
   *
   * 提交顺序有讲究：**先低后高**。
   * 服务端提交一件时会当场推导支撑，如果上层货先提交，它要支撑的那件还
   * 不在柜里，必然判 FLOATING_PACKAGE。所以按 z 升序、同高按底面积降序
   * （大件更可能是承托方）排一次，让"联合承托"能一次摆完并一次通过。
   * 这个排序只影响提交次序，不会改动任何一个坐标。
   */
  const confirmAll = useCallback(async (allowConditional: boolean) => {
    if (!plan) return
    if (!dirtyIds.length) { message.info('没有待确认的改动'); return }
    setBusy('confirm')
    // 版本链的 id 会变：每次 confirm / move 都在链尾追加一个新版本，
    // 返回记录里的 `id` 是**新版本自己的 id**，不是发起时那个。
    // 所以循环里必须跟着换 `planId` 和 `hash`——否则第二件会拿旧 id
    // 去读旧版本，`expected_plan_hash` 与库里对不上，直接
    // `PLAN_HASH_STALE` 409：一批三件只有第一件进得去，剩下两件全废。
    let planId = plan.id
    let hash = plan.plan_hash
    let latest: V351PlanRecord | null = plan
    const done: string[] = []
    const ordered = [...dirtyIds].sort((a, b) => {
      const za = Number(draft[a]?.z ?? 0)
      const zb = Number(draft[b]?.z ?? 0)
      if (za !== zb) return za - zb
      const ra = master.get(a)
      const rb = master.get(b)
      const aa = Number(ra?.length_mm ?? 0) * Number(ra?.width_mm ?? 0)
      const ab = Number(rb?.length_mm ?? 0) * Number(rb?.width_mm ?? 0)
      return ab - aa
    })
    try {
      for (const id of ordered) {
        const pose = draft[id]
        const alreadyPlaced = (currentBin?.coords ?? []).some((c) => String(c.cargo_id) === id)
        const payloadBase = {
          operation_id: newOperationId(),
          expected_plan_hash: hash,
          cargo_id: id,
          x: pose.x, y: pose.y, z: pose.z, rotated: pose.rotated,
          allow_conditional: allowConditional,
        }
        const next = alreadyPlaced
          ? await moveV351Placement(planId, {
              ...payloadBase, from_slot: slot, to_slot: slot })
          : await confirmPlacement(planId, { ...payloadBase, slot })
        latest = next
        planId = next.id
        hash = next.plan_hash
        done.push(id)
      }
      setPlan(latest)
      setDraft({})
      // 落位提交本身不产生结论：新版本是 DRAFT，没有 validation。
      // 早先这里兜底成 {status:'DRAFT'}，界面就出现「服务端复验结论：DRAFT」
      // ——把"没跑过复验"说成了一个结论。
      setVerdict((latest?.validation as Record<string, unknown>) ?? null)
      message.success(`已提交 ${done.length} 件，服务端生成新版本 v${latest?.revision}`)
    } catch (e) {
      // 失败时把已经成功的部分留在界面上（它们是真的写进版本链的），
      // 并把还没提交的留在草稿里，绝不假装整批成功。
      // 刷新必须用**最新的版本 id**：用最初那个 id 读回来的是提交前的旧版本，
      // 界面会显示"一件都没进"，与库里真实版本相反——这正是最容易误判的假象。
      if (latest && latest !== plan) setPlan(await refresh(latest.id))
      const rest = dirtyIds.filter((id) => !done.includes(id))
      setDraft((prev) => {
        const next: Record<string, Pose> = {}
        rest.forEach((id) => { if (prev[id]) next[id] = prev[id] })
        return next
      })
      const msg = (e as Error).message
      setError(msg)
      message.error(`提交在 ${rest[0] ?? '该件'} 处被拒绝：${msg}`)
    } finally {
      setBusy(null)
    }
  }, [plan, dirtyIds, draft, currentBin, slot, refresh, master])

  const validatePlan = useCallback(async () => {
    if (!plan) return
    setBusy('validate')
    try {
      const next = await validateV351Plan(plan.id)
      const v = (next.validation ?? null) as Record<string, unknown> | null
      setPlan(next)
      setVerdict(v)
      // 说结论，不说状态机名字：VALIDATED_PLAN 只代表"跑过服务端复验"，
      // 不代表"通过"。
      const label = verdictMeta(verdictStatusOf(v)).label
      message.info(`服务端复验：${label}${isFillIncomplete(v) ? '（还有货未装）' : ''}`)
    } catch (e) {
      setError((e as Error).message)
    } finally { setBusy(null) }
  }, [plan])

  const doUndo = useCallback(async () => {
    if (!plan) return
    setBusy('undo')
    try {
      const next = await undoV351Plan(plan.id)
      setPlan(next); setDraft({}); setVerdict(null)
      message.success(`已撤销到 v${next.revision}`)
    } catch (e) { message.error((e as Error).message) } finally { setBusy(null) }
  }, [plan])

  const doRedo = useCallback(async () => {
    if (!plan) return
    setBusy('redo')
    try {
      const next = await redoV351Plan(plan.id)
      setPlan(next); setDraft({}); setVerdict(null)
      message.success(`已重做到 v${next.revision}`)
    } catch (e) { message.error((e as Error).message) } finally { setBusy(null) }
  }, [plan])

  const unplace = useCallback(async () => {
    if (!plan || !selectedId) return
    setBusy('unplace')
    try {
      const next = await unplaceV351Cargo(plan.id, {
        operation_id: newOperationId(),
        expected_plan_hash: plan.plan_hash,
        cargo_id: selectedId,
        note: `人工撤回 ${selectedId}`,
      })
      setPlan(next); setDraft({}); setSelectedId(null); setVerdict(null)
      message.success(`${selectedId} 已回到未装池`)
    } catch (e) { message.error((e as Error).message) } finally { setBusy(null) }
  }, [plan, selectedId])

  /**
   * 跨柜移动：服务端先从原柜移除、再插入目标柜并跑同一个 Validator；
   * 任何失败都不写版本，这里也保留草稿，不做前端乐观移动。
   */
  const handleMoveCargo = useCallback(async (args: {
    cargoId: string; toSlot: number; x: number; y: number; z: number; rotated: boolean
  }) => {
    if (!plan) return { ok: false, message: '请先创建人工方案，再跨柜移动货物' }
    const fromSlot = bins.find((b) => (b.coords ?? []).some(
      (c) => String(c.cargo_id) === args.cargoId))?.slot
    if (fromSlot === undefined) {
      return { ok: false, message: `${args.cargoId} 不在任何柜位中，不能按移动提交` }
    }
    if (!bins.some((b) => b.slot === args.toSlot)) {
      return { ok: false, message: `目标柜 ${args.toSlot + 1} 不在当前方案快照里` }
    }
    try {
      const next = await moveV351Placement(plan.id, {
        operation_id: newOperationId(),
        expected_plan_hash: plan.plan_hash,
        cargo_id: args.cargoId,
        from_slot: fromSlot,
        to_slot: args.toSlot,
        x: args.x, y: args.y, z: args.z, rotated: args.rotated,
        note: `人工跨柜移动 ${args.cargoId}：C${fromSlot + 1} → C${args.toSlot + 1}`,
      })
      setPlan(next)
      setDraft({})
      setSelectedId(null)
      setVerdict(null)
      if (fromSlot !== args.toSlot) setSlot(args.toSlot)
      return { ok: true, message: `服务端已复核并生成 v${next.revision}（C${fromSlot + 1} → C${args.toSlot + 1}）` }
    } catch (e) {
      const msg = (e as Error).message
      setError(msg)
      return { ok: false, message: msg }
    }
  }, [plan, bins])

  /**
   * 人工模式的跨柜提交入口：坐标/旋转来自父级草稿，目标柜来自这里。
   * 不在 LoadingWorkbench3D 里重复一套 XYZ 编辑器，避免两个真相源打架。
   */
  const submitSelectedMove = useCallback(async () => {
    if (!selected) return
    const pose = draft[selected.cargo_id] ?? {
      x: Number(selected.x ?? 0), y: Number(selected.y ?? 0), z: Number(selected.z ?? 0),
      rotated: Boolean(selected.rotated),
    }
    setBusy('move')
    const result = await handleMoveCargo({
      cargoId: selected.cargo_id,
      toSlot: effectiveTargetSlot,
      x: Number(pose.x ?? 0), y: Number(pose.y ?? 0), z: Number(pose.z ?? 0),
      rotated: Boolean(pose.rotated),
    })
    setBusy(null)
    if (!result.ok) message.error(result.message ?? '服务端拒绝移动，正式方案未改动')
  }, [selected, draft, effectiveTargetSlot, handleMoveCargo])

  /** 增删最后一个空柜位；柜内有货时服务端会拒绝，前端不绕过。 */
  const changeContainerSlots = useCallback(async (action: 'add' | 'remove') => {
    if (!plan) return
    if (!operator.trim()) {
      message.error('请填写操作人：增删柜位会写入方案版本链，必须署名。')
      return
    }
    setBusy(action)
    setError(null)
    try {
      const next = await editPlanContainerSlot(plan.id, {
        operation_id: newOperationId(),
        expected_plan_hash: plan.plan_hash,
        action,
        code: action === 'add' ? newSlotCode : null,
        slot: action === 'remove' ? bins.length - 1 : null,
        operator: operator.trim(),
      })
      setPlan(next)
      setDraft({})
      setSelectedId(null)
      setVerdict(null)
      const codes = ((next.snapshot?.container_slots as Array<Record<string, unknown>> | undefined) ?? [])
        .map((s) => String(s.code ?? '')).filter(Boolean)
      if (codes.length) setSlotCodes(codes)
      if (action === 'remove' && slot >= codes.length) setSlot(Math.max(0, codes.length - 1))
      if (action === 'add') setSlot(Math.max(0, codes.length - 1))
      message.success(`柜位已更新，服务端生成 v${next.revision}（旧验证结论已清空）`)
    } catch (e) {
      const msg = (e as Error).message
      setError(msg)
      message.error(msg)
    } finally { setBusy(null) }
  }, [plan, operator, newSlotCode, bins.length, slot])

  /**
   * 切换当前柜位的柜型。
   *
   * 柜型不是界面上的一个选项，而是快照里的真数据（`container_slots[].code`
   * 加一份内部尺寸），Validator 读的就是它。所以这里不走"改个 state 就完事"
   * 的老路：先让服务端按新柜体预检已装货物，把每个方向超出多少毫米、超载
   * 多少公斤逐条摆出来，用户确认后才追加一个 append-only 新版本。
   *
   * 三条硬约定：
   *   · 预检只算不写，货物坐标一个都不动；
   *   · 不可行时不悄悄写库，也不把下拉悄悄回退成旧值——界面上的柜型永远
   *     等于服务端快照，用户看到什么就是什么；
   *   · 写入失败就重新拉服务端那份，而不是假装切换成功。
   */
  const switchContainer = useCallback(async (code: string) => {
    if (!plan || !code || code === interior.code) return
    const target = slot
    // 预检与落库共用同一个操作号：重复点确认是幂等回放，不会连造两个版本。
    const operationId = newOperationId()
    setBusy('switch')
    let preview
    try {
      preview = await previewContainerSwitch(plan.id, {
        operation_id: operationId,
        expected_plan_hash: plan.plan_hash,
        slots: [{ slot: target, code }],
      })
    } catch (e) {
      message.error((e as Error).message)
      setBusy(null)
      return
    }
    setBusy(null)

    const change = preview.changes[0]
    const rows = (list: typeof preview.violations, limit = 10) => (
      <div style={{ fontSize: 12, marginTop: 6 }}>
        {list.slice(0, limit).map((v, i) => <div key={i}>· {v.detail}</div>)}
        {list.length > limit && <div>…另有 {list.length - limit} 项</div>}
      </div>
    )

    Modal.confirm({
      title: `切换柜 ${target + 1}：${change?.from ?? interior.code} → ${code}`,
      width: 580,
      content: (
        <div data-testid="container-switch-preview">
          <div style={{ fontSize: 12, marginBottom: 6 }}>
            新柜内尺寸 {change?.interior.length_mm}×{change?.interior.width_mm}×
            {change?.interior.height_mm} mm，门高 {change?.interior.door_height_mm} mm。
            已有货物的<b>坐标不会被自动移动</b>。
          </div>
          <Alert type={preview.feasible ? 'success' : 'warning'} showIcon
            message={preview.message} />
          {dirtyIds.length > 0 && (
            <Alert style={{ marginTop: 8 }} type="warning" showIcon
              message={`有 ${dirtyIds.length} 件改动还没提交（只在本地草稿里）。`}
              description="切换柜型会以服务端版本为准重建场景，这些未提交的草稿会被丢弃。" />
          )}
          {!preview.feasible && rows(preview.blocking)}
          {preview.advisory.length > 0 && (
            <div style={{ marginTop: 8 }}>
              <div style={{ fontSize: 12, fontWeight: 600 }}>需注意（不阻断）</div>
              {rows(preview.advisory)}
            </div>
          )}
        </div>
      ),
      okText: preview.feasible ? '确认切换' : '仍然切换（方案将不可行）',
      okButtonProps: preview.feasible ? undefined : { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setBusy('switch')
        try {
          const next = await switchContainerType(plan.id, {
            operation_id: operationId,
            expected_plan_hash: plan.plan_hash,
            slots: [{ slot: target, code }],
            allow_infeasible: !preview.feasible,
          })
          setPlan(next)
          setDraft({})
          setSelectedId(null)
          setVerdict((next.validation as Record<string, unknown>) ?? null)
          message.success(
            `柜 ${target + 1} 已切换为 ${code}（v${next.revision}），已按新柜型重新校验`)
        } catch (e) {
          message.error((e as Error).message)
          // 失败就回到服务端的真实状态，绝不把界面留在"看起来切了"的位置。
          try { await refresh(plan.id) } catch { /* ignore */ }
        } finally {
          setBusy(null)
        }
      },
    })
  }, [plan, slot, interior.code, refresh, dirtyIds.length])

  const exportPdf = useCallback(async () => {
    if (!plan) return
    setBusy('pdf')
    try {
      await downloadV351Manual3DReport(plan.id, {
        file_name: `${fileName || '人工装柜'}_3D.pdf`,
        title: '人工装柜方案 · 3D 效果图报告',
        report_name: reportName,
      })
    } catch (e) {
      message.error((e as Error).message)
    } finally { setBusy(null) }
  }, [plan, fileName, reportName])

  // -- 尚未创建方案：先给表单 ---------------------------------------------
  if (!plan) {
    return (
      <Card size="small" title="人工自主装柜 · 创建空柜方案">
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message="人工装柜不需要先跑自动装箱。选好柜型与柜量后从空柜开始，把货物一件件拖进柜内自己决定位置。"
          description={<span style={{ fontSize: 12 }}>
            货物主数据仍取本次上传的箱单；每一件落位都由服务端重算支撑、跑独立校验，
            校验不过不会写入任何版本。
          </span>} />
        {!parseSessionId && (
          <Alert type="warning" showIcon style={{ marginBottom: 12 }}
            message="还没有解析会话：请先在「A · 基础装箱」页上传箱单并完成解析，再回到这里。" />
        )}
        <Row gutter={[12, 12]}>
          <Col xs={24} lg={6}>
            <div><Text type="secondary" style={{ fontSize: 12 }}>柜量</Text></div>
            <Select style={{ width: '100%' }} value={slotCodes.length}
              data-testid="manual-slot-count"
              onChange={(v) => {
                const n = Number(v) || 1
                setSlotCodes((prev) => {
                  const next = [...prev]
                  while (next.length < n) next.push(prev[prev.length - 1] ?? defaultContainerCode)
                  return next.slice(0, n)
                })
              }}
              options={Array.from({ length: 20 }, (_, i) => ({ value: i + 1, label: `${i + 1} 柜` }))} />
          </Col>
          <Col xs={24} lg={10}>
            <div><Text type="secondary" style={{ fontSize: 12 }}>规则档案</Text></div>
            <Select style={{ width: '100%' }} value={profileId} onChange={setProfileId}
              data-testid="manual-profile-select"
              options={[{ value: 'generic', label: '通用规则' },
                ...profiles.filter((p) => p.profile_id !== 'generic').map((p) => ({
                  value: p.profile_id, label: `${p.name}（${p.profile_id}）` }))]} />
          </Col>
          <Col xs={24} lg={8} style={{ display: 'flex', alignItems: 'flex-end' }}>
            <Button type="primary" block loading={creating} disabled={!parseSessionId}
              data-testid="manual-create-btn" onClick={() => void createPlan()}>
              创建空柜人工方案
            </Button>
          </Col>
        </Row>
        <div style={{ marginTop: 10 }}>
          {slotCodes.map((code, i) => (
            <Space key={i} style={{ marginBottom: 6, marginRight: 10 }}>
              <Text style={{ fontSize: 12 }}>{`C${i + 1} · DRAFT:${i}`}</Text>
              <Select size="small" style={{ width: 180 }} value={code}
                data-testid={`manual-slot-code-${i}`}
                onChange={(v) => setSlotCodes((prev) => prev.map((c, j) => j === i ? v : c))}
                // 清单为空时禁用并说明原因：否则界面会把默认 40GP 显示成"已选好
                // 的柜型"，看起来像系统只支持 40GP，掩盖了接口没回来的真因。
                disabled={!containers.length}
                notFoundContent={containers.length ? undefined : '柜型清单未加载'}
                options={containers.map((c) => ({
                  value: c.code,
                  label: `${c.code} · ${c.internal_length_mm}×${c.internal_width_mm}×${c.internal_height_mm}` }))} />
            </Space>
          ))}
        </div>
        {error && <Alert style={{ marginTop: 10 }} type="error" showIcon message={error} />}
      </Card>
    )
  }

  const binStats = plan.summary?.per_bin.find((b) => b.slot === slot)
  // 结论优先用刚跑完的那次；刷新页面后回落到版本链里存着的那份。
  // VALIDATED_PLAN 只说明"跑过服务端复验"，结论是 CONDITIONAL / PARTIAL 还是
  // INFEASIBLE，必须由 validation.status 说了算，不能用 state 冒充"通过"。
  const activeVerdict = (verdict ?? (plan.validation as Record<string, unknown> | null)) ?? null
  const stateInfo = stateTag(plan.state, activeVerdict)
  const verdictStatus = verdictStatusOf(activeVerdict)
  const verdictInfo = verdictMeta(verdictStatus)
  const fill = fillCounts(activeVerdict)
  const verdictBins = binRows(activeVerdict)
  const alertTone: 'success' | 'warning' | 'error' | 'info' =
    verdictInfo.tone === 'success' ? 'success'
      : verdictInfo.tone === 'error' ? 'error'
        : verdictInfo.tone === 'warning' ? 'warning' : 'info'

  return (
    <div>
      {/* 柜位增删只在实际方案已创建后才有意义：放在无方案分支里等于永远不可达。 */}
      <Card size="small" style={{ marginBottom: 10 }} title="动态柜量管理">
        <Space wrap>
          <Input
            placeholder="操作人（增删柜署名）"
            style={{ width: 170 }}
            value={operator}
            onChange={(e) => {
              const next = e.target.value
              setOperator(next)
              try { window.localStorage.setItem('v37.manualCargo.operator', next.trim()) } catch { /* ignore */ }
            }}
          />
          <Select size="small" style={{ width: 150 }} value={newSlotCode}
            data-testid="manual-new-slot-code" onChange={setNewSlotCode}
            options={containers.map((c) => ({ value: c.code, label: c.code }))} />
          <Button size="small"
            data-testid="manual-add-container"
            loading={busy === 'add'}
            onClick={() => { void changeContainerSlots('add') }}>
            增加空柜位
          </Button>
          <Button size="small" danger
            data-testid="manual-remove-container"
            loading={busy === 'remove'}
            disabled={bins.length <= 1}
            onClick={() => {
              const last = bins[bins.length - 1]
              const count = (last?.coords ?? []).length
              if (count > 0) {
                message.error(`C${bins.length} 已有 ${count} 件货物，请先跨柜转移或撤回`)
                return
              }
              void changeContainerSlots('remove')
            }}>
            删除末柜
          </Button>
          <Text type="secondary" style={{ fontSize: 11 }}>
            柜位身份 = 方案 ID + 序号；删除前服务端再次检查箱内货物，失败不写版本。
          </Text>
        </Space>
      </Card>
      <Card size="small" style={{ marginBottom: 10 }}>
        <Row gutter={[12, 12]} align="middle">
          <Col xs={24} lg={10}>
            <Space size={6} wrap>
              <Tag color={stateInfo.color}
                data-testid="manual-state-tag">{stateInfo.text}</Tag>
              <Text type="secondary" style={{ fontSize: 12 }}>
                v{plan.revision} · Plan Hash {plan.plan_hash.slice(0, 12)}…
              </Text>
              {/* 刷新恢复的验收锚点：恢复出来的方案必须还是同一份（id 相同），
                  不能是"看起来像"的另一个空方案。 */}
              <Text type="secondary" style={{ fontSize: 11 }}
                data-testid="manual-plan-id" data-plan-id={plan.id}
                data-revision={plan.revision} data-plan-hash={plan.plan_hash}>
                #{plan.id.slice(-8)}
              </Text>
              <Tooltip title={deliveryBlockReason(activeVerdict)}>
                <Tag color={plan.delivery_eligible ? 'green' : 'red'}
                  data-testid="manual-delivery-tag">
                  {plan.delivery_eligible ? '可出运' : '不可出运'}
                </Tag>
              </Tooltip>
            </Space>
            <div style={{ marginTop: 4 }}>
              <Text type="secondary" style={{ fontSize: 11 }}>
                {dirtyIds.length > 0
                  ? `有 ${dirtyIds.length} 件改动只在本地草稿里，点「确认并提交」才会写服务端`
                  : '全部改动已同步到服务端版本链'}
              </Text>
            </div>
          </Col>
          <Col xs={24} lg={14}>
            <Space size={6} wrap>
              <span data-testid="manual-slot-switch">
                <Select size="small" style={{ width: 160 }} value={slot}
                  onChange={(v) => { setSlot(Number(v)); setDraft({}); setSelectedId(null) }}
                  options={bins.map((b) => ({
                    value: b.slot,
                    label: `柜 ${b.slot + 1} · ${b.code}（${b.coords.length} 件）` }))} />
              </span>
              {/*
                柜型切换器。
                之前这里只有"柜位"下拉，柜型在创建那一刻就被冻结在快照里，方案
                建好后没有任何入口能改，用户只能整份重做——"柜型切不了"就是这么
                来的。现在柜型可切，但值永远取自快照（interior.code），不是本地
                state：服务端说是什么，屏幕上就是什么。
              */}
              <span data-testid="manual-container-type">
                <Space size={4}>
                  <Text type="secondary" style={{ fontSize: 12 }}>柜型</Text>
                  <Tag color="blue" style={{ marginInlineEnd: 0 }}
                    data-testid="manual-container-code"
                    data-slot-code={interior.code}>{interior.code || '—'}</Tag>
                  <Select size="small" style={{ width: 116 }}
                    value={interior.code || undefined}
                    data-testid="manual-container-switch"
                    loading={busy === 'switch'}
                    onChange={(v) => void switchContainer(String(v))}
                    disabled={!containers.length || plan.state === 'ARCHIVED_PLAN'}
                    notFoundContent={containers.length ? undefined : '柜型清单未加载'}
                    options={containers.map((c) => ({ value: c.code, label: c.code }))} />
                </Space>
                <div style={{ marginTop: 2 }}>
                  <Text type="secondary" style={{ fontSize: 11 }}
                    data-testid="manual-container-interior">
                    内 {interior.length_mm}×{interior.width_mm}×{interior.height_mm} mm
                    {' · '}门高 {interior.door_height_mm} mm
                  </Text>
                </div>
              </span>
              <Button size="small" icon={<CheckCircleOutlined />} loading={busy === 'confirm'}
                disabled={!dirtyIds.length} data-testid="manual-confirm-btn"
                onClick={() => void confirmAll(false)}>确认并提交</Button>
              <Tooltip title="客户规则暂时不满足时（例如首件凑不出第二层），可显式接受为条件性放置；物理违规仍然一律拒绝">
                <Button size="small" loading={busy === 'confirm'} disabled={!dirtyIds.length}
                  data-testid="manual-confirm-conditional-btn"
                  onClick={() => void confirmAll(true)}>条件性提交</Button>
              </Tooltip>
              <Button size="small" icon={<CloseCircleOutlined />} disabled={!dirtyIds.length}
                data-testid="manual-cancel-btn"
                onClick={() => { setDraft({}); setVerdict(null) }}>取消草稿</Button>
              <Tooltip title="独立实验会话：三维抓取、悬浮跟随、碰撞约束、六面吸附、自由下落。不写正式方案，退出即丢弃">
                <Button size="small" data-testid="manual-lab-open"
                  onClick={() => {
                    if (onOpenSharedLab) {
                      if (plan) onOpenSharedLab(plan, slot)
                      else message.warning('请先创建或恢复人工方案，再进入共享三维实验室')
                    } else setLabOpen(true)
                  }}>三维物理操控实验室</Button>
              </Tooltip>
              <Divider type="vertical" />
              <Button size="small" icon={<UndoOutlined />} loading={busy === 'undo'}
                disabled={!plan.can_undo} data-testid="manual-undo-btn"
                onClick={() => void doUndo()}>撤销</Button>
              <Button size="small" icon={<RedoOutlined />} loading={busy === 'redo'}
                disabled={!plan.can_redo} data-testid="manual-redo-btn"
                onClick={() => void doRedo()}>重做</Button>
              <Button size="small" icon={<SafetyCertificateOutlined />} loading={busy === 'validate'}
                data-testid="manual-validate-btn" onClick={() => void validatePlan()}>服务端复验</Button>
              <Button size="small" icon={<ReloadOutlined />}
                onClick={() => void refresh(plan.id)}>刷新</Button>
              <ReportNameField
                compact value={reportName} onChange={setReportName}
                fallback={`${fileName || '人工装柜'}_3D`} testId="manual-report-name" />
              <Button size="small" type="primary" ghost icon={<DownloadOutlined />}
                loading={busy === 'pdf'} data-testid="manual-pdf-btn"
                onClick={() => void exportPdf()}>导出 3D PDF</Button>
            </Space>
          </Col>
        </Row>
      </Card>

      {error && <Alert style={{ marginBottom: 10 }} type="error" showIcon closable
        message={error} onClose={() => setError(null)} />}
      {/*
        复验结论必须"可读且不自相矛盾"。
        旧版把整段 JSON 截断 400 字直接糊在屏幕上：既看不出结论是什么，
        又会在 JSON 里露出 per_container 的 INFEASIBLE 而方案级写着
        CONDITIONAL —— 用户读到的就是"这个柜装不下这两箱"。现在分三层：
        一句话结论 → 逐柜明细 → 原始 JSON（折叠，给复核用）。
      */}
      {activeVerdict && (
        <Alert style={{ marginBottom: 10 }} type={alertTone} showIcon
          data-testid="manual-verdict"
          message={<span data-testid="manual-verdict-status">
            服务端复验结论：{verdictInfo.label}
            {fill.unplaced !== null && isFillIncomplete(activeVerdict) ? `（未装 ${fill.unplaced} 件）` : ''}
          </span>}
          description={<div style={{ fontSize: 12 }} data-testid="manual-verdict-body">
            <div data-testid="manual-verdict-headline">{verdictHeadline(activeVerdict)}</div>
            {(fill.placed !== null || fill.unplaced !== null) && (
              <div style={{ marginTop: 4 }} data-testid="manual-verdict-fill">
                已装 {fill.placed ?? '—'} 件 · 未装 {fill.unplaced ?? '—'} 件
                {isFillIncomplete(activeVerdict)
                  ? '（未装完＝还没摆完，不代表这件柜装不下）'
                  : '（清单已全部落位）'}
              </div>
            )}
            {verdictBins.length > 0 && (
              <div style={{ marginTop: 6 }} data-testid="manual-verdict-bins">
                {verdictBins.map((b) => (
                  <div key={b.label} style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    <Text style={{ fontSize: 11 }}>{b.label}</Text>
                    <Tag color={binStatusLabel(b.status).color} style={{ marginInlineEnd: 0 }}>
                      {binStatusLabel(b.status).label}
                    </Tag>
                    <Text type="secondary" style={{ fontSize: 11 }}>
                      {b.placed === null ? '—' : b.placed} 装 / {b.unplaced === null ? '—' : b.unplaced} 未装
                      {b.errors.length ? ` · ${b.errors.join('、')}` : ' · 无 error'}
                    </Text>
                  </div>
                ))}
              </div>
            )}
            <Collapse size="small" ghost style={{ marginTop: 2 }}
              items={[{
                key: 'raw',
                label: <span style={{ fontSize: 11 }}>原始 JSON（复核用）</span>,
                children: (
                  <pre data-testid="manual-verdict-raw"
                    style={{ fontSize: 10, maxHeight: 200, overflow: 'auto', margin: 0 }}>
                    {JSON.stringify(activeVerdict, null, 2)}
                  </pre>
                ),
              }]} />
          </div>} />
      )}

      <Card size="small" title="统一三维工作台"
        data-testid="manual-unified-scene-notice" style={{ marginBottom: 10 }}>
        <Alert type="info" showIcon
          message="人工摆放统一在页面上方「唯一正式三维场景」中进行"
          description="左侧 Cargo Dock 已整合待装货物池、已放/暂存计数与货物属性 Inspector；支持拖拽、Q/E 旋转、目标层/高度调整、暂存与重力落位，每次应用仍由服务端 preview 与生产 Validator 复核后写正式版本。本区域不再重复挂载第二套三维场景或货物池。"
          style={{ marginBottom: 8 }} />
        <Button size="small" type="primary" data-testid="manual-open-unified-scene"
          onClick={() => { if (plan) onOpenSharedLab?.(plan, slot) }}>
          在统一三维场景中打开当前柜位
        </Button>
      </Card>

      <Card size="small" title="装载状态（服务端计数）" data-testid="manual-stats">
        <Row gutter={8}>
          <Col span={8}><Statistic title="已装" value={placedCount}
            valueStyle={{ fontSize: 20 }} /></Col>
          <Col span={8}><Statistic title="待装" value={pool.length}
            valueStyle={{ fontSize: 20 }} /></Col>
          <Col span={8}><Statistic title="总件数" value={totalCount}
            valueStyle={{ fontSize: 20 }} /></Col>
        </Row>
        {binStats && (
          <div style={{ marginTop: 6, fontSize: 11, color: '#64748b' }}>
            本柜 {binStats.placed} 件 · {binStats.volume_m3} m³ · {binStats.mass_kg} kg ·
            最高 {binStats.stack_height_mm} mm
          </div>
        )}
        <Divider style={{ margin: '8px 0' }} />
        <Text type="secondary" style={{ fontSize: 11 }}>
          这里的数字全部来自服务端快照现算；前端不推导装载率，也不把「还没放完」
          显示成「已通过」。
        </Text>
      </Card>
    </div>
  )
}
