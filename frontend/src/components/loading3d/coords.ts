/** Pure coordinate mapping between cargo coords and three.js world space.

Cargo convention: x = head->door, y = left wall, z = up (mm), placement = min corner.
Three world: Y is up. Mapping: worldX = cargo.x, worldY = cargo.z, worldZ = cargo.y.
Keeping this in a pure module makes the most error-prone part testable without WebGL.
 */

export type CargoBox = {
  x: number; y: number; z: number
  length_mm: number; width_mm: number; height_mm: number
}

/** Center position in three.js world coordinates. */
export function worldCenter(c: CargoBox) {
  return {
    x: c.x + c.length_mm / 2,
    y: c.z + c.height_mm / 2,
    z: c.y + c.width_mm / 2,
  }
}

/** three.js BoxGeometry dimensions (width=X, height=Y, depth=Z). */
export function worldSize(c: CargoBox) {
  return { w: c.length_mm, h: c.height_mm, d: c.width_mm }
}

/**
 * 毫米 → Three.js 世界单位的唯一比例。
 *
 * 全链路 1:1：一架 11800mm 的柜子在场景里就是 11800 个单位。不缩放的好处是
 * 任何位置的数字都能和业务坐标直接对照（射线命中的世界点去掉映射就是 mm），
 * 也避免"某个组件顺手乘了个 0.01"这类只在截图里看得出来的偏差。
 * 视觉上要"大小合适"应该调相机距离，不是调这个常量。
 */
export const MM_PER_WORLD_UNIT = 1

/**
 * 当前朝向下的地面占位。
 *
 * `length_mm/width_mm` 已经是旋转后的占位尺寸（后端 `cargo_coordinates` 的
 * 口径就是如此），**不要再按 `rotated` 交换**。
 */
export function occupancy(c: CargoBox) {
  return { fpX: c.length_mm, fpY: c.width_mm }
}

/** 反推申报尺寸（未旋转时的长宽），只给界面显示用，不参与几何计算。 */
export function declaredSize(c: CargoBox & { rotated?: boolean }) {
  return c.rotated
    ? { length_mm: c.width_mm, width_mm: c.length_mm }
    : { length_mm: c.length_mm, width_mm: c.width_mm }
}

export type Bounds = { x0: number; y0: number; z0: number; x1: number; y1: number; z1: number }

/** 业务坐标系下的包围盒（底部基准角 + 占位尺寸）。 */
export function businessBounds(c: CargoBox): Bounds {
  return {
    x0: c.x, y0: c.y, z0: c.z,
    x1: c.x + c.length_mm, y1: c.y + c.width_mm, z1: c.z + c.height_mm,
  }
}

/**
 * 世界坐标系下的包围盒（three.js：Y 向上）。
 *
 * 这是"视觉模型到底占了哪块空间"的唯一答案：调试面板、几何一致性测试、
 * 以及"两件货到底有没有重叠"都读它，不再各自用中心点 ± 半尺寸现算。
 */
export function worldBounds(c: CargoBox): Bounds {
  const b = businessBounds(c)
  return { x0: b.x0, y0: b.z0, z0: b.y0, x1: b.x1, y1: b.z1, z1: b.y1 }
}

/** 两个世界包围盒在三个轴上都严格相交（共面/共边不算）。 */
export function worldOverlap(a: Bounds, b: Bounds, eps = 0.5) {
  const d = (x0: number, x1: number, y0: number, y1: number) =>
    Math.max(0, Math.min(x1, y1) - Math.max(x0, y0))
  return {
    dx: d(a.x0, a.x1, b.x0, b.x1),
    dy: d(a.y0, a.y1, b.y0, b.y1),
    dz: d(a.z0, a.z1, b.z0, b.z1),
    hit: d(a.x0, a.x1, b.x0, b.x1) > eps
      && d(a.y0, a.y1, b.y0, b.y1) > eps
      && d(a.z0, a.z1, b.z0, b.z1) > eps,
  }
}

/** Inverse: three world point back to cargo coords (for hover space probing). */
export function toCargoPoint(world: { x: number; y: number; z: number }) {
  return { x: world.x, y: world.z, z: world.y }
}

