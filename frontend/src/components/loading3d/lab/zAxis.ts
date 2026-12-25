/**
 * Gate M1-A · Z 轴高度控制的纯函数（不依赖 Three.js / DOM / React）。
 *
 * 为什么单独一层
 * ----------------
 * Z 轴有六种输入方式（Gizmo、Q/E、Shift+滚轮、方向键、数值输入、高度滑块），
 * 如果每种各自算"目标高度 / 能不能到"，迟早会出现"滑块显示 1500，实际停在
 * 1400，而数值框又说 1500"。这里只回答三件事，且答案可被任何入口复用：
 *
 *   1. 用户这次要的是**哪个业务 Z**（parseHeightInput / stepTargetZ）；
 *   2. 物理包络允许的 Z 区间是多少（geometricZRange）；
 *   3. 撞上之后**为什么**没到（zBlockOf / describeZBlock）。
 *
 * 它**不**判定合法性，也不改任何坐标：真正的裁决永远是
 * `moveWithConstraints`（分轴 Swept）+ `checkPose`。把包络当"合法范围"、
 * 把滑块上限当"可达高度"，都是本模块刻意不提供的错误抽象。
 */

/** 高度微调步长（mm）。顺序就是 UI 展示顺序，从小到大。 */
export const Z_STEPS_MM = [1, 5, 10, 25, 50] as const
export type ZStepMm = (typeof Z_STEPS_MM)[number]
export const DEFAULT_Z_STEP_MM: ZStepMm = 10

/** Q/E 与 Shift+滚轮的粗调步长（沿用既有交互，不悄悄改手感）。 */
export const Z_COARSE_STEP_MM = 50

export type ZInputError = 'EMPTY' | 'NOT_NUMERIC' | 'NOT_FINITE' | 'NEGATIVE' | 'OUT_OF_RANGE'

export type ZParseResult =
  | { ok: true; value: number }
  | { ok: false; reason: ZInputError; message: string }

const REASON_TEXT: Record<ZInputError, string> = {
  EMPTY: '高度不能为空',
  NOT_NUMERIC: '只接受数字（毫米），不接受单位或其它字符',
  NOT_FINITE: '数值无效（NaN / Infinity 不接受）',
  NEGATIVE: '高度不能为负（业务 Z 从柜底向上）',
  OUT_OF_RANGE: '超出该柜型的几何高度范围',
}

/**
 * 解析用户输入的业务高度（mm）。
 *
 * 严格拒绝：空串、空白、带单位、科学计数法以外的非数字、NaN、Infinity、负数、
 * 超过柜内净高。接受小数但**取整到毫米**——业务坐标是毫米整数，保留 0.4mm
 * 只会让"输入 800 显示 799.6"变成新的困惑来源。
 *
 * 不在 [0, maxMm] 内的值不静默夹紧：夹紧会让用户以为"我填了 3000 系统接受了"，
 * 而实际柜子只有 2350。返回 OUT_OF_RANGE，由调用方要求用户重填。
 */
export function parseHeightInput(
  raw: string | number | null | undefined,
  maxMm: number,
  minMm = 0,
): ZParseResult {
  if (raw == null) return { ok: false, reason: 'EMPTY', message: REASON_TEXT.EMPTY }
  if (typeof raw === 'string') {
    const t = raw.trim()
    if (!t) return { ok: false, reason: 'EMPTY', message: REASON_TEXT.EMPTY }
    // 只允许可选负号 + 数字 + 可选小数；"1200mm"、"1.2e3"、"12,00" 一律拒绝。
    if (!/^[+-]?\d+(\.\d+)?$/.test(t)) {
      return { ok: false, reason: 'NOT_NUMERIC', message: REASON_TEXT.NOT_NUMERIC }
    }
  }
  const n = typeof raw === 'number' ? raw : Number(raw)
  if (Number.isNaN(n)) return { ok: false, reason: 'NOT_FINITE', message: REASON_TEXT.NOT_FINITE }
  if (!Number.isFinite(n)) return { ok: false, reason: 'NOT_FINITE', message: REASON_TEXT.NOT_FINITE }
  if (n < 0) return { ok: false, reason: 'NEGATIVE', message: REASON_TEXT.NEGATIVE }
  const v = Math.round(n)
  if (v < Math.min(0, minMm) || v > Math.round(maxMm)) {
    return {
      ok: false, reason: 'OUT_OF_RANGE',
      message: `${REASON_TEXT.OUT_OF_RANGE}（0 – ${Math.round(maxMm)} mm）`,
    }
  }
  return { ok: true, value: v }
}

