/**
 * V5.6.2 · 人工自由摆放（柜外暂存 → 柜内 → 柜内连续三维操纵）纯函数层
 *
 * 边界（不得越过）：
 *   - 本模块**只**回答"人工编辑态下目标位姿是否越界 / 与其他货物重叠"与
 *     "显式重力落位会把 Z 降到哪里"；它不修改 `poseCheck.checkPose`、
 *     不修改后端权威 Validator、不伪造支撑或顶载证据。
 *   - `checkPose` 的 `ok` 同时包含支撑约束，人工摆放必须允许悬停，
 *     因此这里复用它的 bounds/overlaps/supportRatio/unsupported 结论，
 *     但把"几何合法"（不越界不重叠）与"物理支撑"明确拆开返回；
 *     界面与探针必须如实显示 `unsupported=true`，绝不把悬停说成已落定。
 *   - 移动路径不做中间货物拦截（与障碍物自由重定位统一）；
 *     最终目标位置仍做完整的几何合法性验证，非法目标一律回滚。
 */

import { checkPose, HEIGHT_EPS } from '../poseCheck.ts'
import { simulateFall, type LabBox, type LabInterior } from './labMath.ts'
import type { LabPlacement } from './labSession.ts'

export type GravityState = 'MANUAL_FREE' | 'GRAVITY_SETTLED'

export type ManualVerdict = {
  /** 几何合法：不越界、不重叠；不要求支撑。 */
  ok: boolean
  outOfBounds: Array<'x' | 'y' | 'z'>
  overlaps: string[]
  /** 真实支撑比例（0..1），z≈0 记 1；悬停为 0，绝不伪造。 */
  supportRatio: number
  /** z>0 且底下完全没有支撑。 */
  unsupported: boolean
  /** 支撑结论文案（与几何结论分开）。 */
  supportNote: string
  message: string
}

/** 只夹紧三轴到柜内边界：绝不把 Z 归零、绝不吸附地坪。 */
export function clampManualPose(
  box: Pick<LabBox, 'x' | 'y' | 'z' | 'length_mm' | 'width_mm' | 'height_mm'>,
  interior: LabInterior,
): { x: number; y: number; z: number } {
  const maxX = Math.max(0, interior.length_mm - box.length_mm)
  const maxY = Math.max(0, interior.width_mm - box.width_mm)
  const maxZ = Math.max(0, interior.height_mm - box.height_mm)
  return {
    x: Math.min(Math.max(0, box.x), maxX),
    y: Math.min(Math.max(0, box.y), maxY),
    z: Math.min(Math.max(0, box.z), maxZ),
  }
}

/** 人工编辑态最终目标验证：几何完整校验 + 如实的物理支撑读数。 */
export function manualGeometricVerdict(
  self: LabBox,
  others: readonly LabBox[],
  interior: LabInterior,
): ManualVerdict {
  const v = checkPose(
    { cargo_id: self.id, x: self.x, y: self.y, z: self.z,
      length_mm: self.length_mm, width_mm: self.width_mm, height_mm: self.height_mm },
    others.map((o) => ({
      cargo_id: o.id, x: o.x, y: o.y, z: o.z,
      length_mm: o.length_mm, width_mm: o.width_mm, height_mm: o.height_mm,
    })),
    interior,
  )
  const ok = v.outOfBounds.length === 0 && v.overlaps.length === 0
  const parts: string[] = []
  if (v.outOfBounds.length) parts.push(`超出柜内${v.outOfBounds.map((a) => a.toUpperCase()).join('/')}方向`)
  if (v.overlaps.length) parts.push(`与 ${v.overlaps.join('、')} 占用同一空间`)
  const supportNote = self.z <= HEIGHT_EPS
    ? '柜底支撑 100%'
    : v.unsupported
      ? '底面悬空（人工摆放保留；未执行重力落位，不作为最终落定证据）'
      : `底面支撑 ${(v.supportRatio * 100).toFixed(0)}%（人工摆放未自动沉降）`
  return {
    ok,
    outOfBounds: v.outOfBounds,
    overlaps: v.overlaps,
    supportRatio: v.supportRatio,
    unsupported: v.unsupported,
    supportNote,
    message: parts.join('；'),
  }
}

/**
 * 显式「重力落位」：按现有物理规则模拟下降与支撑。
 * 返回最终 Z 与支撑对象 id；不改变 X/Y、不改变尺寸与质量。
 */
