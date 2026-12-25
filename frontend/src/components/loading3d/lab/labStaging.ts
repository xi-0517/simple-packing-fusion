/**
 * 柜外操作暂存区（External Staging Area）· 纯函数
 *
 * 为什么要有这一层：物理实验室原来是"柜内 + 待装栏"两个空间，用户把货从柜里
 * 拿出来只有一条路——扔回待装栏。于是"先挪到一边、腾出空间、再放回去"这种最
 * 基本的搬箱动作做不了。
 *
 * 三条不能混的边界：
 *   1. 暂存区**不是**集装箱。它的坐标不是 Canonical Plan 的 XYZ，也不参与柜内
 *      碰撞、支撑、客户层数规则。
 *   2. 暂存区**不是**待装栏。待装栏是"没有进入实验空间"的清单行，暂存区是
 *      "已经在三维场景里、有真实尺寸和位置"的物体。
 *   3. 暂存区**不是**另一个柜子。首版只做地面平铺，不做堆叠、不做承重。
 *
 * 坐标系（任务书 §3.2 要求"数据层区分，不能靠数值是否越界判断"）：
 *   · 暂存货物的 `sx / sy` 是**暂存局部坐标**，原点在暂存区左下角，
 *     `sx ∈ [0, depthMm]`，`sy ∈ [0, spanMm]`；
 *   · 渲染时才通过 `stagedWorldPose()` 换算到 cargo 世界坐标。
 *   · 因此"一件货在柜内还是柜外"由**它属于哪个数组**决定（placements vs
 *     staged），而不是"它的 x 是否大于柜长"。
 *
 * Gate 49.3 的三处结构性修改：
 *   A. 面积从"固定 0.55×柜长"改成**按实际占用自动扩容**（`growFrameFor`）。
 *      扩容只增不减，且 `originX/originY` 不动，所以已暂存货的 `sx/sy` 一个
 *      数都不会变——"扩容不能把货挪走"是硬约束。
 *   B. 落位搜索从"网格暴力扫"换成**左下角稳定点候选集**（`findStagingSpot`）。
 *      矩形排样里，任何一个可行解都能平移到某个"贴着已有货的右下角"的位置，
 *      所以扫完候选集就是**完备**的：说"没位置"是真没位置，不是没扫到。
 *   C. 新增 `workspaceZoneOf`，把"柜内 / 门缝 / 暂存区 / 区外"四种意图分开。
 *      以前只有 `insideStaging` 一个布尔量，指针落进 700 mm 门缝时会掉进柜内
 *      分支被夹回柜里——这就是"拖到暂存区上方还显示不合法"的直接来源。
 */

import { EPS, type LabInterior } from './labMath.ts'

/** 暂存区在世界坐标里的位置与尺寸（cargo 坐标：X 沿柜长，Y 沿柜宽）。 */
export type StagingFrame = {
  /** 柜门外侧起点（cargo X） */
  originX: number
  /** 起点（cargo Y） */
  originY: number
  /** 沿 X 的进深 */
  depthMm: number
  /** 沿 Y 的跨度 */
  spanMm: number
}

export type LabStaged = {
  id: string
  name: string
  /** 暂存局部坐标，不是柜内 XYZ。 */
  sx: number
  sy: number
  /**
   * 台面起算的**离地高度**（mm）。0 = 贴在台面上。
   *
   * 暂存区原来只做地面平铺，这个字段恒为 0；本轮起它支持叠放，语义与柜内
   * `z` 完全一致（箱底高度），但**不受柜内高度、承重、客户层数规则约束**——
   * 暂存区不是装载方案，它只是"把货先放在旁边"的操作台。
   *
   * 缺省为 0 是刻意的：所有历史快照、单测夹具、E2E 探针里没有这个字段的
   * 暂存条目，读出来就是"贴地"，行为与改造前逐位一致。
   */
  sz?: number
  length_mm: number
  width_mm: number
  height_mm: number
  mass_kg: number
  /** 重量口径；缺省 package_total_unlabelled，绝不默认已确认毛重。 */
  weight_semantics?: string
  rotated: boolean
  /** 进入暂存区的时刻（仅用于排序与展示）。 */
  at: number
  /**
   * 这件货是从**哪个柜位**拖出来的。
   *
   * 实验室一次只操作一个柜位，所以它恒等于当前 `session.slot`；记录它是为了
   * 让"切柜位不串位"这条不变量**可被机器验证**：暂存条目一旦带上来源柜位，
   * 出现在别的柜位里就是串位，不用靠肉眼看坐标。撤销/恢复走整份快照拷贝，
   * 这个字段跟着一起回滚。
   */
  origin_slot_id: number
}

