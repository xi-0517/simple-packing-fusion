/**
 * Motion Design System (P3-V) — single source for durations, easings, state
 * transitions, interaction feedback and runtime probes.
 *
 * Rules
 * -----
 * 1. Animations are render-layer only: they never mutate canonical cargo
 *    coordinates, plan state or SceneEngine ownership.  A tween animates a
 *    visual value (mesh transform, CSS opacity) while the truth stays in the
 *    server-confirmed state.
 * 2. `prefers-reduced-motion: reduce` (system) and the in-app preference
 *    collapse every duration to 0 and skip rAF loops.
 * 3. The runtime probe (`window.__spfMotion`) records engine init/dispose
 *    counts, tween counts, interaction counts and FPS samples so browser tests
 *    can assert "no SceneEngine rebuild / no coordinate drift during motion".
 */

export type MotionFeedbackState =
  | 'idle' | 'hover' | 'selected' | 'dragging' | 'rotating' | 'gravity'
  | 'loading' | 'solving' | 'validating' | 'success' | 'error'

export interface MotionFeedbackSpec {
  /** Duration in ms for this state's micro-interaction. */
  duration: number
  /** CSS easing token name (see MOTION_EASING). */
  easing: string
  /** CSS class applied to DOM affordances for this state. */
  cssClass: string
  /** Human description shown in docs / tooltips. */
  description: string
}

export const MOTION_DURATION = {
  instant: 0,
  fast: 120,
  normal: 200,
  slow: 320,
  deliberate: 480,
  solve: 640,
} as const

export const MOTION_EASING = {
  standard: 'cubic-bezier(0.2, 0, 0, 1)',
  decelerate: 'cubic-bezier(0, 0, 0.2, 1)',
  accelerate: 'cubic-bezier(0.4, 0, 1, 1)',
  emphasized: 'cubic-bezier(0.2, 0, 0, 1.15)',
  linear: 'linear',
} as const

export type MotionEasingName = keyof typeof MOTION_EASING

/**
 * Feedback table: every interactive / system state maps to one duration,
 * one easing token and one CSS class.  Components must consume this table
 * instead of inventing ad-hoc timings.
 */
export const FEEDBACK_TABLE: Record<MotionFeedbackState, MotionFeedbackSpec> = {
  idle: {
    duration: MOTION_DURATION.normal, easing: 'standard',
    cssClass: 'motion-idle', description: '静止态：无持续动画，仅保留静态高亮',
  },
  hover: {
    duration: MOTION_DURATION.fast, easing: 'standard',
    cssClass: 'motion-hover', description: '悬停：高亮描边与轻微抬升（渲染层缩放）',
  },
  selected: {
    duration: MOTION_DURATION.normal, easing: 'emphasized',
    cssClass: 'motion-selected', description: '选中：描边脉冲与聚焦环一次强调',
  },
  dragging: {
    duration: MOTION_DURATION.fast, easing: 'decelerate',
    cssClass: 'motion-dragging', description: '拖拽：跟随指针的平面位移，无累加误差',
  },
  rotating: {
    duration: MOTION_DURATION.slow, easing: 'emphasized',
    cssClass: 'motion-rotating', description: '旋转/移动：整体插值到新姿态，成员相对位置不变',
  },
  gravity: {
    duration: MOTION_DURATION.deliberate, easing: 'decelerate',
    cssClass: 'motion-gravity', description: '重力落位：自上方短距离下落到权威 z 值',
  },
  loading: {
    duration: MOTION_DURATION.slow, easing: 'standard',
    cssClass: 'motion-loading', description: '场景加载：骨架屏渐显与进度条脉冲',
  },
  solving: {
    duration: MOTION_DURATION.solve, easing: 'linear',
    cssClass: 'motion-solving', description: '求解/提交中：状态指示器循环脉冲',
  },
  validating: {
    duration: MOTION_DURATION.normal, easing: 'standard',
    cssClass: 'motion-validating', description: '校验/预览：扫描条与待确认标记',
  },
  success: {
    duration: MOTION_DURATION.slow, easing: 'decelerate',
    cssClass: 'motion-success', description: '完成/通过：一次绿色确认脉冲',
  },
  error: {
    duration: MOTION_DURATION.fast, easing: 'accelerate',
    cssClass: 'motion-error', description: '异常/拒绝：短促横向抖动 + 红色提示',
  },
}

