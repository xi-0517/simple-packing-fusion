/**
 * Gate Z7 · 轴向投影质量与「固定标尺」拖动数学（纯函数，不依赖 Three.js / DOM / React）。
 *
 * 为什么需要这一层
 * ----------------
 * 现有 `SceneEngine.axisDragDelta` 用的是「把轴上 1000mm 投影到屏幕、量出像素数」
 * 的经典做法（TransformControls 的 probe 思路）。它本身是对的，但有两个真实缺陷，
 * 都在 Gate Z7 实测中复现过：
 *
 *   1. **质量没有分级**：只要 1000mm 投影 ≥0.5px 就允许拖。实测 top 视角下
 *      1000mm 只占 20.9px（48 mm/px），早已无法做毫米级控制，代码却认为"能用"。
 *   2. **标尺每帧重算**：投影长度随货物高度变化（实测 iso 下同一点从 52.7px
 *      涨到 64.5px，+22%；靠边的点可达 +50%）。若每帧都用"当前位姿"重算长度，
 *      就会形成「位置→增益→位置」的反馈回路，缩放、抖动、方向感漂移都从这里来。
 *
 * 本模块只回答两件事，且答案与任何具体入口无关：
 *   · 这个轴向投影**够不够用**（classifyAxisProjection）；
 *   · 在**拖动开始时固定**的标尺下，这段屏幕位移等于多少毫米
 *     （axisDeltaMm）。
 *
 * 它不判合法性、不改坐标：产物仍必须交给
 * `moveWithConstraints`（逐轴 Swept）+ `checkPose` 裁决。
 */

/** 投影探针长度（mm）：与既有实现保持一致，改它等于改手感。 */
export const AXIS_PROBE_MM = 1000

export type ProjectionGrade = 'GOOD' | 'COARSE' | 'DEGENERATE'

export type AxisProjection = {
  /** 轴向正方向的单位屏幕方向（CSS 像素，y 向下为正）。 */
  ux: number
  uy: number
  /** 探针长度在屏幕上占的像素数（= 灵敏度分母）。 */
  pxPerProbe: number
  /** 屏幕上 1 像素对应多少毫米（= 灵敏度）。 */
  mmPerPx: number
  grade: ProjectionGrade
  /** 一句话结论，可直接进状态栏。 */
  reason: string
}

/**
 * 分级阈值 —— **由实测标定，不是拍脑袋**（数据见 evidence/gate_z7/02 号）。
 *
 * 实测（20GP，真实箱单 V37-D1 1200×1000×900，固定相机距离）：
 *   back  9.0 mm/px · left 9.7 · right 13.9 · front 14.6 · iso 18.3
 *   top  48.0 mm/px（且投影方向斜 45°，见 02 号问题 V5）
 *   柜中心正下方看（真退化）：1000mm 投影 = 0 px
 *
 * 取 25 mm/px 作为 GOOD 上限的理由是**业务精度**而不是观感：产品要求毫米级微调，
 * 常用步长 5/10mm。若 1px 就跳 25mm，指针抖动 2px（人手常态）已是 50mm，
 * 微调在这条通道上不可能完成。五常用视角全部 ≤25，top 判为 COARSE。
 */
export const Z_GOOD_MM_PER_PX = 25

/**
 * 200 mm/px（即 1000mm 不足 5px）判为 DEGENERATE：此时拖 5px 就是 1 米，
 * 任何"拖动"都只是在掷骰子。到这个程度必须拒绝开始，而不是给一个能算但没意义的数字。
 */
export const Z_DEGENERATE_MM_PER_PX = 200

/** 硬退化：探针在屏幕上不到半像素（沿用既有阈值，不放松）。 */
export const Z_HARD_DEGENERATE_PX = 0.5

/**
 * 由「探针像素长度」与「屏幕方向」构造轴向投影描述并分级。
 *
 * 任何非有限输入、零向量、负长度一律判 DEGENERATE：宁可不给拖动，
 * 也不产生 NaN / Infinity（任务书 §7.4）。
 */