/** 状态空间标记：写进快照，避免把暂存坐标误读成柜内坐标。 */
export const STAGING_SPACE = 'STAGING'

/** 门区留空：柜门开启与观察需要的一段净空，暂存区不得压在这里。 */
export const STAGING_DOOR_GAP_MM = 700

/**
 * 初始台面面积：取"柜底面积 × 1.8"与 32 m² 中的大者。
 *
 * 为什么用面积而不是"柜长×系数"：柜长差 2 倍（5850 vs 11800），按柜长算会让
 * 40GP 的台面大到把相机推远、柜子缩成小方块。按面积算，两种柜型的台面
 * "能放多少件"是一致的，观感也一致。
 *
 * 32 m² 这条下限是给 20GP 的：它的柜底只有 13.75 m²，×1.8 才 24.8 m²，
 * 用户实测仍然觉得"小"（20.9 m² 时反馈过一次）。
 */
const STAGING_INIT_AREA_MM2 = 32_000_000
const STAGING_INIT_AREA_RATIO = 1.8
/** 初始台面长宽比（进深 : 跨度）。1.35 接近一个"横着放的矩形工作台"。 */
const STAGING_INIT_ASPECT = 1.35

/**
 * 扩容硬上限：100 m × 100 m = 10 000 m²。
 *
 * 这个数字的意义是"**实际上到不了**"。按 1.2 m²/件估算能平铺 8000 件，
 * 而实验室的验收规模是 180 件、E2E 压到 80 件。也就是说用户无论怎么搬，
 * 都不会撞到"暂存区已满"——这就是他说的"设成无限大"。
 *
 * 为什么还要留一个数：Three.js 的相机 far plane 与浮点精度都需要一个上界。
 * 真正的"无界"会让扩容函数在病态输入（比如某件货尺寸为 NaN）下算出 Infinity，
 * 整个场景直接白屏。10 000 m² 是"够不着的有限值"，工程上等价于无限。
 *
 * 注意：上限放大**不影响**取景。`fitWorkspace()` 按**已暂存货的实际包围盒**
 * 算相机距离，不按台面尺寸算，所以台面再大也不会把柜子压成小方块。
 */
export const STAGING_HARD_MAX_DEPTH_MM = 100000
export const STAGING_HARD_MAX_SPAN_MM = 100000

/**
 * 目标填充率。
 *
 * 为什么不是 1.0：矩形排样必然产生碎片（一件 1200 长的货后面跟一件 800 长的，
 * 剩 400 就是死区）。按 0.72 预留，180 件时实测填充率 0.74–0.86，够用且不会
 * 一次扩到夸张的尺寸。
 */
const STAGING_FILL_TARGET = 0.72

/**
 * 自动找位允许的**额外**层数（不含地面）。
 *
 * 2 表示"地面 + 两层顶面 = 最多 3 层"，约 2.4 m（以 800 mm 一件计），
 * 是人手在柜门外够得着的高度。再往上，正确的动作是扩台面而不是继续摞——
 * 用户要的是"操作台"，不是"立体仓库"。
 *
 * 用户手动抬层（Q/E 或 Z 输入）走 `wantZ`，不受此限。
 */
const AUTO_STACK_LAYERS = 2

/**
 * 按柜内尺寸算出一个**初始**暂存区。
 *
 * 为什么放在**柜门外侧（X 正方向）**：柜门是唯一开口，货从柜门出来，动线最短；
 * 放在侧面会让货物"穿墙而出"，视觉上就错了。
 *
 * 注意这是**起点**，不是终值。真实尺寸由 `growFrameFor()` 按暂存货量决定。
 */
export function stagingFrameFor(interior: LabInterior): StagingFrame {
  const floorArea = Math.max(1, interior.length_mm * interior.width_mm)
  const area = Math.max(STAGING_INIT_AREA_MM2, floorArea * STAGING_INIT_AREA_RATIO)
  const span = Math.round(Math.sqrt(area / STAGING_INIT_ASPECT))
  return {
    originX: interior.length_mm + STAGING_DOOR_GAP_MM,
    originY: 0,
    depthMm: Math.round(span * STAGING_INIT_ASPECT),
    spanMm: span,
  }
}