export interface MotionTransitionSpec {
  from: MotionFeedbackState
  to: MotionFeedbackState
  duration: number
  easing: MotionEasingName
  feedback: string
}

/** Documented state transition matrix consumed by UI state machines and tests. */
export const STATE_TRANSITIONS: MotionTransitionSpec[] = [
  { from: 'idle', to: 'hover', duration: MOTION_DURATION.fast, easing: 'standard', feedback: '高亮描边渐显 + 抬升' },
  { from: 'hover', to: 'selected', duration: MOTION_DURATION.normal, easing: 'emphasized', feedback: '聚焦环强调 + 信息卡展开' },
  { from: 'selected', to: 'dragging', duration: MOTION_DURATION.fast, easing: 'decelerate', feedback: '脱离支撑抬升到拖拽平面，阴影跟随' },
  { from: 'dragging', to: 'selected', duration: MOTION_DURATION.normal, easing: 'standard', feedback: '回落归位，读数收起' },
  { from: 'selected', to: 'rotating', duration: MOTION_DURATION.slow, easing: 'emphasized', feedback: '整体/单件姿态插值旋转' },
  { from: 'rotating', to: 'selected', duration: MOTION_DURATION.normal, easing: 'standard', feedback: '新姿态稳定提示' },
  { from: 'dragging', to: 'gravity', duration: MOTION_DURATION.deliberate, easing: 'decelerate', feedback: '松手自由下落到权威坐标' },
  { from: 'gravity', to: 'selected', duration: MOTION_DURATION.normal, easing: 'standard', feedback: '落位确认闪烁' },
  { from: 'idle', to: 'loading', duration: MOTION_DURATION.slow, easing: 'standard', feedback: '场景骨架渐显' },
  { from: 'loading', to: 'idle', duration: MOTION_DURATION.fast, easing: 'standard', feedback: '场景淡入完成' },
  { from: 'idle', to: 'solving', duration: MOTION_DURATION.solve, easing: 'linear', feedback: '求解/提交进度脉冲' },
  { from: 'solving', to: 'validating', duration: MOTION_DURATION.normal, easing: 'standard', feedback: '进入服务端校验' },
  { from: 'validating', to: 'success', duration: MOTION_DURATION.slow, easing: 'decelerate', feedback: '确认通过一次脉冲' },
  { from: 'validating', to: 'error', duration: MOTION_DURATION.fast, easing: 'accelerate', feedback: '拒绝抖动 + 错误说明' },
  { from: 'solving', to: 'error', duration: MOTION_DURATION.fast, easing: 'accelerate', feedback: '异常提示' },
  { from: 'error', to: 'idle', duration: MOTION_DURATION.fast, easing: 'standard', feedback: '错误淡出' },
  { from: 'success', to: 'idle', duration: MOTION_DURATION.normal, easing: 'standard', feedback: '完成态淡出' },
]

export function feedbackFor(state: MotionFeedbackState): MotionFeedbackSpec {
  return FEEDBACK_TABLE[state] ?? FEEDBACK_TABLE.idle
}

// ---------------------------------------------------------------------------
// easing math (unit-testable outside the DOM)
// ---------------------------------------------------------------------------

function cubicBezier(p1x: number, p1y: number, p2x: number, p2y: number, t: number): number {
  const x = Math.min(1, Math.max(0, t))
  // Solve x(u) = t with Newton iterations, then return y(u).
  let u = x
  for (let i = 0; i < 6; i += 1) {
    const ux = 3 * (1 - u) * (1 - u) * u * p1x + 3 * (1 - u) * u * u * p2x + u * u * u
    const dx = 3 * (1 - u) * (1 - u) * p1x + 6 * (1 - u) * u * (p2x - p1x) + 3 * u * u * (1 - p2x)
    if (Math.abs(ux - x) < 1e-5) break
    if (Math.abs(dx) < 1e-6) break
    u -= (ux - x) / dx
    u = Math.min(1, Math.max(0, u))
  }
  return 3 * (1 - u) * (1 - u) * u * p1y + 3 * (1 - u) * u * u * p2y + u * u * u
}

const EASING_CURVES: Record<MotionEasingName, [number, number, number, number]> = {
  standard: [0.2, 0, 0, 1],
  decelerate: [0, 0, 0.2, 1],
  accelerate: [0.4, 0, 1, 1],
  emphasized: [0.2, 0, 0, 1.15],
  linear: [0, 0, 1, 1],
}

