/**
 * Stage 2 · 选中货物空间信息（纯几何/只读，零 THREE、零物理判定）。
 *
 * 所有数值来自真实来源：
 *   · 已落位：LabPlacement（AABB 最小角 x/y/z + 实际展向长宽高）与 interior；
 *   · 暂存：LabStaged 局部坐标 sx/sy/sz（不显示任何柜内净空，避免误判为柜内件）；
 *   · 待装：池行规格；不在柜内 → 不显示柜内 XYZ / 净空。
 *
 * 缺数据一律 known=false 显示「—」，不猜、不 clamp 掩盖越界符号。
 * 重量：只有 weight_semantics ∈ {gross, line_total_gross} 才可作为已核实毛重；
 * 其它语义单列"规划质量/原语义"，永不用 N.W./未标注冒充 G.W.。
 */

export type SpatialZone = 'POOL' | 'PLACED' | 'STAGED'

export type SpatialCargoSpec = {
  package_id: string
  cargo_name?: string | null
  cargo_type?: string | null
  package_type?: string | null
  length_mm?: number | null
  width_mm?: number | null
  height_mm?: number | null
  gross_weight_kg?: number | null
  weight_semantics?: string | null
}

export type SpatialPlacementLike = {
  id: string
  x: number; y: number; z: number
  length_mm: number; width_mm: number; height_mm: number
  rotated?: boolean
  mass_kg?: number | null
  weight_semantics?: string | null
  landing?: {
    contactIds: string[]
    onFloor: boolean
    supportRatio: number
    status: 'CANDIDATE' | 'NO_SUPPORT' | 'GEOMETRY_INVALID'
    note: string
  } | null
}

export type SpatialStagedLike = {
  id: string; sx: number; sy: number; sz?: number
  length_mm: number; width_mm: number; height_mm: number
}

export type SpatialInterior = { length_mm: number; width_mm: number; height_mm: number }

export type SpatialField = { value: string; known: boolean; source: string; note?: string }

export type SpatialBoundary = {
  head_mm: number
  door_mm: number
  left_mm: number
  right_mm: number
  nearest_side: '箱头' | '箱门' | '左壁' | '右壁'
  nearest_mm: number
}

export type SpatialInfo = {
  package_id: string
  cargo_name: string
  zone: SpatialZone
  zone_label: string
  dims_mm: { length_mm: number; width_mm: number; height_mm: number } | null
  occupied_dims_mm: { length_mm: number; width_mm: number; height_mm: number } | null
  volume_m3: number | null
  xyz: { x: number; y: number; z: number } | null
  top_mm: number | null
  ceiling_gap_mm: number | null
  to_floor_mm: number | null
  boundary: SpatialBoundary | null
  staged_local: { sx: number; sy: number; sz: number } | null
  support: {
    status: 'CANDIDATE' | 'NO_SUPPORT' | 'GEOMETRY_INVALID' | 'UNKNOWN'
    status_label: string
    supportRatio: number | null
    contactIds: string[]
    note: string
  }
  weight: { value_kg: number | null; semantics: string; verified_gross: boolean; label: string }
  interaction: string
  fields: Record<string, SpatialField>
}

const VERIFIED_GROSS = new Set(['gross', 'line_total_gross'])

export function isVerifiedGross(semantics: string | null | undefined): boolean {
  return VERIFIED_GROSS.has(String(semantics ?? '').trim())
}

