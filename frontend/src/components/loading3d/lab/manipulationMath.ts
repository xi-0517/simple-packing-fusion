/**
 * Gate Z2 · 平面联动 / Screen Plane 的纯数学（不依赖 Three.js / DOM）
 *
 * 坐标映射（任务书 §5.2，单一权威，禁止各模块重复写）：
 *   业务 (x, y, z)  →  Three 世界 (x, z, y)
 *   业务 X → world X；业务 Y → world Z；业务 Z → world Y（垂直）
 *   Plan XYZ 是 AABB 最小角；渲染取几何中心（worldCenter 负责，与这里无关）。
 *
 * 本模块只做「屏幕位移 → 业务毫米增量」的数学，不做任何合法性判定：
 *   得到的增量必须交给 moveWithConstraints 逐轴 Swept + checkPose 复检，
 *   与单轴操控、Smart Lift、数值输入共用同一套预检，绝不另开旁路。
 */

export type Vec3 = { x: number; y: number; z: number }
export type BusinessDelta = { dx: number; dy: number; dz: number }

const EPS = 1e-7

/** 业务点 → 世界点（唯一映射入口）。 */
export function businessToWorld(p: Vec3): Vec3 {
  return { x: p.x, y: p.z, z: p.y }
}

/** 世界点 → 业务点。 */
export function worldToBusiness(p: Vec3): Vec3 {
  return { x: p.x, y: p.z, z: p.y }
}

/** 世界增量 → 业务增量。 */
export function worldDeltaToBusiness(w: Vec3): BusinessDelta {
  return { dx: w.x, dy: w.z, dz: w.y }
}

/** 业务增量 → 世界增量。 */
export function businessDeltaToWorld(d: BusinessDelta): Vec3 {
  return { x: d.dx, y: d.dz, z: d.dy }
}

const dot = (a: Vec3, b: Vec3) => a.x * b.x + a.y * b.y + a.z * b.z
const sub = (a: Vec3, b: Vec3): Vec3 => ({ x: a.x - b.x, y: a.y - b.y, z: a.z - b.z })
const scale = (a: Vec3, k: number): Vec3 => ({ x: a.x * k, y: a.y * k, z: a.z * k })
const norm = (a: Vec3) => Math.hypot(a.x, a.y, a.z)
const unit = (a: Vec3): Vec3 => { const n = norm(a); return n < EPS ? { x: 0, y: 0, z: 0 } : scale(a, 1 / n) }

export type PlaneHit = {
  /** 沿射线的距离参数 t（射线 = origin + t*dir）。 */
  t: number
  point: Vec3
}

/**
 * 射线与平面求交。平面由法线 n（不必单位化）与过点 p0 定义。
 *
 * 退化处理（任务书 §6.3）：
 *   · 射线与平面近平行（|dir·n| < cosThreshold）→ 返回 null，绝不产生 NaN；
 *   · 交点在射线背后（t < 0）→ 返回 null；
 *   · dir/n 含非有限值 → 返回 null。
 * 调用方收到 null 必须保留上一帧位姿，不得提交。
 */
export function rayPlaneIntersect(
  origin: Vec3, dir: Vec3, p0: Vec3, n: Vec3,
  cosThreshold = 1e-4,
): PlaneHit | null {
  const vals = [...Object.values(origin), ...Object.values(dir),
    ...Object.values(p0), ...Object.values(n)]
  if (vals.some((v) => !Number.isFinite(v))) return null
  const nu = unit(n)
  const du = unit(dir)
  const denom = dot(du, nu)
  if (Math.abs(denom) < cosThreshold) return null // 近平行 / 零向量
  // t 是沿**单位方向 du** 的距离，交点必须用 du 还原。
  // 若误用未归一化的 dir（长度≠1），交点会按 |dir| 比例偏移——
  // 曾经这就让一次水平拖动多出近百毫米的业务 Y 漂移。
  const t = dot(sub(p0, origin), nu) / denom
  if (!Number.isFinite(t) || t < 0) return null
  return { t, point: { x: origin.x + du.x * t, y: origin.y + du.y * t, z: origin.z + du.z * t } }
}