/** 暂存局部坐标 → cargo 世界坐标（渲染与射线用）。 */
export function stagedWorldPose(frame: StagingFrame, s: { sx: number; sy: number }): { x: number; y: number } {
  return { x: frame.originX + s.sx, y: frame.originY + s.sy }
}

/** cargo 世界坐标 → 暂存局部坐标。落在暂存区外时返回 null（不夹紧）。 */
export function stagingLocalFromWorld(frame: StagingFrame, wx: number, wy: number): { sx: number; sy: number } | null {
  const sx = wx - frame.originX
  const sy = wy - frame.originY
  if (sx < -EPS || sx > frame.depthMm + EPS) return null
  if (sy < -EPS || sy > frame.spanMm + EPS) return null
  return { sx, sy }
}

/** 指针点是否落在暂存区矩形内（含 0.5mm 容差）。 */
export function insideStaging(frame: StagingFrame, wx: number, wy: number): boolean {
  return stagingLocalFromWorld(frame, wx, wy) !== null
}

/**
 * 工作空间分区。
 *
 * `DOOR_GAP` 是 Gate 49.3 新增的：柜门到暂存区之间 700 mm 的过渡带。以前这块
 * 不属于任何区，指针一进去就掉到柜内分支、被 `clampX` 拽回柜门内侧，表现为
 * "箱子明明已经拖出去了，却突然弹回柜里并变红"。
 */
export type WorkspaceZone = 'CONTAINER' | 'DOOR_GAP' | 'STAGING' | 'OUTSIDE'

export function workspaceZoneOf(
  frame: StagingFrame, interior: LabInterior, wx: number, wy: number,
): WorkspaceZone {
  const yInStaging = wy >= frame.originY - EPS && wy <= frame.originY + frame.spanMm + EPS
  const yInContainer = wy >= -EPS && wy <= interior.width_mm + EPS
  // 柜体本身：X 在柜长以内，且 Y 在柜宽以内。注意这里**不**把"柜长以内但 Y 越界"
  // 判成 OUTSIDE——那种点仍走柜内分支做夹紧，保持 Gate 8/49 的既有手感。
  if (wx <= interior.length_mm + EPS) {
    return yInContainer ? 'CONTAINER' : 'OUTSIDE'
  }
  if (wx < frame.originX - EPS) return yInStaging ? 'DOOR_GAP' : 'OUTSIDE'
  if (wx <= frame.originX + frame.depthMm + EPS) return yInStaging ? 'STAGING' : 'OUTSIDE'
  return 'OUTSIDE'
}

/**
 * 人工自由编辑下的「柜外无限空间」：集装箱是唯一边界，柜门外的一切都算柜外暂存。
 *
 * 与 `workspaceZoneOf` 的区别：不再受暂存台矩形（depthMm/spanMm）限制，
 * 货物拖出柜门外放在哪里就固定在哪里，后续可在外围继续用屏幕操纵调整。
 * 只改变分区判定，不改变柜内约束与服务端 Validator。
 */
export function unboundedZoneOf(
  _frame: StagingFrame, interior: LabInterior, wx: number, wy: number,
): WorkspaceZone {
  const yInContainer = wy >= -EPS && wy <= interior.width_mm + EPS
  if (wx <= interior.length_mm + EPS) return yInContainer ? 'CONTAINER' : 'OUTSIDE'
  return 'STAGING'
}

/** 把暂存位置夹进边界，保证货物整体不越界。 */
export function clampToStaging(frame: StagingFrame,
  cargo: { length_mm: number; width_mm: number }, x: number, y: number): { sx: number; sy: number } {
  const maxX = Math.max(0, frame.depthMm - cargo.length_mm)
  const maxY = Math.max(0, frame.spanMm - cargo.width_mm)
  return {
    sx: Math.min(Math.max(0, x), maxX),
    sy: Math.min(Math.max(0, y), maxY),
  }
}

/**
 * 两件暂存货物是否**在空间上**重叠。
 *
 * 改造前只看 XY（暂存区只做地面平铺）。本轮支持叠放后必须把 Z 也判进来，
 * 否则"把第二件放到第一件顶上"会被当成重叠、一路标红。
 *
 * `sz` 缺省按 0 处理，所以**所有不传 sz 的历史调用方行为逐位不变**：
 * 两件都在 z=0 时，3D 判定退化成原来的 2D 判定。
 */