const num = (v: unknown): number | null => {
  if (v == null || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

/** 最近边界：返回四个方向真实距离（可负 = 越界量，原样符号化，不 clamp）。 */
export function nearestBoundary(
  p: { x: number; y: number; length_mm: number; width_mm: number },
  interior: SpatialInterior,
): SpatialBoundary {
  const head = p.x
  const door = interior.length_mm - (p.x + p.length_mm)
  const left = p.y
  const right = interior.width_mm - (p.y + p.width_mm)
  const rows: Array<{ side: SpatialBoundary['nearest_side']; mm: number }> = [
    { side: '箱头', mm: head }, { side: '箱门', mm: door },
    { side: '左壁', mm: left }, { side: '右壁', mm: right },
  ]
  rows.sort((a, b) => a.mm - b.mm)
  return {
    head_mm: head, door_mm: door, left_mm: left, right_mm: right,
    nearest_side: rows[0].side, nearest_mm: rows[0].mm,
  }
}

function interactionText(input: {
  dragPhase?: 'idle' | 'dragging' | 'floating'
  heldMode?: 'new' | 'move' | 'staging' | null
  zPending?: boolean
  liftPlanStatus?: string | null
}): string {
  if (input.zPending) return '高度待确认（预览未提交）'
  if (input.dragPhase === 'dragging') {
    return input.heldMode === 'staging' ? '拖动暂存预览（未提交）'
      : input.heldMode === 'move' ? '拖动移动预览（未提交）' : '拖动新货预览（未提交）'
  }
  if (input.dragPhase === 'floating') return '悬浮中（未落位）'
  if (input.liftPlanStatus === 'PATH_FOUND') return 'Smart Lift 路径已规划（未确认搬运）'
  if (input.liftPlanStatus === 'NO_PATH') return 'Smart Lift 未找到可行路径'
  if (input.liftPlanStatus === 'BUDGET_EXHAUSTED') return 'Smart Lift 搜索预算耗尽（未判定无路径）'
  return '空闲（已选中）'
}

export function buildSpatialInfo(input: {
  zone: SpatialZone
  cargo: SpatialCargoSpec
  placement?: SpatialPlacementLike | null
  staged?: SpatialStagedLike | null
  interior: SpatialInterior
  /** 预览位姿（拖拽中）：只作预览列，不覆盖已提交 xyz。 */
  preview?: { x: number; y: number; z: number } | null
  interaction?: {
    dragPhase?: 'idle' | 'dragging' | 'floating'
    heldMode?: 'new' | 'move' | 'staging' | null
    zPending?: boolean
    liftPlanStatus?: string | null
  }
}): SpatialInfo {
  const { cargo, placement, staged, interior } = input
  const zone = input.zone
  const zoneLabel = zone === 'PLACED' ? '柜内已落位（已提交）'
    : zone === 'STAGED' ? '柜外暂存（不计入装载）' : '待装栏（尚未在柜内）'
  const specDims = (() => {
    const l = num(cargo.length_mm), w = num(cargo.width_mm), h = num(cargo.height_mm)
    return l != null && w != null && h != null && l > 0 && w > 0 && h > 0
      ? { length_mm: l, width_mm: w, height_mm: h } : null
  })()

  let occupied: SpatialInfo['occupied_dims_mm'] = null
  if (zone === 'PLACED' && placement
    && placement.length_mm > 0 && placement.width_mm > 0 && placement.height_mm > 0) {
    occupied = {
      length_mm: placement.length_mm, width_mm: placement.width_mm, height_mm: placement.height_mm,
    }
  } else if (zone === 'STAGED' && staged
    && staged.length_mm > 0 && staged.width_mm > 0 && staged.height_mm > 0) {
    occupied = {
      length_mm: staged.length_mm, width_mm: staged.width_mm, height_mm: staged.height_mm,
    }
  }
  const dims = occupied ?? specDims
  const volume = dims ? (dims.length_mm * dims.width_mm * dims.height_mm) / 1e9 : null

  let xyz: SpatialInfo['xyz'] = null
  let top: number | null = null
  let ceilingGap: number | null = null
  let toFloor: number | null = null
  let boundary: SpatialInfo['boundary'] = null
  let stagedLocal: SpatialInfo['staged_local'] = null
  if (zone === 'PLACED' && placement) {
    xyz = { x: placement.x, y: placement.y, z: placement.z }
    top = placement.z + placement.height_mm
    // 净空 = 柜内高 - 顶面高度；可负（超出净高），原样显示，不夹成 0。
    ceilingGap = interior.height_mm - top
    toFloor = placement.z
    boundary = nearestBoundary(placement, interior)
  } else if (zone === 'STAGED' && staged) {
    stagedLocal = { sx: staged.sx, sy: staged.sy, sz: staged.sz ?? 0 }
  }

  const landing = placement?.landing ?? null
  const support: SpatialInfo['support'] = landing
    ? {
      status: landing.status,
      status_label: landing.status === 'CANDIDATE' ? '几何/接触候选（非业务通过）'
        : landing.status === 'NO_SUPPORT' ? '已接触但支撑不足' : '几何不成立',
      supportRatio: landing.supportRatio,
      contactIds: [...landing.contactIds],
      note: landing.note,
    }
    : {
      status: 'UNKNOWN', status_label: '未知/待预检（尚无权威落位结论）',
      supportRatio: null, contactIds: [], note: '尚无已提交的 landing 结果',
    }

  // 重量：只有 verified gross 语义才可当正式毛重；其余单列规划质量与原语义。
  const semantics = String(
    (zone === 'PLACED' ? placement?.weight_semantics : cargo.weight_semantics)
    ?? cargo.weight_semantics ?? 'missing',
  )
  const rawGross = num(cargo.gross_weight_kg)
  const rawMass = num(placement?.mass_kg ?? cargo.gross_weight_kg)
  const verified = isVerifiedGross(semantics) && rawGross != null
  const weightKg = verified ? rawGross : rawMass
  const weight = {
    value_kg: weightKg,
    semantics,
    verified_gross: verified,
    label: verified
      ? `已核实 G.W. ${weightKg} kg`
      : weightKg == null
        ? '重量待确认（—）'
        : `规划质量 ${weightKg} kg（原语义 ${semantics}，未核实毛重）`,
  }

  const interaction = interactionText(input.interaction ?? {})

  const fields: Record<string, SpatialField> = {
    package_id: { value: String(cargo.package_id || placement?.id || '—'), known: true, source: 'package_id' },
    cargo_name: cargo.cargo_name
      ? { value: String(cargo.cargo_name), known: true, source: 'cargo_packages.cargo_name' }
      : { value: '—', known: false, source: '缺货名' },
    zone: { value: zoneLabel, known: true, source: 'LabSession 数组归属' },
    dims_spec: specDims
      ? { value: `${specDims.length_mm} × ${specDims.width_mm} × ${specDims.height_mm} mm`, known: true, source: 'cargo_packages' }
      : { value: '尺寸待确认', known: false, source: '缺尺寸' },
    dims_occupied: occupied
      ? { value: `${occupied.length_mm} × ${occupied.width_mm} × ${occupied.height_mm} mm`, known: true, source: zone === 'PLACED' ? 'LabPlacement 实际展向' : 'LabStaged 实际展向' }
      : { value: '—', known: false, source: '未在三维落位' },
    volume: volume != null
      ? { value: `${volume.toFixed(3)} m³`, known: true, source: '实际展向长×宽×高/1e9' }
      : { value: '—', known: false, source: '缺尺寸' },
    xyz: xyz
      ? { value: `X${Math.round(xyz.x)} / Y${Math.round(xyz.y)} / Z${Math.round(xyz.z)} mm`, known: true, source: 'LabPlacement 最小角' }
      : { value: zone === 'STAGED' ? '不适用（柜外暂存）' : '—', known: false, source: '不在柜内' },
    top_mm: top != null
      ? { value: `${Math.round(top)} mm`, known: true, source: 'z + height_mm' }
      : { value: '—', known: false, source: '不在柜内' },
    ceiling_gap_mm: ceilingGap != null
      ? { value: `${Math.round(ceilingGap)} mm${ceilingGap < 0 ? '（超出净高）' : ''}`, known: true, source: 'interior.height_mm − 顶面高度' }
      : { value: '—', known: false, source: '不在柜内' },
    to_floor_mm: toFloor != null
      ? { value: `${Math.round(toFloor)} mm`, known: true, source: 'placement.z' }
      : { value: '—', known: false, source: '不在柜内' },
    head_mm: boundary
      ? { value: `${Math.round(boundary.head_mm)} mm`, known: true, source: 'x' }
      : { value: '—', known: false, source: '不在柜内' },
    door_mm: boundary
      ? { value: `${Math.round(boundary.door_mm)} mm`, known: true, source: 'L − (x + 展向长)' }
      : { value: '—', known: false, source: '不在柜内' },
    left_mm: boundary
      ? { value: `${Math.round(boundary.left_mm)} mm`, known: true, source: 'y' }
      : { value: '—', known: false, source: '不在柜内' },
    right_mm: boundary
      ? { value: `${Math.round(boundary.right_mm)} mm`, known: true, source: 'W − (y + 展向宽)' }
      : { value: '—', known: false, source: '不在柜内' },
    nearest_boundary: boundary
      ? { value: `${boundary.nearest_side} ${Math.round(boundary.nearest_mm)} mm`, known: true, source: '四向距离最小值' }
      : { value: '—', known: false, source: '不在柜内' },
    staged_local: stagedLocal
      ? { value: `sx ${Math.round(stagedLocal.sx)} / sy ${Math.round(stagedLocal.sy)} / sz ${Math.round(stagedLocal.sz)} mm`, known: true, source: 'LabStaged 局部坐标' }
      : { value: '—', known: false, source: '非暂存货物' },
    support_status: { value: support.status_label, known: landing != null, source: 'LabPlacement.landing' },
    support_ratio: support.supportRatio != null
      ? { value: `${(support.supportRatio * 100).toFixed(0)}%`, known: true, source: 'landing.supportRatio（实测）' }
      : { value: '—', known: false, source: '尚无落位结论' },
    contacts: support.contactIds.length
      ? { value: support.contactIds.join('、'), known: true, source: 'landing.contactIds' }
      : { value: landing?.onFloor ? '柜底' : '—', known: landing != null, source: 'landing.contactIds/onFloor' },
    weight: {
      value: weight.label, known: weight.value_kg != null,
      source: verified ? 'weight_semantics 属已核实毛重' : '原语义分列，未核实毛重不得当 G.W.',
    },
    interaction: { value: interaction, known: true, source: 'dragPhase/held/zPending/liftPlan' },
  }
  return {
    package_id: String(cargo.package_id || placement?.id || ''),
    cargo_name: String(cargo.cargo_name ?? ''),
    zone, zone_label: zoneLabel,
    dims_mm: dims,
    occupied_dims_mm: occupied,
    volume_m3: volume,
    xyz, top_mm: top, ceiling_gap_mm: ceilingGap, to_floor_mm: toFloor,
    boundary, staged_local: stagedLocal,
    support, weight, interaction, fields,
  }
}