/**
 * Screen Plane 拖动：固定「过货物中心、法线 = 相机视线」的参考平面，
 * 用按下与移动两帧的射线与该平面求交，取世界位移差，再转成业务增量。
 *
 * cameraForward 用相机 getWorldDirection（世界坐标，指向看向的方向）。
 * 拖动全程传同一个 planePoint / cameraForward（按下时快照），保证视角即使
 * 微动也用同一参考平面，不会跳变。
 *
 * 返回 null 表示退化（任一条射线近平行/背后/非有限），调用方保留上一帧。
 *
 * Gate VIS-1.2：SCREEN 再次使用本函数恢复完整三维拖拽；`planePointWorld` 与
 * `cameraForward` 都必须来自 pointerdown 的同一份快照，全程不再重算相机朝向。
 * 本函数**不会**把 dz 静默归零 —— 目标 Z 的真伪交给后续物理沉降裁决。
 */
export function screenPlaneDelta(
  origin: Vec3,
  dirFrom: Vec3,
  dirTo: Vec3,
  planePointWorld: Vec3,
  cameraForward: Vec3,
): BusinessDelta | null {
  const hitFrom = rayPlaneIntersect(origin, dirFrom, planePointWorld, cameraForward)
  const hitTo = rayPlaneIntersect(origin, dirTo, planePointWorld, cameraForward)
  if (!hitFrom || !hitTo) return null
  return worldDeltaToBusiness(sub(hitTo.point, hitFrom.point))
}

/**
 * Gate VIS-1.1 · SCREEN 在货物当前水平支撑面上的投影增量。
 *
 * 注：VIS-1.2 起 SCREEN 已恢复上面的相机平面三维语义，本函数不再进入 SCREEN
 * 判定链；保留仅作水平面投影的数学工具与其历史单测，避免无声删除既有口径。
 *
 * 与 `screenPlaneDelta`（相机朝向平面，允许三维平移）的区别：这里把屏幕射线
 * 投到**世界水平面**（法线 = world Y = 业务 Z 轴），交点世界 Y 恒等于按下时
 * 快照的平面高度，所以业务 Z 不动。鼠标跟手的仍是相机射线与平面的交点，
 * 不是 XY 手柄那种"投影固定标尺"，因此 SCREEN 仍是屏幕平面操纵，不是 XY 的别名。
 *
 * 平面法线固定为 world +Y；`planePointWorld.y` 必须来自 pointerdown 时的快照，
 * 不随拖动中的位姿或相机变化。近平行（相机接近水平）返回 null，调用方显式
 * 回退到业务 XY 平面投影，不静默裁剪。
 */
export function screenGroundPlaneDelta(
  origin: Vec3,
  dirFrom: Vec3,
  dirTo: Vec3,
  planePointWorld: Vec3,
): BusinessDelta | null {
  const horizontal = { x: 0, y: 1, z: 0 }
  const hitFrom = rayPlaneIntersect(origin, dirFrom, planePointWorld, horizontal)
  const hitTo = rayPlaneIntersect(origin, dirTo, planePointWorld, horizontal)
  if (!hitFrom || !hitTo) return null
  const d = worldDeltaToBusiness(sub(hitTo.point, hitFrom.point))
  // 水平面交点的 world Y 理论上完全相等；显式归零，杜绝浮点残差变成高度漂移。
  return { dx: d.dx, dy: d.dy, dz: 0 }
}

/**
 * 双轴平面联动：把两个单轴的屏幕投影增量（mm）合成一次业务增量。
 * 未锁定的第三轴强制为 0；任何一轴为 null（该轴在屏幕上退化）→ 整段返回 null，
 * 由调用方保留上一帧，不产生半轴跳变。
 *
 * perAxisMm 来自与 axisDragDelta 相同的投影法（TransformControls 经典做法），
 * 稳定、无累积误差、相机旋转后方向天然正确。
 */
export function planeDelta(
  planeAxesPair: readonly ['x' | 'y' | 'z', 'x' | 'y' | 'z'],
  perAxisMm: Record<'x' | 'y' | 'z', number | null>,
): BusinessDelta | null {
  const [a, b] = planeAxesPair
  const va = perAxisMm[a]
  const vb = perAxisMm[b]
  if (va === null || vb === null || !Number.isFinite(va) || !Number.isFinite(vb)) return null
  return {
    dx: a === 'x' ? va : b === 'x' ? vb : 0,
    dy: a === 'y' ? va : b === 'y' ? vb : 0,
    dz: a === 'z' ? va : b === 'z' ? vb : 0,
  }
}

/** 数值是否可用（非退化）。 */
export function isFiniteDelta(d: BusinessDelta | null): d is BusinessDelta {
  return !!d && Number.isFinite(d.dx) && Number.isFinite(d.dy) && Number.isFinite(d.dz)
}