export function gravitySettlePose(
  self: LabBox,
  others: readonly LabBox[],
  stepMs = 8,
): { x: number; y: number; z: number; byId: string | null; moved: boolean; steps: number } {
  const fall = simulateFall(self, [...others], { stepMs })
  return {
    x: self.x,
    y: self.y,
    z: fall.z,
    byId: fall.byId,
    moved: Math.abs(fall.z - self.z) > HEIGHT_EPS,
    steps: fall.steps,
  }
}

/**
 * P3.1 · 人工自由摆放「释放判定」：把路径与最终位置彻底解耦。
 *
 * 拖动过程中不做任何中间货物拦截（预览允许穿过既存货物占据的空间）；
 * 松开鼠标这一刻只检查**最终位姿**：
 *   - 与其他货物重叠 → 拒绝（OVERLAP），调用方回滚到抓取前位置；
 *   - 超出柜内 X/Y/Z 边界 → 拒绝（OUT_OF_BOUNDS）；
 *   - 其余（含悬停未支撑）→ 接受，交给调用方进入正式提交流程。
 * 本函数不改 Validator / plan_authority，也不伪造支撑；`verdict.supportNote`
 * 仍如实标注悬停未落定。
 */
export type FreeReleaseCode = 'OK' | 'OVERLAP' | 'OUT_OF_BOUNDS' | 'OVERLAP_OUT_OF_BOUNDS'

export type FreeReleaseDecision = {
  accepted: boolean
  code: FreeReleaseCode
  overlapIds: string[]
  outOfBounds: Array<'x' | 'y' | 'z'>
  verdict: ManualVerdict
  /** 面向用户的中文原因（仅拒绝时非空）。 */
  message: string
}

export function manualReleaseDecision(
  self: LabBox,
  others: readonly LabBox[],
  interior: LabInterior,
): FreeReleaseDecision {
  const verdict = manualGeometricVerdict(self, others, interior)
  const overlap = verdict.overlaps.length > 0
  const out = verdict.outOfBounds.length > 0
  const code: FreeReleaseCode = overlap && out
    ? 'OVERLAP_OUT_OF_BOUNDS'
    : overlap
      ? 'OVERLAP'
      : out
        ? 'OUT_OF_BOUNDS'
        : 'OK'
  const parts: string[] = []
  if (overlap) parts.push(`与其他货物重叠：${verdict.overlaps.join('、')}`)
  if (out) parts.push(`超出柜内 ${verdict.outOfBounds.map((axis) => axis.toUpperCase()).join('/')} 边界`)
  return {
    accepted: verdict.ok,
    code,
    overlapIds: verdict.overlaps.slice(),
    outOfBounds: verdict.outOfBounds.slice(),
    verdict,
    message: parts.join('；'),
  }
}

/** 生成人工摆放的 landing 记录：如实标注悬停，绝不写成"已落定并接触"。 */
export function manualLanding(verdict: ManualVerdict) {
  return {
    contactIds: verdict.overlaps.slice(),
    onFloor: false,
    supportRatio: verdict.supportRatio,
    status: (verdict.ok
      ? verdict.unsupported ? 'NO_SUPPORT' : 'CANDIDATE'
      : 'GEOMETRY_INVALID') as 'CANDIDATE' | 'NO_SUPPORT' | 'GEOMETRY_INVALID',
    note: verdict.ok
      ? `人工摆放：${verdict.supportNote}`
      : `人工摆放几何不成立：${verdict.message}`,
  }
}

/** 把重力落位后的真实接触写进 landing，供物理读数展示。 */
export function settledLanding(box: LabPlacement, supportRatio: number, byId: string | null) {
  const onFloor = box.z <= HEIGHT_EPS
  return {
    contactIds: byId ? [byId] : [],
    onFloor,
    supportRatio: onFloor ? 1 : supportRatio,
    status: (onFloor || supportRatio > 0 ? 'CANDIDATE' : 'NO_SUPPORT') as
      'CANDIDATE' | 'NO_SUPPORT' | 'GEOMETRY_INVALID',
    note: onFloor
      ? '显式重力落位：落在柜底（支撑 100%）'
      : `显式重力落位：由 ${byId ?? '下方货物'} 支撑 ${(supportRatio * 100).toFixed(0)}%`,
  }
}