/**
 * 两件货的相对关系：留缝 / 刚好接触 / 真重叠。
 *
 * 业务上「接触」和「重叠」必须能分开：容器里的货物本来就要互相压着放，
 * `z` 恰好等于下一件的顶面是正常堆码，`z` 比顶面少 5mm 才是数据错误。
 * 用一个 epi 容差把两者切开，任何阈值判断只允许出现在这里。
 *
 * 单轴分离量 `sep = max(b0 - a1, a0 - b1)`：三个轴里任意一个 > eps 就是
 * 分开了，平移距离取三者的最大值（最小平移距离，MTD）。
 */
export type Relation = 'gap' | 'touch' | 'overlap'

export function relationBetween(a: CargoBox, b: CargoBox, eps = 0.5) {
  const A = businessBounds(a)
  const B = businessBounds(b)
  const sep = (a0: number, a1: number, b0: number, b1: number) =>
    Math.max(b0 - a1, a0 - b1)
  const sx = sep(A.x0, A.x1, B.x0, B.x1)
  const sy = sep(A.y0, A.y1, B.y0, B.y1)
  const sz = sep(A.z0, A.z1, B.z0, B.z1)
  const depth = (a0: number, a1: number, b0: number, b1: number) =>
    Math.max(0, Math.min(a1, b1) - Math.max(a0, b0))
  const overlap = {
    dx: depth(A.x0, A.x1, B.x0, B.x1),
    dy: depth(A.y0, A.y1, B.y0, B.y1),
    dz: depth(A.z0, A.z1, B.z0, B.z1),
  }
  const separated = sx > eps || sy > eps || sz > eps
  if (separated) {
    const gapMm = Math.max(sx, sy, sz)
    return { relation: (gapMm > eps ? 'gap' : 'touch') as Relation, gapMm, overlap }
  }
  // 三个轴都「贴住或压入」：三轴都有正压入量才算重叠
  const penetrating = overlap.dx > eps && overlap.dy > eps && overlap.dz > eps
  const gapMm = penetrating ? 0 : Math.max(sx, sy, sz)
  return { relation: (penetrating ? 'overlap' : 'touch') as Relation, gapMm, overlap }
}

/** 到最近邻居的间隙（mm）。没有任何邻居时 relation = 'none'。 */
export function nearestNeighbor(self: CargoBox, others: Array<CargoBox & { cargo_id?: string }>, eps = 0.5) {
  let best: { cargoId?: string; relation: Relation | 'none'; gapMm: number;
    overlap: { dx: number; dy: number; dz: number } } = {
    relation: 'none', gapMm: Number.POSITIVE_INFINITY, overlap: { dx: 0, dy: 0, dz: 0 },
  }
  for (const o of others) {
    const r = relationBetween(self, o, eps)
    // 重叠要优先于留缝被报出来，否则最近的一件压住了反而不提示
    const rank = r.relation === 'overlap' ? -1 : r.relation === 'touch' ? 0 : r.gapMm
    const bestRank = best.relation === 'overlap' ? -1 : best.relation === 'touch' ? 0 : best.gapMm
    if (rank < bestRank) {
      best = { cargoId: o.cargo_id, ...r }
    }
  }
  return best.relation === 'none'
    ? { cargoId: null as string | null, relation: 'none' as const, gapMm: 0,
        overlap: { dx: 0, dy: 0, dz: 0 } }
    : { cargoId: best.cargoId ?? null, relation: best.relation, gapMm: best.gapMm,
        overlap: best.overlap }
}

/**
 * 一次几何自检：把「业务数字」和「Mesh 真实占的地方」逐项对照。
 *
 * 这是 §六「视觉几何与碰撞几何统一」的可执行形式 —— 不是靠人看截图，
 * 而是算出三组数字并各自给结论：
 *   1. Mesh 本地几何 == 业务占位尺寸（长宽高，含旋转后口径）
 *   2. Mesh 世界中心 == 业务包围盒中心
 *   3. Mesh 世界包围盒 == 业务包围盒映射到世界后
 * 任何一组超出 eps 就是「视觉与业务不一致」，必须修，不允许改成放宽 eps。
 */
