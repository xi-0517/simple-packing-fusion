/**
 * 货物标签 · 屏幕空间避让（纯函数）
 *
 * 问题不是"标签画不出来"，而是斜视角下多个标签的矩形互相压住，读不出字。
 * 这里只做一件事：给定一批"锚点 + 标签尺寸 + 优先级"，在屏幕二维平面上
 * 为每张标签找一个不与已放置标签重叠的位置。
 *
 * 四条约束（对应任务书 §3.2）：
 *   1. 优先不动：能不挪就不挪，挪动距离受 `steps` 限制，标签不会飞离货物。
 *   2. 优先级严格：抓取 > 选中 > 悬停 > 靠近视野中心；高优先级先占位，
 *      低优先级让路。同级按 id 排序，保证同一场景每次结果一致（可复现）。
 *   3. 粘性：上次的位置若仍然可用就继续用，避免相机轻移时标签跳来跳去。
 *   4. 放不下就明说：返回 `hidden` 并给出原因，由调用方统计上报；
 *      不假装"避让完成"。
 *
 * 这个文件不碰 Three.js、不碰 DOM，因此可以脱离浏览器单测。
 */

export type LabelAnchorInput = {
  id: string
  /** 锚点：标签底边中心的屏幕坐标（px，相对画布左上角）。 */
  ax: number
  ay: number
  /** 标签在屏幕上的实际宽高（px）。字号恒定，所以这两个值基本不随相机变。 */
  w: number
  h: number
  /** 越大越重要。调用方按业务语义给值，本模块只比较大小。 */
  priority: number
}

export type LabelSlot = {
  id: string
  /** 最终左上角（px）。 */
  x: number
  y: number
  /** 相对"不偏移"位置的位移（px）。dy > 0 表示向下。 */
  dx: number
  dy: number
  level: 'anchor' | 'shifted' | 'hidden'
  reason?: 'OFFSCREEN' | 'OCCLUDED'
}

export type LabelLayoutOptions = {
  viewport?: { w: number; h: number }
  /** 两个标签之间至少留出的空隙（px）。 */
  gap?: number
  /** 最多向上下左右错开几"格"（一格 = 标签自身高度 + gap）。 */
  steps?: number
  /** 上一次的偏移，用于粘性：仍可用就沿用，减少跳动。 */
  sticky?: Map<string, { dx: number; dy: number }>
}

export const LABEL_GAP_PX = 2
export const LABEL_MAX_STEPS = 2

type Rect = { x: number; y: number; w: number; h: number }

function overlaps(a: Rect, b: Rect, gap: number): boolean {
  return a.x < b.x + b.w + gap
    && b.x < a.x + a.w + gap
    && a.y < b.y + b.h + gap
    && b.y < a.y + a.h + gap
}

function insideViewport(r: Rect, vp: { w: number; h: number }): boolean {
  // 完全在视口外才丢弃；部分露出仍然保留——用户还能看到半张标签。
  return r.x + r.w > 0 && r.x < vp.w && r.y + r.h > 0 && r.y < vp.h
}

/**
 * 候选偏移的顺序：先"不动"，再一格一格往外扩。
 *
 * 为什么先向上：标签默认长在箱顶上方，往上错开不会压到货物本体，也不会挡住
 * 下面那件货的抓取区。左右平移会让标签跑到相邻货物头顶，所以放在后面。
 */
function offsetsFor(w: number, h: number, gap: number, steps: number): Array<[number, number]> {
  const out: Array<[number, number]> = [[0, 0]]
  const stepY = h + gap
  const stepX = Math.max(12, w * 0.5 + gap)
  for (let s = 1; s <= steps; s += 1) {
    const dy = stepY * s
    const dx = stepX * s
    out.push([0, -dy], [0, dy], [-dx, 0], [dx, 0])
    out.push([-dx, -dy], [dx, -dy], [-dx, dy], [dx, dy])
  }
  return out
}

/**
 * 在屏幕平面上排布标签。
 *
 * 返回数组与输入同序，调用方可以直接按下标回填到 Sprite 上。
 */
export function layoutLabels(
  labels: LabelAnchorInput[],
  opts: LabelLayoutOptions = {},
): LabelSlot[] {
  const gap = opts.gap ?? LABEL_GAP_PX
  const steps = Math.max(0, opts.steps ?? LABEL_MAX_STEPS)
  const vp = opts.viewport ?? { w: Number.POSITIVE_INFINITY, h: Number.POSITIVE_INFINITY }

  // 高优先级先占位；同级按 id 保证确定性（同样的场景每次排出来一样）。
  const order = labels.map((l, i) => ({ l, i }))
    .sort((a, b) => (b.l.priority - a.l.priority) || a.l.id.localeCompare(b.l.id))

  const taken: Rect[] = []
  const result: LabelSlot[] = new Array(labels.length)

  for (const { l, i } of order) {
    const baseX = l.ax - l.w / 2
    const baseY = l.ay - l.h

    // 锚点本身就在画布外：这张标签没有展示意义，直接记 OFFSCREEN，
    // 不占位（否则会把柜内正常标签挤开）。
    if (!insideViewport({ x: baseX, y: baseY, w: l.w, h: l.h }, vp)) {
      result[i] = { id: l.id, x: baseX, y: baseY, dx: 0, dy: 0, level: 'hidden', reason: 'OFFSCREEN' }
      continue
    }

    const offsets = offsetsFor(l.w, l.h, gap, steps)
    // 粘性优先：上次落点若还在候选范围内且不冲突，先用它。
    const prev = opts.sticky?.get(l.id)
    if (prev) {
      const maxY = (l.h + gap) * steps
      const maxX = Math.max(12, l.w * 0.5 + gap) * steps
      if (Math.abs(prev.dx) <= maxX + 0.5 && Math.abs(prev.dy) <= maxY + 0.5) {
        offsets.unshift([prev.dx, prev.dy])
      }
    }

    let placed: LabelSlot | null = null
    for (const [dx, dy] of offsets) {
      const rect: Rect = { x: baseX + dx, y: baseY + dy, w: l.w, h: l.h }
      if (!insideViewport(rect, vp)) continue
      if (taken.some((t) => overlaps(t, rect, gap))) continue
      taken.push(rect)
      placed = {
        id: l.id, x: rect.x, y: rect.y, dx, dy,
        level: dx === 0 && dy === 0 ? 'anchor' : 'shifted',
      }
      break
    }

    result[i] = placed ?? {
      id: l.id, x: baseX, y: baseY, dx: 0, dy: 0, level: 'hidden', reason: 'OCCLUDED',
    }
  }

  return result
}

/** 统计结果，验收报告要如实写"挪了几张、藏了几张"。 */
export function summarizeLayout(slots: LabelSlot[]): {
  total: number; anchor: number; shifted: number; hidden: number; occluded: number
} {
  let anchor = 0, shifted = 0, hidden = 0, occluded = 0
  for (const s of slots) {
    if (s.level === 'anchor') anchor += 1
    else if (s.level === 'shifted') shifted += 1
    else {
      hidden += 1
      if (s.reason === 'OCCLUDED') occluded += 1
    }
  }
  return { total: slots.length, anchor, shifted, hidden, occluded }
}