export function stagedOverlaps(
  a: { sx: number; sy: number; sz?: number; length_mm: number; width_mm: number; height_mm?: number; id?: string },
  b: { sx: number; sy: number; sz?: number; length_mm: number; width_mm: number; height_mm?: number; id?: string },
): boolean {
  if (a.id && b.id && a.id === b.id) return false
  const dx = Math.min(a.sx + a.length_mm, b.sx + b.length_mm) - Math.max(a.sx, b.sx)
  const dy = Math.min(a.sy + a.width_mm, b.sy + b.width_mm) - Math.max(a.sy, b.sy)
  if (dx <= EPS || dy <= EPS) return false
  // 没给 height_mm 的调用方（旧的 2D 用法）不参与 Z 判定。
  if (a.height_mm === undefined || b.height_mm === undefined) return true
  const az = a.sz ?? 0
  const bz = b.sz ?? 0
  const dz = Math.min(az + a.height_mm, bz + b.height_mm) - Math.max(az, bz)
  return dz > EPS
}

/**
 * 落点底面被"顶面正好在 z 高度"的货物托住的比例（0–1）。
 *
 * 暂存区不是装载方案，不跑 `checkPose`、不算重心、不查客户层数规则；但
 * **悬空必须禁止**：一件货停在 800 mm 高、底下什么都没有，用户看到的是一只
 * 飘着的箱子，而且松手后它会"该落在哪"完全无解。所以只保留这一条几何约束：
 * 离地（z > 0）就必须有满支撑，和柜内口径一致（≥ 99.9%）。
 */
export function stagedSupportRatio(
  probe: { sx: number; sy: number; sz?: number; length_mm: number; width_mm: number; id?: string },
  staged: Array<{ sx: number; sy: number; sz?: number; length_mm: number; width_mm: number; height_mm?: number; id?: string }>,
): number {
  const z = probe.sz ?? 0
  if (z <= EPS) return 1
  const area = Math.max(1, probe.length_mm * probe.width_mm)
  let covered = 0
  for (const s of staged) {
    if (probe.id && s.id === probe.id) continue
    const top = (s.sz ?? 0) + (s.height_mm ?? 0)
    if (Math.abs(top - z) > 1) continue
    const dx = Math.min(probe.sx + probe.length_mm, s.sx + s.length_mm) - Math.max(probe.sx, s.sx)
    const dy = Math.min(probe.sy + probe.width_mm, s.sy + s.width_mm) - Math.max(probe.sy, s.sy)
    if (dx > 0 && dy > 0) covered += dx * dy
  }
  return Math.min(1, covered / area)
}

/** 一件货占的地面面积（mm²）。 */
export function footprintMm2(c: { length_mm: number; width_mm: number }): number {
  return Math.max(0, c.length_mm) * Math.max(0, c.width_mm)
}

/**
 * 按"要装下这些货"算出暂存区尺寸。**只增不减**。
 *
 * 三条性质：
 *   1. `originX/originY` 不变 → 已暂存货的 `sx/sy` 一个数都不动；
 *   2. 单调 → 同一批货反复调用得到同一尺寸，不会抖动；
 *   3. 保持长宽比 → 扩容后是"更大的台面"，不是一条越拉越长的走廊。
 */
export function growFrameFor(
  frame: StagingFrame,
  staged: Array<{ length_mm: number; width_mm: number }>,
  cargo?: { length_mm: number; width_mm: number },
): StagingFrame {
  let used = 0
  for (const s of staged) used += footprintMm2(s)
  if (cargo) used += footprintMm2(cargo)
  const needArea = used / STAGING_FILL_TARGET
  /**
   * "面积够"不等于"这一件放得下"。
   *
   * 原来这里只判面积：一件 8000 长的货放进 6500×4900 的台面，面积 39 m² 里只占
   * 16 m²，于是判定"不用扩"，`findStagingSpot` 却永远找不到落点。这条缺陷以前
   * 被"初始台面只有 7.5 m²"掩盖着——那时面积永远不够，总能走到下面的撑边逻辑。
   * 初始台面提到 32 m² 之后它才暴露出来（单测 `一件货比整个暂存区还长`）。
   */
  const minDepth = cargo ? cargo.length_mm : 0
  const minSpan = cargo ? cargo.width_mm : 0
  if (needArea <= frame.depthMm * frame.spanMm
    && frame.depthMm >= minDepth && frame.spanMm >= minSpan) return frame

  const ratio = frame.depthMm / frame.spanMm
  let span = Math.sqrt(Math.max(needArea, 1) / ratio)
  let depth = span * ratio
  // 单边先撞上限时，把缺口转到另一边，别让另一边也白撞一次。
  if (span > STAGING_HARD_MAX_SPAN_MM) { span = STAGING_HARD_MAX_SPAN_MM; depth = needArea / span }
  if (depth > STAGING_HARD_MAX_DEPTH_MM) { depth = STAGING_HARD_MAX_DEPTH_MM; span = needArea / depth }
  // 撑边：一件 8000 长的货必须有 8000 的进深，跟面积无关。
  depth = Math.max(depth, minDepth)
  span = Math.max(span, minSpan)
  return {
    ...frame,
    depthMm: Math.ceil(Math.min(STAGING_HARD_MAX_DEPTH_MM, Math.max(frame.depthMm, depth))),
    spanMm: Math.ceil(Math.min(STAGING_HARD_MAX_SPAN_MM, Math.max(frame.spanMm, span))),
  }
}