export type GeometryAuditRow = {
  key: string
  label: string
  business: string
  mesh: string
  delta: string
  ok: boolean
}

export type GeometryAudit = {
  ok: boolean
  rows: GeometryAuditRow[]
  issues: string[]
}

const fmt = (x: number) => {
  const r = Math.round(x * 1000) / 1000
  return String(Object.is(r, -0) ? 0 : r)
}

export function auditGeometry(input: {
  placement: CargoBox & { cargo_id?: string; rotated?: boolean }
  meshLocal: { w: number; h: number; d: number }
  meshWorldPos: { x: number; y: number; z: number }
  bboxWorld: { min: { x: number; y: number; z: number }; max: { x: number; y: number; z: number } }
  meshScale?: { x: number; y: number; z: number }
}, eps = 0.5): GeometryAudit {
  const p = input.placement
  const occ = occupancy(p)
  const c = worldCenter(p)
  const wb = worldBounds(p)
  const rows: GeometryAuditRow[] = []
  const issues: string[] = []
  const push = (key: string, label: string, bv: number, mv: number) => {
    const d = mv - bv
    const ok = Math.abs(d) <= eps
    rows.push({ key, label, business: fmt(bv), mesh: fmt(mv), delta: fmt(d), ok })
    if (!ok) issues.push(`${label} 偏差 ${fmt(d)}mm`)
  }

  // 1. 本地几何尺寸（BoxGeometry 的 width/height/depth）
  push('local-w', 'Mesh 长（X）', occ.fpX, input.meshLocal.w)
  push('local-h', 'Mesh 高（Y）', p.height_mm, input.meshLocal.h)
  push('local-d', 'Mesh 宽（Z）', occ.fpY, input.meshLocal.d)
  // 2. 世界中心
  push('pos-x', '中心 X', c.x, input.meshWorldPos.x)
  push('pos-y', '中心 Y', c.y, input.meshWorldPos.y)
  push('pos-z', '中心 Z', c.z, input.meshWorldPos.z)
  // 3. 世界包围盒（视觉 vs 业务）
  push('min-x', '包围盒 minX', wb.x0, input.bboxWorld.min.x)
  push('min-y', '包围盒 minY', wb.y0, input.bboxWorld.min.y)
  push('min-z', '包围盒 minZ', wb.z0, input.bboxWorld.min.z)
  push('max-x', '包围盒 maxX', wb.x1, input.bboxWorld.max.x)
  push('max-y', '包围盒 maxY', wb.y1, input.bboxWorld.max.y)
  push('max-z', '包围盒 maxZ', wb.z1, input.bboxWorld.max.z)

  // 4. 缩放必须是 1：装饰性缩放一旦非 1，视觉尺寸就和业务尺寸脱钩。
  //    这里不能用毫米容差 —— 缩放是无量纲的，1.02 的缩放已经是 2% 的视觉
  //    误差（一件 1200mm 的货会凭空长出 24mm），毫米容差会把它放过去。
  const s = input.meshScale ?? { x: 1, y: 1, z: 1 }
  for (const [k, v] of [['x', s.x], ['y', s.y], ['z', s.z]] as const) {
    const ok = Math.abs(v - 1) <= 1e-6
    rows.push({
      key: `scale-${k}`, label: `缩放 ${k.toUpperCase()}`,
      business: '1', mesh: fmt(v), delta: fmt(v - 1), ok,
    })
    if (!ok) issues.push(`缩放 ${k.toUpperCase()} = ${fmt(v)}，应为 1`)
  }

  return { ok: issues.length === 0, rows, issues }
}

/** Is a cargo point inside the container interior envelope? */
export function withinInterior(p: { x: number; y: number; z: number },
  interior: { length_mm: number; width_mm: number; height_mm: number }) {
  return p.x >= -1e-6 && p.x <= interior.length_mm + 1e-6 &&
    p.y >= -1e-6 && p.y <= interior.width_mm + 1e-6 &&
    p.z >= -1e-6 && p.z <= interior.height_mm + 1e-6
}
