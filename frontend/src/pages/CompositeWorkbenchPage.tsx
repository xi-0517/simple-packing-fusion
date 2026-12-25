/**
 * P3.1 — 货物组合编辑器（Composite Loading Unit Editor）。
 *
 * 定位（重新梳理）：本页是**货物组合编辑器**，不是第二个独立装箱求解工作台：
 *   - 三级模型：SKU_BATCH（仅输入层批量，生成独立实例）
 *             → VIRTUAL_GROUP（虚拟货组：非物理单元，可拆分/展开，不能作为
 *               固定实体加入正式装箱工作台）
 *             → UNITIZED_LOAD（物理组合单元：单一实体，整体移动/旋转，可加入
 *               正式装箱工作台）
 *   - 只做组合建模、单件调整、拆分/展开/重组与整体变换；不运行求解器、不写
 *     正式 V351 Plan（预览/提交均只作用在组合单元自身版本链，服务端裁决）。
 *   - 组合操作先预览（persist=false，零写入）再显式提交（幂等 operation_id）；
 *     动效只作用于渲染层，不重建场景引擎、不改写权威坐标。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, Button, Card, Input, InputNumber, Select, Space, Switch, Table, Tag, Tooltip, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  AppstoreAddOutlined, ArrowRightOutlined, CheckCircleOutlined, ExperimentOutlined,
  InboxOutlined, ReloadOutlined, SaveOutlined, ScissorOutlined, SwapOutlined,
} from '@ant-design/icons'
import {
  applyCompositeOperation, createBatch, createCargoType, createComposite,
  evaluateCastIronScenario, listBatches, listCargoTypes, listComposites, recombineComposite,
  updateCargoType,
  type BatchView, type CargoTypeView, type CompositeMemberView, type CompositeView, type OperationResult,
  type ScenarioResult,
} from '../api/composite'
import CompositeViewport3D from '../components/composite/CompositeViewport3D'
import MotionStatusPill from '../components/motion/MotionStatusPill'
import { motionProbe, type MotionFeedbackState } from '../design/motion'
import { addHandoff } from '../components/composite/compositeHandoff'

const { Text } = Typography

type PendingOp = {
  operationId: string
  opType: string
  params: Record<string, unknown>
  previewVersion: number
  previewHash: string
}

type KindTab = 'SKU_BATCH' | 'VIRTUAL_GROUP' | 'UNITIZED_LOAD'

const KIND_META: Record<KindTab, { label: string; short: string; color: string; semantics: string }> = {
  SKU_BATCH: {
    label: 'SKU_BATCH · 批量录入', short: 'SKU 批量', color: 'default',
    semantics: '仅输入层：按 SKU 批量生成独立货物实例，本身不是组合单元、不占柜内空间。',
  },
  VIRTUAL_GROUP: {
    label: 'VIRTUAL_GROUP · 虚拟货组', short: '虚拟货组', color: 'blue',
    semantics: '非物理单元：只表达成员分组与相对排布，可拆分 / 展开 / 重组；不会被当作已固定的实体货物，也不能直接加入正式装箱工作台。',
  },
  UNITIZED_LOAD: {
    label: 'UNITIZED_LOAD · 物理组合单元', short: '物理单元', color: 'purple',
    semantics: '单一物理实体：有外廓/毛重/皮重，整体移动与旋转；不可拆分；可整体加入正式装箱工作台作为一件物理组合货物。',
  },
}

function normalizeView(view: CompositeView, fallbackId?: string): CompositeView {
  return {
    ...view,
    id: view.id || view.composite_id || fallbackId || '',
    composite_id: view.composite_id || view.id || fallbackId || '',
    current_version: view.current_version ?? view.version ?? 1,
    current_hash: view.current_hash ?? view.content_hash ?? '',
  }
}

function fmtNum(v: unknown, digits = 0): string {
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  return n.toFixed(digits)
}

export default function CompositeWorkbenchPage(
  { onNavigate }: { onNavigate?: (page: string) => void } = {},
) {
  // ---- 层级导航 ----
  const [kindFocus, setKindFocus] = useState<KindTab>('SKU_BATCH')
  const [intentNote, setIntentNote] = useState<string | null>(null)

  // ---- 1 · SKU_BATCH ----
  const [sku, setSku] = useState('APPAREL-BOX')
  const [name, setName] = useState('服装纸箱')
  const [dimL, setDimL] = useState(400)
  const [dimW, setDimW] = useState(300)
  const [dimH, setDimH] = useState(250)
  const [unitWeight, setUnitWeight] = useState(6.5)
  const [quantity, setQuantity] = useState(30)
  const [cargoTypes, setCargoTypes] = useState<CargoTypeView[]>([])
  const [batches, setBatches] = useState<BatchView[]>([])
  const [activeBatch, setActiveBatch] = useState<BatchView | null>(null)

  // ---- 2 · VIRTUAL_GROUP ----
  const [rows, setRows] = useState(4)
  const [cols, setCols] = useState(3)

  // ---- 3 · UNITIZED_LOAD ----
  const [uName, setUName] = useState('纸箱 · 集装托盘单元')
  const [uOuterL, setUOuterL] = useState(1200)
  const [uOuterW, setUOuterW] = useState(1000)
  const [uOuterH, setUOuterH] = useState(1250)
  const [uGross, setUGross] = useState(210)
  const [uTare, setUTare] = useState(25)
  const [uPallet, setUPallet] = useState('PALLET')
  const [uStackable, setUStackable] = useState(true)
  const [uMaxLayers, setUMaxLayers] = useState(2)
  const [uMaxTopLoad, setUMaxTopLoad] = useState(300)
  const [uWrapping, setUWrapping] = useState('STRETCH_FILM')
  const [uSeal, setUSeal] = useState('')
  const [uBatchId, setUBatchId] = useState<string | null>(null)
  const [uNoMembers, setUNoMembers] = useState(false)

  // ---- 组合与操作 ----
  const [composites, setComposites] = useState<CompositeView[]>([])
  const [current, setCurrent] = useState<CompositeView | null>(null)
  const [persistedVersion, setPersistedVersion] = useState(0)
  const [persistedHash, setPersistedHash] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingOp | null>(null)
  const [lastResult, setLastResult] = useState<OperationResult | null>(null)
  const [motionState, setMotionState] = useState<MotionFeedbackState>('idle')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const opSeq = useRef(0)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  // 单件调整输入
  const [adjDx, setAdjDx] = useState(50)
  const [adjDy, setAdjDy] = useState(0)
  const [adjDz, setAdjDz] = useState(0)

  // 场景专项
  const [baseSku, setBaseSku] = useState('CAST-CRATE')
  const [topSku, setTopSku] = useState('APPAREL-BOX')
  const [topCount, setTopCount] = useState(10)
  const [capacityKg, setCapacityKg] = useState(100)
  const [scenario, setScenario] = useState<ScenarioResult | null>(null)
  const [scenarioBusy, setScenarioBusy] = useState(false)

  const scheduleIdle = useCallback(() => {
    if (idleTimer.current) clearTimeout(idleTimer.current)
    idleTimer.current = setTimeout(() => setMotionState('idle'), 900)
  }, [])

  useEffect(() => {
    try {
      const intent = window.localStorage.getItem('spf.composite.intent')
      window.localStorage.removeItem('spf.composite.intent')
      if (intent === 'batch') {
        setKindFocus('SKU_BATCH')
        setIntentNote('已从主工作台 Cargo Dock 进入：先批量录入 SKU（生成独立实例），再创建虚拟货组或物理组合单元。')
      } else if (intent === 'build') {
        setKindFocus('VIRTUAL_GROUP')
        setIntentNote('已从主工作台 Cargo Dock 进入：使用已有批次创建虚拟货组，或切到 UNITIZED_LOAD 创建可加入正式装箱的物理组合单元。')
      }
    } catch { /* ignore */ }
  }, [])

  const refreshLists = useCallback(async () => {
    try {
      const [types, batchList, compList] = await Promise.all([
        listCargoTypes(), listBatches(), listComposites().catch(() => ({ composites: [] as CompositeView[], count: 0 })),
      ])
      setCargoTypes(types.cargo_types)
      setBatches(batchList.batches)
      setComposites(compList.composites.map((c) => normalizeView(c)))
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载货物/批次失败')
    }
  }, [])

  useEffect(() => {
    void refreshLists()
    return () => {
      if (idleTimer.current) clearTimeout(idleTimer.current)
    }
  }, [refreshLists])

  // 默认把当前批次带进物理单元表单的来源批次
  useEffect(() => {
    if (!uBatchId && activeBatch) setUBatchId(activeBatch.id)
  }, [activeBatch, uBatchId])

  const newOperationId = (prefix: string): string => {
    opSeq.current += 1
    return `${prefix}-${Date.now()}-${opSeq.current}`
  }

  const errText = (err: unknown): string => {
    const e = err as { code?: string; message?: string }
    return e?.code ? `${e.code}: ${e.message || ''}` : (e?.message || '操作失败')
  }

  const focusSection = (kind: KindTab) => {
    setKindFocus(kind)
    const id = kind === 'SKU_BATCH' ? 'batch-entry-card' : kind === 'VIRTUAL_GROUP' ? 'group-card' : 'unitized-card'
    const el = document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
    el?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }

  // ---- create batch (SKU_BATCH) ----
  const createBatchEntry = async () => {
    setBusy(true); setError(null); setNotice(null); setMotionState('validating')
    try {
      const typePayload = {
        sku_code: sku.trim(), name: name.trim() || sku.trim(),
        length_mm: Number(dimL), width_mm: Number(dimW), height_mm: Number(dimH),
        unit_weight_kg: Number(unitWeight), packaging_type: 'carton',
        can_rotate_90: true, stackable: true, stackable_known: true,
        max_stack_layers: 4, max_top_load_kg: 120, top_load_bearing_known: true,
      }
      let typeRow: CargoTypeView | null = null
      try {
        typeRow = await createCargoType(typePayload)
      } catch (err) {
        const e = err as { code?: string }
        if (e?.code !== 'SKU_CODE_EXISTS') throw err
        const existing = await listCargoTypes()
        typeRow = existing.cargo_types.find((t) => t.sku_code === typePayload.sku_code) || null
        if (!typeRow) throw err
      }
      const batch = await createBatch({ cargo_type_id: typeRow.id, sku_code: typeRow.sku_code, quantity: Number(quantity) })
      setActiveBatch(batch)
      setUBatchId(batch.id)
      await refreshLists()
      setNotice(`已批量录入 ${batch.active_count} 件独立货物实例（SKU_BATCH 仅输入层，非物理组合）`)
      motionProbe.recordCanonicalWrite('batch-entry')
      setMotionState('success')
      scheduleIdle()
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }

  // ---- create VIRTUAL_GROUP ----
  const createGroup = async () => {
    if (!activeBatch) { setError('请先批量录入一个批次'); return }
    setBusy(true); setError(null); setNotice(null); setMotionState('loading')
    try {
      const created = await createComposite({
        composite_kind: 'VIRTUAL_GROUP',
        name: `${activeBatch.name} · ${rows}×${cols} 虚拟货组`,
        batch_id: activeBatch.id,
        layout: { rows: Number(rows), cols: Number(cols) },
      })
      const view = normalizeView(created)
      setCurrent(view)
      setPersistedVersion(view.current_version || 1)
      setPersistedHash(view.current_hash || '')
      setComposites((prev) => [view, ...prev])
      setSelectedId(null); setPending(null); setLastResult(null)
      motionProbe.recordCanonicalWrite('composite-create')
      const spec = view.layout_spec as Record<string, unknown> | undefined
      setNotice(`已创建虚拟货组（非物理单元）：${view.member_count ?? view.members.length} 件，${spec?.layers ?? '?'} 层，余量 ${spec?.remainder_count ?? 0} 件保留`)
      setMotionState('success')
      scheduleIdle()
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }

  // ---- create UNITIZED_LOAD ----
  const createUnitized = async () => {
    const batch = uNoMembers ? null : (batches.find((b) => b.id === uBatchId) || activeBatch)
    if (!uNoMembers && !batch) {
      setError('物理组合单元需要成员来源：请先批量录入一个批次并选择「成员来源批次」，或打开「不含成员」按整箱 / 托盘单一实体创建。')
      setMotionState('error')
      return
    }
    const memberIds = batch ? batch.cargo_ids : []
    setBusy(true); setError(null); setNotice(null); setMotionState('loading')
    try {
      const created = await createComposite({
        composite_kind: 'UNITIZED_LOAD',
        name: uName.trim() || `物理组合单元 · ${memberIds.length} 件`,
        cargo_ids: memberIds,
        // P3.1：不含成员时不能携带 batch_id——服务端会把批次实例当作成员锁定；
        // 显式 cargo_ids=[] 且无批次表示“整箱 / 托盘自身即单一实体”。
        ...(batch ? { batch_id: batch.id } : {}),
        layout: { rows: 1, cols: Math.max(1, memberIds.length) },
        origin: { x: 0, y: 0, z: 0 },
        unitized_spec: {
          outer_length_mm: Number(uOuterL), outer_width_mm: Number(uOuterW), outer_height_mm: Number(uOuterH),
          gross_weight_kg: Number(uGross), tare_weight_kg: Number(uTare),
          pallet_type: uPallet, stackable: uStackable,
          max_stack_layers: Number(uMaxLayers), max_top_load_kg: Number(uMaxTopLoad),
          wrapping: uWrapping, seal_no: uSeal.trim() || null,
        },
      })
      const view = normalizeView(created)
      setCurrent(view)
      setPersistedVersion(view.current_version || 1)
      setPersistedHash(view.current_hash || '')
      setComposites((prev) => [view, ...prev])
      setSelectedId(null); setPending(null); setLastResult(null)
      motionProbe.recordCanonicalWrite('composite-unitized-create')
      setNotice(`已创建物理组合单元（UNITIZED_LOAD，单一实体）：${view.name} · ${view.member_count ?? 0} 件成员 · 毛重 ${view.total_weight_kg} kg · 可整体加入正式装箱工作台`)
      setMotionState('success')
      scheduleIdle()
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }

  const promoteToUnitized = () => {
    if (!current) return
    if (current.composite_kind !== 'VIRTUAL_GROUP') return
    const env = current.envelope
    setUName(`${current.name} · 物理单元`)
    setUOuterL(Math.max(Number(env?.length_mm) || 0, 1))
    setUOuterW(Math.max(Number(env?.width_mm) || 0, 1))
    setUOuterH(Math.max(Number(env?.height_mm) || 0, 1))
    setUGross(Math.max(Number(current.total_weight_kg) || 0, 0.1))
    // P3.1：虚拟货组的散件实例已被该货组锁定，提升为物理单元时按“单一实体”创建
    // （不含成员，不重复锁定/释放原货组散件；原虚拟货组保持不变）。
    setUBatchId(null)
    setUNoMembers(true)
    focusSection('UNITIZED_LOAD')
    setNotice('已按当前虚拟货组的包络与重量预填物理组合单元（单一实体，不含散件成员；原虚拟货组保持不变，尚未创建）。确认外廓 / 毛重 / 皮重后点「创建物理组合单元」。')
  }

  // ---- operations (preview → commit) ----
  const runPreview = useCallback(async (opType: string, params: Record<string, unknown>, visual: MotionFeedbackState) => {
    if (!current) return
    setBusy(true); setError(null); setNotice(null)
    setMotionState('validating')
    const operationId = newOperationId('web')
    try {
      const res = await applyCompositeOperation(current.id, {
        operation_id: operationId, op_type: opType, params,
        preview: true, persist: false, expected_hash: persistedHash || undefined,
      })
      const view = normalizeView(res.composite as unknown as CompositeView, current.id)
      setCurrent(view)
      setPending({
        operationId, opType, params,
        previewVersion: res.version,
        previewHash: res.content_hash,
      })
      setLastResult(res)
      setMotionState(visual)
      scheduleIdle()
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }, [current, persistedHash, scheduleIdle])

  const commitPending = useCallback(async () => {
    if (!current || !pending) return
    setBusy(true); setError(null); setNotice(null); setMotionState('solving')
    try {
      const res = await applyCompositeOperation(current.id, {
        operation_id: pending.operationId, op_type: pending.opType, params: pending.params,
        preview: false, persist: true, expected_hash: persistedHash || undefined,
      })
      const view = normalizeView(res.composite as unknown as CompositeView, current.id)
      setCurrent(view)
      setPersistedVersion(res.version)
      setPersistedHash(res.content_hash)
      setPending(null)
      setLastResult(res)
      motionProbe.recordCanonicalWrite('composite-op-commit')
      setComposites((prev) => prev.map((c) => (c.id === view.id ? view : c)))
      setNotice(`已提交 ${res.op_type}（幂等号 ${res.operation_id}）· 版本 v${res.version}`)
      setMotionState('success')
      scheduleIdle()
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }, [current, pending, persistedHash, scheduleIdle])

  const handleDragEnd = useCallback((dx: number, dy: number) => {
    if (!current || busy) return
    motionProbe.recordInteraction('viewport-drag-commit')
    void runPreview('MOVE', { dx, dy, dz: 0 }, 'rotating')
  }, [current, busy, runPreview])

  const doRecombine = async () => {
    if (!current) return
    setBusy(true); setError(null); setMotionState('loading')
    try {
      const ids = current.members.map((m) => m.cargo_id)
      const res = await recombineComposite(current.id, {
        cargo_ids: ids, layout: { rows: Number(cols), cols: Number(rows) },
        operation_id: newOperationId('recombine'),
      })
      const next = normalizeView(res.new_composite)
      setCurrent(next)
      setPersistedVersion(next.current_version || 1)
      setPersistedHash(next.current_hash || next.content_hash || '')
      setComposites((prev) => [next, ...prev.map((c) => (c.id === current.id ? { ...c, status: 'SUPERSEDED' } : c))])
      setPending(null); setSelectedId(null)
      motionProbe.recordCanonicalWrite('composite-recombine')
      setNotice(`已重组为 ${next.id.slice(0, 8)}…（${cols}×${rows} 布局互换），原组合标记 SUPERSEDED`)
      setMotionState('success')
      scheduleIdle()
    } catch (err) {
      setError(errText(err))
      setMotionState('error')
    } finally {
      setBusy(false)
    }
  }

  const loadExisting = (id: string) => {
    const found = composites.find((c) => c.id === id)
    if (!found) return
    const view = normalizeView(found)
    setCurrent(view)
    setPersistedVersion(view.current_version || 1)
    setPersistedHash(view.current_hash || '')
    setPending(null); setSelectedId(null); setLastResult(null)
    setNotice(`已载入组合 ${view.name}（${view.composite_kind} · ${view.status}）`)
  }

  const addCurrentToFormal = () => {
    if (!current) return
    if (current.composite_kind !== 'UNITIZED_LOAD') {
      setError('只有 UNITIZED_LOAD 物理组合单元可以作为固定实体加入正式装箱工作台；VIRTUAL_GROUP 是非物理单元，请先提升为物理组合单元。')
      setMotionState('error')
      return
    }
    if (current.status !== 'ACTIVE') {
      setError(`组合状态为 ${current.status}，只有 ACTIVE 的物理组合单元可以加入正式装箱工作台。`)
      setMotionState('error')
      return
    }
    addHandoff({
      id: current.id,
      name: current.name,
      composite_kind: 'UNITIZED_LOAD',
      member_count: current.member_count ?? current.members.length,
      total_count: current.total_count,
      total_weight_kg: current.total_weight_kg,
      envelope: (current.envelope ?? null) as unknown as Record<string, unknown> | null,
      unitized_spec: current.unitized_spec ?? null,
      version: current.current_version ?? null,
    })
    motionProbe.recordInteraction('composite-add-to-formal')
    motionProbe.recordCanonicalWrite('composite-handoff')
    setNotice(`已将物理组合单元「${current.name}」加入正式装箱工作台（主工作台 Cargo Dock → 组合货物）；它是单一物理实体，作为整体参考，不拆分成员。`)
    setMotionState('success')
    scheduleIdle()
    window.setTimeout(() => onNavigate?.('simple-packing'), 450)
  }

  // ---- scenario ----
  const ensureDemoTypes = async () => {
    setScenarioBusy(true); setError(null)
    try {
      const defs = [
        {
          sku_code: baseSku.trim() || 'CAST-CRATE', name: '大型铸件木箱',
          length_mm: 1600, width_mm: 1200, height_mm: 900, unit_weight_kg: 850,
          packaging_type: 'crate', can_rotate_90: false,
          stackable: true, stackable_known: true,
          max_stack_layers: 1, max_top_load_kg: null, top_load_bearing_known: false,
        },
        {
          sku_code: topSku.trim() || 'APPAREL-BOX', name: '服装纸箱',
          length_mm: 400, width_mm: 300, height_mm: 250, unit_weight_kg: 6.5,
          packaging_type: 'carton', can_rotate_90: true,
          stackable: true, stackable_known: true,
          max_stack_layers: 4, max_top_load_kg: 120, top_load_bearing_known: true,
        },
      ]
      for (const def of defs) {
        try {
          await createCargoType(def)
        } catch (err) {
          const e = err as { code?: string }
          if (e?.code !== 'SKU_CODE_EXISTS') throw err
        }
      }
      await refreshLists()
      setNotice('示例货物类型已就绪（铸件木箱初始不含顶部承载证据）')
    } catch (err) {
      setError(errText(err))
    } finally {
      setScenarioBusy(false)
    }
  }

  const runScenario = async () => {
    setScenarioBusy(true); setError(null)
    try {
      const res = await evaluateCastIronScenario({
        base_sku: baseSku.trim(), top_sku: topSku.trim(),
        top_count: Number(topCount), layout: { rows: 2, cols: 3, layers: 2 }, container_code: '40GP',
      })
      setScenario(res)
    } catch (err) {
      setError(errText(err))
    } finally {
      setScenarioBusy(false)
    }
  }

  const addBearingEvidence = async () => {
    setScenarioBusy(true); setError(null)
    try {
      await updateCargoType(baseSku.trim(), {
        top_load_bearing_known: true, max_top_load_kg: Number(capacityKg),
        stackable: true, stackable_known: true,
      })
      await runScenario()
      setNotice(`已为 ${baseSku} 补充顶部承载证据（${capacityKg} kg）并独立复算`)
    } catch (err) {
      setError(errText(err))
    } finally {
      setScenarioBusy(false)
    }
  }

  const memberRows = useMemo(() => current?.members || [], [current])
  const selectedMember: CompositeMemberView | null = useMemo(
    () => memberRows.find((m) => m.cargo_id === selectedId) || null, [memberRows, selectedId])
  const isVirtual = current?.composite_kind === 'VIRTUAL_GROUP'
  const isUnitized = current?.composite_kind === 'UNITIZED_LOAD'
  const canAddToFormal = Boolean(current && isUnitized && current.status === 'ACTIVE')
  const addToFormalReason = !current
    ? '请先创建或载入一个组合'
    : isVirtual
      ? 'VIRTUAL_GROUP 是非物理单元，不能作为固定实体加入正式装箱工作台；请先「提升为物理组合单元」'
      : current.status !== 'ACTIVE'
        ? `组合状态为 ${current.status}，不可加入`
        : '作为单一物理实体加入主工作台 Cargo Dock 的组合货物区（不拆分成员）'

  const columns: ColumnsType<CompositeMemberView> = [
    {
      title: '货物实例', dataIndex: 'cargo_id', width: 168,
      render: (v: string) => <Text code className="cmp-member-id">{v}</Text>,
    },
    {
      title: '局部 x / y / z (mm)', width: 158,
      render: (_, m) => <span className="ds-num">{fmtNum(m.local.x)} / {fmtNum(m.local.y)} / {fmtNum(m.local.z)}</span>,
    },
    {
      title: '世界 x / y / z (mm)', width: 158,
      render: (_, m) => m.world
        ? <span className="ds-num">{fmtNum(m.world.x)} / {fmtNum(m.world.y)} / {fmtNum(m.world.z)}</span>
        : '—',
    },
    { title: '旋转', width: 64, align: 'center', render: (_, m) => <span className="ds-num">{m.rotation}°</span> },
    { title: '层', width: 46, align: 'center', render: (_, m) => <span className="ds-num">{m.tier ?? 0}</span> },
    {
      title: '尺寸 L×W×H (mm)', width: 134,
      render: (_, m) => <span className="ds-num">{m.length_mm}×{m.width_mm}×{m.height_mm}</span>,
    },
  ]

  const verdictColor = scenario
    ? (scenario.verdict === 'FEASIBLE_INDEPENDENT_RECOMPUTE' ? 'green'
      : scenario.verdict.startsWith('VIOLATION') ? 'red'
        : scenario.verdict === 'NOT_ALLOWED' ? 'red' : 'gold')
    : 'default'

  return (
    <div data-testid="composite-page" className="cmp-editor">
      {/* ---- Page header ---- */}
      <header className="cmp-header">
        <div className="cmp-header__main">
          <div className="cmp-header__title-row">
            <Typography.Title level={4} className="cmp-header__title">货物组合编辑器</Typography.Title>
            <Tag color="blue" bordered={false}>CR-01 Composite Loading Unit</Tag>
            <Tag bordered={false}>组合装载工作台 · 非独立求解工作台</Tag>
            <MotionStatusPill state={motionState} label={
              motionState === 'idle' ? '空闲' : motionState === 'loading' ? '场景加载'
                : motionState === 'validating' ? '预览/校验中' : motionState === 'solving' ? '提交中'
                  : motionState === 'gravity' ? '重力落位' : motionState === 'rotating' ? '整体变换'
                    : motionState === 'success' ? '已完成' : motionState === 'error' ? '异常' : motionState
            } detail={current ? `v${persistedVersion}` : undefined} testId="scene-status-pill" />
          </div>
          <div className="cmp-header__sub">
            三级模型：<b>SKU_BATCH</b>（输入层）→ <b>VIRTUAL_GROUP</b>（非物理分组，可拆分）→ <b>UNITIZED_LOAD</b>（单一物理实体，可整体加入正式装箱）。
            坐标均以服务端返回为准；3D 动效只作用于渲染层，不重建场景引擎、不改写权威坐标。
          </div>
        </div>
        <div className="cmp-header__side">
          <span className="cmp-header__load-label">载入已有组合</span>
          <Select
            size="small"
            className="cmp-header__load"
            style={{ width: 230 }}
            placeholder="选择已创建的组合"
            value={current && composites.some((c) => c.id === current.id) ? current.id : undefined}
            onChange={loadExisting}
            data-testid="composite-load-select"
            options={composites.map((c) => ({
              value: c.id,
              label: `${c.name.slice(0, 18)} · ${c.composite_kind === 'UNITIZED_LOAD' ? '物理单元' : '虚拟货组'} · ${c.status}`,
            }))}
            notFoundContent="暂无已创建组合"
          />
          <Button size="small" icon={<ReloadOutlined />} onClick={() => { void refreshLists() }}>刷新</Button>
        </div>
      </header>

      {/* ---- Level tabs (anchors, all sections remain visible) ---- */}
      <div className="cmp-levels" role="tablist" aria-label="组合层级" data-testid="composite-kind-tabs">
        {(['SKU_BATCH', 'VIRTUAL_GROUP', 'UNITIZED_LOAD'] as KindTab[]).map((kind, i) => (
          <button
            key={kind}
            type="button"
            role="tab"
            aria-selected={kindFocus === kind}
            data-testid={`composite-kind-${kind}`}
            data-active={kindFocus === kind ? '1' : '0'}
            className={`cmp-levels__tab${kindFocus === kind ? ' is-active' : ''} cmp-levels__tab--${kind.toLowerCase()}`}
            onClick={() => focusSection(kind)}
          >
            <span className="cmp-levels__index">{i + 1}</span>
            <span className="cmp-levels__text">
              <b>{KIND_META[kind].label}</b>
              <em>{KIND_META[kind].semantics}</em>
            </span>
          </button>
        ))}
      </div>

      {intentNote && (
        <Alert className="cmp-banner" type="info" showIcon closable onClose={() => setIntentNote(null)}
          message={intentNote} data-testid="composite-intent-note" />
      )}
      {error && <Alert className="cmp-banner" type="error" showIcon message={error} closable
        onClose={() => setError(null)} data-testid="composite-error" />}
      {notice && <Alert className="cmp-banner" type="success" showIcon message={notice} closable
        onClose={() => setNotice(null)} data-testid="composite-notice" />}

      <div className="cmp-layout">
        {/* ================= LEFT: build column ================= */}
        <div className="cmp-col cmp-col--left">
          <Card size="small" className="cmp-card panel-transition" data-testid="batch-entry-card"
            title={<span className="cmp-card__title"><span className="cmp-step">1</span>批量录入 <small>SKU_BATCH · 仅输入层</small></span>}>
            <div className="cmp-form-grid cmp-form-grid--4">
              <label className="cmp-field"><span>SKU</span>
                <Input size="small" value={sku} onChange={(e) => setSku(e.target.value)} data-testid="ct-sku" />
              </label>
              <label className="cmp-field cmp-field--span2"><span>名称</span>
                <Input size="small" value={name} onChange={(e) => setName(e.target.value)} data-testid="ct-name" />
              </label>
              <label className="cmp-field"><span>长 mm</span>
                <InputNumber size="small" value={dimL} onChange={(v) => setDimL(Number(v || 0))} data-testid="ct-l" />
              </label>
              <label className="cmp-field"><span>宽 mm</span>
                <InputNumber size="small" value={dimW} onChange={(v) => setDimW(Number(v || 0))} data-testid="ct-w" />
              </label>
              <label className="cmp-field"><span>高 mm</span>
                <InputNumber size="small" value={dimH} onChange={(v) => setDimH(Number(v || 0))} data-testid="ct-h" />
              </label>
              <label className="cmp-field"><span>单重 kg</span>
                <InputNumber size="small" step={0.5} value={unitWeight} onChange={(v) => setUnitWeight(Number(v || 0))} data-testid="ct-weight" />
              </label>
              <label className="cmp-field"><span>数量</span>
                <InputNumber size="small" min={1} value={quantity} onChange={(v) => setQuantity(Number(v || 0))} data-testid="batch-qty" />
              </label>
            </div>
            <div className="cmp-actions-row">
              <Button type="primary" size="small" loading={busy} onClick={() => { void createBatchEntry() }} data-testid="btn-create-batch">
                建档并批量录入（生成独立实例）
              </Button>
              <Button size="small" onClick={() => { void refreshLists() }}>刷新</Button>
            </div>
            {activeBatch && (
              <div data-testid="batch-summary" data-batch-id={activeBatch.id} data-active-count={activeBatch.active_count}
                className="cmp-summary-box">
                <div className="cmp-summary-box__row">
                  <span>批次 <Text code>{activeBatch.batch_code}</Text></span>
                  <Tag color="green" bordered={false}>is_input_layer_only=true</Tag>
                </div>
                <div className="cmp-summary-box__meta ds-num">
                  实例 {activeBatch.active_count} 件 · {activeBatch.cargo_ids[0]} … {activeBatch.cargo_ids[activeBatch.cargo_ids.length - 1]} · 总重 {activeBatch.total_weight_kg} kg
                </div>
              </div>
            )}
            {batches.length > 0 && (
              <label className="cmp-field cmp-field--block">
                <span>当前批次（用于创建虚拟货组 / 物理单元成员）</span>
                <Select
                  size="small"
                  value={activeBatch?.id}
                  onChange={(id) => {
                    const b = batches.find((x) => x.id === id) || null
                    setActiveBatch(b)
                    if (b) setUBatchId(b.id)
                  }}
                  options={batches.map((b) => ({ value: b.id, label: `${b.batch_code} · ${b.active_count} 件 · ¥SKU ${cargoTypes.find((t) => t.id === b.cargo_type_id)?.sku_code || ''}` }))}
                  data-testid="batch-select"
                />
              </label>
            )}
          </Card>

          <Card size="small" className="cmp-card panel-transition" data-testid="group-card"
            title={<span className="cmp-card__title"><span className="cmp-step">2</span>虚拟货组 <small>VIRTUAL_GROUP · 非物理单元</small></span>}>
            <div className="cmp-inline-row">
              <label className="cmp-field"><span>排布 行</span>
                <InputNumber size="small" min={1} max={10} value={rows} onChange={(v) => setRows(Number(v || 4))} data-testid="layout-rows" />
              </label>
              <label className="cmp-field"><span>列</span>
                <InputNumber size="small" min={1} max={10} value={cols} onChange={(v) => setCols(Number(v || 3))} data-testid="layout-cols" />
              </label>
              <Button type="primary" size="small" loading={busy} disabled={!activeBatch} onClick={() => { void createGroup() }} data-testid="btn-create-group">
                由批次创建虚拟货组
              </Button>
            </div>
            <div className="cmp-hint">
              每层 {Number(rows) * Number(cols)} 件；余量保留在最后一层（KEEP_AS_PARTIAL_LAYER）。虚拟货组不会被当作已固定的实体货物。
            </div>
          </Card>

          <Card size="small" className="cmp-card panel-transition" data-testid="unitized-card"
            title={<span className="cmp-card__title"><span className="cmp-step">3</span>物理组合单元 <small>UNITIZED_LOAD · 单一实体</small></span>}>
            <div className="cmp-form-grid cmp-form-grid--2">
              <label className="cmp-field cmp-field--span2"><span>名称</span>
                <Input size="small" value={uName} onChange={(e) => setUName(e.target.value)} data-testid="unitized-name" />
              </label>
              <label className="cmp-field cmp-field--span2"><span>成员来源批次</span>
                <Select
                  size="small" allowClear placeholder="不选批次（无成员，纯单件实体）"
                  value={uBatchId ?? undefined}
                  onChange={(v) => setUBatchId(v ?? null)}
                  options={batches.map((b) => ({ value: b.id, label: `${b.batch_code} · ${b.active_count} 件` }))}
                  disabled={uNoMembers}
                  data-testid="unitized-source-batch"
                />
              </label>
              <div className="cmp-switch-row cmp-field--span2">
                <Switch size="small" checked={uNoMembers} onChange={setUNoMembers} data-testid="unitized-no-members" />
                <span>不含成员（整箱 / 托盘自身即单一不可分实体）</span>
              </div>
              <label className="cmp-field"><span>外廓长 mm</span>
                <InputNumber size="small" min={1} value={uOuterL} onChange={(v) => setUOuterL(Number(v || 0))} data-testid="unitized-outer-l" />
              </label>
              <label className="cmp-field"><span>外廓宽 mm</span>
                <InputNumber size="small" min={1} value={uOuterW} onChange={(v) => setUOuterW(Number(v || 0))} data-testid="unitized-outer-w" />
              </label>
              <label className="cmp-field"><span>外廓高 mm</span>
                <InputNumber size="small" min={1} value={uOuterH} onChange={(v) => setUOuterH(Number(v || 0))} data-testid="unitized-outer-h" />
              </label>
              <label className="cmp-field"><span>毛重 kg</span>
                <InputNumber size="small" min={0.1} step={1} value={uGross} onChange={(v) => setUGross(Number(v || 0))} data-testid="unitized-gross" />
              </label>
              <label className="cmp-field"><span>皮重 kg</span>
                <InputNumber size="small" min={0} step={1} value={uTare} onChange={(v) => setUTare(Number(v || 0))} data-testid="unitized-tare" />
              </label>
              <label className="cmp-field"><span>托盘 / 载体</span>
                <Select size="small" value={uPallet} onChange={setUPallet} data-testid="unitized-pallet"
                  options={[{ value: 'PALLET', label: '托盘' }, { value: 'CRATE', label: '木箱/框架' }, { value: 'NONE', label: '无' }]} />
              </label>
              <div className="cmp-switch-row">
                <Switch size="small" checked={uStackable} onChange={setUStackable} data-testid="unitized-stackable" />
                <span>允许堆码</span>
              </div>
              <label className="cmp-field"><span>最大堆码层</span>
                <InputNumber size="small" min={1} value={uMaxLayers} onChange={(v) => setUMaxLayers(Number(v || 1))} data-testid="unitized-max-layers" />
              </label>
              <label className="cmp-field"><span>最大顶载 kg</span>
                <InputNumber size="small" min={0} value={uMaxTopLoad} onChange={(v) => setUMaxTopLoad(Number(v || 0))} data-testid="unitized-max-top-load" />
              </label>
              <label className="cmp-field"><span>缠膜 / 加固</span>
                <Select size="small" value={uWrapping} onChange={setUWrapping} data-testid="unitized-wrapping"
                  options={[{ value: 'STRETCH_FILM', label: '缠绕膜' }, { value: 'STRAP', label: '打包带' }, { value: 'NONE', label: '无' }]} />
              </label>
              <label className="cmp-field"><span>封签号</span>
                <Input size="small" value={uSeal} placeholder="可选" onChange={(e) => setUSeal(e.target.value)} data-testid="unitized-seal" />
              </label>
            </div>
            <div className="cmp-actions-row">
              <Button type="primary" size="small" loading={busy} onClick={() => { void createUnitized() }} data-testid="btn-create-unitized">
                创建物理组合单元
              </Button>
              <Tooltip title={isVirtual ? '按当前虚拟货组包络/重量预填外廓与毛重，再创建物理组合单元（成员取当前批次）' : '先创建或载入一个虚拟货组'}>
                <Button size="small" icon={<SwapOutlined />} disabled={!isVirtual} onClick={promoteToUnitized} data-testid="btn-promote-unitized">
                  由当前虚拟货组提升
                </Button>
              </Tooltip>
            </div>
            <div className="cmp-hint">
              服务端校验：外廓必填且 &gt; 0；成员包络不得超出外廓（UNITIZED_MEMBERS_EXCEED_OUTER）；成员重量 + 皮重不得超毛重（UNITIZED_WEIGHT_EXCEEDS_GROSS）。物理单元不可拆分、不可展开为散件。
            </div>
          </Card>
        </div>

        {/* ================= RIGHT: viewport + operations + members ================= */}
        <div className="cmp-col cmp-col--main">
          <Card
            size="small"
            className="cmp-card cmp-card--viewport panel-transition"
            data-testid="viewport-card"
            title={<span className="cmp-card__title"><span className="cmp-step">4</span>三维预览 <small>{current ? `${current.name} · ${isUnitized ? '单一物理实体（整体变换）' : '虚拟货组（分组预览）'}` : '尚未创建组合'}</small></span>}
            extra={current ? (
              <Space size={6}>
                <Tag color={isUnitized ? 'purple' : 'blue'} bordered={false} data-testid="composite-kind-tag">{current.composite_kind}</Tag>
                <Tag color={current.status === 'ACTIVE' ? 'green' : 'default'} data-testid="composite-status">{current.status}</Tag>
              </Space>
            ) : null}
          >
            {current ? (
              <>
                <div className="cmp-viewport-wrap" data-kind={current.composite_kind}>
                  <CompositeViewport3D
                    compositeId={current.id}
                    members={current.members}
                    envelope={current.envelope}
                    selectedId={selectedId}
                    motionState={motionState}
                    onSelect={(id) => { setSelectedId(id); if (id) motionProbe.recordInteraction('member-select') }}
                    onDragEnd={handleDragEnd}
                  />
                </div>
                <div className="cmp-envelope-strip" data-testid="composite-envelope">
                  <span><em>外廓</em><b className="ds-num">{current.envelope.length_mm}×{current.envelope.width_mm}×{current.envelope.height_mm} mm</b></span>
                  <span><em>件数</em><b className="ds-num">{current.member_count ?? current.members.length}</b></span>
                  <span><em>总重</em><b className="ds-num">{current.total_weight_kg} kg</b></span>
                  <span><em>版本</em><b className="ds-num">v{current.current_version}</b></span>
                  <span><em>哈希</em><b className="ds-num">{String(current.current_hash || '').slice(0, 12)}</b></span>
                </div>
                {current.unitized_spec && (
                  <div className="cmp-unitized-strip" data-testid="unitized-spec-strip">
                    <Tag color="purple" bordered={false}>unitized_spec</Tag>
                    <span className="ds-num">毛重 {fmtNum(current.unitized_spec.gross_weight_kg, 1)} kg</span>
                    <span className="ds-num">皮重 {fmtNum(current.unitized_spec.tare_weight_kg, 1)} kg</span>
                    <span>载体 {String(current.unitized_spec.pallet_type ?? '—')}</span>
                    <span>可堆码 {current.unitized_spec.stackable ? '是' : '否'}</span>
                    <span>single_entity={String(current.unitized_spec.single_entity ?? true)}</span>
                  </div>
                )}
              </>
            ) : (
              <div data-testid="composite-empty" className="cmp-empty">
                <InboxOutlined className="cmp-empty__icon" />
                <div className="cmp-empty__title">尚未创建组合</div>
                <div className="cmp-empty__hint">
                  在左侧先批量录入 SKU（SKU_BATCH）并创建 <b>虚拟货组</b>，或直接创建 <b>物理组合单元（UNITIZED_LOAD）</b>；三维场景将在创建后以真实组合数据挂载。
                </div>
              </div>
            )}
          </Card>

          <div className="cmp-ops-row">
            <Card size="small" className="cmp-card panel-transition" data-testid="ops-card"
              title={<span className="cmp-card__title"><span className="cmp-step">5</span>组合操作 <small>先预览（零写入）再提交</small></span>}>
              <div className="cmp-btn-grid">
                <Button size="small" disabled={!current || busy} onClick={() => { void runPreview('MOVE', { dx: 100, dy: 0, dz: 0 }, 'rotating') }} data-testid="btn-op-move-x">整体 X+100</Button>
                <Button size="small" disabled={!current || busy} onClick={() => { void runPreview('ROTATE', { angle: 90 }, 'rotating') }} data-testid="btn-op-rotate">整体旋转 90°</Button>
                <Button size="small" disabled={!current || busy} onClick={() => { void runPreview('MOVE', { dz: 300 }, 'rotating') }} data-testid="btn-op-lift">抬升 +300</Button>
                <Button size="small" disabled={!current || busy} onClick={() => { void runPreview('MOVE', { z: 0 }, 'gravity') }} data-testid="btn-op-gravity">重力落位 z=0</Button>
                <Button size="small" disabled={!current || !selectedId || busy}
                  title="对选中成员做局部平移 +50 mm（需在 3D 或成员表选中一件）"
                  onClick={() => { if (selectedId) void runPreview('SINGLE_ADJUST', { cargo_id: selectedId, dx: 50, dy: 0, dz: 0 }, 'rotating') }} data-testid="btn-op-single">单件调整 +50</Button>
                <Button size="small" disabled={!current || busy} onClick={() => { void runPreview('EXPAND', {}, 'success') }} data-testid="btn-op-expand">展开散件</Button>
                <Button size="small" disabled={!current || busy} icon={<ScissorOutlined />}
                  title={isUnitized ? 'UNITIZED_LOAD 是单一物理实体，不支持拆分（会用 EXPAND 拒绝）' : '拆分选中成员（至少保留 1 件）'}
                  onClick={() => { if (selectedId) void runPreview('SPLIT', { cargo_ids: [selectedId] }, 'success') }} data-testid="btn-op-split">拆分选中</Button>
                <Button size="small" disabled={!current || busy} icon={<SwapOutlined />} onClick={() => { void doRecombine() }} data-testid="btn-op-recombine">拆分重组</Button>
                <Button size="small" disabled={!current || busy}
                  title="标记组合为 UNPLACED（不删除数据）"
                  onClick={() => { void runPreview('UNPLACE', {}, 'validating') }} data-testid="btn-op-unplace">标记未落位</Button>
              </div>
              <div className="cmp-commit-row">
                <Button type="primary" size="small" disabled={!pending || busy} loading={busy && motionState === 'solving'}
                  onClick={() => { void commitPending() }} data-testid="btn-op-commit">提交当前预览（幂等提交）</Button>
                <span data-testid="composite-version" data-persisted-version={persistedVersion} className="ds-num cmp-version">
                  已持久化 v<b>{persistedVersion}</b> · {persistedHash ? persistedHash.slice(0, 12) : '—'}
                </span>
              </div>
              {pending && (
                <div className="cmp-pending" data-testid="pending-op-tag">
                  <Tag color="blue" bordered={false}>{pending.opType}</Tag>
                  <span className="ds-num">待提交 · {pending.operationId.slice(0, 26)} · 预览 v{pending.previewVersion}</span>
                </div>
              )}
              {lastResult && (
                <div data-testid="op-result-banner" data-persisted={String(lastResult.persisted)} data-preview={String(lastResult.preview)}
                  className={`cmp-result ${lastResult.preview ? 'is-preview' : 'is-committed'}`}>
                  <b>{lastResult.op_type}</b>：{lastResult.preview ? '预览（未写入）' : '已提交'} · 版本 v{lastResult.version} ·
                  <span className="ds-num"> hash {lastResult.content_hash.slice(0, 12)}</span> · {lastResult.idempotent_replay ? '幂等重放' : '首次执行'}
                </div>
              )}
            </Card>

            <Card size="small" className="cmp-card panel-transition" data-testid="member-adjust-card"
              title={<span className="cmp-card__title"><span className="cmp-step">6</span>单件调整 <small>{selectedMember ? selectedMember.cargo_id : '先选中一名成员'}</small></span>}>
              {selectedMember ? (
                <div data-testid="selected-member-info" className="cmp-selected-info">
                  <div className="cmp-selected-info__row">
                    <Text code>{selectedMember.cargo_id}</Text>
                    <Tag bordered={false}>旋转 {selectedMember.rotation}°</Tag>
                    <Tag bordered={false} color="blue">tier {selectedMember.tier ?? 0}</Tag>
                  </div>
                  <div className="cmp-selected-info__pose ds-num">
                    世界坐标 ({fmtNum(selectedMember.world?.x)}, {fmtNum(selectedMember.world?.y)}, {fmtNum(selectedMember.world?.z)}) ·
                    局部 ({fmtNum(selectedMember.local.x)}, {fmtNum(selectedMember.local.y)}, {fmtNum(selectedMember.local.z)})
                  </div>
                </div>
              ) : (
                <div className="cmp-hint cmp-hint--box">
                  在三维视口点击成员，或在下方成员清单选择一行；随后可做局部 XYZ 微调、单件旋转、拆分。
                </div>
              )}
              <div className="cmp-inline-row cmp-inline-row--tight">
                <label className="cmp-field"><span>ΔX mm</span>
                  <InputNumber size="small" value={adjDx} onChange={(v) => setAdjDx(Number(v || 0))} disabled={!selectedMember} data-testid="single-dx" />
                </label>
                <label className="cmp-field"><span>ΔY mm</span>
                  <InputNumber size="small" value={adjDy} onChange={(v) => setAdjDy(Number(v || 0))} disabled={!selectedMember} data-testid="single-dy" />
                </label>
                <label className="cmp-field"><span>ΔZ mm</span>
                  <InputNumber size="small" value={adjDz} onChange={(v) => setAdjDz(Number(v || 0))} disabled={!selectedMember} data-testid="single-dz" />
                </label>
              </div>
              <div className="cmp-actions-row">
                <Button size="small" type="primary" ghost disabled={!selectedMember || !selectedId || busy}
                  onClick={() => { if (selectedId) void runPreview('SINGLE_ADJUST', { cargo_id: selectedId, dx: adjDx, dy: adjDy, dz: adjDz }, 'rotating') }}
                  data-testid="btn-apply-single">单件平移（预览）</Button>
                <Button size="small" disabled={!selectedMember || !selectedId || busy}
                  onClick={() => { if (selectedId && selectedMember) void runPreview('SINGLE_ADJUST', { cargo_id: selectedId, rotation: (selectedMember.rotation + 90) % 360 }, 'rotating') }}
                  data-testid="btn-single-rotate-90">旋转 90°</Button>
                <Button size="small" disabled={!selectedMember || !selectedId || busy}
                  onClick={() => { if (selectedId && selectedMember) void runPreview('SINGLE_ADJUST', { cargo_id: selectedId, rotation: (selectedMember.rotation + 180) % 360 }, 'rotating') }}
                  data-testid="btn-single-rotate-180">旋转 180°</Button>
              </div>
              <div className="cmp-hint">单件调整只改该成员局部坐标/朝向；服务端校验非负局部坐标（COMPOSITE_NEGATIVE_LOCAL）与成员间不重叠，失败零写入。</div>
            </Card>
          </div>

          <Card size="small" className="cmp-card panel-transition" data-testid="member-card"
            title={<span className="cmp-card__title"><span className="cmp-step">7</span>成员清单 <small>每件独立实例；虚拟货组整体变换时相对位置不变</small></span>}
            extra={<span className="cmp-count ds-num">{memberRows.length} 件</span>}>
            <Table
              size="small"
              rowKey="cargo_id"
              data-testid="member-table"
              dataSource={memberRows}
              columns={columns}
              tableLayout="fixed"
              pagination={{ pageSize: 6, size: 'small', showSizeChanger: false }}
              scroll={{ x: 700 }}
              locale={{ emptyText: '尚未创建组合：创建后在此查看成员局部/世界坐标' }}
              onRow={(record) => ({
                onClick: () => {
                  setSelectedId(record.cargo_id)
                  motionProbe.recordInteraction('member-row-select')
                },
                style: { cursor: 'pointer' },
                className: record.cargo_id === selectedId ? 'cmp-member-row is-selected' : 'cmp-member-row',
                'data-testid': `member-row-${record.cargo_id}`,
              } as React.HTMLAttributes<HTMLElement> & { 'data-testid': string })}
            />
          </Card>

          <Card size="small" className="cmp-card panel-transition" data-testid="scenario-card"
            title={<span className="cmp-card__title"><span className="cmp-step">8</span>专项场景验证 <small>大型铸件木箱底层 + 上层服装纸箱 · 证据不足保持 UNKNOWN</small></span>}>
            <div className="cmp-form-grid cmp-form-grid--4">
              <label className="cmp-field"><span>底层木箱 SKU</span>
                <Input size="small" value={baseSku} onChange={(e) => setBaseSku(e.target.value)} data-testid="scenario-base-sku" />
              </label>
              <label className="cmp-field"><span>上层纸箱 SKU</span>
                <Input size="small" value={topSku} onChange={(e) => setTopSku(e.target.value)} data-testid="scenario-top-sku" />
              </label>
              <label className="cmp-field"><span>上层件数</span>
                <InputNumber size="small" min={1} value={topCount} onChange={(v) => setTopCount(Number(v || 1))} data-testid="scenario-top-count" />
              </label>
              <label className="cmp-field"><span>承载证据 kg</span>
                <InputNumber size="small" min={1} value={capacityKg} onChange={(v) => setCapacityKg(Number(v || 0))} data-testid="scenario-capacity" />
              </label>
            </div>
            <div className="cmp-actions-row">
              <Button size="small" loading={scenarioBusy} onClick={() => { void ensureDemoTypes() }} data-testid="btn-demo-types">创建示例货物类型</Button>
              <Button type="primary" size="small" loading={scenarioBusy} onClick={() => { void runScenario() }} data-testid="btn-scenario-eval">评估顶载场景</Button>
              <Button size="small" loading={scenarioBusy} onClick={() => { void addBearingEvidence() }} data-testid="btn-scenario-evidence">写入承载证据并复算</Button>
            </div>
            {scenario && (
              <div className="cmp-scenario" data-testid="scenario-result" data-verdict={scenario.verdict} data-evidence-complete={String(scenario.evidence_complete)}>
                <Space wrap size={6}>
                  <Tag color={verdictColor} data-testid="scenario-verdict">{scenario.verdict}</Tag>
                  <Tag bordered={false}>规则中心状态 {scenario.rule_evaluation.status}</Tag>
                  <Tag bordered={false} color={scenario.evidence_complete ? 'green' : 'gold'}>
                    证据{scenario.evidence_complete ? '完整' : '缺失（保持 UNKNOWN）'}
                  </Tag>
                  <Tag bordered={false}>is_authoritative=false</Tag>
                </Space>
                <div className="cmp-scenario__line ds-num">
                  上层总重 {String(scenario.load_check.top_weight_kg)} kg · 承载能力 {String(scenario.load_check.capacity_kg ?? 'UNKNOWN')} kg ·
                  余量 {String(scenario.load_check.margin_kg ?? '—')} kg · 承压面积比 {String(scenario.load_check.bearing_area_ratio ?? '—')} ·
                  原因 {scenario.reasons.length ? scenario.reasons.join(', ') : '—'}
                </div>
                <div className="cmp-hint">{scenario.validator_note} 缺失证据时只给出 UNKNOWN/CONDITIONAL，绝不推定为可承重。</div>
              </div>
            )}
          </Card>
        </div>
      </div>

      {/* ---- Handoff bar: add composite to formal packing workbench ---- */}
      <footer className="cmp-handoff" data-testid="composite-handoff-bar">
        <div className="cmp-handoff__text">
          <AppstoreAddOutlined />
          <span>
            <b>加入正式装箱工作台</b> · {current
              ? `${current.name}（${isUnitized ? 'UNITIZED_LOAD · 单一物理实体' : 'VIRTUAL_GROUP · 非物理单元'}）`
              : '尚未创建组合'}
            <em>{addToFormalReason}</em>
          </span>
        </div>
        <Space size={8} wrap>
          <Tooltip title={isVirtual ? '先按当前虚拟货组提升为物理组合单元，再整体加入' : addToFormalReason}>
            <Button size="small" icon={<SwapOutlined />} disabled={!isVirtual} onClick={promoteToUnitized} data-testid="btn-promote-unitized-footer">
              提升为物理组合单元
            </Button>
          </Tooltip>
          <Tooltip title={addToFormalReason}>
            <Button size="small" type="primary" icon={<CheckCircleOutlined />} disabled={!canAddToFormal || busy}
              onClick={addCurrentToFormal} data-testid="btn-add-to-formal">
              加入正式装箱工作台 <ArrowRightOutlined />
            </Button>
          </Tooltip>
          <Button size="small" icon={<SaveOutlined />} disabled={!current || busy}
            onClick={() => { if (current) { setNotice(`组合 ${current.name} 已保存在服务端版本链 v${persistedVersion}`); setMotionState('success'); scheduleIdle() } }}>
            记录版本提示
          </Button>
        </Space>
      </footer>

      {busy && <div className="cmp-busy-veil" data-testid="composite-busy-veil" aria-hidden="true"><ExperimentOutlined spin /></div>}
    </div>
  )
}
