/**
 * 货物标签的**纯规划**（不依赖 Three.js / DOM）。
 *
 * 标签只回答一个问题：这件货是"谁"。它不承担规格、重量、客户规则——那些全部
 * 留在右侧详情面板。把标签做成"能看懂的短文本"，才有可能在 180 件货的柜子里
 * 持续显示而不糊成一片。
 *
 * 四种模式（任务书 §2.3）：
 *   all      全部货名（默认）：编号 + 货名简称
 *   short    简洁编号：只留编号末段，货物密集时用
 *   selected 仅选中：只画选中那件，观察复杂堆叠时用
 *   off      关闭：纯三维观察
 *
 * 密度策略（任务书 §2.4 末段要求"通过字体、标签位置和显示密度处理，而不是
 * 简单地全部隐藏"）：件数超过阈值时自动退化为单行、货名截断。**不因为拥挤
 * 就把标签整体关掉**——那样用户又要回到悬停识别。
 */

export type LabelMode = 'all' | 'short' | 'selected' | 'off'

export type LabelItem = {
  /** 绑定对象：必须是 CargoPackage 的真实 id，标签不得自造键。 */
  id: string
  /** 逐行文本，最多两行。 */
  lines: string[]
  /** 是否按"密集"口径排版（决定字号与行高，由渲染层读取）。 */
  dense: boolean
}

/** 单件货物参与标签规划所需的最小信息。 */
export type LabelSource = { id: string; name?: string | null }

/** 货物密集的阈值：超过它就退化成单行。 */
export const LABEL_DENSE_COUNT = 120

/** 单行文本上限（字符）。超长截断并加省略号，避免标签横向拉出整个画布。 */
const MAX_LINE_CHARS = 14
const MAX_NAME_CHARS = 10
const MAX_NAME_CHARS_DENSE = 6

function clamp(text: string, max: number): string {
  const t = text.trim()
  if (t.length <= max) return t
  return `${t.slice(0, Math.max(1, max - 1))}…`
}

/**
 * 短编号：取 id 的最后一段（`JS-2` → `2`，`POOL-A1-1` → `1`）。
 *
 * 为什么取末段而不是前两段：真实箱单里同一货名的包装靠末段区分（JS-1、JS-2），
 * 前两段往往整组相同，截前两段等于把一组都标成同一个字。
 */
export function shortLabel(id: string): string {
  const parts = id.split(/[-_/\s]+/).filter(Boolean)
  if (parts.length <= 1) return clamp(id, MAX_LINE_CHARS)
  return clamp(parts[parts.length - 1], MAX_LINE_CHARS)
}

/**
 * 规划当前应该画哪些标签、每个画什么。
 *
 * 纯函数：同样的输入一定得到同样的输出，方便单测锁"模式切换真的换了内容"，
 * 而不是只换了一个状态变量。
 */
export function planLabels(input: {
  items: LabelSource[]
  mode: LabelMode
  selectedId?: string | null
  /** 覆盖密集判定（渲染层按真实件数传入，测试可直接指定）。 */
  dense?: boolean
}): LabelItem[] {
  const { items, mode, selectedId } = input
  if (mode === 'off' || !items.length) return []
  const dense = input.dense ?? items.length > LABEL_DENSE_COUNT
  const source = mode === 'selected'
    ? items.filter((it) => selectedId != null && it.id === selectedId)
    : items

  const out: LabelItem[] = []
  for (const item of source) {
    const id = String(item.id ?? '')
    if (!id) continue
    if (mode === 'short') {
      out.push({ id, lines: [shortLabel(id)], dense })
      continue
    }
    const lines = [clamp(id, MAX_LINE_CHARS)]
    const name = item.name ? String(item.name).trim() : ''
    // 货名与编号相同（很多箱单没有独立品名）时不再重复一行。
    if (name && name !== id) {
      lines.push(clamp(name, dense ? MAX_NAME_CHARS_DENSE : MAX_NAME_CHARS))
    }
    out.push({ id, lines: dense && lines.length > 1 ? lines.slice(0, 2) : lines, dense })
  }
  return out
}

/** 标签模式的中文名（界面切换用，避免各处各写一套）。 */
export const LABEL_MODE_LABEL: Record<LabelMode, string> = {
  all: '全部货名',
  short: '简洁编号',
  selected: '仅选中',
  off: '关闭',
}

/** 参与遮挡判断所需的几何（就是 cargo_coordinates 的占位口径）。 */
export type LabelGeometry = {
  id: string
  x: number
  y: number
  z: number
  length_mm: number
  width_mm: number
  height_mm: number
}

/** 被"直接压住"的判定：上方货物的底面与本箱顶面齐平、且覆盖本箱顶面 ≥90%。 */
export const BURIED_COVER_RATIO = 0.9
/** 与 poseCheck.HEIGHT_EPS 同口径。 */
const LEVEL_EPS = 1.0

/**
 * 哪些货物被另一件几乎完全压在下面。
 *
 * 为什么需要它：标签是"读数层"，如果给埋在下面的货也画标签，那些标签必然
 * 漂浮在上面那件货的表面（它自己的顶面被盖住了）——任务书 §2.4 第 9 条明确
 * 禁止这种"贴在别人身上"的标签。所以被压住的件不画，选中时例外。
 *
 * 纯函数 + O(n²)：180 件约 3.2 万次矩形比较，一次重建十几毫秒，可接受；
 * 不做逐帧计算。
 */
export function buriedCargoIds(items: LabelGeometry[]): Set<string> {
  const out = new Set<string>()
  for (const a of items) {
    const area = a.length_mm * a.width_mm
    if (area <= 0) continue
    const top = a.z + a.height_mm
    for (const b of items) {
      if (b.id === a.id) continue
      if (Math.abs(b.z - top) > LEVEL_EPS) continue
      const dx = Math.min(a.x + a.length_mm, b.x + b.length_mm) - Math.max(a.x, b.x)
      const dy = Math.min(a.y + a.width_mm, b.y + b.width_mm) - Math.max(a.y, b.y)
      if (dx <= 0 || dy <= 0) continue
      if ((dx * dy) / area >= BURIED_COVER_RATIO) { out.add(a.id); break }
    }
  }
  return out
}