export function easingProgress(name: string, t: number): number {
  const clamped = Math.min(1, Math.max(0, t))
  if (name === 'linear') return clamped
  const curve = EASING_CURVES[name as MotionEasingName] || EASING_CURVES.standard
  return cubicBezier(curve[0], curve[1], curve[2], curve[3], clamped)
}

export function lerp(from: number, to: number, t: number): number {
  return from + (to - from) * t
}

// ---------------------------------------------------------------------------
// reduced-motion environment
// ---------------------------------------------------------------------------

const REDUCED_QUERY = '(prefers-reduced-motion: reduce)'

export function systemPrefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  try {
    return window.matchMedia(REDUCED_QUERY).matches
  } catch {
    return false
  }
}

export function appPrefersReducedMotion(): boolean {
  if (typeof document === 'undefined') return false
  return document.documentElement.getAttribute('data-v3-reduce-motion') === '1'
}

/** True when either the OS preference or the in-app switch asks for less motion. */
export function reducedMotionActive(): boolean {
  return systemPrefersReducedMotion() || appPrefersReducedMotion()
}

export function effectiveDuration(ms: number, reduced?: boolean): number {
  const isReduced = reduced === undefined ? reducedMotionActive() : reduced
  if (isReduced) return 0
  return Math.max(0, Number(ms) || 0)
}

export function motionCssVars(reduced?: boolean): Record<string, string> {
  const isReduced = reduced === undefined ? reducedMotionActive() : reduced
  const factor = isReduced ? 0 : 1
  const vars: Record<string, string> = {}
  for (const [key, value] of Object.entries(MOTION_DURATION)) {
    vars[`--motion-duration-${key}`] = `${Math.round(value * factor)}ms`
  }
  for (const [key, value] of Object.entries(MOTION_EASING)) {
    vars[`--motion-ease-${key}`] = value
  }
  vars['--motion-stagger'] = isReduced ? '0ms' : '24ms'
  vars['--motion-lift-scale'] = isReduced ? '1' : '1.04'
  return vars
}

let envInstalled = false

/** Sync CSS variables + data attributes with the OS media query; returns cleanup. */
export function installMotionEnvironment(): () => void {
  if (typeof window === 'undefined' || typeof document === 'undefined') return () => undefined
  const root = document.documentElement
  let media: MediaQueryList | null = null
  const sync = () => {
    const system = systemPrefersReducedMotion()
    root.setAttribute('data-v3-system-reduce-motion', system ? '1' : '0')
    const reduced = system || appPrefersReducedMotion()
    for (const [key, value] of Object.entries(motionCssVars(reduced))) {
      root.style.setProperty(key, value)
    }
  }
  try {
    media = window.matchMedia(REDUCED_QUERY)
    if (typeof media.addEventListener === 'function') media.addEventListener('change', sync)
    else if (typeof (media as unknown as { addListener?: (cb: () => void) => void }).addListener === 'function') {
      ;(media as unknown as { addListener: (cb: () => void) => void }).addListener(sync)
    }
  } catch {
    media = null
  }
  const onPrefs = () => sync()
  root.addEventListener('v3:prefschange', onPrefs)
  sync()
  const win = window as unknown as { __spfMotion?: MotionProbe }
  win.__spfMotion = motionProbe
  envInstalled = true
  return () => {
    root.removeEventListener('v3:prefschange', onPrefs)
    if (media) {
      if (typeof media.removeEventListener === 'function') media.removeEventListener('change', sync)
      else if (typeof (media as unknown as { removeListener?: (cb: () => void) => void }).removeListener === 'function') {
        ;(media as unknown as { removeListener: (cb: () => void) => void }).removeListener(sync)
      }
    }
    envInstalled = false
  }
}

export function motionEnvironmentInstalled(): boolean {
  return envInstalled
}

// ---------------------------------------------------------------------------
// tween utility (render-layer only)
// ---------------------------------------------------------------------------

export interface TweenHandle {
  cancel: () => void
  finish: () => void
  active: () => boolean
}

export interface TweenOptions {
  kind: string
  from: number[]
  to: number[]
  duration: number
  easing?: string
  onUpdate: (values: number[], progress: number) => void
  onComplete?: () => void
}