/**
 * 货物的几何高度包络：不撞柜底、不穿柜顶。
 *
 * 这是**物理包络**，不是"合法高度集合"：包络内仍可能被其它货物挡住、仍可能
 * 支撑不足。任何具体目标都必须再过 moveWithConstraints + checkPose。
 */
export function geometricZRange(
  interiorHeightMm: number,
  boxHeightMm: number,
  floorMm = 0,
): { min: number; max: number } {
  const min = Math.max(0, floorMm)
  const max = Math.max(min, interiorHeightMm - Math.max(0, boxHeightMm))
  return { min, max }
}

/** 目标高度夹进物理包络（只用于滑块的显示边界，不代表可达）。 */
export function clampZ(z: number, range: { min: number; max: number }): number {
  if (!Number.isFinite(z)) return range.min
  return Math.min(range.max, Math.max(range.min, z))
}

/** 步进按钮：方向 × 步长，返回带符号增量。 */
export function stepDelta(stepMm: number, dir: 1 | -1): number {
  const s = Number.isFinite(stepMm) ? Math.abs(stepMm) : 0
  return dir * s
}

export type ZLimit = 'TOP' | 'BOTTOM' | 'CARGO' | null

export type ZBlock = {
  /** 撞的是柜顶 / 柜底 / 柜内其它货物。 */
  limit: Exclude<ZLimit, null>
  /** 挡路的货物 id；撞柜壁/柜顶时为 null。 */
  byId: string | null
}

type BlockedLike = { axis: string; dir: number; byId: string | null }

/**
 * 从 moveWithConstraints 的 blocked 列表里挑出 Z 轴那一条。
 *
 * 必须按 `axis === 'z'` 过滤：搬运是 x→y→z 逐轴推进，如果只看"有没有 blocked"，
 * 一次被柜壁挡住的水平移动会被误报成"高度被挡"，用户就会被告知去调 Z——
 * 而真正的问题是 X/Y 越界。
 */
export function zBlockOf(blocked: readonly BlockedLike[] | undefined): ZBlock | null {
  if (!blocked) return null
  const hit = blocked.find((b) => b.axis === 'z')
  if (!hit) return null
  if (hit.byId) return { limit: 'CARGO', byId: hit.byId }
  return { limit: hit.dir > 0 ? 'TOP' : 'BOTTOM', byId: null }
}

export type ZBlockView = {
  limit: ZLimit
  byId: string | null
  /** 一句话结论（状态栏正文）。 */
  text: string
  /** 补充说明：差多少、为什么、下一步能做什么。 */
  detail?: string
  /** 直接 Z 走不通时，是否值得建议用户改用智能搬运（需用户自己点）。 */
  canSmartLift: boolean
}

/**
 * 把一次高度调整的结果翻译成用户能执行的话。
 *
 * 原则：只说这次实际发生了什么。"被 JS-2 挡住"是可核实的（byId 来自碰撞）；
 * "上方空间不足"这种不可核实的概括一律不写。未识别挡路者时明说未识别，
 * 不编一个 id。
 */
export function describeZBlock(
  block: ZBlock | null,
  requestedZ: number,
  allowedZ: number,
): ZBlockView {
  const want = Math.round(requestedZ)
  const got = Math.round(allowedZ)
  if (!block) {
    return {
      limit: null, byId: null, canSmartLift: false,
      text: `Z ${got} mm`,
    }
  }
  const gap = Math.abs(want - got)
  if (block.limit === 'TOP') {
    return {
      limit: 'TOP', byId: null, canSmartLift: false,
      text: `已到柜顶：实际停在 Z ${got} mm`,
      detail: `目标 ${want} mm 超出几何上限，差 ${gap} mm（柜内净高 − 货物高度）`,
    }
  }
  if (block.limit === 'BOTTOM') {
    return {
      limit: 'BOTTOM', byId: null, canSmartLift: false,
      text: `已到柜底：实际停在 Z ${got} mm`,
      detail: `目标 ${want} mm 低于当前承载面，差 ${gap} mm`,
    }
  }
  // byId 可能为 null（撞到了东西但没记录到具体货物）。这时必须说"未识别"，
  // 决不能把 null 拼进句子——用户会读到"被 null 挡住"。
  const who = block.byId ?? '未识别货物'
  return {
    limit: 'CARGO', byId: block.byId, canSmartLift: true,
    text: `被 ${who} 挡住：实际停在 Z ${got} mm`,
    detail: `目标 ${want} mm 未到达（差 ${gap} mm）。垂直通道受阻时可改用智能搬运规划绕行路径。`,
  }
}

// ───────────────────────────── Gate Z7 · 高度尺 ─────────────────────────────