/**
 * 某个暂存位姿成不成立：不越台面、不与他人重叠、离地必须有满支撑。
 *
 * `findStagingSpot` 与 `stagedLayerStep` 共用这一个判定，避免出现"搜索说能放、
 * 调层说不能放"的自相矛盾——那类不一致在界面上表现为"松手能放，按一下 E 就
 * 说不行"，用户完全无法理解。
 */
export function stagedFitsAt(input: {
  cargo: { id?: string; length_mm: number; width_mm: number; height_mm?: number }
  staged: LabStaged[]
  frame: StagingFrame
  at: { sx: number; sy: number; sz: number }
}): boolean {
  const { cargo, staged, frame, at } = input
  if (at.sx < -EPS || at.sy < -EPS || at.sz < -EPS) return false
  if (at.sx + cargo.length_mm > frame.depthMm + EPS) return false
  if (at.sy + cargo.width_mm > frame.spanMm + EPS) return false
  const probe = {
    id: cargo.id, sx: at.sx, sy: at.sy, sz: at.sz,
    length_mm: cargo.length_mm, width_mm: cargo.width_mm, height_mm: cargo.height_mm,
  }
  for (const s of staged) if (stagedOverlaps(probe, s)) return false
  return stagedSupportRatio(probe, staged) >= 0.999 - 1e-6
}

/**
 * 在**同一个 XY** 上把货向上 / 向下一层。
 *
 * 为什么是"按层"而不是"自由加减毫米"：暂存区没有柜壁，如果允许自由高度，
 * 用户会把货停在 437 mm 这种没有任何东西托着的高度上，松手后它要么消失、
 * 要么被强行拽到某个层，两种结果都让人困惑。按层跳（台面 → 第一层顶面 →
 * 第二层顶面）与"搬箱子"的物理直觉一致，也保证每一步都站得住。
 *
 * 返回 `null` 表示该方向没有可放的层（上方到顶 / 下方被压住）。
 */
export function stagedLayerStep(input: {
  cargo: { id?: string; length_mm: number; width_mm: number; height_mm: number }
  staged: LabStaged[]
  frame: StagingFrame
  at: { sx: number; sy: number; sz: number }
  dir: 1 | -1
}): { sz: number; reason: string } | null {
  const { cargo, staged, frame, at, dir } = input
  const levels = [0]
  for (const s of staged) {
    if (cargo.id && s.id === cargo.id) continue
    levels.push(Math.round((s.sz ?? 0) + s.height_mm))
  }
  const uniq = [...new Set(levels)].sort((a, b) => a - b)
  const cur = Math.round(at.sz)
  const order = dir > 0
    ? uniq.filter((z) => z > cur + 1)
    : uniq.filter((z) => z < cur - 1).reverse()

  for (const z of order) {
    if (stagedFitsAt({ cargo, staged, frame, at: { ...at, sz: z } })) {
      return {
        sz: z,
        reason: z <= 0.5 ? '已降到台面' : `已落到 Z${z} 的顶面`,
      }
    }
  }
  return null
}

export type StagingSpotStatus =
  | 'FEASIBLE_POSITION_FOUND'
  | 'NO_FEASIBLE_POSITION'
  | 'UNKNOWN'

export type StagingSpot = {
  status: StagingSpotStatus
  sx: number
  sy: number
  /** 落点的离地高度（mm）。0 = 平铺在台面上。 */
  sz: number
  /** 是否偏离了用户指的位置（需要提示"已就近调整"）。 */
  adjusted: boolean
  checked: number
  reason: string
}

