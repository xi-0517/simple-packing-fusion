/**
 * 拖动中的几何预检（纯函数，不依赖 Three.js）。
 *
 * 只回答一个几何问题：给定一个位姿，这只箱子是不是"放得住"——
 * 会不会伸出柜外、会不会插进别的箱子里、底面有没有东西托着。
 *
 * 它**不回答**业务问题：客户规则允不允许压、承重够不够、层数超没超。
 * 那些只能由服务端的 Validator 判，前端预检永远不写库、不改 Plan，也不
 * 替代承重校验。界面上预检为红也允许提交，服务端才是准。
 *
 * 与后端 `services/loading/support_geometry.py` 的口径保持一致：
 *   - footprint 用 `coords.occupancy`（占位尺寸，不再二次交换）；
 *   - 支撑面按"顶面高度恰好等于本箱底面高度"的那些箱取并集；
 *   - 支撑比例用 x 方向切条带累加，重叠部分不重复计算。
 */

import { declaredSize, occupancy } from './coords.ts'

export type Pose = { x: number; y: number; z: number }

export type CargoBox = Pose & {
  cargo_id: string
  /**
   * 当前朝向下的**占位**尺寸（已经含 90° 旋转的结果）。
   *
   * 这是全链路唯一的尺寸口径：后端 `cargo_coordinates` 的 length_mm/width_mm
   * 就是旋转后的占位值（`solver` 里 `l, w` 取的正是旋转后的值），`rotated`
   * 只是"转没转过"的标记。这里若再按 rotated 交换一次，就会把转过 90° 的
   * 箱子画成 / 判成另一种占位——正是"旋转后几何对不上"的根源。
   */
  length_mm: number
  width_mm: number
  height_mm: number
  /** 仅用于展示与反推声明尺寸；几何计算一律用上面的占位尺寸。 */
  rotated?: boolean
}

export type Interior = {
  length_mm: number
  width_mm: number
  height_mm: number
}

export type PoseVerdict = {
  /** 几何上站得住：不越界、不重叠、有支撑（或在柜底）。 */
  ok: boolean
  outOfBounds: Array<'x' | 'y' | 'z'>
  /** 与哪些 cargo_id 的包围盒相交。 */
  overlaps: string[]
  /** 底面悬空（z > 0 且没有任何支撑）。 */
  unsupported: boolean
  /** 底面被支撑的比例 0..1；z = 0 视为 1。 */
  supportRatio: number
  /** 给界面用的一句话；ok 时为空串。 */
  message: string
}

/**
 * 地面占位（长、宽）。
 *
 * 统一走 `coords.occupancy`：那里钉死了"length/width 已是当前朝向的占位尺寸，
 * 不再按 rotated 交换"。判定层自己再算一遍，就是给双重交换留了口子。
 */
export const footprint = occupancy

/** 反推申报尺寸：只给界面显示用。 */
export const declaredFootprint = declaredSize

/** 两个轴对齐矩形在某个轴向上的重叠长度；不重叠返回 0。 */
function overlap1d(a0: number, a1: number, b0: number, b1: number): number {
  return Math.max(0, Math.min(a1, b1) - Math.max(a0, b0))
}

const EPS = 0.5 // mm：共面/共边不算重叠，也容忍浮点误差

/**
 * 「同高」判定的容差（mm）。
 *
 * 必须与后端 `services/loading/support_geometry.py:HEIGHT_EPS` 取同一个值：
 * 那里是支撑面判等的**唯一依据**，前端若自己写 0.5，就会出现「服务端认两件
 * 齐平、前端只认一件」——同一层货在两个界面上给出不同的支撑率。
 *
 * 真实数据的顶面高度来自 Excel 尺寸，常有 0.2~0.8 mm 的取整差；1 mm 之内
 * 视为同一层，是可以交代的物理事实，不是把规则放宽。
 */
export const HEIGHT_EPS = 1.0

export type SupportInfo = {
  /** 底面被支撑的比例 0..1。 */
  ratio: number
  /** 真正与本箱底面相交的下层货物 id（同高且有正面积重叠）。 */
  supportIds: string[]
  /** 被认定为「同一层」的顶面高度（= 本箱底面 z）。 */
  levelZ: number
}

/**
 * 底面被支撑的比例。
 *
 * 支撑来源：`others` 中顶面高度与本箱底面 z 齐平（±HEIGHT_EPS）的那些箱。把
 * 它们的顶面矩形按 x 边界切成竖条，每条按 y 方向合并区间后累加，重叠不重复
 * 计算——与后端 `union_area` 是同一套数学。
 */
