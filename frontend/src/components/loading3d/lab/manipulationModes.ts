/**
 * Gate Z2 · 统一智能操控模式与状态（单一权威源）
 *
 * 设计目标（任务书 §4）：让操控模式与操作状态只有一个事实源，避免 UI、
 * SceneEngine、Smart Lift、Lab Session 各自维护互相矛盾的状态。
 *
 * 本模块只定义**类型与纯逻辑**，不持有可变状态、不依赖 Three.js/React。
 * 真正的可变状态由 PhysicsLabPanel 的 state/ref 持有，但状态取值与迁移规则
 * 一律来自这里。
 */

/** 九种操控模式（任务书 §4.1）。 */
export type ManipulationMode =
  | 'x' | 'y' | 'z' | 'xyz'
  | 'xy' | 'xz' | 'yz'
  | 'screen'
  | 'numeric'
  | 'smart'

export const ALL_MODES: readonly ManipulationMode[] = [
  'x', 'y', 'z', 'xyz', 'xy', 'xz', 'yz', 'screen', 'numeric', 'smart',
] as const

/**
 * P3.1 产品收敛（用户指令：只保留屏幕调整，其余调整方式收敛）：
 * Gizmo 调整只保留「屏幕」一种模式——随视角在面向相机的屏幕平面内拖动 XYZ。
 * 其余单轴 / 平面 / 三轴分柄模式（x/y/z/xyz/xy/xz/yz）与 numeric/smart 仅保留
 * 类型与数学定义以兼容历史数据与纯函数测试，界面不再暴露入口，也不再把它们
 * 传给 SceneEngine。
 */
export const SCREEN_MODE = 'screen' as const
export const UI_GIZMO_MODES: readonly ManipulationMode[] = [SCREEN_MODE] as const
export const LEGACY_GIZMO_MODES: readonly ManipulationMode[] = [
  'x', 'y', 'z', 'xyz', 'xy', 'xz', 'yz',
] as const

/** 把任意历史/外部传入的调整模式收敛为界面唯一允许的 screen（null 保持关闭）。 */
export function normalizeGizmoMode(mode: ManipulationMode | null | undefined): 'screen' | null {
  if (!mode) return null
  if (mode === 'numeric' || mode === 'smart') return null
  return SCREEN_MODE
}

/** 操控生命周期状态（任务书 §4.2，13 态）。 */
export type ManipulationState =
  | 'IDLE' | 'SELECTED' | 'MANIPULATION_READY' | 'DRAGGING' | 'PREVIEWING'
  | 'BLOCKED' | 'PATH_FOUND' | 'NO_PATH' | 'BUDGET_EXHAUSTED'
  | 'CONFIRMING' | 'COMMITTED' | 'CANCELLED' | 'ERROR'

/** 模式锁定的业务轴：单轴只动一个，平面动两个，smart/screen/numeric 由路径/射线决定全部。 */
export function lockedAxes(mode: ManipulationMode): Array<'x' | 'y' | 'z'> {
  switch (mode) {
    case 'x': return ['x']
    case 'y': return ['y']
    case 'z': return ['z']
    case 'xy': return ['x', 'y']
    case 'xz': return ['x', 'z']
    case 'yz': return ['y', 'z']
    default: return ['x', 'y', 'z'] // screen / numeric / smart
  }
}

export type PlaneKind = 'xy' | 'xz' | 'yz'

export function isPlane(mode: ManipulationMode): mode is PlaneKind {
  return mode === 'xy' || mode === 'xz' || mode === 'yz'
}

/** 平面的两个业务轴（锁定第三轴）。 */
export function planeAxes(plane: PlaneKind): ['x' | 'y' | 'z', 'x' | 'y' | 'z'] {
  switch (plane) {
    case 'xy': return ['x', 'y']
    case 'xz': return ['x', 'z']
    case 'yz': return ['y', 'z']
  }
}

/** 平面锁定（不变）的轴。 */
export function planeLockAxis(plane: PlaneKind): 'x' | 'y' | 'z' {
  switch (plane) {
    case 'xy': return 'z'
    case 'xz': return 'y'
    case 'yz': return 'x'
  }
}

/**
 * 合法状态迁移表。任一模式共享同一套生命周期；路径规划结果三态只能通过
 * smart 模式的 PREVIEWING 进入。返回 false 表示非法迁移（调用方应报错而非静默）。
 */
const TRANSITIONS: Record<ManipulationState, readonly ManipulationState[]> = {
  IDLE: ['SELECTED'],
  SELECTED: ['IDLE', 'MANIPULATION_READY'],
  MANIPULATION_READY: ['SELECTED', 'DRAGGING', 'PREVIEWING', 'CANCELLED'],
  DRAGGING: ['PREVIEWING', 'COMMITTED', 'CANCELLED', 'BLOCKED', 'ERROR'],
  PREVIEWING: ['PATH_FOUND', 'NO_PATH', 'BUDGET_EXHAUSTED', 'CONFIRMING',
    'COMMITTED', 'CANCELLED', 'BLOCKED', 'ERROR'],
  BLOCKED: ['PREVIEWING', 'DRAGGING', 'CANCELLED'],
  PATH_FOUND: ['CONFIRMING', 'PREVIEWING', 'CANCELLED'],
  NO_PATH: ['PREVIEWING', 'CANCELLED'],
  BUDGET_EXHAUSTED: ['PREVIEWING', 'CANCELLED'],
  CONFIRMING: ['COMMITTED', 'CANCELLED', 'PREVIEWING', 'ERROR'],
  COMMITTED: ['SELECTED', 'IDLE'],
  CANCELLED: ['SELECTED', 'IDLE'],
  ERROR: ['SELECTED', 'IDLE'],
}

export function canTransition(from: ManipulationState, to: ManipulationState): boolean {
  return TRANSITIONS[from].includes(to)
}