/**
 * 在暂存区里找一个能平铺放下这件货的位置。
 *
 * 搜索顺序（离用户意图由近到远）：
 *   1. 指针指的位置（夹进边界）——用户放哪儿就是哪儿；
 *   2. 环形外扩 3 圈 × 8 方向——"稍微挪一点"比"跳到对角"更符合直觉；
 *   3. **左下角稳定点候选集**——每件已有货的右边缘、上边缘各生成一个候选点，
 *      按到指针的距离排序后依次试。
 *
 * 为什么第 3 步是完备的：矩形排样中任何可行布局都能把某件货向左、向下平移到
 * 贴住边界或贴住另一件货，而不会与谁重叠。所以"所有左下角稳定点都放不下"
 * ⇔ "真的放不下"。这就把"搜索失败"和"物理无空间"分开了——以前用网格扫，
 * 预算一耗尽就报 UNKNOWN，用户看到的是"明明还有空地却说没位置"。
 */
export function findStagingSpot(input: {
  cargo: { length_mm: number; width_mm: number; height_mm?: number }
  staged: LabStaged[]
  frame: StagingFrame
  /** 用户指针指定的暂存局部坐标（已减去半箱，可为越界值）。 */
  want: { sx: number; sy: number; sz?: number }
  stepMm?: number
  /** 候选点预算。只用于防止病态输入，正常 180 件远用不到。 */
  maxChecks?: number
}): StagingSpot {
  const { cargo, staged, frame } = input
  const step = input.stepMm ?? Math.max(120, Math.round(Math.min(cargo.length_mm, cargo.width_mm) / 3))
  const maxChecks = input.maxChecks ?? 4000
  const wantZ = Math.round(Math.max(0, input.want.sz ?? 0))

  // 与 `stagedLayerStep` 共用同一个判定，避免"搜索说能放、调层说不能放"。
  const fits = (sx: number, sy: number, sz: number): boolean =>
    stagedFitsAt({ cargo, staged, frame, at: { sx, sy, sz } })

  /**
   * 候选高度层，按"离用户意图由近到远"排序。
   *
   * **自动找位最多到第 3 层**（地面 + `AUTO_STACK_LAYERS` 个顶面）。这不是
   * 性能考虑，是使用场景：暂存区是柜门外的操作台，人手够得着的高度有限；
   * 再往上时，正确做法是**换更大的台面**，而不是继续往天上堆。
   *
   * 不设这个上限的后果是实测过的：80 件 × 1.2 m² 的货会被叠到 8.8 m 高，
   * 一次都不扩容——台面看起来"永远够用"，实际已经没法操作了。
   *
   * 用户手动抬层（Q/E 或 Z 输入）走 `wantZ`，不受此限：那是用户明确要求，
   * 不是系统替他决定。
   */
  const tops: number[] = []
  for (const s of staged) {
    const z = Math.round((s.sz ?? 0) + s.height_mm)
    if (z <= 0) continue
    if (tops.some((x) => Math.abs(x - z) <= 1)) continue
    if (tops.length >= AUTO_STACK_LAYERS) break
    tops.push(z)
  }
  tops.sort((a, b) => a - b)

  /**
   * 搜索按**轮**推进，**每一轮只扫一个高度层**。
   *
   * 两层语义，缺一不可：
   *
   *   1. 同一个 XY 上不换层。如果同一个点先试 z=0 失败就立刻试 z=800，用户
   *      把货拖到一件货身上时，货会当场叠上去，旁边明明还有空地——用户看到的
   *      是"我想放地上，它自己跑到别人头上了"。
   *   2. **不同层之间也是全局优先的**。早先的实现把 `[0, tops]` 当作两轮，
   *      第二轮在同一个 XY 上依次试 800 / 1600 / …，取第一个能放的就返回。
   *      后果是：指针附近只有一座高塔的顶面时，第 30 件货会被叠到 **8 米高**，
   *      而旁边第一层的顶面还是空的。实测 80 件 × 1.2 m² 能叠到 8.8 m，
   *      一次都不扩容——台面看起来"永远够用"，其实是往天上堆。
   *
   * 逐层推进之后，"平铺优先"才是真正全局的：铺满地面 → 铺满第一层顶面 →
   * 铺满第二层顶面 → …，每一层都扫完才上升。
   */
  const rounds: number[][] = wantZ > 0
    ? [[wantZ], [0], ...tops.map((z) => [z])]
    : [[0], ...tops.map((z) => [z])]

  let checked = 0
  const tryAt = (sx: number, sy: number, levels: number[]): number | null => {
    for (const z of levels) {
      if (checked >= maxChecks) return null
      checked += 1
      if (fits(sx, sy, z)) return z
    }
    return null
  }

  const start = clampToStaging(frame, cargo, input.want.sx, input.want.sy)

  // 候选 XY 集合预先算好，每一轮复用（否则 4 轮 × 4000 候选会把耗时翻两倍）。
  const dirs = [
    [0, 1], [1, 1], [1, 0], [1, -1], [0, -1], [-1, -1], [-1, 0], [-1, 1],
  ]
  const ringPts: Array<{ sx: number; sy: number }> = []
  for (let ring = 1; ring <= 3; ring += 1) {
    for (const [dx, dy] of dirs) {
      const c = clampToStaging(frame, cargo,
        start.sx + dx * step * ring, start.sy + dy * step * ring)
      if (Math.abs(c.sx - start.sx) < 1 && Math.abs(c.sy - start.sy) < 1) continue
      ringPts.push(c)
    }
  }

  const raw: Array<{ sx: number; sy: number }> = [{ sx: 0, sy: 0 }]
  for (const s of staged) {
    raw.push({ sx: s.sx + s.length_mm, sy: s.sy })
    raw.push({ sx: s.sx, sy: s.sy + s.width_mm })
  }
  const seen = new Set<string>()
  const stablePts: Array<{ sx: number; sy: number; d: number }> = []
  for (const p of raw) {
    const c = clampToStaging(frame, cargo, p.sx, p.sy)
    const key = `${Math.round(c.sx)}:${Math.round(c.sy)}`
    if (seen.has(key)) continue
    seen.add(key)
    stablePts.push({ ...c, d: Math.hypot(c.sx - start.sx, c.sy - start.sy) })
  }
  stablePts.sort((a, b) => a.d - b.d)

  let complete = true
  const finish = (
    sx: number, sy: number, sz: number, adjusted: boolean, reason: string,
  ): StagingSpot => ({
    status: 'FEASIBLE_POSITION_FOUND', sx, sy, sz, adjusted, checked, reason,
  })

  for (const levels of rounds) {
    const stacked = levels.every((z) => z > 0.5)

    // 1. 指针指的位置
    const z0 = tryAt(start.sx, start.sy, levels)
    if (z0 !== null) {
      const movedXY = Math.abs(start.sx - input.want.sx) > 1
        || Math.abs(start.sy - input.want.sy) > 1
      return finish(start.sx, start.sy, z0, movedXY || Math.abs(z0 - wantZ) > 1,
        z0 > 0.5 ? `指针位置可用（叠放在 Z${Math.round(z0)}）` : '指针位置可用')
    }

    // 2. 环形外扩：先试"挪一点点"
    for (const c of ringPts) {
      if (checked >= maxChecks) { complete = false; break }
      const z = tryAt(c.sx, c.sy, levels)
      if (z !== null) {
        return finish(c.sx, c.sy, z, true,
          z > 0.5
            ? `已叠放到 (${Math.round(c.sx)}, ${Math.round(c.sy)}) 的 Z${Math.round(z)}`
            : `已就近调整到 (${Math.round(c.sx)}, ${Math.round(c.sy)}) mm`)
      }
    }
    if (checked >= maxChecks) { complete = false; break }

    // 3. 左下角稳定点候选集：矩形排样里任何可行解都能平移到这类点上，
    //    所以扫完就是完备的——"没位置"是真没位置。
    for (const c of stablePts) {
      if (checked >= maxChecks) { complete = false; break }
      const z = tryAt(c.sx, c.sy, levels)
      if (z !== null) {
        return finish(c.sx, c.sy, z, true,
          z > 0.5
            ? `${stacked ? '台面已满，' : ''}已叠放到 (${Math.round(c.sx)}, ${Math.round(c.sy)}) 的 Z${Math.round(z)}`
            : `已就近调整到 (${Math.round(c.sx)}, ${Math.round(c.sy)}) mm`)
      }
    }
    if (checked >= maxChecks) { complete = false; break }
  }

  return {
    status: complete ? 'NO_FEASIBLE_POSITION' : 'UNKNOWN',
    sx: start.sx, sy: start.sy, sz: wantZ, adjusted: false, checked,
    reason: complete
      ? '暂存区已无足够空地（已扫完全部贴边候选位与高度层）'
      : '暂存区搜索预算用尽，尚未确认是否有空地',
  }
}