export function classifyAxisProjection(
  dirX: number,
  dirY: number,
  pxPerProbe: number,
): AxisProjection {
  const bad: AxisProjection = {
    ux: 0, uy: 0, pxPerProbe: 0, mmPerPx: Infinity,
    grade: 'DEGENERATE', reason: '投影不可用（轴向正对镜头或数据无效）',
  }
  if (![dirX, dirY, pxPerProbe].every((v) => Number.isFinite(v))) return bad
  if (pxPerProbe < Z_HARD_DEGENERATE_PX) return bad
  const len = Math.hypot(dirX, dirY)
  if (!Number.isFinite(len) || len < 1e-9) return bad

  const mmPerPx = AXIS_PROBE_MM / pxPerProbe
  if (!Number.isFinite(mmPerPx)) return bad
  const ux = dirX / len
  const uy = dirY / len

  if (mmPerPx > Z_DEGENERATE_MM_PER_PX) {
    return {
      ux, uy, pxPerProbe, mmPerPx, grade: 'DEGENERATE',
      reason: `每像素 ${Math.round(mmPerPx)} mm，拖动无法控制，请用高度面板`,
    }
  }
  if (mmPerPx > Z_GOOD_MM_PER_PX) {
    return {
      ux, uy, pxPerProbe, mmPerPx, grade: 'COARSE',
      reason: `当前视角较粗（每像素 ${Math.round(mmPerPx)} mm），可拖动，毫米级微调请用高度面板`,
    }
  }
  return {
    ux, uy, pxPerProbe, mmPerPx, grade: 'GOOD',
    reason: `每像素 ${Math.round(mmPerPx * 10) / 10} mm`,
  }
}

/**
 * 固定标尺下的轴向位移（mm）。
 *
 * `from` 必须是**按下时的指针**，`to` 是当前指针——因此得到的是相对按下点的
 * **累计**位移，而不是帧间增量：
 *   · 与指针事件被拆成几步无关（实测缺陷 V1：12 步只剩最后一步的位移）；
 *   · 不累积误差（每次都从同一个起点算）；
 *   · 拖动期间标尺不变，所以不会出现"越拖越灵/越拖越钝"的反馈回路。
 *
 * 标尺（ux/uy/mmPerPx）必须在拖动开始时快照，全程复用——中途重算等于换算法，
 * 任务书 §6.2 明令禁止。
 *
 * 返回 null 表示投影不可用或输入无效：调用方必须保留上一帧，不得提交。
 */
export function axisDeltaMm(
  spec: Pick<AxisProjection, 'ux' | 'uy' | 'mmPerPx' | 'grade'>,
  from: { clientX: number; clientY: number },
  to: { clientX: number; clientY: number },
): number | null {
  if (!spec || spec.grade === 'DEGENERATE') return null
  const vals = [spec.ux, spec.uy, spec.mmPerPx,
    from?.clientX, from?.clientY, to?.clientX, to?.clientY]
  if (!vals.every((v) => typeof v === 'number' && Number.isFinite(v))) return null
  const dx = to.clientX - from.clientX
  const dy = to.clientY - from.clientY
  // 沿屏幕单位方向投影：只有沿轴的那一段位移计入，垂直分量不产生毫米。
  const along = dx * spec.ux + dy * spec.uy
  const mm = along * spec.mmPerPx
  if (!Number.isFinite(mm)) return null
  return mm
}

/**
 * 屏幕方向与「用户直觉方向」的一致性（0–1）。
 *
 * 用途：top 视角下 Z 轴投影方向实测是 (-0.236, -0.972) 或 (0.236, 0.972)
 * ——斜了约 14°，靠边时更斜。用户按"往上拖"的直觉操作会得到带 X/Y 分量的
 * 位移感受。这个指标只用于**提示文案**，不参与计算：
 * 计算必须忠实于真实投影，不能为了让文案好看而伪造方向。
 */
export function intuitiveAlignment(uy: number): number {
  if (!Number.isFinite(uy)) return 0
  return Math.max(0, Math.min(1, Math.abs(uy)))
}