export function createTween(options: TweenOptions): TweenHandle {
  const { kind, from, to, onUpdate, onComplete } = options
  const easing = options.easing || 'standard'
  const reduced = reducedMotionActive()
  const duration = effectiveDuration(options.duration, reduced)
  let done = false
  let rafId = 0
  let timerId: ReturnType<typeof setTimeout> | null = null

  if (duration <= 0 || typeof requestAnimationFrame !== 'function') {
    onUpdate(to.slice(), 1)
    if (onComplete) onComplete()
    return { cancel: () => undefined, finish: () => undefined, active: () => false }
  }

  const start = (typeof performance !== 'undefined' ? performance.now() : Date.now())
  motionProbe.tweenStarted(kind)

  const finish = () => {
    if (done) return
    done = true
    if (rafId) cancelAnimationFrame(rafId)
    if (timerId) clearTimeout(timerId)
    motionProbe.tweenEnded(kind)
  }
  const step = (now: number) => {
    if (done) return
    const elapsed = now - start
    const raw = Math.min(1, Math.max(0, elapsed / duration))
    const eased = easingProgress(easing, raw)
    const values = from.map((f, idx) => lerp(f, to[idx] ?? f, eased))
    onUpdate(values, raw)
    if (raw >= 1) {
      finish()
      if (onComplete) onComplete()
      return
    }
    rafId = requestAnimationFrame(step)
  }
  rafId = requestAnimationFrame(step)
  // Safety net for throttled/background tabs where rAF may stall: complete by timer.
  timerId = setTimeout(() => {
    if (done) return
    onUpdate(to.slice(), 1)
    finish()
    if (onComplete) onComplete()
  }, duration + 120)

  return {
    cancel: () => {
      if (done) return
      done = true
      if (rafId) cancelAnimationFrame(rafId)
      if (timerId) clearTimeout(timerId)
      motionProbe.tweenEnded(kind)
    },
    finish: () => {
      if (done) return
      onUpdate(to.slice(), 1)
      finish()
      if (onComplete) onComplete()
    },
    active: () => !done,
  }
}

// ---------------------------------------------------------------------------
// runtime probe
// ---------------------------------------------------------------------------

export interface FpsSample {
  fps: number
  frames: number
  durationMs: number
  cargoCount: number
  targetFps: number
  meets60fpsTarget: boolean
  reducedMotion: boolean
  device: {
    userAgent: string
    hardwareConcurrency: number | null
    viewport: { width: number; height: number } | null
    devicePixelRatio: number | null
  }
  recordedAt: string
}

export class MotionProbe {
  engineInitCount = 0
  engineDisposeCount = 0
  engineInitsByLabel: Record<string, number> = {}
  engineAlive: Record<string, number> = {}
  rebuildsDuringMotion = 0
  tweenStarts = 0
  tweenCompletions = 0
  activeTweens = 0
  tweensByKind: Record<string, number> = {}
  interactions: Record<string, number> = {}
  feedbackLog: Array<{ state: string; at: number }> = []
  lastFeedback = 'idle'
  canonicalWrites = 0
  stateLossEvents = 0
  fpsSamples: FpsSample[] = []
  lastInteractionAt = 0

  recordEngineInit(label = 'scene'): void {
    if (this.activeTweens > 0) this.rebuildsDuringMotion += 1
    const key = String(label || 'scene')
    this.engineInitCount += 1
    this.engineInitsByLabel[key] = (this.engineInitsByLabel[key] || 0) + 1
    this.engineAlive[key] = (this.engineAlive[key] || 0) + 1
  }

  recordEngineDispose(label = 'scene'): void {
    const key = String(label || 'scene')
    this.engineDisposeCount += 1
    this.engineAlive[key] = Math.max(0, (this.engineAlive[key] || 0) - 1)
  }

  recordInteraction(kind: string): void {
    const key = String(kind || 'unknown')
    this.interactions[key] = (this.interactions[key] || 0) + 1
    this.lastInteractionAt = Date.now()
  }

  recordFeedback(state: MotionFeedbackState | string): void {
    this.lastFeedback = String(state)
    this.feedbackLog.push({ state: String(state), at: Date.now() })
    if (this.feedbackLog.length > 200) this.feedbackLog.splice(0, this.feedbackLog.length - 200)
  }