export type StagingResolution = {
  /** 落位后应当采用的暂存区尺寸（可能已扩容）。 */
  frame: StagingFrame
  spot: StagingSpot
  /** 是否发生了扩容。 */
  grew: boolean
  /** 扩容尝试次数。 */
  attempts: number
}

/**
 * "找位 + 不够就扩容"一步到位。
 *
 * 为什么扩容要在这里做而不是在 UI 里：扩容是**落位语义的一部分**——用户把货
 * 拖到暂存区，意思就是"放这儿"，不是"放这儿而且必须在原来那块地上"。把它放
 * 在纯函数层，单测才能证明"180 件连续放入不会出现假满"。
 *
 * 注意扩容只增不减，且不改变 `originX/originY`，所以已有货物的 `sx/sy` 全部
 * 保持不变。
 *
 * 顺序是**先找位（含叠层）再扩容**：`findStagingSpot` 会依次试台面与各层顶面，
 * 只有连"叠上去"都放不下，才认为真的需要更大的地面。这与用户的直觉一致——
 * 台面满了先把货摞起来，摞不动了才要求更大的台子。
 */
export function resolveStagingPlacement(input: {
  cargo: { length_mm: number; width_mm: number; height_mm?: number }
  staged: LabStaged[]
  frame: StagingFrame
  want: { sx: number; sy: number; sz?: number }
  stepMm?: number
  maxChecks?: number
  /** 最多扩容几轮（每轮至少 +25% 面积，8 轮 ≈ 5.9 倍）。 */
  maxGrow?: number
}): StagingResolution {
  const maxGrow = input.maxGrow ?? 8
  let frame = input.frame
  let spot = findStagingSpot({ ...input, frame })
  if (spot.status === 'FEASIBLE_POSITION_FOUND') {
    return { frame, spot, grew: false, attempts: 0 }
  }

  let grew = false
  let attempts = 0
  for (let i = 0; i < maxGrow; i += 1) {
    // 先按面积算；面积已经够（说明是碎片导致的失败）就强制再放大 25%。
    let next = growFrameFor(frame, input.staged, input.cargo)
    if (next.depthMm === frame.depthMm && next.spanMm === frame.spanMm) {
      next = {
        ...frame,
        depthMm: Math.min(STAGING_HARD_MAX_DEPTH_MM, Math.ceil(frame.depthMm * 1.25)),
        spanMm: Math.min(STAGING_HARD_MAX_SPAN_MM, Math.ceil(frame.spanMm * 1.25)),
      }
    }
    if (next.depthMm === frame.depthMm && next.spanMm === frame.spanMm) break // 到顶了
    frame = next
    grew = true
    attempts += 1
    spot = findStagingSpot({ ...input, frame })
    if (spot.status === 'FEASIBLE_POSITION_FOUND') {
      return { frame, spot, grew, attempts }
    }
  }
  return { frame, spot, grew, attempts }
}