export function supportInfo(
  box: Pose & { fpX: number; fpY: number },
  others: CargoBox[],
): SupportInfo {
  const area = box.fpX * box.fpY
  if (area <= 0) return { ratio: 0, supportIds: [], levelZ: box.z }
  const tops = others.filter((o) => Math.abs(o.z + o.height_mm - box.z) <= HEIGHT_EPS)
  const supportIds = tops
    .filter((o) => {
      const tf = footprint(o)
      const dx = overlap1d(box.x, box.x + box.fpX, o.x, o.x + tf.fpX)
      const dy = overlap1d(box.y, box.y + box.fpY, o.y, o.y + tf.fpY)
      return dx > EPS && dy > EPS
    })
    .map((o) => o.cargo_id)
  if (!tops.length) return { ratio: 0, supportIds, levelZ: box.z }

  const x0 = box.x
  const x1 = box.x + box.fpX
  const cuts = new Set<number>([x0, x1])
  for (const t of tops) {
    const tf = footprint(t)
    const a = Math.max(x0, t.x)
    const b = Math.min(x1, t.x + tf.fpX)
    if (b - a > EPS) { cuts.add(a); cuts.add(b) }
  }
  const xs = [...cuts].sort((p, q) => p - q)

  let covered = 0
  for (let i = 0; i < xs.length - 1; i += 1) {
    const a = xs[i]
    const b = xs[i + 1]
    const w = b - a
    if (w <= EPS) continue
    const mid = (a + b) / 2
    // 这一竖条内，所有覆盖到 mid 的支撑箱在 y 方向的区间并集长度。
    const spans: Array<[number, number]> = []
    for (const t of tops) {
      const tf = footprint(t)
      if (mid < t.x - EPS || mid > t.x + tf.fpX + EPS) continue
      const lo = Math.max(box.y, t.y)
      const hi = Math.min(box.y + box.fpY, t.y + tf.fpY)
      if (hi - lo > EPS) spans.push([lo, hi])
    }
    if (!spans.length) continue
    spans.sort((p, q) => p[0] - q[0])
    let y = spans[0][0]
    let end = spans[0][1]
    for (let k = 1; k < spans.length; k += 1) {
      if (spans[k][0] <= end + EPS) { end = Math.max(end, spans[k][1]); continue }
      covered += (end - y) * w
      y = spans[k][0]
      end = spans[k][1]
    }
    covered += (end - y) * w
  }
  return { ratio: Math.max(0, Math.min(1, covered / area)), supportIds, levelZ: box.z }
}

/**
 * 判定一个位姿。
 *
 * @param self   被拖的箱子（坐标取**待判定**的新位姿）
 * @param others 同一柜内的其它箱（必须已经排除 self）
 * @param interior 柜内净尺寸
 */
export function checkPose(self: CargoBox, others: CargoBox[], interior: Interior): PoseVerdict {
  const fp = footprint(self)
  const outOfBounds: Array<'x' | 'y' | 'z'> = []
  if (self.x < -EPS || self.x + fp.fpX > interior.length_mm + EPS) outOfBounds.push('x')
  if (self.y < -EPS || self.y + fp.fpY > interior.width_mm + EPS) outOfBounds.push('y')
  if (self.z < -EPS || self.z + self.height_mm > interior.height_mm + EPS) outOfBounds.push('z')

  const overlaps: string[] = []
  for (const o of others) {
    if (o.cargo_id === self.cargo_id) continue
    const of = footprint(o)
    const dx = overlap1d(self.x, self.x + fp.fpX, o.x, o.x + of.fpX)
    const dy = overlap1d(self.y, self.y + fp.fpY, o.y, o.y + of.fpY)
    const dz = overlap1d(self.z, self.z + self.height_mm, o.z, o.z + o.height_mm)
    // 三轴都严格相交才算重叠：贴着侧面、摞在顶上都不算。
    if (dx > EPS && dy > EPS && dz > EPS) overlaps.push(o.cargo_id)
  }

  const info = self.z <= EPS
    ? { ratio: 1, supportIds: [], levelZ: 0 }
    : supportInfo({ ...self, fpX: fp.fpX, fpY: fp.fpY }, others)
  const ratio = info.ratio
  const unsupported = self.z > EPS && ratio <= 0

  const parts: string[] = []
  if (outOfBounds.length) parts.push(`超出柜内${outOfBounds.map((a) => a.toUpperCase()).join('/')}方向`)
  if (overlaps.length) parts.push(`与 ${overlaps.join('、')} 占用同一空间`)
  if (unsupported) parts.push('底面悬空，没有支撑')

  return {
    ok: parts.length === 0,
    outOfBounds,
    overlaps,
    unsupported,
    supportRatio: ratio,
    message: parts.join('；'),
  }
}

/**
 * 俄罗斯方块式落点：保持当前 x/y，问"这只箱子最低能落到哪个 z"。
 *
 * 候选高度只有两类：柜底（0）和别人的顶面（`o.z + o.height_mm`）。只考虑
 * 不比当前位置更高的候选——下落是"往下掉"，不是"往上跳"。
 *
 * 从高到低逐个试，第一个"几何上站得住"的候选就是落点。判定复用 `checkPose`，
 * 所以越界、与别人抢同一块空间、底面没有支撑都不会被选中。
 *
 * 一个候选都不成立时返回原 z：宁可"落不下去、保持原位"，也不要悄悄把货挪到
 * 一个没人验证过的位置。
 */
export function dropZ(self: CargoBox, others: CargoBox[], interior: Interior): number {
  const cands = new Set<number>([0])
  for (const o of others) {
    if (o.cargo_id === self.cargo_id) continue
    cands.add(Math.round(o.z + o.height_mm))
  }
  const list = [...cands].filter((z) => z <= self.z + EPS).sort((a, b) => b - a)
  for (const z of list) {
    if (checkPose({ ...self, z }, others, interior).ok) return z
  }
  return self.z
}