  tweenStarted(kind: string): void {
    this.tweenStarts += 1
    this.activeTweens += 1
    const key = String(kind || 'tween')
    this.tweensByKind[key] = (this.tweensByKind[key] || 0) + 1
  }

  tweenEnded(_kind: string): void {
    this.activeTweens = Math.max(0, this.activeTweens - 1)
    this.tweenCompletions += 1
  }

  /** Canonical state changes are only allowed on explicit user-confirmed writes. */
  recordCanonicalWrite(_source = 'server'): void {
    this.canonicalWrites += 1
  }

  recordStateLoss(_detail = ''): void {
    this.stateLossEvents += 1
  }

  reset(): void {
    this.engineInitCount = 0
    this.engineDisposeCount = 0
    this.engineInitsByLabel = {}
    this.engineAlive = {}
    this.rebuildsDuringMotion = 0
    this.tweenStarts = 0
    this.tweenCompletions = 0
    this.activeTweens = 0
    this.tweensByKind = {}
    this.interactions = {}
    this.feedbackLog = []
    this.lastFeedback = 'idle'
    this.canonicalWrites = 0
    this.stateLossEvents = 0
    this.fpsSamples = []
  }

  /** Count rAF frames over ``durationMs`` and classify against the 60 FPS target. */
  sampleFps(durationMs = 1200, cargoCount = 0): Promise<FpsSample> {
    return new Promise((resolve) => {
      const device = {
        userAgent: typeof navigator !== 'undefined' ? navigator.userAgent : 'unknown',
        hardwareConcurrency: typeof navigator !== 'undefined' ? (navigator.hardwareConcurrency || null) : null,
        viewport: typeof window !== 'undefined'
          ? { width: window.innerWidth, height: window.innerHeight } : null,
        devicePixelRatio: typeof window !== 'undefined' ? (window.devicePixelRatio || null) : null,
      }
      const finalize = (frames: number, elapsedMs: number) => {
        const seconds = Math.max(elapsedMs, 1) / 1000
        const fps = Math.round((frames / seconds) * 10) / 10
        const sample: FpsSample = {
          fps, frames, durationMs: Math.round(elapsedMs), cargoCount,
          targetFps: 60, meets60fpsTarget: fps >= 58.5,
          reducedMotion: reducedMotionActive(), device,
          recordedAt: new Date().toISOString(),
        }
        this.fpsSamples.push(sample)
        if (this.fpsSamples.length > 20) this.fpsSamples.shift()
        resolve(sample)
      }
      if (typeof requestAnimationFrame !== 'function') {
        finalize(0, durationMs)
        return
      }
      let frames = 0
      const start = performance.now()
      const tick = (now: number) => {
        frames += 1
        const elapsed = now - start
        if (elapsed >= durationMs) {
          finalize(frames, elapsed)
          return
        }
        requestAnimationFrame(tick)
      }
      requestAnimationFrame(tick)
    })
  }

  snapshot(): Record<string, unknown> {
    const reduced = reducedMotionActive()
    return {
      engineInitCount: this.engineInitCount,
      engineDisposeCount: this.engineDisposeCount,
      engineInitsByLabel: { ...this.engineInitsByLabel },
      engineAlive: { ...this.engineAlive },
      rebuildsDuringMotion: this.rebuildsDuringMotion,
      tweenStarts: this.tweenStarts,
      tweenCompletions: this.tweenCompletions,
      activeTweens: this.activeTweens,
      tweensByKind: { ...this.tweensByKind },
      interactions: { ...this.interactions },
      lastFeedback: this.lastFeedback,
      canonicalWrites: this.canonicalWrites,
      stateLossEvents: this.stateLossEvents,
      reducedMotion: reduced,
      systemPrefersReducedMotion: systemPrefersReducedMotion(),
      appReduceMotion: appPrefersReducedMotion(),
      effectiveSelectedDuration: effectiveDuration(FEEDBACK_TABLE.selected.duration, reduced),
      effectiveTweenDuration: effectiveDuration(FEEDBACK_TABLE.rotating.duration, reduced),
      fpsSamples: this.fpsSamples.slice(),
      currentFps: this.fpsSamples.length ? this.fpsSamples[this.fpsSamples.length - 1] : null,
    }
  }
}

export const motionProbe = new MotionProbe()