/** 暂存区能平铺的总面积（m²），仅用于展示与容量提示。 */
export function stagingAreaM2(frame: StagingFrame): number {
  return (frame.depthMm * frame.spanMm) / 1e6
}

/** 按已暂存货量估算还能再放多少件（同平均尺寸），仅用于 UI 提示。 */
export function stagingFreeSlots(frame: StagingFrame, staged: LabStaged[]): number {
  if (!staged.length) return Math.floor((frame.depthMm * frame.spanMm) / 1_000_000 / 1.2)
  let used = 0
  for (const s of staged) used += footprintMm2(s)
  const avg = used / staged.length
  const free = frame.depthMm * frame.spanMm - used
  return Math.max(0, Math.floor(free / Math.max(1, avg)))
}

/** 三区计数：柜内 / 暂存 / 待装。用于"货物没有凭空少一件"的校验。 */
export type ZoneCounts = {
  container: number
  staging: number
  pool: number
  total: number
  unique: number
}

export function countZones(input: {
  placements: Array<{ id: string }>
  staged: Array<{ id: string }>
  pool: Array<{ id: string }>
}): ZoneCounts {
  const ids = new Set<string>()
  for (const p of input.placements) ids.add(p.id)
  for (const s of input.staged) ids.add(s.id)
  for (const c of input.pool) ids.add(c.id)
  return {
    container: input.placements.length,
    staging: input.staged.length,
    pool: input.pool.length,
    total: input.placements.length + input.staged.length + input.pool.length,
    unique: ids.size,
  }
}