/**
 * 高度尺上的一条刻度线。
 *
 * `at` 是**比例位置**（0 = 柜底，1 = 柜内净高），不是毫米——
 * 这样尺子换柜型时不用改布局，也不依赖任何像素常量。
 */
export type GaugeMark = {
  key: 'top' | 'ceilingGap' | 'geomMax' | 'request' | 'allowed' | 'topFace' | 'bottom'
  at: number
  /** 该线的毫米值（真实计算，不是示意）。 */
  mm: number
  label: string
  tone: 'top' | 'limit' | 'request' | 'allowed' | 'face' | 'current'
  /** 数值是否已越出柜内（画到端点上，但文案仍说真值）。 */
  clamped: boolean
}

export type GaugeModel = {
  marks: GaugeMark[]
  /** 柜内净高（mm）。 */
  interiorMm: number
  /** 货物高度（mm）。 */
  boxMm: number
  /** 当前底面 Z。 */
  bottomMm: number
  /** 当前顶面 Z = 底面 + 货高。 */
  topFaceMm: number
  /** 顶部剩余间隙 = 净高 − 顶面，允许为负（说明已越顶，需如实显示）。 */
  ceilingGapMm: number
}

const pct = (mm: number, total: number): { at: number; clamped: boolean } => {
  if (!Number.isFinite(mm) || !Number.isFinite(total) || total <= 0) {
    return { at: 0, clamped: true }
  }
  const raw = mm / total
  return { at: Math.min(1, Math.max(0, raw)), clamped: raw < 0 || raw > 1 }
}

/**
 * 构造高度尺模型。
 *
 * 关键区分（任务书 §8.1 明确要求）：
 *   · **Plan Z 是货物 AABB 最小角**，即底面高度，不是顶面；
 *   · 顶面必须用 `底面 + 货物真实高度` 计算，不能拿别的数凑；
 *   · 几何上限 = 净高 − 货高，这是"物理包络"，**不是**碰撞后的可达高度；
 *   · 可达高度（allowed）与几何上限是两件事，两条线必须分开画。
 *
 * 本函数不做合法性判定，只把已有数字映射成可画的位置。
 */
export function heightGaugeModel(input: {
  interiorHeightMm: number
  boxHeightMm: number
  bottomMm: number
  requestedZ?: number | null
  allowedZ?: number | null
}): GaugeModel {
  const interiorMm = Math.max(0, Math.round(input.interiorHeightMm) || 0)
  const boxMm = Math.max(0, Math.round(input.boxHeightMm) || 0)
  const bottomMm = Math.round(input.bottomMm)
  const topFaceMm = bottomMm + boxMm
  const geomMax = Math.max(0, interiorMm - boxMm)
  const ceilingGapMm = interiorMm - topFaceMm

  const marks: GaugeMark[] = []
  const push = (m: Omit<GaugeMark, 'at' | 'clamped'>) => {
    const p = pct(m.mm, interiorMm)
    marks.push({ ...m, at: p.at, clamped: p.clamped })
  }

  push({ key: 'top', mm: interiorMm, label: `柜内净高 ${interiorMm}`, tone: 'top' })
  push({ key: 'geomMax', mm: geomMax, label: `几何上限 ${geomMax}`, tone: 'limit' })
  if (input.requestedZ != null && Number.isFinite(input.requestedZ)) {
    push({ key: 'request', mm: Math.round(input.requestedZ), label: `目标 ${Math.round(input.requestedZ)}`, tone: 'request' })
  }
  if (input.allowedZ != null && Number.isFinite(input.allowedZ)) {
    push({ key: 'allowed', mm: Math.round(input.allowedZ), label: `可达 ${Math.round(input.allowedZ)}`, tone: 'allowed' })
  }
  push({ key: 'topFace', mm: topFaceMm, label: `货物顶面 ${topFaceMm}`, tone: 'face' })
  push({ key: 'bottom', mm: bottomMm, label: `货物底面 ${bottomMm}`, tone: 'current' })

  return { marks, interiorMm, boxMm, bottomMm, topFaceMm, ceilingGapMm }
}

/**
 * 顶部间隙的一句话结论。
 *
 * 不写"空间充足"这类无法核实的评价：只说还剩多少毫米、是否已经顶到。
 */
export function ceilingGapText(gapMm: number): string {
  const g = Math.round(gapMm)
  if (!Number.isFinite(g)) return '顶部间隙未知'
  if (g < 0) return `已越出柜顶 ${Math.abs(g)} mm`
  if (g === 0) return '顶面已贴柜顶'
  return `顶部余量 ${g} mm`
}

