/**
 * Three.js scene engine for the 3D loading workbench (P4).
 *
 * Pure TypeScript class, no React. The React wrapper owns lifecycle. The engine
 * renders ONLY the data it is given (placements from the authoritative result);
 * it never computes a loading plan and never writes one back.
 *
 * Camera convention: container x -> world X (head->door), y -> world Y (left
 * wall), z -> world Z (up, but three uses Y up; we map cargo z to world Y).
 * We use a mapping: world_x = cargo_x, world_y = cargo_z, world_z = cargo_y.
 */
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import {
  MM_PER_WORLD_UNIT, businessBounds, declaredSize, nearestNeighbor, relationBetween,
  toCargoPoint, worldBounds, worldCenter, worldSize,
} from './coords'
import { buriedCargoIds, planLabels, type LabelMode } from './cargoLabels'
import { layoutLabels, summarizeLayout, type LabelAnchorInput, type LabelSlot } from './labelLayout'
import {
  screenPlaneDelta as mathScreenPlaneDelta,
  planeDelta as mathPlaneDelta,
  type BusinessDelta,
} from './lab/manipulationMath.ts'
import { planeAxes, type PlaneKind } from './lab/manipulationModes.ts'
import {
  createTween, motionProbe, reducedMotionActive, type TweenHandle,
} from '../../design/motion'

export type Placement3D = {
  cargo_id: string
  cargo_name?: string
  cargo_type_id?: string
  geometry_capability?: string
  x: number; y: number; z: number
  length_mm: number; width_mm: number; height_mm: number
  rotated?: boolean
  tier?: number
  support_below?: string[]
  color_group?: string | null
  validation_status?: string
  exception_codes?: string[]
  // V3.4 P6: per-cargo exception detail (11 fields shown in the workbench).
  exception_container_id?: string | number
  exception_required_value?: string
  exception_actual_value?: string
  exception_deviation_value?: string
  exception_reason?: string
  exception_loading_benefit?: string
  exception_approval_status?: string
}

export type ContainerInterior = {
  code?: string
  length_mm: number
  width_mm: number
  height_mm: number
  door_height_mm?: number
}

/**
 * 柜外操作暂存区的几何（cargo 坐标）。
 *
 * 刻意不叫 ContainerInterior：它不是柜子，不能被 `checkPose`、`occupancy`、
 * 客户规则当成柜内空间使用。这里只用于渲染平台与把指针换算成暂存局部坐标。
 */
export type StagingFrameLike = {
  originX: number
  originY: number
  depthMm: number
  spanMm: number
}

export type HoverInfo = {
  kind: 'cargo' | 'empty' | 'boundary'
  placement?: Placement3D
  point?: { x: number; y: number; z: number }
  boundary?: string
}

/** V3.7 人工装柜：单轴手柄轴向，一律用 cargo 坐标命名（x/y/z）。 */
export type DragAxis = 'x' | 'y' | 'z'
/** 平面拖拽：在哪个平面内自由移动。 */
export type DragPlane = 'xy' | 'xz' | 'yz'

/** 单轴拖动的换算探针长度（mm）：轴上一段多长的线，投影到屏幕上量像素。 */
const AXIS_PROBE_MM = 1000

/** 尚未进入 Plan 的候选箱体（从未装池拖入时跟着鼠标走的那个）。 */export type GhostBox = {
  x: number; y: number; z: number
  length_mm: number; width_mm: number; height_mm: number
}

const CAP_COLOR: Record<string, number> = {
  EXACT: 0x4c8bf5,
  CONSERVATIVE_APPROX: 0xe8912d,
  UNSUPPORTED: 0xb0529b,
}

/**
 * V3.4 P5 — bright industrial-CAD palette.
 * Cargo colours follow cargo type (not capability), so the same type stays
 * visually consistent. Exceptions are overlaid as edge colours only.
 */
export type ContainerBodyMode = 'full' | 'translucent' | 'frame'
const CARGO_TYPE_COLOR: Record<string, number> = {
  box: 0xE3C79A, carton: 0xDCC39A, case: 0xD9BE92,
  drum: 0x9AA6B2, barrel: 0x9AA6B2,
  pallet: 0xB58B5E, crate: 0xB58B5E,
  casting: 0x8C949C, machine: 0x8C949C, equipment: 0x8C949C,
  bar: 0xA9B4BF, steel: 0xA9B4BF, long: 0xA9B4BF,
}
const EXCEPTION_EDGE = 0xE8A100       // authorised business-rule exception (amber)
const SAFETY_EDGE = 0xD93025          // non-relaxable physical violation (red)
const UNKNOWN_EDGE = 0x7A869A         // unknown evidence (grey)
const NORMAL_EDGE = 0x5B6672          // normal cargo outline (subtle)
const SELECTED_COLOR = 0x1677ff

function cargoColor(c: Placement3D): number {
  const t = (c.cargo_type_id || '').toLowerCase()
  for (const [k, v] of Object.entries(CARGO_TYPE_COLOR)) {
    if (t.includes(k)) return v
  }
  if (c.geometry_capability === 'CONSERVATIVE_APPROX') return CARGO_TYPE_COLOR.casting
  if (c.geometry_capability === 'UNSUPPORTED') return UNKNOWN_EDGE
  return CARGO_TYPE_COLOR.case
}

function colorFromGroup(group: string | null | undefined, fallback: number): number {
  if (!group) return fallback
  // stable hash -> pastel hue
  let h = 0
  for (let i = 0; i < group.length; i++) h = (h * 31 + group.charCodeAt(i)) % 360
  return new THREE.Color(`hsl(${h},55%,60%)`).getHex()
}

export class SceneEngine {
  readonly scene = new THREE.Scene()
  readonly camera: THREE.PerspectiveCamera
  readonly renderer: THREE.WebGLRenderer
  readonly controls: OrbitControls
  private cargoGroup = new THREE.Group()
  private wireGroup = new THREE.Group()
  private emptyGroup = new THREE.Group()
  // V3.7 人工装柜：三轴手柄（显示层）与它的拾取代理（不可见、加粗）
  private handles = new THREE.Group()
  private handleAxis = new THREE.Group()
  // Gate Z3-A：实验室统一操纵 Gizmo（平面手柄 + Screen Plane），与 V3.7 三轴手柄分开。
  private manipGizmo = new THREE.Group()
  private manipPick = new THREE.Group()
  private manipMode: 'x' | 'y' | 'z' | 'xyz' | 'xy' | 'xz' | 'yz' | 'screen' | null = null
  private manipBox: Placement3D | null = null
  private manipPlanePoint = new THREE.Vector3()
  private manipForward = new THREE.Vector3(0, 0, -1)
  /** Gate VIS-1.1：最后一次 SCREEN 射线/平面计算的只读诊断快照（不参与判定）。 */
  private lastScreenProbe: {
    planePoint: { x: number; y: number; z: number }
    origin: { x: number; y: number; z: number }
    dirFrom: { x: number; y: number; z: number }
    dirTo: { x: number; y: number; z: number }
    hitFrom: { x: number; y: number; z: number } | null
    hitTo: { x: number; y: number; z: number } | null
    /** 拖动参考平面的法线（世界坐标，= pointerdown 时快照的相机朝向）。 */
    planeNormal: { x: number; y: number; z: number }
    delta: BusinessDelta | null
    projection: 'CAMERA_PLANE_3D' | 'DEGENERATE'
  } | null = null
  // 从未装池拖入时跟随鼠标的候选箱体
  private ghostGroup = new THREE.Group()
  /**
   * 柜外操作暂存区（External Staging Area）—— 显示层。
   *
   * 与 cargoGroup 分开的三个理由：
   *   1. `setPlacements` 会 `clear()` cargoGroup，暂存货不能被顺手清掉；
   *   2. 暂存货不参与柜内碰撞、支撑、标签统计，混在一起会污染这些计算；
   *   3. 射线拾取要能命中暂存货（用户要能再抓回来），但业务判定要能区分——
   *      靠"在哪个 group / 哪个 map 里"区分，而不是靠坐标数值。
   *
   * `stagingGroup` 画平台与边框，`stagedGroup` 放暂存货物 Mesh。
   */
  private stagingGroup = new THREE.Group()
  private stagedGroup = new THREE.Group()
  private stagedMeshById = new Map<string, THREE.Mesh>()
  private stagingFrame: StagingFrameLike | null = null
  /**
   * 已暂存货物的实际占用包围盒（cargo 世界坐标的最大 X / Y）。
   *
   * 只给 `fitWorkspace()` 用。台面尺寸上限已经放到 100 m（等价于无限），
   * 如果取景按台面算，相机要退到几百米外，柜子会被压成一个点。按"实际有货的
   * 范围"取景，台面再大也只框住真正在用的那一块。
   */
  private stagedExtent: { maxX: number; maxY: number } | null = null
  /**
   * 几何一致性调试叠层（§七）。
   *
   * 只在调试开关打开时存在，全部是 Line/Mesh 辅助物，不参与任何业务判定。
   * 放进独立 group 而不是塞进 cargoGroup：`setPlacements` 会 `clear()` 掉
   * cargoGroup，调试叠层不能因为它被顺手清掉，反之也不能被射线拾取到。
   */
  private debugGroup = new THREE.Group()
  /** Stage 2 视觉辅助层：独立非拾取组（标尺/柜体框/选中环/最近边界/支撑面）。 */
  private visualAidGroup = new THREE.Group()
  /**
   * Gate VIS-1.2：SCREEN 拖动专属辅助层 —— 拖动目标虚线框 + 垂直落位引导线
   * + 预计落位框。只做视觉提示，绝不参与拾取/物理/业务判定。
   */
  private screenLandingGroup = new THREE.Group()
  /**
   * Gate AUTO-PLACE-1.1：智能就近推荐层（绿色，与蓝色候选框分开）。
   * 只展示 checkPose 通过的推荐 AABB；不进入 cargoMeshes / occupancy /
   * Raycaster / Validator，也不写业务位姿。
   */
  private recommendedGhostGroup = new THREE.Group()
  /**
   * Gate RC-1 阶段一：只读性能计时。仅在 perfSnapshot 读取，不参与任何判定。
   * setPlacements/rebuildLabels 是拖拽抓取/提交时最可能的整批重建点，
   * 计数与累计耗时可证明长帧来自"整批重建"还是"每帧物理"。
   */
  private perfCounts = {
    setPlacements: 0, setPlacementsMs: 0,
    rebuildLabels: 0, rebuildLabelsMs: 0,
    maxSetPlacementsMs: 0, maxRebuildLabelsMs: 0,
    incremental: 0, fullRebuild: 0,
  }
  /**
   * Gate RC-1：上一次**整批重建**时的视觉签名。只有货物集合、尺寸、颜色、异常码、
   * 显示选项、标签模式与埋压集合全部一致时，才允许走"只更新位姿"的增量路径。
   * 任一视觉相关字段变化都必须回退到整批重建——绝不为了省时而画错。
   */
  private renderedSig = ''
  private renderedOptsSig = ''
  private renderedBuriedSig = ''
  private visualAidMode: 'off' | 'selected' | 'all' = 'selected'
  private visualAidSelection: Placement3D | null = null
  private visualAidState: {
    mode: 'off' | 'selected' | 'all'
    selected_id: string | null
    objects: number
    container_frame: boolean
    rulers: Array<{ axis: 'x' | 'y' | 'z'; mm: number }>
    nearest: { side: string; mm: number } | null
  } = { mode: 'selected', selected_id: null, objects: 0, container_frame: false, rulers: [], nearest: null }
  /** 当前正在调试的货物（拖动时要跟着重建叠层）。 */
  private debugCargoId: string | null = null
  /**
   * 持续货物标签（物理实验室交互增强 · P0）。
   *
   * 独立 group 的四个理由，缺一不可：
   *   1. `setPlacements` 会 `clear()` cargoGroup，标签不能被顺手清掉或误留；
   *   2. 射线拾取只查 cargoGroup，标签天然不抢 Pointer（任务书 §2.4 第 6 条）；
   *   3. 标签不进 any 包围盒，也不参与碰撞——它只是 Sprite，没有数据；
   *   4. 开关/换模式只重建这一组，不碰货物 Mesh。
   */
  private labelGroup = new THREE.Group()
  private labelMode: LabelMode = 'off'
  private labelSelected: string | null = null
  /** 标签精灵：id -> 贴图与屏幕像素高，用于每帧按相机距离换算世界尺寸。 */
  private labelById = new Map<string, {
    sprite: THREE.Sprite
    tex: THREE.CanvasTexture
    aspect: number
    pxHeight: number
  }>()
  /** 上一次重建时的货物清单（改标签模式时只重排文本，不重新解析数据）。 */
  private labelSources: Placement3D[] = []
  /** 因"被直接压住"而不画标签的件数（诊断/验收要能读到这个数）。 */
  private labelSuppressed = 0
  /**
   * 屏幕空间避让状态。
   *
   * 标签尺寸在屏幕上是恒定的，所以"会不会互相压字"完全由二维位置决定。
   * `labelOffsetPx` 存的是**像素**偏移而不是世界偏移：相机推近推远时，像素
   * 偏移要跟着换算成世界位移，否则拉近之后标签会被推得离货物很远。
   */
  private labelHovered: string | null = null
  private labelOffsetPx = new Map<string, { dx: number; dy: number }>()
  private labelOccluded = 0
  private labelLayoutDirty = true
  private labelLayoutAt = 0
  private labelCamKey = ''
  /** 避让统计：anchor 不动 / shifted 挪过 / hidden 放不下。 */
  private labelLayoutStats = { anchor: 0, shifted: 0, hidden: 0, occluded: 0 }
  /** 正在被手抓着的那件：避让时它必须第一个占位。 */
  private labelHeld: string | null = null
  /** P3.1 动效层（仅渲染层）：悬停/选中高亮渐变与离散姿态过渡。不写权威坐标。 */
  private highlightTweens = new Map<string, TweenHandle>()
  private poseTweens = new Map<string, TweenHandle>()
  /**
   * 引导线：标签被挪开之后，靠一条细线连回货物顶面。
   *
   * 没有这条线，用户看到的是"一堆飘在空中的白块"，根本不知道哪张对应哪件货。
   * 只给 `shifted` 的标签画线——没挪过的不需要，画了反而更乱。
   */
  private labelLeaders = new Map<string, THREE.Line>()
  /**
   * V3.7.2 M1：货物正在被拖动。
   *
   * 置位期间 `handlePointerMove` 直接返回，不再做 hover 射线探测 ——
   * 组件侧就不用为每一次鼠标移动跑一次空间查询请求。拖拽本身由组件
   * 直接调 `previewMove`，不依赖这条 hover 通路。
   */
  private dragging = false
  /** 手柄建立时货物中心的世界坐标：拖动时用手柄做「绝对偏移」，不累加。 */
  private handleAnchor = new THREE.Vector3()
  /**
   * 每根箭头在世界里的线段（起点在死区之外，终点到箭头尖）。
   *
   * 按下时要判断"这个像素最该抓哪根轴"：三根粗拾取管在中心附近互相重叠，
   * 按"离相机最近的那次命中"会挑到后面那根，用户按住蓝色 Z 箭头，货却沿
   * 红色 X 平移。改为把每根轴的线段投到屏幕上，取离按下像素垂直距离最小的。
   */
  private axisSpans: Array<{ axis: DragAxis; a: THREE.Vector3; b: THREE.Vector3 }> = []
  // V3.4 P5: real container shell, never derived from / written to the Plan.
  private containerGroup = new THREE.Group()
  private containerSub = {
    floor: new THREE.Group(), walls: new THREE.Group(), roof: new THREE.Group(),
    frame: new THREE.Group(), door: new THREE.Group(), grid: new THREE.Group(),
    dims: new THREE.Group(),
  }
  private raycaster = new THREE.Raycaster()
  private mouse = new THREE.Vector2()
  private meshById = new Map<string, THREE.Mesh>()
  /** Edge outline of each cargo, kept in step with the mesh during a drag. */
  private edgeById = new Map<string, THREE.LineSegments>()
  private interior: ContainerInterior
  private placements: Placement3D[] = []
  private onHover?: (info: HoverInfo | null, clientX: number, clientY: number) => void
  private onSelect?: (info: HoverInfo | null) => void
  /** §3.2：鼠标靠近某根轴时高亮它，并告诉宿主要改光标。 */
  private onHandleHover?: (axis: DragAxis | null) => void
  /** 相机手势（中键旋转 / 右键平移）进行中：此时不探测悬停。 */
  private cameraGesture = false
  /**
   * 在空白处按下的屏幕坐标。松手时用它判断这是"点一下空白处"（应取消选中）
   * 还是"拖了一下空白处"（相机平移/框选，不该动选中）。
   */
  private blankDown: { x: number; y: number } | null = null
  private hoverAt: { x: number; y: number } | null = null
  private hoverAxis: DragAxis | null = null
  private raf = 0
  private resizeObserver?: ResizeObserver
  private disposed = false

  /** 画布外松手/失焦：清掉相机手势标志（dispose 时按同一引用移除）。 */
  private onWindowRelease = () => { this.cameraGesture = false }

  /** 双击货物聚焦：只改相机，不改任何坐标。 */
  private onDoubleClick = (e: MouseEvent) => {
    const rect = this.renderer.domElement.getBoundingClientRect()
    this.mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
    this.mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
    this.raycaster.setFromCamera(this.mouse, this.camera)
    const hits = this.raycaster.intersectObjects(this.cargoGroup.children, false)
    const cargo = hits[0]?.object.userData.cargo as Placement3D | undefined
    if (cargo) this.focusCargo(cargo.cargo_id)
  }

  constructor(private host: HTMLElement, interior: ContainerInterior,
              opts?: { onHover?: SceneEngine['onHover']; onSelect?: SceneEngine['onSelect'];
                       onHandleHover?: SceneEngine['onHandleHover'] }) {
    this.interior = interior
    this.onHover = opts?.onHover
    this.onSelect = opts?.onSelect
    this.onHandleHover = opts?.onHandleHover

    this.scene.background = new THREE.Color(0xEDF1F5)  // bright industrial CAD
    this.camera = new THREE.PerspectiveCamera(45, 1, 1, 200000)
    // `preserveDrawingBuffer` 是截图的前提：WebGL 的绘制缓冲在合成后会被
    // 清空，不带这个开关时 `toDataURL()` 在下一帧拿到的是全透明图 —— PDF
    // 里会出现一整块白，而且不报错。代价是一次额外的缓冲拷贝，对这个场景
    // （千级三角面）可以忽略。
    this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true })
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    host.appendChild(this.renderer.domElement)
    this.renderer.domElement.style.display = 'block'
    this.renderer.domElement.style.width = '100%'
    this.renderer.domElement.style.height = '100%'

    this.controls = new OrbitControls(this.camera, this.renderer.domElement)
    // Blender-style: left button picks (no camera), middle rotates, right pans, wheel zooms.
    // -1 disables the left-button camera action so pointerdown can select cargo.
    this.controls.mouseButtons = {
      LEFT: -1 as THREE.MOUSE,
      MIDDLE: THREE.MOUSE.ROTATE,
      RIGHT: THREE.MOUSE.PAN,
    }
    // V3.4: Shift+middle button pans (user requirement); right button stays as
    // an alternative. OrbitControls sends modifier state via the DOM event.
    this.renderer.domElement.addEventListener('pointerdown', (e) => {
      // 非左键就是相机手势（中键旋转 / 右键平移），期间不探测悬停
      if (e.button !== 0) this.cameraGesture = true
      if (e.button === 1 && e.shiftKey) {
        this.controls.mouseButtons.MIDDLE = THREE.MOUSE.PAN
      }
    }, true)
    this.renderer.domElement.addEventListener('pointerup', () => {
      this.cameraGesture = false
      this.controls.mouseButtons.MIDDLE = THREE.MOUSE.ROTATE
    }, true)
    // 松手/取消可能发生在画布之外：补两个兜底，避免标志位卡在 true。
    // 必须用**具名**函数：匿名箭头没法在 dispose 里 remove，每重建一次引擎
    // 就永久多三个 window 监听（20 次进出实验室 = 60 个）。
    window.addEventListener('pointerup', this.onWindowRelease)
    window.addEventListener('pointercancel', this.onWindowRelease)
    window.addEventListener('blur', this.onWindowRelease)
    this.renderer.domElement.addEventListener('dblclick', this.onDoubleClick)
    this.controls.enableDamping = true
    this.controls.dampingFactor = 0.08

    this.scene.add(this.containerGroup, this.cargoGroup, this.wireGroup, this.emptyGroup)
    // V3.7: handles render above everything; hit-proxies live in their own group
    // so `intersectObjects` never has to filter cargo out.
    this.scene.add(this.handles, this.handleAxis, this.ghostGroup)
    this.scene.add(this.manipGizmo, this.manipPick)
    this.scene.add(this.debugGroup)
    this.scene.add(this.labelGroup)
    this.scene.add(this.visualAidGroup)
    this.scene.add(this.screenLandingGroup)
    this.scene.add(this.recommendedGhostGroup)
    this.scene.add(this.stagingGroup, this.stagedGroup)
    Object.values(this.containerSub).forEach((g) => this.containerGroup.add(g))
    const ambient = new THREE.AmbientLight(0xffffff, 1.15)
    const dir = new THREE.DirectionalLight(0xffffff, 0.9)
    dir.position.set(1, 2, 1)
    const fill = new THREE.DirectionalLight(0xdce6f2, 0.35)
    fill.position.set(-1, 1, -1)
    this.scene.add(ambient, dir, fill)
    this.buildContainerShell()
    this.applyContainerMode('translucent', {})

    this.renderer.domElement.addEventListener('pointermove', this.handlePointerMove)
    this.renderer.domElement.addEventListener('pointerdown', this.handlePointerDown)
    this.renderer.domElement.addEventListener('pointerup', this.handlePointerUp)
    // 松手不一定回到 canvas 上。
    //
    // 拖拽会话开始时会 `setPointerCapture` 到画布容器，之后**所有**指针事件
    // 都改道投递给那个 div，canvas 上的 pointerup 再也收不到。于是「空白处
    // 按下」记下的 blankDown 永远等不到松手：选中清不掉，下一次按下还会被
    // 当成上一轮没结束的点击。
    // window 是捕获改道之后事件仍会经过的最后一站，在这里补一次；
    // handlePointerUp 自己会清空 blankDown，重复调用是安全的。
    window.addEventListener('pointerup', this.handlePointerUp)
    window.addEventListener('pointercancel', this.handlePointerUp)
    this.renderer.domElement.addEventListener('auxclick', (e) => e.preventDefault())
    this.renderer.domElement.addEventListener('contextmenu', (e) => e.preventDefault())

    this.resizeObserver = new ResizeObserver(() => this.resize())
    this.resizeObserver.observe(host)
    this.resize()
    this.fitAll()
    this.loop()
  }

  private worldOf(c: Placement3D) { return worldCenter(c) }
  private sizeOf(c: Placement3D) { return worldSize(c) }

  // -- V3.4 P5 container shell -------------------------------------------
  /** Build a recognisable container: floor, four walls, roof, corner posts,
   *  top/bottom rails, door frame and door aperture. Display-only. */
  private buildContainerShell() {
    const L = this.interior.length_mm, W = this.interior.width_mm
    const H = this.interior.height_mm
    const doorH = Math.min(this.interior.door_height_mm || H, H)
    const t = Math.max(24, Math.min(L, W) * 0.008) // wall thickness for display
    const steel = 0xB8C3CD
    const floorMat = new THREE.MeshStandardMaterial({ color: 0x9AA7B4, roughness: 0.9, metalness: 0.05 })
    const wallMat = new THREE.MeshStandardMaterial({
      color: steel, roughness: 0.65, metalness: 0.25, transparent: true, opacity: 0.2,
      side: THREE.DoubleSide, depthWrite: false,
    })
    const roofMat = wallMat.clone()
    const frameMat = new THREE.MeshStandardMaterial({ color: 0x6E7D8B, roughness: 0.5, metalness: 0.45 })
    const addBox = (group: THREE.Group, w: number, h: number, d: number,
                    x: number, y: number, z: number, mat: THREE.Material) => {
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat)
      mesh.position.set(x, y, z)
      group.add(mesh)
      return mesh
    }
    // floor (world y = cargo z = 0)
    addBox(this.containerSub.floor, L, t, W, L / 2, -t / 2, W / 2, floorMat)
    // left / right side walls (cargo y -> world z); head wall at x=0
    addBox(this.containerSub.walls, L, H, t, L / 2, H / 2, t / 2, wallMat)         // left
    addBox(this.containerSub.walls, L, H, t, L / 2, H / 2, W - t / 2, wallMat)     // right
    addBox(this.containerSub.walls, t, H, W, t / 2, H / 2, W / 2, wallMat)         // head
    // door-end wall with aperture: two side strips + lintel above door height
    const strip = Math.max(80, W * 0.06)
    addBox(this.containerSub.walls, t, H, strip, L - t / 2, H / 2, strip / 2, wallMat)
    addBox(this.containerSub.walls, t, H, strip, L - t / 2, H / 2, W - strip / 2, wallMat)
    addBox(this.containerSub.walls, t, H - doorH, W - 2 * strip,
           L - t / 2, doorH + (H - doorH) / 2, W / 2, wallMat)
    // roof
    addBox(this.containerSub.roof, L, t, W, L / 2, H + t / 2, W / 2, roofMat)
    // corner posts + top/bottom rails
    const post = t * 1.6
    for (const x of [0, L]) for (const z of [0, W]) {
      addBox(this.containerSub.frame, post, H, post, x, H / 2, z, frameMat)
    }
    for (const y of [0, H]) {
      for (const z of [0, W]) addBox(this.containerSub.frame, L, post, post, L / 2, y, z, frameMat)
      for (const x of [0, L]) addBox(this.containerSub.frame, post, post, W, x, y, W / 2, frameMat)
    }
    // door frame (visible aperture) — a distinct outline at x = L
    const doorMat = new THREE.MeshStandardMaterial({ color: 0x4E6E8E, roughness: 0.45, metalness: 0.5 })
    const dpost = Math.max(60, W * 0.045)
    addBox(this.containerSub.door, dpost, doorH, dpost, L, doorH / 2, dpost / 2, doorMat)
    addBox(this.containerSub.door, dpost, doorH, dpost, L, doorH / 2, W - dpost / 2, doorMat)
    addBox(this.containerSub.door, dpost, dpost, W, L, doorH, W / 2, doorMat)
    addBox(this.containerSub.door, dpost, dpost, W, L, 0, W / 2, doorMat)
    // floor grid (X/Y, drawn on world X/Z plane)
    const step = 500
    const pts: number[] = []
    for (let x = 0; x <= L; x += step) pts.push(x, 0.6, 0, x, 0.6, W)
    for (let z = 0; z <= W; z += step) pts.push(0, 0.6, z, L, 0.6, z)
    const gridGeo = new THREE.BufferGeometry()
    gridGeo.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3))
    this.containerSub.grid.add(new THREE.LineSegments(
      gridGeo, new THREE.LineBasicMaterial({ color: 0xC7D0D9, transparent: true, opacity: 0.75 })))
    // dimension guides at floor edges (display only; values from authoritative interior)
    const dimMat = new THREE.LineBasicMaterial({ color: 0x5B7FA6 })
    const dimLine = (a: number[], b: number[]) => {
      const g = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(a[0], a[1], a[2]), new THREE.Vector3(b[0], b[1], b[2])])
      this.containerSub.dims.add(new THREE.Line(g, dimMat))
    }
    dimLine([0, 0, -Math.max(200, W * 0.08)], [L, 0, -Math.max(200, W * 0.08)])
    dimLine([L + Math.max(200, W * 0.08), 0, 0], [L + Math.max(200, W * 0.08), 0, W])
    dimLine([L + Math.max(200, W * 0.08), 0, 0], [L + Math.max(200, W * 0.08), H, 0])
  }

  /** Container body modes: full / translucent (default) / frame only. */
  applyContainerMode(mode: ContainerBodyMode, flags: {
    showRoof?: boolean; showWalls?: boolean; showDoor?: boolean;
    showAxes?: boolean; showGrid?: boolean; showDims?: boolean;
  }) {
    const showWalls = flags.showWalls !== false
    this.containerSub.floor.visible = true
    this.containerSub.frame.visible = true
    this.containerSub.walls.visible = mode === 'full' ? showWalls : mode === 'translucent' ? showWalls : false
    this.containerSub.roof.visible = mode === 'full' ? (flags.showRoof !== false) : false
    this.containerSub.door.visible = mode === 'frame' ? (flags.showDoor !== false) : true
    this.containerSub.grid.visible = flags.showGrid !== false
    this.containerSub.dims.visible = flags.showDims !== false
    // Translucent: keep floor clear and walls see-through.
    this.containerSub.walls.traverse((o) => {
      const m = (o as THREE.Mesh).material as THREE.MeshStandardMaterial | undefined
      if (m && 'opacity' in m) {
        m.opacity = mode === 'full' ? 0.55 : 0.2
        m.depthWrite = mode === 'full'
      }
    })
  }

  /**
   * Gate RC-1：货物"静态视觉身份"签名（不含 x/y/z）。
   * 拖动只改位姿时，这个签名不变 → 可以复用已建好的 Mesh/几何/材质/标签贴图，
   * 只更新 position 与锚点，省掉每次抓取/提交重建 100 个 BoxGeometry+Edges+
   * CanvasTexture 的长帧。任何会影响外观的字段都必须进签名，宁可多重建一次。
   */
  private staticVisualSig(placements: Placement3D[]): string {
    // 按 cargo_id 排序：抓取时会把被抓的货挪到数组末尾，顺序变化不该触发整批重建。
    return placements.map((c) => [
      c.cargo_id, c.cargo_name ?? '', c.cargo_type_id ?? '', c.geometry_capability ?? '',
      c.length_mm, c.width_mm, c.height_mm, c.rotated ? 1 : 0, c.tier ?? '',
      c.color_group ?? '', c.validation_status ?? '', (c.exception_codes ?? []).join('~'),
      c.exception_required_value ?? '', c.exception_actual_value ?? '',
      c.exception_deviation_value ?? '', c.exception_reason ?? '',
      c.exception_loading_benefit ?? '', c.exception_approval_status ?? '',
    ].join('|')).sort().join(';')
  }

  private staticOptsSig(o: {
    showIds?: boolean; hiddenIds?: Set<string>; transparentIds?: Set<string>
    clipAxis?: 'x' | 'y' | 'z' | null; clipValue?: number; onlySelectedChain?: string | null
  }): string {
    return JSON.stringify({
      showIds: !!o.showIds,
      hidden: o.hiddenIds ? [...o.hiddenIds].sort() : [],
      transparent: o.transparentIds ? [...o.transparentIds].sort() : [],
      clipAxis: o.clipAxis ?? null, clipValue: o.clipValue ?? null,
      chain: o.onlySelectedChain ?? null,
      // labelSelected 不进签名：选中变化只影响标签显示，且 setLabelSelected 已
      // 单独处理（selected 模式下重建标签）。把它算进来会让每次抓取都白重建
      // 整批 Mesh —— 正是 RC-1 阶段一要消除的长帧。
      labelMode: this.labelMode,
    })
  }

  setPlacements(placements: Placement3D[], opts?: {
    showIds?: boolean
    hiddenIds?: Set<string>
    transparentIds?: Set<string>
    clipAxis?: 'x' | 'y' | 'z' | null
    clipValue?: number
    onlySelectedChain?: string | null
  }) {
    const _t0 = performance.now()
    const beforePose = new Map<string, { x: number; y: number; z: number; rotated: boolean }>()
    for (const p of this.placements) {
      if (this.meshById.has(p.cargo_id)) {
        beforePose.set(p.cargo_id, { x: p.x, y: p.y, z: p.z, rotated: Boolean(p.rotated) })
      }
    }
    this.placements = placements
    const o = opts || {}
    const sig = this.staticVisualSig(placements)
    const optsSig = this.staticOptsSig(o)
    // 埋压集合也进签名：它决定哪些标签被抑制，位姿变了可能翻埋压关系。
    const buriedSig = [...this.buriedIds(placements)].sort().join(',')
    /**
     * 增量快路径：仅当"同一批货 + 同样的静态外观 + 同样的显示选项 + 同样的埋压关系"
     * 且每个 id 的 Mesh/边线/标签都还在时，才只更新位姿。抓取与提交都走这里，
     * 物理仍由调用方 moveWithConstraints/checkPose 全量裁决，本路径不碰判定。
     */
    if (this.renderedSig === sig && this.renderedOptsSig === optsSig
      && this.renderedBuriedSig === buriedSig
      && placements.length === this.meshById.size
      && placements.every((c) => this.meshById.has(c.cargo_id)
        && this.edgeById.has(c.cargo_id))) {
      for (const c of placements) {
        const mesh = this.meshById.get(c.cargo_id)!
        const edge = this.edgeById.get(c.cargo_id)!
        const pos = this.worldOf(c)
        mesh.position.copy(pos)
        edge.position.copy(pos)
        mesh.userData.cargo = c
        // 抓取/提交时把可能残留的红色预检色恢复为本色（逐帧红预览仍走 previewMove）。
        const mat = mesh.material as THREE.MeshStandardMaterial | undefined
        if (mat?.color) {
          const base = Number(mesh.userData.baseColor ?? mat.color.getHex())
          if (mat.color.getHex() !== base) mat.color.setHex(base)
        }
        // 标签可能因为 labelMode=off/selected 或埋压而没有 sprite；有才更新锚点。
        // 埋压集合进签名，因此"该不该有标签"的变化一定已回退到整批重建。
        const label = this.labelById.get(c.cargo_id)
        if (label) this.placeLabelSprite(label.sprite, c)
      }
      this.labelSources = placements
      this.labelLayoutDirty = true
      // P3.1：离散姿态变化（重力落位、数值提交、撤销/重做、旋转）在渲染层做
      // 自然过渡；拖动中的连续跟随仍走 previewMove 直接定位，不排 tween。
      for (const c of placements) {
        const prev = beforePose.get(c.cargo_id)
        if (!prev) continue
        const moved = Math.hypot(c.x - prev.x, c.y - prev.y, c.z - prev.z)
        const turned = Boolean(c.rotated) !== prev.rotated
        if (moved > 0.5 || turned) this.animatePose(c, prev, 'incremental')
      }
      this.perfCounts.incremental += 1
      return
    }
    this.cancelPoseTweens()
    this.perfCounts.fullRebuild += 1
    /**
     * F1（VIS-1 Stage 2）：重建前逐项释放旧 Mesh 的独占资源。
     * `cargoGroup`/`wireGroup` 里每个 geometry/material 都由本引擎为该批 Mesh
     * 独占创建（见下方 for 循环），不与任何缓存/其它 group 共享；旧实现直接
     * `clear()` 只解除引用而把几何/材质留给 GC，频繁重建持续占用 GPU 资源。
     * 走 `clearGroup` 逐项 dispose；仍通过 `userData.shared` 豁免未来共享资源。
     */
    this.clearGroup(this.cargoGroup)
    this.clearGroup(this.wireGroup)
    this.meshById.clear()
    this.edgeById.clear()
    const chain = o.onlySelectedChain ? this.chainOf(o.onlySelectedChain, placements) : null
    /** 真正进了场景的货物：标签只给它们建，隐藏件不生成标签。 */
    const shown: Placement3D[] = []

    for (const c of placements) {
      if (o.hiddenIds?.has(c.cargo_id)) continue
      if (chain && !chain.has(c.cargo_id)) continue
      shown.push(c)
      const { x, y, z } = this.worldOf(c)
      const { w, h, d } = this.sizeOf(c)
      // V3.4: type-based colour, exceptions shown on the EDGE (not every
      // cargo in red). Color group is still applied with a light tint.
      let color = cargoColor(c)
      if (c.color_group) {
        const tint = colorFromGroup(c.color_group, color)
        color = new THREE.Color(color).lerp(new THREE.Color(tint), 0.25).getHex()
      }
      const codes = (c.exception_codes || []).map((x) => String(x).toUpperCase())
      const hasSafety = codes.some((code) =>
        code.includes('SAFETY') || code.includes('OVERLAP') || code.includes('OVERFLOW') ||
        code.includes('PAYLOAD') || code.includes('TOP_LOAD_EXCEEDED') || code.includes('DOOR_'))
      const hasUnknown = codes.some((code) => code.includes('UNKNOWN') || code.includes('UNVERIFIED'))
      const hasException = (c.validation_status || '').toUpperCase().includes('EXCEPTION') || codes.length > 0
      const isTransparent = o.transparentIds?.has(c.cargo_id) || false
      const mat = new THREE.MeshStandardMaterial({
        color, transparent: isTransparent, opacity: isTransparent ? 0.28 : 0.9,
        roughness: 0.78, metalness: 0.05, side: THREE.DoubleSide,
      })
      const geo = new THREE.BoxGeometry(w, h, d)
      const mesh = new THREE.Mesh(geo, mat)
      mesh.position.set(x, y, z)
      mesh.userData.cargo = c
      // 拖动预检要把箱子染红再染回来，所以本色必须留一份。存在 mesh 上而不是
      // 材质上：材质可能被别的逻辑复用，写到 userData 不污染共享状态。
      mesh.userData.baseColor = color
      this.cargoGroup.add(mesh)
      this.meshById.set(c.cargo_id, mesh)

      const edgeColor = hasSafety ? SAFETY_EDGE : hasUnknown ? UNKNOWN_EDGE
        : hasException ? EXCEPTION_EDGE : NORMAL_EDGE
      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(geo),
        new THREE.LineBasicMaterial({
          color: edgeColor, transparent: edgeColor !== NORMAL_EDGE,
          opacity: edgeColor === NORMAL_EDGE ? 0.55 : 0.95,
        }),
      )
      edges.position.copy(mesh.position)
      this.wireGroup.add(edges)
      this.edgeById.set(c.cargo_id, edges)
    }

    // clipping planes (display-only; never changes data)
    const clipPlanes: THREE.Plane[] = []
    if (o.clipAxis && o.clipValue !== undefined) {
      const v = o.clipValue
      if (o.clipAxis === 'x') clipPlanes.push(new THREE.Plane(new THREE.Vector3(-1, 0, 0), v))
      if (o.clipAxis === 'y') clipPlanes.push(new THREE.Plane(new THREE.Vector3(0, 0, -1), v))  // cargo y -> world z
      if (o.clipAxis === 'z') clipPlanes.push(new THREE.Plane(new THREE.Vector3(0, -1, 0), v))  // cargo z -> world y
    }
    ;[...this.cargoGroup.children, ...this.wireGroup.children].forEach((obj) => {
      const m = (obj as THREE.Mesh).material
      if (m && !Array.isArray(m)) (m as THREE.Material).clippingPlanes = clipPlanes
    })
    this.renderer.localClippingEnabled = clipPlanes.length > 0

    // 标签跟着这一批货物重建：数据源与 Mesh 完全同一份，绝不各算一套尺寸。
    this.rebuildLabels(shown)
    // 记录本次整批重建对应的视觉签名，后续仅位姿变化时走增量路径。
    // shown 才是真正画出来的集合（hidden/chain 被过滤），签名必须基于 shown。
    this.renderedSig = this.staticVisualSig(shown)
    this.renderedOptsSig = optsSig
    this.renderedBuriedSig = buriedSig
    // 整批重建（例如旋转改变了占地尺寸）后，对同一件货物从旧位姿过渡到新位姿，
    // 只在渲染层插值；权威位置仍是调用方传入的 placements。
    for (const c of shown) {
      const prev = beforePose.get(c.cargo_id)
      if (!prev) continue
      const moved = Math.hypot(c.x - prev.x, c.y - prev.y, c.z - prev.z)
      const turned = Boolean(c.rotated) !== prev.rotated
      if (moved > 0.5 || turned) this.animatePose(c, prev, 'rebuild')
    }
    const _dt = performance.now() - _t0
    this.perfCounts.setPlacements += 1
    this.perfCounts.setPlacementsMs += _dt
    if (_dt > this.perfCounts.maxSetPlacementsMs) this.perfCounts.maxSetPlacementsMs = _dt
  }

  /**
   * P3.1 渲染层姿态过渡：把一件货物的 Mesh 从旧位姿插值到权威新位姿。
   * - 重力落位（dz 下降且无水平位移）→ 480ms decelerate，自上方真实下落到 z；
   * - 旋转 90°（rotated 翻转）→ 320ms emphasized，绕竖轴转到新朝向；
   * - 其他平移/抬升 → 240ms standard。
   * 结束后精确落到权威坐标并恢复本色；不写 placements、不触发业务状态。
   * reduced-motion 下 createTween 同步落终值，不启动 rAF。
   */
  private animatePose(
    c: Placement3D,
    prev: { x: number; y: number; z: number; rotated: boolean },
    _origin: 'incremental' | 'rebuild',
  ) {
    const mesh = this.meshById.get(c.cargo_id)
    if (!mesh) return
    const prior = this.poseTweens.get(c.cargo_id)
    if (prior) { prior.cancel(); this.poseTweens.delete(c.cargo_id) }
    // 以权威旧位姿为起点：此时 mesh 可能已经在新位姿（整批重建/增量都已写入），
    // 先把渲染层摆回旧位姿，再逐帧插值到新位姿，避免出现“先跳过去再动”。
    const fromX = prev.x
    const fromY = prev.y
    const fromZ = prev.z
    const turned = Boolean(c.rotated) !== prev.rotated
    const dx = c.x - fromX
    const dy = c.y - fromY
    const dz = c.z - fromZ
    const isGravity = !turned && dz < -1 && Math.abs(dx) <= 0.5 && Math.abs(dy) <= 0.5
    const kind = turned ? 'cargo-rotate' : isGravity ? 'cargo-gravity' : 'cargo-move'
    const duration = turned ? 320 : isGravity ? 480 : 240
    const easing = turned ? 'emphasized' : isGravity ? 'decelerate' : 'standard'
    const rotFrom = turned ? (c.rotated ? Math.PI / 2 : -Math.PI / 2) : 0
    // 旋转从视觉偏置开始：先摆到旧朝向的视觉位置，再插值回 0。
    if (turned) mesh.rotation.y = rotFrom
    else mesh.rotation.y = 0
    // 起点先行落到旧位姿（不染色），避免高亮/手柄停留在终点。
    this.previewMove(c.cargo_id, fromX, fromY, fromZ, null)
    if (!reducedMotionActive()) {
      motionProbe.recordFeedback(turned ? 'rotating' : isGravity ? 'gravity' : 'dragging')
    }
    const handle = createTween({
      kind,
      from: [fromX, fromY, fromZ, rotFrom],
      to: [c.x, c.y, c.z, 0],
      duration,
      easing,
      onUpdate: (v) => {
        const m = this.meshById.get(c.cargo_id)
        if (!m) return
        this.previewMove(c.cargo_id, v[0], v[1], v[2], null)
        if (turned) m.rotation.y = v[3]
      },
      onComplete: () => {
        this.poseTweens.delete(c.cargo_id)
        const m = this.meshById.get(c.cargo_id)
        if (!m) return
        m.rotation.y = 0
        // 最终精确落回权威坐标与本色（true = 保持 baseColor，不染色）。
        this.previewMove(c.cargo_id, c.x, c.y, c.z, true)
        if (!reducedMotionActive()) motionProbe.recordFeedback(c.cargo_id)
      },
    })
    this.poseTweens.set(c.cargo_id, handle)
  }

  private cancelPoseTweens() {
    this.poseTweens.forEach((h) => h.cancel())
    this.poseTweens.clear()
  }

  /** P3.1 只读探针：当前渲染层动效状态（供验收判断过渡是否真实发生）。 */
  motionSnapshot() {
    return {
      activeHighlightTweens: this.highlightTweens.size,
      activePoseTweens: this.poseTweens.size,
      poseTweenIds: [...this.poseTweens.keys()],
      reducedMotion: reducedMotionActive(),
    }
  }

  // =========================================================================
  // 持续货物标签
  // =========================================================================

  /** 切换标签模式（全部货名 / 简洁编号 / 仅选中 / 关闭）。 */
  setLabelMode(mode: LabelMode) {
    if (this.labelMode === mode) return
    this.labelMode = mode
    this.rebuildLabels(this.labelSources)
  }

  /** 告知引擎"当前选中哪一件"：`selected` 模式据此只画一件。 */
  setLabelSelected(cargoId: string | null) {
    if (this.labelSelected === cargoId) return
    this.labelSelected = cargoId
    // 选中改变优先级：避让顺序要跟着变，否则"选中的那张"可能还被人挤着。
    this.labelLayoutDirty = true
    if (this.labelMode === 'selected') this.rebuildLabels(this.labelSources)
  }

  /** 当前标签显示模式（宿主读取用）。 */
  get currentLabelMode(): LabelMode {
    return this.labelMode
  }

  /**
   * 标签可读性诊断：返回这次实际画了什么。
   *
   * 验收必须能读到"标签绑在哪个 CargoPackage 上"，而不是只看截图里像不像。
   */
  labelSnapshot(): {
    mode: LabelMode
    total: number
    drawn: number
    suppressed: number
    occluded: number
    visible: number
    leaders: number
    layout: { anchor: number; shifted: number; hidden: number; occluded: number }
    items: Array<{
      id: string; lines: string[]; dense: boolean
      screen: { x: number; y: number } | null
      anchor: { x: number; y: number } | null
      level: 'anchor' | 'shifted' | 'hidden'
      w: number; h: number
    }>
  } {
    const items = [...this.labelById.entries()].map(([id, entry]) => {
      const s = this.projectWorld(entry.sprite.position)
      const a = entry.sprite.userData.anchor as THREE.Vector3 | undefined
      const anchor = a ? this.projectWorld(a) : null
      const off = this.labelOffsetPx.get(id)
      const level: 'anchor' | 'shifted' | 'hidden' = !entry.sprite.visible
        ? 'hidden'
        : off && (off.dx !== 0 || off.dy !== 0) ? 'shifted' : 'anchor'
      return {
        id,
        lines: (entry.sprite.userData.lines as string[] | undefined) ?? [],
        dense: Boolean(entry.sprite.userData.dense),
        screen: s,
        anchor,
        level,
        // 屏幕像素宽高：验收要按真实矩形判"有没有互相压字"，
        // 只比较中心点会把"压了一半"当成没压。
        w: entry.pxHeight * entry.aspect,
        h: entry.pxHeight,
      }
    })
    return {
      mode: this.labelMode,
      total: this.labelSources.length,
      // drawn 仍是"建出来的标签数"，与 suppressed 相加等于柜内件数；
      // 避让藏起来的那部分单独记 occluded，不混进这两个数里。
      drawn: items.length,
      suppressed: this.labelSuppressed,
      occluded: this.labelOccluded,
      visible: items.length - this.labelOccluded,
      leaders: [...this.labelLeaders.values()].filter((l) => l.visible).length,
      layout: { ...this.labelLayoutStats },
      items,
    }
  }

  private projectWorld(p: THREE.Vector3): { x: number; y: number } | null {
    const rect = this.renderer.domElement.getBoundingClientRect()
    return this.projectToScreen(p, rect)
  }

  /**
   * 重建标签。
   *
   * 只对**看得见**的货画标签：一件货若被另一件直接压在顶面上（投影覆盖 ≥90%、
   * 且顶面与本箱底面齐平），说明它完全埋在下面——这时再画标签，标签必然漂浮在
   * 上面那件货的表面，正是任务书 §2.4 第 9 条禁止的现象。被压住的件不画，
   * 但"选中"模式下始终画：用户点它就是要看得见它。
   *
   * 这是**显示规则**，不改任何数据，也不影响拾取——被压住的货仍然可以点中
   * 露出来的侧面。
   */
  private rebuildLabels(placements: Placement3D[]) {
    const _t0 = performance.now()
    this.labelSources = placements
    // 引导线是 labelGroup 的子对象，`clearGroup` 只 remove 不 dispose；
    // 这里显式释放，避免反复换模式时积累几何体。
    this.labelLeaders.forEach((line) => {
      line.geometry.dispose()
      ;(line.material as THREE.Material).dispose()
    })
    this.labelLeaders.clear()
    this.clearGroup(this.labelGroup)
    this.labelById.clear()
    this.labelOffsetPx.clear()
    this.labelSuppressed = 0
    // 重建等于"标签集合换了"，旧偏移全部作废，下一帧必须重新排。
    this.labelOffsetPx.clear()
    this.labelOccluded = 0
    this.labelLayoutStats = { anchor: 0, shifted: 0, hidden: 0, occluded: 0 }
    this.labelLayoutDirty = true
    this.labelCamKey = ''
    if (this.labelMode === 'off' || !placements.length) {
      const _dt = performance.now() - _t0
      this.perfCounts.rebuildLabels += 1
      this.perfCounts.rebuildLabelsMs += _dt
      if (_dt > this.perfCounts.maxRebuildLabelsMs) this.perfCounts.maxRebuildLabelsMs = _dt
      return
    }

    const planned = planLabels({
      items: placements.map((p) => ({ id: p.cargo_id, name: p.cargo_name })),
      mode: this.labelMode,
      selectedId: this.labelSelected,
      dense: placements.length > 120,
    })
    const byId = new Map(placements.map((p) => [p.cargo_id, p]))
    const buried = this.buriedIds(placements)

    for (const item of planned) {
      const cargo = byId.get(item.id)
      if (!cargo) continue
      if (buried.has(item.id) && item.id !== this.labelSelected) {
        this.labelSuppressed += 1
        continue
      }
      const { sprite, tex, aspect, pxHeight } = this.makeLabelSprite(item.lines, item.dense)
      sprite.userData.lines = item.lines
      sprite.userData.dense = item.dense
      sprite.userData.cargoId = item.id
      this.placeLabelSprite(sprite, cargo)
      this.labelGroup.add(sprite)
      this.labelById.set(item.id, { sprite, tex, aspect, pxHeight })
    }
    // 立刻按当前相机换算一次，避免第一帧出现巨大/极小的标签。
    this.updateLabelScales()
    const _dt = performance.now() - _t0
    this.perfCounts.rebuildLabels += 1
    this.perfCounts.rebuildLabelsMs += _dt
    if (_dt > this.perfCounts.maxRebuildLabelsMs) this.perfCounts.maxRebuildLabelsMs = _dt
  }

  /** 被"直接压住"的货物 id（规则在 cargoLabels.buriedCargoIds，可单测）。 */
  private buriedIds(placements: Placement3D[]): Set<string> {
    return buriedCargoIds(placements.map((p) => ({
      id: p.cargo_id, x: p.x, y: p.y, z: p.z,
      length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
    })))
  }

  /** 标签锚点：箱顶面中心上方 20 mm（不压住箱体本身的抓取区域）。 */
  private placeLabelSprite(sprite: THREE.Sprite, c: Placement3D) {
    // 锚点单独存一份：避让会给 sprite 加屏幕偏移，`position` 已经不等于锚点。
    // 重排时必须以锚点为准重新投影，否则偏移会被反复累加，标签越跑越远。
    const anchor = new THREE.Vector3(
      c.x + c.length_mm / 2,
      c.z + c.height_mm + 20,
      c.y + c.width_mm / 2,
    )
    sprite.userData.anchor = anchor
    sprite.position.copy(anchor)
  }

  /**
   * 画一张标签贴图。
   *
   * 为什么用 canvas 贴图而不是 DOM 覆盖层：DOM 标签每件一个节点，180 件就是
   * 180 个参与布局/重绘的节点，且必须自己做遮挡判断；Sprite 由 GPU 直接画，
   * 相机怎么转都是正对视线（阅读方向天然正确）。
   *
   * 屏幕尺寸恒定怎么做：Sprite 的世界尺寸每帧按"相机到标签的距离"换算
   * （见 `updateLabelScales`），所以拉远拉近都是同一号字，不会缩成一个点。
   */
  private makeLabelSprite(lines: string[], dense: boolean) {
    const dpr = 2
    const mainPx = dense ? 11 : 12
    const subPx = dense ? 9 : 10
    const padX = 6
    const padY = 4
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d')
    const fontMain = `600 ${mainPx * dpr}px ui-sans-serif, system-ui, "Microsoft YaHei", sans-serif`
    const fontSub = `${subPx * dpr}px ui-sans-serif, system-ui, "Microsoft YaHei", sans-serif`
    const lineH = (mainPx + 3) * dpr
    let width = 40 * dpr
    if (ctx) {
      let w = 0
      lines.forEach((line, i) => {
        ctx.font = i === 0 ? fontMain : fontSub
        w = Math.max(w, ctx.measureText(line).width)
      })
      width = Math.ceil(w) + padX * 2 * dpr
    }
    const height = Math.ceil(lines.length * lineH + padY * 2 * dpr)
    canvas.width = Math.max(2, width)
    canvas.height = Math.max(2, height)

    const c2 = canvas.getContext('2d')
    if (c2) {
      const r = 4 * dpr
      const w = canvas.width
      const h = canvas.height
      // 圆角底板 + 细边框：没有底板，深色货物上根本看不清字。
      c2.beginPath()
      c2.moveTo(r, 0)
      c2.lineTo(w - r, 0)
      c2.quadraticCurveTo(w, 0, w, r)
      c2.lineTo(w, h - r)
      c2.quadraticCurveTo(w, h, w - r, h)
      c2.lineTo(r, h)
      c2.quadraticCurveTo(0, h, 0, h - r)
      c2.lineTo(0, r)
      c2.quadraticCurveTo(0, 0, r, 0)
      c2.closePath()
      c2.fillStyle = 'rgba(255,255,255,0.94)'
      c2.fill()
      c2.lineWidth = Math.max(1, dpr * 0.8)
      c2.strokeStyle = 'rgba(71,85,105,0.45)'
      c2.stroke()
      c2.textBaseline = 'middle'
      lines.forEach((line, i) => {
        c2.font = i === 0 ? fontMain : fontSub
        c2.fillStyle = i === 0 ? '#0f172a' : '#475569'
        c2.fillText(line, padX * dpr, padY * dpr + lineH * (i + 0.5))
      })
    }

    const tex = new THREE.CanvasTexture(canvas)
    tex.needsUpdate = true
    // 关掉 mipmap + 用线性过滤：文字贴图缩小时不会被糊成一团灰块。
    tex.generateMipmaps = false
    tex.minFilter = THREE.LinearFilter
    tex.magFilter = THREE.LinearFilter
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
      map: tex, transparent: true,
      // depthTest=false：标签是"读数层"，必须始终读得到；
      // 遮挡交给 `buriedIds` 的业务规则处理，而不是靠深度缓冲碰运气。
      depthTest: false, depthWrite: false,
    }))
    sprite.center.set(0.5, 0)
    sprite.renderOrder = 700
    const aspect = canvas.width / Math.max(1, canvas.height)
    return { sprite, tex, aspect, pxHeight: canvas.height / dpr }
  }

  /** 每帧把标签尺寸换算成"屏幕上恒定高度"，并把像素偏移换算成世界位移。 */
  private updateLabelScales() {
    if (!this.labelById.size) return
    const viewH = this.host.clientHeight || 500
    const vFov = (this.camera.fov * Math.PI) / 180
    const k = (2 * Math.tan(vFov / 2)) / viewH
    // 相机矩阵要先更新：下面按右/上向量分解偏移，拿旧矩阵会让标签差一帧。
    this.camera.updateMatrixWorld()
    const right = new THREE.Vector3()
    const up = new THREE.Vector3()
    for (const [id, entry] of this.labelById) {
      const anchor = entry.sprite.userData.anchor as THREE.Vector3 | undefined
      // 距离按**锚点**算，不按已偏移的 position：否则偏移越大 → 距离越远 →
      // 换算系数越大 → 偏移再变大，形成正反馈，标签会慢慢漂走。
      const base = anchor ?? entry.sprite.position
      const dist = this.camera.position.distanceTo(base)
      const wpp = Math.max(1e-6, dist * k)
      const h = Math.max(1e-4, entry.pxHeight * wpp)
      entry.sprite.scale.set(h * entry.aspect, h, 1)
      if (!anchor) continue
      const off = this.labelOffsetPx.get(id)
      if (!off || (off.dx === 0 && off.dy === 0)) {
        entry.sprite.position.copy(anchor)
        const leader = this.labelLeaders.get(id)
        if (leader) leader.visible = false
        continue
      }
      // 屏幕偏移必须沿相机的右/上向量换算。
      //
      // 直接把 dx 加到世界 X、dy 加到世界 Y，只在"相机正对 Z 轴"时才成立；
      // 斜视角下这两个方向在屏幕上并不正交，标签会朝错误方向跑——现象就是
      // "算法认为已经错开了，画面上仍然压字"。
      right.setFromMatrixColumn(this.camera.matrixWorld, 0)
      up.setFromMatrixColumn(this.camera.matrixWorld, 1)
      entry.sprite.position.copy(anchor)
        .addScaledVector(right, off.dx * wpp)
        .addScaledVector(up, -off.dy * wpp)
      this.syncLeader(id, anchor, entry.sprite.position)
    }
  }

  /**
   * 同步一张标签的引导线。
   *
   * 只在标签被挪开时显示：起点是货物顶面锚点，终点是标签底边中心。
   * 线的材质关掉 depthTest，与标签同层，不会被货物挡住。
   */
  private syncLeader(id: string, anchor: THREE.Vector3, tip: THREE.Vector3) {
    let line = this.labelLeaders.get(id)
    if (!line) {
      const geo = new THREE.BufferGeometry()
      geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(6), 3))
      const mat = new THREE.LineBasicMaterial({
        color: 0x1f2937, transparent: true, opacity: 0.85,
        depthTest: false, depthWrite: false,
      })
      line = new THREE.Line(geo, mat)
      line.renderOrder = 690
      line.frustumCulled = false
      this.labelGroup.add(line)
      this.labelLeaders.set(id, line)
    }
    const attr = line.geometry.getAttribute('position') as THREE.BufferAttribute
    attr.setXYZ(0, anchor.x, anchor.y, anchor.z)
    attr.setXYZ(1, tip.x, tip.y, tip.z)
    attr.needsUpdate = true
    line.visible = true
  }

  // =========================================================================
  // 标签屏幕空间避让
  // =========================================================================

  /** 悬停到某件货：避让时它比普通货物优先，但仍低于"选中"和"抓取中"。 */
  setLabelHovered(cargoId: string | null) {
    if (this.labelHovered === cargoId) return
    this.labelHovered = cargoId
    this.labelLayoutDirty = true
  }

  /** 抓起/放下时告知引擎，让手上那件的标签永远第一个占位。 */
  setLabelHeld(cargoId: string | null) {
    if (this.labelHeld === cargoId) return
    this.labelHeld = cargoId
    this.labelLayoutDirty = true
  }

  /** 相机指纹：位置/朝向/缩放任一变化都算"画面变了"，需要重排。 */
  private cameraKey(): string {
    const p = this.camera.position
    const q = this.camera.quaternion
    return [
      p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1),
      q.x.toFixed(3), q.y.toFixed(3), q.z.toFixed(3), q.w.toFixed(3),
      this.camera.zoom.toFixed(2),
    ].join('|')
  }

  /**
   * 按需重排：相机没动就不重算，动了两帧之间最多算一次。
   *
   * 为什么要节流：180 件标签每次重排要跑 180×9 次矩形相交判断。每帧都做会
   * 把渲染预算吃掉；而相机连续拖动时人眼也分辨不出 8ms 与 120ms 的差别。
   */
  private maybeRelayoutLabels() {
    if (!this.labelById.size) return
    const now = performance.now()
    const key = this.cameraKey()
    if (!this.labelLayoutDirty && key === this.labelCamKey) return
    if (now - this.labelLayoutAt < 120) return
    this.labelCamKey = key
    this.labelLayoutDirty = false
    this.labelLayoutAt = now
    this.relayoutLabels()
  }

  /**
   * 在屏幕二维平面上给每张标签找位置。
   *
   * 优先级：抓取中 > 选中 > 悬停 > 离视野中心近的 > 其余。高优先级先占位，
   * 低优先级依次往上下左右让；让不开就标记 hidden，由 `labelSnapshot` 如实
   * 报出数量——绝不假装"全部避让成功"。
   */
  private relayoutLabels() {
    if (!this.labelById.size) return
    const rect = this.renderer.domElement.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return

    const viewH = this.host.clientHeight || 500
    const vFov = (this.camera.fov * Math.PI) / 180
    const k = (2 * Math.tan(vFov / 2)) / viewH
    const cx = rect.width / 2
    const cy = rect.height / 2
    const diag = Math.max(1, Math.hypot(rect.width, rect.height))

    const items: LabelAnchorInput[] = []
    const meta = new Map<string, {
      entry: { sprite: THREE.Sprite; tex: THREE.CanvasTexture; aspect: number; pxHeight: number }
      anchor: THREE.Vector3
      wpp: number
    }>()

    for (const [id, entry] of this.labelById) {
      const anchor = entry.sprite.userData.anchor as THREE.Vector3 | undefined
      if (!anchor) continue
      const p = this.projectToScreen(anchor, rect)
      const sx = p ? p.x - rect.left : Number.NEGATIVE_INFINITY
      const sy = p ? p.y - rect.top : Number.NEGATIVE_INFINITY
      const dist = this.camera.position.distanceTo(anchor)
      const wpp = Math.max(1e-6, dist * k)
      const priority = id === this.labelHeld ? 1000
        : id === this.labelSelected ? 800
          : id === this.labelHovered ? 600
            : 400 - Math.min(200, (Math.hypot(sx - cx, sy - cy) / diag) * 200)
      items.push({
        id,
        ax: sx,
        ay: sy,
        w: Math.max(8, entry.pxHeight * entry.aspect),
        h: Math.max(8, entry.pxHeight),
        priority,
      })
      meta.set(id, { entry, anchor, wpp })
    }

    const slots: LabelSlot[] = layoutLabels(items, {
      viewport: { w: rect.width, h: rect.height },
      sticky: this.labelOffsetPx,
    })

    this.labelOffsetPx.clear()
    this.labelOccluded = 0
    for (const slot of slots) {
      const m = meta.get(slot.id)
      if (!m) continue
      if (slot.level === 'hidden') {
        this.labelOccluded += 1
        m.entry.sprite.visible = false
        continue
      }
      m.entry.sprite.visible = true
      if (slot.dx !== 0 || slot.dy !== 0) {
        this.labelOffsetPx.set(slot.id, { dx: slot.dx, dy: slot.dy })
      }
    }
    this.labelLayoutStats = summarizeLayout(slots)

    // 立即应用一次：否则重排结果要等到下一帧才反映到 `labelSnapshot` 里，
    // 验收读到的是上一帧的位置。
    this.updateLabelScales()
  }

  private chainOf(rootId: string, placements: Placement3D[]): Set<string> {
    const byId = new Map(placements.map((p) => [p.cargo_id, p]))
    const out = new Set<string>()
    const stack = [rootId]
    while (stack.length) {
      const id = stack.pop()!
      if (out.has(id)) continue
      out.add(id)
      const p = byId.get(id)
      if (p) {
        ;(p.support_below || []).forEach((s) => stack.push(s))
        placements.filter((x) => (x.support_below || []).includes(id))
          .forEach((x) => stack.push(x.cargo_id))
      }
    }
    return out
  }

  setEmptyBoxes(boxes: Array<{ x: number; y: number; z: number;
    length_mm: number; width_mm: number; height_mm: number }>) {
    this.clearGroup(this.emptyGroup)
    for (const b of boxes) {
      const { x, y, z } = { x: b.x + b.length_mm / 2, y: b.z + b.height_mm / 2, z: b.y + b.width_mm / 2 }
      const geo = new THREE.BoxGeometry(b.length_mm, b.height_mm, b.width_mm)
      const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
        color: 0x39d98a, transparent: true, opacity: 0.1, depthWrite: false,
      }))
      mesh.position.set(x, y, z)
      this.emptyGroup.add(mesh)
    }
  }

  private axesHelper?: THREE.AxesHelper

  setLayerVisibility(layers: { cargo?: boolean; ids?: boolean; axes?: boolean; empty?: boolean }) {
    if (layers.cargo !== undefined) {
      this.cargoGroup.visible = layers.cargo
      this.wireGroup.visible = layers.cargo
    }
    if (layers.empty !== undefined) this.emptyGroup.visible = layers.empty
    if (layers.axes !== undefined) {
      if (layers.axes && !this.axesHelper) {
        this.axesHelper = new THREE.AxesHelper(Math.min(this.interior.width_mm, 800))
        this.scene.add(this.axesHelper)
      }
      if (this.axesHelper) this.axesHelper.visible = layers.axes
    }
  }

  /**
   * 按下时判定「抓的是哪根轴」。
   *
   * 不能只用一次射线：用户看到的"哪根轴亮着"是 pointermove 的射线结论，
   * 按下时的射线在同一个像素上有极小概率落到箭头外面（箭头是细长碰撞体，
   * 边缘处对亚像素很敏感）。两者一旦不一致，用户明明点着亮起的 Z 箭头，
   * 程序却当成"在平面里拖"，表现就是"轴拖不动/方向乱"。
   *
   * 这里以**用户看到的**为准：按下点与当前悬停点相差 2px 以内时，直接沿用
   * 悬停结论；超出这个范围说明鼠标已经移开，悬停态过期，才单纯信射线。
   */
  pickHandleAt(e: { clientX: number; clientY: number }): DragAxis | null {
    const byRay = this.pickHandle(e)
    if (byRay) return byRay
    if (!this.hoverAxis || !this.hoverAt) return null
    const dx = e.clientX - this.hoverAt.x
    const dy = e.clientY - this.hoverAt.y
    return Math.hypot(dx, dy) <= 2 ? this.hoverAxis : null
  }

  private handlePointerMove = (e: PointerEvent) => {
    // 相机手势期间不做 hover 探测——但"是否在转相机"必须由**自己的**标志位
    // 回答，不能读 OrbitControls 的私有 `state`。
    //
    // 实测：中键旋转之后 `state` 会停在 ROTATE 不再回到 -1（pointerup 没被它
    // 收到，例如松手时指针已在画布外）。从那以后每一次 pointermove 都在第一
    // 行被 return 掉：悬停高亮冻结在旧轴、`this.mouse` 不再更新，用户按住
    // 明明亮着的箭头，程序却判定"没抓到轴"，拖动再也不起步。
    if (this.disposed || this.cameraGesture) return
    // V3.7.2 M1：拖动货物期间不做 hover 探测。
    //
    // 原来这里每次 pointermove 都算射线命中，组件侧再用 60ms 防抖发一次
    // /space/query-point 并 setState。拖着箱子走的时候，这等于「一边拖一边
    // 打后端 + 重渲染整个工作台」，返回的旧结果还会覆盖当前提示。
    // 用户看到的就是「手停了箱子才落定，接着又抖一下」。
    // 拖动只关心位姿，不需要空间提示。
    if (this.dragging) return
    // §3.2：靠近某根轴就把它点亮。这既是可用性要求，也让「现在抓的是哪根轴」
    // 在页面状态里可观察（宿主据此改光标）。
    if (this.handleAxis.children.length) {
      this.setHandleHover(this.pickHandle(e), e)
    } else if (this.hoverAxis) {
      this.setHandleHover(null)
    }
    const rect = this.renderer.domElement.getBoundingClientRect()
    this.mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
    this.mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
    this.raycaster.setFromCamera(this.mouse, this.camera)
    const hits = this.raycaster.intersectObjects(this.cargoGroup.children, false)
    if (hits.length) {
      const cargo = hits[0].object.userData.cargo as Placement3D
      this.onHover?.({ kind: 'cargo', placement: cargo }, e.clientX, e.clientY)
    } else {
      // ray against container interior floor plane to find a point
      const point = this.rayInteriorPoint()
      this.onHover?.(point ? { kind: 'empty', point } : null, e.clientX, e.clientY)
    }
  }

  private handlePointerDown = (e: PointerEvent) => {
    if (this.disposed || e.button !== 0) return
    // 必须用事件本身重算射线。
    //
    // 原来这里用缓存下来的 `this.mouse`，而它只在 pointermove 里更新。画布
    // 一旦挪了位置或换了尺寸（点「适配整柜」、切页签、窗口变化），缓存的
    // NDC 就指向别的世界点了：射线上什么都没有，于是「点了空白处」，把选中
    // 清空——用户明明点着货物，选中却掉了。`dblclick` 早就是现算的，这里
    // 与它保持一致。
    this.setRayFromEvent(e)
    // V3.7: 手柄是三轴拖拽的起点。按在手柄上不能当作「点了空白处」而清掉选中，
    // 否则刚抓住 X 轴箭头，货物就被取消选中了。
    if (this.handleAxis.children.length) {
      const onHandle = this.raycaster.intersectObjects(this.handleAxis.children, false)
      if (onHandle.length) return
      // 悬停亮着的那根轴就是用户眼里"抓得住"的箭头。细长箭头在边缘处对
      // 亚像素很敏感，射线漏判一两个像素时，用户明明按着亮起的箭头，程序
      // 却当成点了空白处把选中清掉——表现就是"选中突然掉了、拖不动"。
      // 以用户看到的为准：亮着就按抓取处理，不再走清空分支。
      //
      // 但"亮着的轴"是**上一个指针位置**的结论，不能跨位置复用：拖动和相机
      // 手势期间 pointermove 是短路的，悬停会冻结在上一根轴上。若只判
      // `this.hoverAxis` 有没有值，画布上任何一点都会被当成"按在箭头上"
      // 提前返回：点空白取消选中失效、按在货物上选不中、按在空白还会被
      // 组件当成"抓住那根轴"而拖出一个零位移会话。
      // 所以必须校验指针是否真的还在那个悬停点附近（≤2px），不在就把陈旧
      // 的高亮清掉，继续往下走正常的选中判定。
      if (this.pickHandleAt(e)) return
      // 悬停高亮若是**这一刻**的（指针没离过那个像素），就不要清掉。
      //
      // 按下瞬间的射线和悬停时的射线可能差一两个像素，细箭头边缘会出现
      // "悬停亮着、按下却打空"。这时清掉高亮，组件那边读到的 hoverAxis 就是
      // 空的，于是一次轴拖被当成"按在箱子上"，变成整体平移 —— 用户的原话
      // 会是"我明明按的是箭头，箱子整个跑了"。
      const freshHover = this.hoverAt
        && Math.hypot(e.clientX - this.hoverAt.x, e.clientY - this.hoverAt.y) <= 2
      if (this.hoverAxis && !freshHover) this.setHandleHover(null)
    }
    const hits = this.raycaster.intersectObjects(this.cargoGroup.children, false)
    if (hits.length) {
      this.onSelect?.({ kind: 'cargo', placement: hits[0].object.userData.cargo })
      this.blankDown = null
    } else {
      // 空白处按下：**先不动选中**，把"取消选中"推迟到 pointerup 且确认没有
      // 拖动、指针也没移动。理由见 handlePointerUp 的注释。
      this.blankDown = { x: e.clientX, y: e.clientY }
    }
  }

  /**
   * 松手：只有在"空白处按下且几乎没移动"时才取消选中。
   *
   * 原来这一步发生在 pointerdown 里，而引擎的监听器挂在 canvas 上，比 React
   * 根节点的 onPointerDown 更早执行。一次按下就先把选中清成 null，组件侧的
   * 拖拽入口读到的就是"当前没有选中件"，于是既不开轴拖、也不开平面拖——
   * 用户按在货物或箭头上却什么也拖不动。取消选中本来就是"点一下"的语义，
   * 放到松手时判，与拖拽会话彻底解耦。
   */
  private handlePointerUp = (e: PointerEvent) => {
    const at = this.blankDown
    this.blankDown = null
    if (this.disposed || !at || e.button !== 0) return
    if (Math.hypot(e.clientX - at.x, e.clientY - at.y) > 4) return   // 拖过就不是点击
    this.onSelect?.(null)
  }

  /** Intersect ray with the container floor / walls to obtain a world point. */
  private rayInteriorPoint(): { x: number; y: number; z: number } | null {
    const L = this.interior.length_mm, W = this.interior.width_mm, H = this.interior.height_mm
    const floor = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0)
    const p = new THREE.Vector3()
    if (this.raycaster.ray.intersectPlane(floor, p)) {
      const cargo = toCargoPoint({ x: p.x, y: p.y, z: p.z })
      if (cargo.x >= 0 && cargo.x <= L && cargo.y >= 0 && cargo.y <= W && cargo.z >= 0 && cargo.z <= H) {
        return cargo
      }
    }
    return null
  }

  highlight(cargoId: string | null) {
    this.meshById.forEach((mesh, id) => {
      const mat = mesh.material as THREE.MeshStandardMaterial
      const active = id === cargoId
      const target = active ? 0.6 : 0
      const prev = this.highlightTweens.get(id)
      if (prev) { prev.cancel(); this.highlightTweens.delete(id) }
      if (active) mat.emissive.setHex(0x1677ff)
      const fromInt = Number(mat.emissiveIntensity ?? 0)
      if (Math.abs(fromInt - target) < 0.001) {
        mat.emissiveIntensity = target
        if (!active) mat.emissive.setHex(0x000000)
        return
      }
      const handle = createTween({
        kind: active ? 'cargo-hover-in' : 'cargo-hover-out',
        from: [fromInt], to: [target], duration: active ? 140 : 110, easing: 'standard',
        onUpdate: (v) => {
          mat.emissiveIntensity = v[0]
          if (!active && v[0] <= 0.02) mat.emissive.setHex(0x000000)
        },
        onComplete: () => {
          this.highlightTweens.delete(id)
          if (!active) { mat.emissive.setHex(0x000000); mat.emissiveIntensity = 0 }
        },
      })
      this.highlightTweens.set(id, handle)
    })
    if (!reducedMotionActive()) motionProbe.recordFeedback(cargoId ? 'hover' : 'idle')
    // 选中即"我要看这一件"：`selected` 标签模式据此只画它。
    // 悬停另外记一份，只用于避让优先级——鼠标扫过时它的标签不该被别人挤掉。
    this.setLabelHovered(cargoId)
    this.setLabelSelected(cargoId)
  }

  // -- camera presets ------------------------------------------------------
  /**
   * 相机包围半径 · **只按柜体物理边界**。
   *
   * Gate 49.2 曾把暂存区并进来，后果是 20GP 下 `spanX` 从 5850 变成 9767，
   * 相机拉远约 67%，"画布 50% 处 = 柜底某处"这条既有语义被悄悄改掉，直接
   * 造成 4 个回归（v42 C3 / v43 P2 / v45 C2 / v37-hotfix2 H5）。
   *
   * Gate 49.3 恢复成只看柜体：暂存区再大也不会把柜子缩小。要看柜外那一块，
   * 用 `fitWorkspace()`（对应 UI 的「工作区视角」），那是**用户主动切换**的。
   */
  private fitRadius() {
    const L = this.interior.length_mm, W = this.interior.width_mm, H = this.interior.height_mm
    return Math.sqrt(L * L + W * W + H * H) * 0.62
  }

  /** 柜内视角：柜体充满画面。默认视角，也是所有既有落点语义的基准。 */
  fitAll() {
    const L = this.interior.length_mm, W = this.interior.width_mm, H = this.interior.height_mm
    const target = new THREE.Vector3(L / 2, H / 2, W / 2)
    this.controls.target.copy(target)
    const r = this.fitRadius()
    // three-quarter view: see the door (x=L), a side wall and the floor.
    this.camera.position.set(target.x + r * 0.92, target.y + r * 0.72, target.z + r * 1.05)
    this.camera.near = Math.max(1, r / 2000)
    this.camera.far = r * 30
    this.camera.updateProjectionMatrix()
    this.controls.update()
  }

  /**
   * 工作区视角：柜体 + 柜外暂存区一起框进来。
   *
   * 只改相机，**不改任何尺寸、不写任何业务状态**。切回 `fitAll()` 时货物位置
   * 一个数都不会变——这是任务书 §5.4 的硬要求。
   *
   * 用包围球 + 视锥算距离，而不是像 `fitAll()` 那样乘一个经验系数：暂存区
   * 可能是 11 m × 2.35 m 这种极端长宽比，经验系数会把平台裁到画布外（实测
   * 平台右下角被画布下沿切掉，E2E 投影点被迫夹到边缘，落点全错）。
   */
  fitWorkspace() {
    const L = this.interior.length_mm, W = this.interior.width_mm, H = this.interior.height_mm
    const f = this.stagingFrame
    /**
     * 暂存侧的取景范围：**有货就按货，没货才按台面**。
     *
     * 台面上限已经是 100 m（用户要的"无限大"）。若这里仍按 `originX + depthMm`
     * 算，一旦扩容到几十米，相机就得退到几百米外，柜子变成画面里的一个点——
     * 这正是任务书 §5.2 禁止的"暂存区扩大导致集装箱自动缩小"。
     *
     * 按已暂存货的包围盒 + 1.2 m 边距算，台面扩多大都不影响取景；用户看到的
     * 永远是"柜子 + 真正在用的那块台面"。
     */
    const ext = this.stagedExtent
    const stageMaxX = f
      ? (ext ? ext.maxX + 1200 : f.originX + f.depthMm)
      : L
    const stageMaxY = f
      ? (ext ? ext.maxY + 1200 : f.originY + f.spanMm)
      : W
    const spanX = Math.max(L, stageMaxX)
    const spanY = Math.max(W, stageMaxY)
    const target = new THREE.Vector3(spanX / 2, H / 2, spanY / 2)
    this.controls.target.copy(target)

    // 半对角线 = 包围球半径；球在任何视角下都完整可见所需的距离是 r / sin(fov/2)。
    const radius = 0.5 * Math.sqrt(spanX * spanX + spanY * spanY + H * H)
    const fovV = (this.camera.fov * Math.PI) / 180
    const fovH = 2 * Math.atan(Math.tan(fovV / 2) * Math.max(0.2, this.camera.aspect))
    const fitFov = Math.min(fovV, fovH)
    const dist = (radius / Math.max(0.1, Math.sin(fitFov / 2))) * 1.06

    const dir = new THREE.Vector3(0.92, 0.72, 1.05).normalize()
    this.camera.position.copy(target).addScaledVector(dir, dist)
    this.camera.near = Math.max(1, dist / 2000)
    this.camera.far = Math.max(dist * 30, radius * 8)
    this.camera.updateProjectionMatrix()
    this.controls.update()
  }

  setView(view: 'iso' | 'top' | 'front' | 'back' | 'left' | 'right') {
    const L = this.interior.length_mm, W = this.interior.width_mm, H = this.interior.height_mm
    const t = new THREE.Vector3(L / 2, H / 2, W / 2)
    const r = this.fitRadius()
    const pos: Record<string, THREE.Vector3> = {
      iso: new THREE.Vector3(t.x + r, t.y + r * 0.9, t.z + r),
      top: new THREE.Vector3(t.x, t.y + r * 1.6, t.z + 0.001),
      front: new THREE.Vector3(t.x + r * 1.6, t.y, t.z),      // looking along x (door)
      back: new THREE.Vector3(t.x - r * 1.6, t.y, t.z),
      left: new THREE.Vector3(t.x, t.y, t.z - r * 1.6),
      right: new THREE.Vector3(t.x, t.y, t.z + r * 1.6),
    }
    this.controls.target.copy(t)
    this.camera.position.copy(pos[view])
    this.camera.up.set(0, view === 'top' ? 0 : 1, view === 'top' ? -1 : 0)
    this.camera.updateProjectionMatrix()
    this.controls.update()
  }

  focusCargo(cargoId: string) {
    const mesh = this.meshById.get(cargoId)
    if (!mesh) return
    this.controls.target.copy(mesh.position)
    const r = 1200
    this.camera.position.set(mesh.position.x + r, mesh.position.y + r * 0.8, mesh.position.z + r)
    this.controls.update()
  }

  /**
   * 把当前场景按指定视角渲染成 PNG dataURL（PDF 报告用）。
   *
   * 为什么需要它：报告里的四视图是**后端按 placement 重绘的矢量图**，它们
   * 准确，但不是用户在实验室里看到的那一柜。用户要的是"我装出来的样子"
   * 能进报告，所以只能让浏览器把真实 WebGL 画面截下来。
   *
   * 四个不变量（改这里之前先读）：
   *   1. **只动相机**。货物、暂存区、柜体尺寸、业务状态一个数都不改，返回前
   *      把 position / up / aspect / near / far / controls.target 全部还原，
   *      并重渲染一帧，画布不会停在截图视角上。
   *   2. **离屏尺寸只改 drawingBuffer**。`setSize(w, h, false)` 不动画布在
   *      页面里的 CSS 尺寸，所以截图期间布局不会跳动。
   *   3. **保留标签**。用户要的是"看到的那张图"，不是无标注渲染；`labelGroup`
   *      属于 scene，天然会被截进去，只需按新画布比例重算字号。
   *   4. 失败返回 `null`，**不抛**。导出 PDF 是只读动作，截图失败不该让整个
   *      导出流程中断 —— 调用方据此降级为"只有表格、没有实景图"。
   */
  captureView(
    view: 'iso' | 'top' | 'front' | 'side' | 'workspace' = 'iso',
    size: { width: number; height: number } = { width: 1600, height: 1000 },
  ): string | null {
    if (this.disposed) return null
    const cam = this.camera
    const saved = {
      position: cam.position.clone(),
      up: cam.up.clone(),
      aspect: cam.aspect,
      near: cam.near,
      far: cam.far,
      target: this.controls.target.clone(),
    }
    const hostWidth = this.host.clientWidth || 800
    const hostHeight = this.host.clientHeight || 500
    const width = Math.max(320, Math.round(size.width))
    const height = Math.max(240, Math.round(size.height))
    // 暂存台面的可见性由调用方/场景决定；截图只借用一下，用完必须还原，
    // 否则一次导出会把用户关掉的台面重新打开。
    const stagingVisible = this.stagingGroup.visible
    try {
      this.renderer.setSize(width, height, false)
      cam.aspect = width / height
      cam.updateProjectionMatrix()
      if (view === 'workspace') {
        /**
         * 报告主图：暂存区**有货**才框到柜外，没货就只框柜体。
         *
         * `fitWorkspace()` 在没有暂存货时按整个台面取景——那是给交互用的
         * （用户要看见台面在哪、能往哪放）。但报告里台面是空的，按它取景
         * 会把柜子压成画面里的一个小方块，实景图就白拍了。
         */
        if (this.stagedExtent) {
          this.fitWorkspace()
        } else {
          this.fitAll()
          // `fitAll` 的经验系数是按交互视口调的，1.6 宽高比的报告图会顶到
          // 画框边缘（柜体上角被裁）。后退 8% 留出安全边距。
          const away = this.camera.position.clone().sub(this.controls.target)
          this.camera.position.copy(this.controls.target).addScaledVector(away, 1.08)
          this.camera.updateProjectionMatrix()
          // 空台面在图上是一块悬空的灰三角，读起来像渲染错误；既然没货，就
          // 别让它进画面。
          this.stagingGroup.visible = false
        }
      } else {
        // `setView` 只有 left/right，没有 side；侧视即沿 -z 看向柜内。
        this.setView(view === 'side' ? 'left' : view)
      }
      this.updateLabelScales()
      this.renderer.render(this.scene, cam)
      /**
       * 出 JPEG 而不是 PNG：报告是打印件，1600×1000 的 PNG 嵌进 PDF 后会
       * 变成数 MB 的无损位图（实测 4 张 ≈ 14 MB），而同一画面的 JPEG 只要
       * 一两百 KB。3D 实景本身带抗锯齿，JPEG 的振铃在 A3 上不可见。
       */
      return this.renderer.domElement.toDataURL('image/jpeg', 0.92)
    } catch {
      return null
    } finally {
      this.stagingGroup.visible = stagingVisible
      cam.position.copy(saved.position)
      cam.up.copy(saved.up)
      cam.aspect = saved.aspect
      cam.near = saved.near
      cam.far = saved.far
      this.controls.target.copy(saved.target)
      cam.updateProjectionMatrix()
      this.renderer.setSize(hostWidth, hostHeight, false)
      this.controls.update()
      this.renderer.render(this.scene, cam)
    }
  }

  /** Convert a world point to a NDC ray so callers can probe space status. */
  pointFromEvent(e: PointerEvent) {
    const rect = this.renderer.domElement.getBoundingClientRect()
    this.mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
    this.mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
    this.raycaster.setFromCamera(this.mouse, this.camera)
    return this.rayInteriorPoint()
  }

  /** V3.7 P0-drag: move ONE cargo's mesh while the pointer drags it.
   *
   * Deliberately not `setPlacements`: rebuilding every mesh on each pointermove
   * would make a 180-package bin unusable. This only repositions the one mesh
   * (and its outline) and changes no data — ``placements`` still holds the
   * authoritative pose, so a drop that the server rejects leaves nothing behind.
   */
  previewMove(
    cargoId: string, x: number, y: number, z: number,
    legal?: boolean | 'ok' | 'warn' | 'bad' | null,
  ): boolean {
    // 暂存货走同一条预览通路，但它在 stagedMeshById 里、没有 placements 记录。
    // 坐标仍用 cargo 世界坐标（调用方已把暂存局部坐标加上 originX/originY）。
    const mesh = this.meshById.get(cargoId) ?? this.stagedMeshById.get(cargoId)
    const src = this.placements.find((p) => p.cargo_id === cargoId)
      ?? (mesh?.userData.cargo as Placement3D | undefined)
    if (!mesh || !src) return false
    const pos = this.worldOf({ ...src, x, y, z })
    mesh.position.copy(pos)
    const edge = this.edgeById.get(cargoId) ?? (mesh.userData.edge as THREE.Object3D | undefined)
    if (edge) edge.position.copy(pos)
    // 几何预检三态反馈（任务书 §4）：
    //   'bad' / false = 碰撞或越界（红）；'warn' = 支撑不足（黄）；
    //   'ok' = 几何合法（绿）；true / null / undefined = 保持本色（历史调用兼容）。
    // 这只是几何提示，落位成立与否仍以服务端 Validator 为准——尤其绿色不代表
    // 承重/客户 HARD 规则通过，不能拿它当用户可确认的依据。
    const mat = mesh.material as THREE.MeshStandardMaterial | undefined
    if (mat?.color) {
      const base = Number(mesh.userData.baseColor ?? mat.color.getHex())
      const want = legal === 'bad' || legal === false ? 0xEA1B22
        : legal === 'warn' ? 0xF5A623
        : legal === 'ok' ? 0x1E9E5A
        : base
      if (mat.color.getHex() !== want) mat.color.setHex(want)
    }
    // 三轴手柄跟着箱子走，否则拖到一半会看到箭头留在原地，用户以为没生效。
    //
    // 必须按「相对建立手柄时的锚点」做**绝对**偏移：早先写的是每次
    // `handles.position.add(delta)`，增量累加会随每一帧的浮点误差漂移，
    // 而且一旦某帧被跳过，箭头就永久偏了，看起来像拖动时抖。
    this.handles.position.copy(pos).sub(this.handleAnchor)
    this.handleAxis.position.copy(this.handles.position)
    // 标签必须跟着货走：拖动时标签留在原地，用户会以为标错了货。
    //
    // 手里这件若原本被上方货物压住（未生成标签），拖动时补一张：用户既然抓起
    // 它，就必须能看见它叫什么，不能因为"刚才埋在下面"就一直空白。
    let label = this.labelById.get(cargoId)
    if (!label && this.labelMode !== 'off') {
      const plan = planLabels({
        items: [{ id: cargoId, name: src.cargo_name }],
        mode: this.labelMode,
        selectedId: cargoId,
        dense: this.labelSources.length > 120,
      })[0]
      if (plan) {
        const made = this.makeLabelSprite(plan.lines, plan.dense)
        made.sprite.userData.lines = plan.lines
        made.sprite.userData.dense = plan.dense
        made.sprite.userData.cargoId = cargoId
        this.labelGroup.add(made.sprite)
        this.labelById.set(cargoId, made)
        label = made
      }
    }
    if (label) {
      this.placeLabelSprite(label.sprite, { ...src, x, y, z })
      // 锚点变了，避让要重算：否则拖到新位置后标签还按旧锚点排，会跟货物脱节。
      this.labelLayoutDirty = true
    }
    // 手上这件在避让里必须第一个占位：用户正在操作它，标签不能被别人挤掉。
    if (this.labelHeld !== cargoId) {
      this.labelHeld = cargoId
      this.labelLayoutDirty = true
    }
    // Keep the hover payload truthful while the box is under the cursor.
    mesh.userData.cargo = { ...src, x, y, z }
    // 调试叠层跟着走：否则打开调试面板拖一下，线框还停在原位，看起来像
    // "网格没有跟着数据走" —— 那正好是这块要排除的怀疑。
    if (this.debugCargoId === cargoId) this.rebuildDebugOverlay()
    return true
  }

  /**
   * 告知引擎「货物正在被拖动」。
   *
   * 只影响 hover 探测：拖动中不做射线命中，也不触发 onHover 回调，
   * 组件就不会在拖动过程里持续发起后端空间查询。
   */
  setDragging(on: boolean) {
    this.dragging = !!on
    if (on) this.onHover?.(null, 0, 0)
  }

  /** Discard a drag preview: put the mesh back where the data says it is. */
  clearPreviewMove(cargoId: string) {
    const src = this.placements.find((p) => p.cargo_id === cargoId)
    if (!src) return
    this.previewMove(cargoId, src.x, src.y, src.z)
  }

  /** Interior dimensions, for clamping a drag inside the container. */
  get interiorSize() {
    return {
      length_mm: this.interior.length_mm,
      width_mm: this.interior.width_mm,
      height_mm: this.interior.height_mm,
    }
  }

  // =========================================================================
  // V3.7 人工装柜：三轴手柄 / 三平面拖拽 / 拖入 ghost
  // =========================================================================

  /**
   * 三轴手柄。选中货物后画三个箭头：X 红（沿柜长）、Y 绿（沿柜宽）、
   * Z 蓝（沿柜高）。箭头本身就是拾取目标，所以「拖 X 轴」是真的沿一条
   * 世界轴线走，不是把鼠标位移猜成某个方向。
   *
   * 手柄只是显示层：它不写任何数据，也不进 Plan。
   */
  setHandles(cargo: Placement3D | null, opts?: { sizeMm?: number }) {
    this.clearGroup(this.handles)
    this.clearGroup(this.handleAxis)
    this.handles.visible = !!cargo
    // 手柄组只做整体平移（拖拽时跟随），重建时把偏移清掉。
    this.handles.position.set(0, 0, 0)
    this.handleAxis.position.set(0, 0, 0)
    // 材质随重建一起换新，旧的悬停态必须清掉，否则会指向已 dispose 的材质。
    this.hoverAxis = null
    this.axisSpans = []
    if (!cargo) return
    const c = this.worldOf(cargo)
    this.handleAnchor.copy(c)
    const span = Math.max(cargo.length_mm, cargo.width_mm, cargo.height_mm)

    // 手柄必须按**屏幕像素**定尺寸，不能只按货物尺寸。
    // 一只 1200mm 的箱子放在 12 米的柜子里，按毫米算出来的手柄在屏幕上只有
    // 2 个像素粗，用户根本抓不住；反过来把货放大到全屏时手柄又会太粗。
    const dist = this.camera.position.distanceTo(new THREE.Vector3(c.x, c.y, c.z))
    const viewH = this.host.clientHeight || 500
    const vFov = (this.camera.fov * Math.PI) / 180
    const worldPerPixel = Math.max(1e-6, (2 * dist * Math.tan(vFov / 2)) / viewH)

    const minLen = 72 * worldPerPixel          // 至少 72 像素长，才点得到
    const baseLen = opts?.sizeMm ?? Math.max(320, Math.min(span * 0.75, Math.max(420, span)))
    const cap = Math.max(minLen, Math.min(this.interior.length_mm, this.interior.width_mm) * 0.45)
    const axisLen = Math.max(minLen, Math.min(baseLen, cap))
    const shaft = Math.max(2.0 * worldPerPixel, axisLen * 0.02)
    const head = Math.max(shaft * 3.2, 7 * worldPerPixel)
    // 拾取代理：半径按像素折算，保证「手指/鼠标粗点也能选中」。
    // 12px 而不是 9px：箭头在屏幕上的直径本就不大，细管边缘的命中与否会随
    // 亚像素抖动翻脸（同一像素这次悬停亮、下次按下却打空），表现为"抓不住
    // 箭头"。宁可让箭头"手感粗一点"，也不要它时灵时不灵。
    const pickR = Math.max(shaft * 2.6, 12 * worldPerPixel)

    // world 轴与 cargo 轴的对应：cargo x->world X, cargo z->world Y, cargo y->world Z
    const specs: Array<{ axis: DragAxis; dir: THREE.Vector3; color: number }> = [
      { axis: 'x', dir: new THREE.Vector3(1, 0, 0), color: 0xd93025 },
      { axis: 'y', dir: new THREE.Vector3(0, 0, 1), color: 0x1e9e5a },
      { axis: 'z', dir: new THREE.Vector3(0, 1, 0), color: 0x1677ff },
    ]
    for (const s of specs) {
      const mat = new THREE.MeshBasicMaterial({ color: s.color, depthTest: false })
      // 记住本色：悬停高亮时改成白色，移开要能准确还原。
      mat.userData.baseColor = s.color
      const barLen = Math.max(1, axisLen - head)
      const bar = new THREE.Mesh(new THREE.CylinderGeometry(shaft, shaft, barLen, 10), mat)
      // 圆柱默认沿 Y 轴，转到目标方向
      bar.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), s.dir)
      bar.position.copy(c).addScaledVector(s.dir, barLen / 2)
      bar.renderOrder = 999
      bar.userData.handleAxis = s.axis
      this.handles.add(bar)

      const cone = new THREE.Mesh(new THREE.ConeGeometry(head * 0.55, head, 14), mat)
      cone.quaternion.copy(bar.quaternion)
      cone.position.copy(c).addScaledVector(s.dir, barLen + head / 2)
      cone.renderOrder = 999
      cone.userData.handleAxis = s.axis
      this.handles.add(cone)

      // 拾取用一根更粗的不可见圆柱，手指/鼠标不需要精确点中细杆。
      //
      // 但它**必须从离开中心一点点的地方起算**：三根代理若都从几何中心长出，
      // 中心那一小块就被三条轴同时命中，`pickHandleAt` 任取一条并 return，
      // 于是"按住箱子中心拖动"什么都不会发生 —— 而这正是用户最自然的起手。
      // 中心留给"抓箱子在平面内移动"，箭头留给"抓某一根轴"。
      const hubGap = Math.max(pickR * 1.5, 13 * worldPerPixel)
      const proxyLen = Math.max(1, axisLen + head - hubGap)
      const hit = new THREE.Mesh(
        new THREE.CylinderGeometry(pickR, pickR, proxyLen, 8),
        new THREE.MeshBasicMaterial({ visible: false }))
      hit.quaternion.copy(bar.quaternion)
      hit.position.copy(c).addScaledVector(s.dir, hubGap + proxyLen / 2)
      hit.userData.handleAxis = s.axis
      this.handleAxis.add(hit)
      const anchorV = new THREE.Vector3(c.x, c.y, c.z)
      this.axisSpans.push({
        axis: s.axis,
        a: anchorV.clone().addScaledVector(s.dir, hubGap),
        b: anchorV.clone().addScaledVector(s.dir, axisLen + head),
      })
    }
  }

  // ---- Gate Z3-A：实验室统一操纵 Gizmo ----------------------------------
  // 与 V3.7 的三轴手柄（this.handles）并存但互不干扰：实验室平时只靠射线抓取，
  // 选中已落位货并进入某个操控模式后，这里画出可见手柄，供真实鼠标拖动。
  // 手柄恒定附着货物几何中心；拖动增量一律来自 Z2 数学层
  // （planeDragDelta / screenPlaneDragDelta / axisDragDelta），再交给组件侧
  // moveWithConstraints + checkPose，绝不直接改 Object3D.position。

  /**
   * 显示/更新操纵 Gizmo。mode=null 或 cargo=null 时清空。
   * 单轴模式画一根对应颜色的箭头；平面模式画半透明平面方块（XY 黄 / XZ 紫 /
   * YZ 青）；screen 模式画面向相机的描边方块。所有手柄都有不可见拾取代理。
   */
  setManipGizmo(
    cargo: Placement3D | null,
    mode: 'x' | 'y' | 'z' | 'xyz' | 'xy' | 'xz' | 'yz' | 'screen' | null,
  ) {
    this.clearGroup(this.manipGizmo)
    this.clearGroup(this.manipPick)
    this.manipMode = cargo ? mode : null
    this.manipBox = cargo
    if (!cargo || !mode) return
    const c = this.worldOf(cargo)
    this.manipPlanePoint.copy(c)
    // screen 模式：参考平面法线 = 相机视线，拖动开始时固定，全程复用。
    this.camera.getWorldDirection(this.manipForward)
    const dist = this.camera.position.distanceTo(new THREE.Vector3(c.x, c.y, c.z))
    const viewH = this.host.clientHeight || 500
    const worldPerPixel = Math.max(1e-6, (2 * dist * Math.tan((this.camera.fov * Math.PI) / 360)) / viewH)
    const span = Math.max(cargo.length_mm, cargo.width_mm, cargo.height_mm, 400)
    const size = Math.max(90 * worldPerPixel, Math.min(span * 0.55, 700))

    if (mode === 'x' || mode === 'y' || mode === 'z' || mode === 'xyz') {
      // V5.6.2：xyz 模式一次画出 X/Y/Z 三根轴柄（各自携带 x/y/z 拾取标签），
      // 用户不必在 Segmented 里来回切换就能依次拖动高度与水平位置。
      const axes: Array<'x' | 'y' | 'z'> = mode === 'xyz' ? ['x', 'y', 'z'] : [mode]
      const shaft = Math.max(3 * worldPerPixel, size * 0.04)
      const barLen = size
      for (const axis of axes) {
        const dir = axis === 'x' ? new THREE.Vector3(1, 0, 0)
          : axis === 'y' ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(0, 1, 0)
        const color = axis === 'x' ? 0xd93025 : axis === 'y' ? 0x1e9e5a : 0x1677ff
        const mat = new THREE.MeshBasicMaterial({ color, depthTest: false })
        const bar = new THREE.Mesh(new THREE.CylinderGeometry(shaft, shaft, barLen, 10), mat)
        bar.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir)
        bar.position.copy(c).addScaledVector(dir, barLen / 2)
        bar.renderOrder = 998
        this.manipGizmo.add(bar)
        const head = new THREE.Mesh(new THREE.ConeGeometry(shaft * 3, shaft * 6, 14), mat)
        head.quaternion.copy(bar.quaternion)
        head.position.copy(c).addScaledVector(dir, barLen + shaft * 3)
        head.renderOrder = 998
        this.manipGizmo.add(head)
        const pick = new THREE.Mesh(
          new THREE.CylinderGeometry(Math.max(shaft * 2.6, 12 * worldPerPixel),
            Math.max(shaft * 2.6, 12 * worldPerPixel), barLen + shaft * 6, 8),
          new THREE.MeshBasicMaterial({ visible: false }))
        pick.quaternion.copy(bar.quaternion)
        pick.position.copy(c).addScaledVector(dir, (barLen + shaft * 6) / 2)
        pick.userData.manipMode = axis
        this.manipPick.add(pick)
      }
      return
    }

    // 平面手柄：两个世界轴张成的半透明薄片。
    const planeSpec: Record<'xy' | 'xz' | 'yz', {
      u: THREE.Vector3; v: THREE.Vector3; color: number; rot: THREE.Euler
    }> = {
      xy: { u: new THREE.Vector3(1, 0, 0), v: new THREE.Vector3(0, 0, 1), color: 0xf5a623,
        rot: new THREE.Euler(Math.PI / 2, 0, 0) },
      xz: { u: new THREE.Vector3(1, 0, 0), v: new THREE.Vector3(0, 1, 0), color: 0x9254de,
        rot: new THREE.Euler(0, 0, 0) },
      yz: { u: new THREE.Vector3(0, 0, 1), v: new THREE.Vector3(0, 1, 0), color: 0x13c2c2,
        rot: new THREE.Euler(0, Math.PI / 2, 0) },
    }
    if (mode !== 'screen') {
      const spec = planeSpec[mode]
      const mat = new THREE.MeshBasicMaterial({ color: spec.color, transparent: true,
        opacity: 0.28, depthTest: false, side: THREE.DoubleSide })
      const plate = new THREE.Mesh(new THREE.PlaneGeometry(size, size), mat)
      plate.quaternion.setFromEuler(spec.rot)
      plate.position.copy(c).addScaledVector(spec.u, size * 0.42)
        .addScaledVector(spec.v, size * 0.42)
      plate.renderOrder = 997
      this.manipGizmo.add(plate)
      const pick = new THREE.Mesh(new THREE.PlaneGeometry(size * 1.05, size * 1.05),
        new THREE.MeshBasicMaterial({ visible: false, side: THREE.DoubleSide }))
      pick.quaternion.copy(plate.quaternion)
      pick.position.copy(plate.position)
      pick.userData.manipMode = mode
      this.manipPick.add(pick)
      return
    }

    // screen 模式：面向相机的描边方块（lookAt 相机）。
    const mat = new THREE.MeshBasicMaterial({ color: 0x2f54eb, wireframe: true, depthTest: false })
    const box = new THREE.Mesh(new THREE.BoxGeometry(size * 0.5, size * 0.5, size * 0.5), mat)
    box.position.copy(c).addScaledVector(
      new THREE.Vector3().subVectors(this.camera.position, c).normalize(), size * 0.55)
    box.lookAt(this.camera.position)
    box.renderOrder = 997
    this.manipGizmo.add(box)
    const pick = new THREE.Mesh(new THREE.PlaneGeometry(size * 0.8, size * 0.8),
      new THREE.MeshBasicMaterial({ visible: false, side: THREE.DoubleSide }))
    pick.position.copy(box.position)
    pick.quaternion.copy(box.quaternion)
    pick.userData.manipMode = 'screen'
    this.manipPick.add(pick)
  }

  /** 命中操纵 Gizmo 的手柄，返回对应模式；未命中返回 null。 */
  pickManipHandle(e: { clientX: number; clientY: number }):
    'x' | 'y' | 'z' | 'xy' | 'xz' | 'yz' | 'screen' | null {
    if (!this.manipPick.children.length) return null
    this.setRayFromEvent(e)
    const hits = this.raycaster.intersectObjects(this.manipPick.children, false)
    if (!hits.length) return null
    return (hits[0].object.userData.manipMode as
      'x' | 'y' | 'z' | 'xy' | 'xz' | 'yz' | 'screen') ?? null
  }

  /** 当前操纵 Gizmo 是否激活（有货 + 有模式）。 */
  hasManipGizmo(): boolean {
    return !!this.manipBox && !!this.manipMode
  }

  /** 当前操纵模式（只读探针）。 */
  manipModeString(): string | null { return this.manipMode }

  /** 操纵 Gizmo 手柄的屏幕坐标（只读探针/E2E 定位用）。 */
  manipHandleScreen(): { x: number; y: number } | null {
    if (!this.manipPick.children.length) return null
    const rect = this.renderer.domElement.getBoundingClientRect()
    const s = this.projectToScreen(this.manipPick.children[0].position.clone(), rect)
    return s
  }

  /** V5.6.2：按轴返回三轴操纵器手柄的屏幕坐标（只读探针/E2E 定位用）。 */
  manipAxisHandles(): Partial<Record<'x' | 'y' | 'z', { x: number; y: number }>> {
    const out: Partial<Record<'x' | 'y' | 'z', { x: number; y: number }>> = {}
    if (!this.manipPick.children.length) return out
    const rect = this.renderer.domElement.getBoundingClientRect()
    for (const child of this.manipPick.children) {
      const axis = child.userData?.manipMode as 'x' | 'y' | 'z' | undefined
      if (!axis || (axis !== 'x' && axis !== 'y' && axis !== 'z') || out[axis]) continue
      const s = this.projectToScreen(child.position.clone(), rect)
      if (s) out[axis] = s
    }
    return out
  }

  /**
   * 操纵拖动增量（业务坐标 mm）。screen 模式用按下时固定的参考平面；
   * 平面/单轴模式用 Z2 数学层。退化返回 null（调用方保留上一帧）。
   */
  manipDragDelta(
    from: { clientX: number; clientY: number },
    to: { clientX: number; clientY: number },
  ): BusinessDelta | null {
    const box = this.manipBox
    const mode = this.manipMode
    if (!box || !mode) return null
    if (mode === 'screen') {
      return this.screenPlaneDragDelta(box, from, to)
    }
    if (mode === 'xyz') {
      // xyz 是三轴同屏手柄容器；具体命中轴由 pickManipHandle 返回 x/y/z。
      return null
    }
    if (mode === 'xy' || mode === 'xz' || mode === 'yz') {
      return this.planeDragDelta(mode, box, from, to)
    }
    const d = this.axisDragDelta(mode, box, from, to)
    if (d === null) return null
    return { dx: mode === 'x' ? d : 0, dy: mode === 'y' ? d : 0, dz: mode === 'z' ? d : 0 }
  }

  /** 释放并清空一个 group 的子对象（重复选中不同货物时手柄会不停重建）。
   *
   * 所有权规则（F1）：本类所有 group 内对象默认**独占**其 geometry/material；
   * 只有显式标 `userData.shared === true` 的对象跳过释放（共享缓存不得销毁）。
   * 若某个材质在同组多个 Mesh 间复用，dispose 幂等，不会误伤其它组。
   */
  private clearGroup(g: THREE.Group) {
    for (const o of g.children) {
      if (o.userData?.shared === true) continue
      const m = o as THREE.Mesh
      // three 的 Sprite 共用模块级单例 geometry（Sprite.js `_geometry`），
      // 归 three 所有、不归本引擎；只释放本引擎创建的 SpriteMaterial 与 CanvasTexture。
      const isSprite = (o as unknown as { isSprite?: boolean }).isSprite === true
      if (!isSprite) m.geometry?.dispose()
      const mat = m.material as THREE.Material | THREE.Material[]
      ;(Array.isArray(mat) ? mat : mat ? [mat] : []).forEach((x) => {
        // 调试叠层/标签的文字是 CanvasTexture，材质 dispose 不会连带释放贴图
        const map = (x as THREE.SpriteMaterial).map
        if (map) map.dispose()
        x.dispose()
      })
    }
    g.clear()
  }

  // -- Stage 2：非拾取视觉辅助层（标尺 / 柜体框 / 选中环 / 最近边界 / 支撑面） ----

  /** 切换辅助模式：off=关闭；selected=仅对选中货物（默认）；all=常显柜体框+选中。 */
  setVisualAidMode(mode: 'off' | 'selected' | 'all') {
    if (this.visualAidMode === mode) return
    this.visualAidMode = mode
    this.rebuildVisualAids()
  }

  /** 告知辅助层当前选中的已落位货物（null = 无选中/暂存/池中）。 */
  setVisualAidSelection(placement: Placement3D | null) {
    const prev = this.visualAidSelection
    if (prev?.cargo_id === placement?.cargo_id && prev?.x === placement?.x
      && prev?.y === placement?.y && prev?.z === placement?.z
      && prev?.length_mm === placement?.length_mm && prev?.width_mm === placement?.width_mm
      && prev?.height_mm === placement?.height_mm) return
    this.visualAidSelection = placement
    this.rebuildVisualAids()
  }

  /** 辅助层只读快照（验收探针）：模式、对象数、标尺数值与最近边界。 */
  visualAidSnapshot() {
    return { ...this.visualAidState, rulers: [...this.visualAidState.rulers] }
  }

  /**
   * 性能对照只读快照：Renderer.info + 各图层对象数。
   * 只读，不改场景/相机；用于 VIS-1 阶段三 OFF vs SELECTED_ONLY 同条件对照。
   */
  /** Gate RC-1：清零只读性能计数（测试在开始拖拽前调用，避免把初始化计入拖拽窗口）。 */
  resetPerfCounters(): void {
    this.perfCounts = {
      setPlacements: 0, setPlacementsMs: 0,
      rebuildLabels: 0, rebuildLabelsMs: 0,
      maxSetPlacementsMs: 0, maxRebuildLabelsMs: 0,
      incremental: 0, fullRebuild: 0,
    }
  }

  perfSnapshot() {
    const info = this.renderer.info
    const gl = this.renderer.getContext()
    return {
      drawCalls: info.render.calls,
      triangles: info.render.triangles,
      lines: info.render.lines,
      points: info.render.points,
      geometries: info.memory.geometries,
      textures: info.memory.textures,
      programs: info.programs?.length ?? 0,
      cargoMeshes: this.cargoGroup.children.length,
      stagedMeshes: this.stagedGroup.children.filter((o) => (o as { isMesh?: boolean }).isMesh === true).length,
      stagingObjects: this.stagingGroup.children.length,
      wireMeshes: this.wireGroup.children.length,
      visualAidObjects: this.visualAidGroup.children.length,
      labelObjects: this.labelGroup.children.length,
      canvasWidth: gl.drawingBufferWidth,
      canvasHeight: gl.drawingBufferHeight,
      pixelRatio: this.renderer.getPixelRatio(),
      // Gate RC-1：只读累计计数（从引擎创建起），用于定位长按帧是否来自整批重建。
      setPlacements: this.perfCounts.setPlacements,
      setPlacementsMs: Math.round(this.perfCounts.setPlacementsMs * 10) / 10,
      maxSetPlacementsMs: Math.round(this.perfCounts.maxSetPlacementsMs * 10) / 10,
      rebuildLabels: this.perfCounts.rebuildLabels,
      rebuildLabelsMs: Math.round(this.perfCounts.rebuildLabelsMs * 10) / 10,
      maxRebuildLabelsMs: Math.round(this.perfCounts.maxRebuildLabelsMs * 10) / 10,
      incremental: this.perfCounts.incremental,
      fullRebuild: this.perfCounts.fullRebuild,
    }
  }

  private rebuildVisualAids() {
    this.clearGroup(this.visualAidGroup)
    const mode = this.visualAidMode
    const p = this.visualAidSelection
    const snap = {
      mode,
      selected_id: p?.cargo_id ?? null,
      objects: 0,
      container_frame: false,
      rulers: [] as Array<{ axis: 'x' | 'y' | 'z'; mm: number }>,
      nearest: null as { side: string; mm: number } | null,
    }
    if (mode === 'off') { this.visualAidState = snap; return }

    const L = this.interior.length_mm, W = this.interior.width_mm, H = this.interior.height_mm
    const addLine = (a: THREE.Vector3, b: THREE.Vector3, color: number,
                     opacity = 0.8, dashed = false) => {
      const geo = new THREE.BufferGeometry().setFromPoints([a, b])
      const mat = dashed
        ? new THREE.LineDashedMaterial({ color, transparent: true, opacity,
          dashSize: 90, gapSize: 45 })
        : new THREE.LineBasicMaterial({ color, transparent: true, opacity })
      const line = new THREE.Line(geo, mat)
      if (dashed) line.computeLineDistances()
      line.renderOrder = 420
      this.visualAidGroup.add(line)
      return line
    }

    // 柜体内部净空线框（只读：尺寸全部来自 interior，不参与碰撞/拾取）。
    const frameColor = 0x64748b
    for (const yy of [0, H]) {
      addLine(new THREE.Vector3(0, yy, 0), new THREE.Vector3(L, yy, 0), frameColor, 0.35)
      addLine(new THREE.Vector3(L, yy, 0), new THREE.Vector3(L, yy, W), frameColor, 0.35)
      addLine(new THREE.Vector3(L, yy, W), new THREE.Vector3(0, yy, W), frameColor, 0.35)
      addLine(new THREE.Vector3(0, yy, W), new THREE.Vector3(0, yy, 0), frameColor, 0.35)
    }
    for (const [xx, zz] of [[0, 0], [L, 0], [L, W], [0, W]]) {
      addLine(new THREE.Vector3(xx, 0, zz), new THREE.Vector3(xx, H, zz), frameColor, 0.3)
    }
    snap.container_frame = true

    if (!p) {
      snap.objects = this.visualAidGroup.children.length
      this.visualAidState = snap
      return
    }
    const wc = this.worldOf(p)
    const { w, h, d } = this.sizeOf(p)
    // 选中环：在货物包围盒外扩 18mm 的独立蓝框，不改货物材质/不覆盖异常边线。
    const pad = 18
    const ring = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(w + pad * 2, h + pad * 2, d + pad * 2)),
      new THREE.LineBasicMaterial({ color: 0x1677ff, transparent: true, opacity: 0.95, depthTest: false }),
    )
    ring.position.copy(wc)
    ring.renderOrder = 430
    this.visualAidGroup.add(ring)

    // 底面支撑投影（只读几何轮廓，不参与支撑计算）。
    const footprint = new THREE.Mesh(
      new THREE.PlaneGeometry(w, d),
      new THREE.MeshBasicMaterial({ color: 0x1677ff, transparent: true, opacity: 0.08, depthWrite: false, side: THREE.DoubleSide }),
    )
    footprint.rotation.x = -Math.PI / 2
    footprint.position.set(wc.x, wc.y - h / 2 + 0.6, wc.z)
    footprint.renderOrder = 415
    this.visualAidGroup.add(footprint)

    // 三向尺寸标尺：沿货物外沿外侧偏移，数值来自实际展向尺寸（mm）。
    const x0 = p.x, y0 = p.y, z0 = p.z, x1 = p.x + p.length_mm, y1 = p.y + p.width_mm, z1 = p.z + p.height_mm
    const off = 55
    const ruler = (axis: 'x' | 'y' | 'z', a: THREE.Vector3, b: THREE.Vector3, mm: number, label: string) => {
      addLine(a, b, 0x334155, 0.9)
      // 端部短刻线：垂直方向各 15mm，便于辨认起止点
      const perp = axis === 'z' ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0)
      const tick = perp.clone().multiplyScalar(15)
      addLine(a.clone().sub(tick), a.clone().add(tick), 0x334155, 0.9)
      addLine(b.clone().sub(tick), b.clone().add(tick), 0x334155, 0.9)
      const mid = a.clone().add(b).multiplyScalar(0.5).add(new THREE.Vector3(0, 30, 0))
      this.visualAidGroup.add(this.debugLabel(label, 0x1a2230, mid, 22))
      snap.rulers.push({ axis, mm })
    }
    ruler('x', new THREE.Vector3(x0, z0 - off, y0), new THREE.Vector3(x1, z0 - off, y0),
      p.length_mm, `X ${Math.round(p.length_mm)} mm`)
    ruler('y', new THREE.Vector3(x0 - off, z0, y0), new THREE.Vector3(x0 - off, z0, y1),
      p.width_mm, `Y ${Math.round(p.width_mm)} mm`)
    ruler('z', new THREE.Vector3(x1 + off, z0, y0), new THREE.Vector3(x1 + off, z1, y0),
      p.height_mm, `Z ${Math.round(p.height_mm)} mm`)

    // 最近边界参考线与数值：越界原样保留符号，不 clamp 掩盖。
    const dists = [
      { side: '箱头', mm: p.x, a: new THREE.Vector3(x0, z0 + p.height_mm / 2, y0 + p.width_mm / 2), b: new THREE.Vector3(0, z0 + p.height_mm / 2, y0 + p.width_mm / 2) },
      { side: '箱门', mm: L - x1, a: new THREE.Vector3(x1, z0 + p.height_mm / 2, y0 + p.width_mm / 2), b: new THREE.Vector3(L, z0 + p.height_mm / 2, y0 + p.width_mm / 2) },
      { side: '左壁', mm: p.y, a: new THREE.Vector3(x0 + p.length_mm / 2, z0 + p.height_mm / 2, y0), b: new THREE.Vector3(x0 + p.length_mm / 2, z0 + p.height_mm / 2, 0) },
      { side: '右壁', mm: W - y1, a: new THREE.Vector3(x0 + p.length_mm / 2, z0 + p.height_mm / 2, y1), b: new THREE.Vector3(x0 + p.length_mm / 2, z0 + p.height_mm / 2, W) },
    ]
    dists.sort((q, r) => q.mm - r.mm)
    const near = dists[0]
    addLine(near.a, near.b, 0x0e7490, 0.95, true)
    const nearLabel = near.a.clone().add(near.b).multiplyScalar(0.5).add(new THREE.Vector3(0, 28, 0))
    this.visualAidGroup.add(this.debugLabel(
      `${near.side} ${Math.round(near.mm)} mm`, 0x0e7490, nearLabel, 22))
    snap.nearest = { side: near.side, mm: near.mm }
    snap.objects = this.visualAidGroup.children.length
    this.visualAidState = snap
  }

  /** 世界点 -> 画布像素。 */
  private toScreen(v: THREE.Vector3) {
    const p = v.clone().project(this.camera)
    const rect = this.renderer.domElement.getBoundingClientRect()
    return {
      x: rect.left + ((p.x + 1) / 2) * rect.width,
      y: rect.top + ((1 - p.y) / 2) * rect.height,
    }
  }

  /**
   * 屏幕点命中的手柄轴（未命中返回 null）。
   *
   * 命中候选可能有三个（三根粗拾取管在中心附近重叠），**不能直接取离相机
   * 最近的那个**：从等轴测视角看，Z 箭头的根部常常压在 X 箭头后面，取最近
   * 会抓到 X，用户按住蓝色箭头箱子却沿红色方向滑。这里改成把每根轴的线段
   * 投到屏幕，取离按下像素垂直距离最小的那根——和用户的眼睛一致。
   */
  pickHandle(e: { clientX: number; clientY: number }): DragAxis | null {
    if (!this.handleAxis.children.length) return null
    this.setRayFromEvent(e)
    const hits = this.raycaster.intersectObjects(this.handleAxis.children, false)
    if (!hits.length) return null
    const candidates = new Set<DragAxis>()
    hits.forEach((h) => {
      const ax = h.object.userData.handleAxis as DragAxis | undefined
      if (ax) candidates.add(ax)
    })
    if (candidates.size <= 1) {
      return (hits[0].object.userData.handleAxis as DragAxis) || null
    }
    let best: { axis: DragAxis; d: number } | null = null
    for (const span of this.axisSpans) {
      if (!candidates.has(span.axis)) continue
      const d = pointToSegmentPx(this.toScreen(span.a), this.toScreen(span.b),
        { x: e.clientX, y: e.clientY })
      if (!best || d < best.d) best = { axis: span.axis, d }
    }
    return best ? best.axis : (hits[0].object.userData.handleAxis as DragAxis) || null
  }

  /**
   * 高亮当前悬停的轴（其余轴回到本色）。
   *
   * 只用材质颜色区分，不加别的几何：拖动时手柄每帧都要跟随，
   * 再叠一层"高亮网格"会让拖动路径多一次状态同步，得不偿失。
   */
  setHandleHover(axis: DragAxis | null, at?: { clientX: number; clientY: number }) {
    this.hoverAt = axis && at ? { x: at.clientX, y: at.clientY } : null
    if (this.hoverAxis === axis) return
    this.hoverAxis = axis
    for (const o of this.handles.children) {
      const mesh = o as THREE.Mesh
      const ax = mesh.userData.handleAxis as DragAxis | undefined
      const mat = mesh.material as THREE.MeshBasicMaterial | undefined
      if (!ax || !mat || !mat.color) continue
      const base = Number(mat.userData.baseColor ?? 0)
      mat.color.setHex(axis === ax ? 0xffffff : base)
    }
    this.renderer.domElement.style.cursor = axis ? 'grab' : ''
    this.onHandleHover?.(axis)
  }

  /** 当前悬停的轴（供宿主读取，避免再多一次回调）。 */
  get hoveredHandleAxis(): DragAxis | null {
    return this.hoverAxis
  }

  /**
   * 屏幕点命中的货物（同步）。
   *
   * V3.7.2 M1：拖拽起点必须由引擎当场给答案，不能等 React 的 `selected`
   * 状态同步。原来 `beginDrag` 读的是上一次渲染的 `selected`，于是：
   *   · 第一次按在没选中的货上 → selected 还是 null → 不拖，用户以为没响应；
   *   · 按在 A 已选中、却按住 B 想拖 → selected 仍是 A → 校验不通过 → 不动。
   * 两种都表现为「抓不住 / 卡一下才跟手」。改成命中即返回，按在哪件就拖哪件。
   */
  /**
   * @param excludeId 忽略手上这件（它自己的预览 mesh 总挡在射线最前面）。
   * @param topOnly   只认射线打到**顶面**的货。找"放到谁上面"时必须开：
   *                  斜视角下指向柜内空地的射线会先擦过前排货的侧面，若按
   *                  任意命中就套顶面高度，用户明明指空地却被拽到二层，
   *                  支撑率不足被退回——这正是 W14/W15 的真实回归。
   */
  pickCargo(e: { clientX: number; clientY: number }, excludeId?: string,
    topOnly = false): Placement3D | null {
    this.setRayFromEvent(e)
    // 暂存货物也在拾取范围内：用户必须能抓住柜外的货再拖回柜内。
    // 命中顺序按真实距离决定——两个 group 一起交给 raycaster，不要先查一个
    // 再查另一个，否则"柜内货挡在暂存货前面"时也会抓到暂存货。
    const hits = this.raycaster.intersectObjects(
      [...this.cargoGroup.children, ...this.stagedGroup.children], false)
    if (!hits.length) return null
    // 预览中 mesh.userData.cargo 已被改写成预览位姿，正好是用户看到的位置。
    // V3.3：拖着货找"放到谁上面"时，手上这件的预览 mesh 必然挡在射线最前面。
    // 允许排除它，取真正指到的下层货；不给 excludeId 时行为与以前完全一致。
    if (excludeId || topOnly) {
      for (const h of hits) {
        const c = h.object.userData.cargo as Placement3D | undefined
        if (!c || (excludeId && c.cargo_id === excludeId)) continue
        // BoxGeometry 顶面法线是局部 +Y；货箱 mesh 无旋转，局部=世界。
        if (topOnly && (!h.face || h.face.normal.y < 0.5)) continue
        return c
      }
      return null
    }
    return (hits[0].object.userData.cargo as Placement3D) ?? null
  }

  private setRayFromEvent(e: { clientX: number; clientY: number }) {
    const rect = this.renderer.domElement.getBoundingClientRect()
    this.mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
    this.mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
    this.raycaster.setFromCamera(this.mouse, this.camera)
  }

  /** cargo 坐标点 -> world 坐标点（不经过 worldCenter，避免缺尺寸时算成 NaN）。 */
  private toWorldPoint(p: { x: number; y: number; z: number }) {
    return new THREE.Vector3(p.x, p.z, p.y)
  }

  /**
   * 沿轴拖动：把鼠标在屏幕上的位移，投影到该轴在屏幕上的方向，换算出毫米。
   *
   * 为什么不用「射线与轴线求最近点」
   * --------------------------------
   * 最近点法在数学上很漂亮，实际却不能用：轴线与视线越接近平行，最近点
   * 对鼠标位移越敏感。实测在 40GP 的默认视角下，拖 Z 手柄移动 7 个像素，
   * 最近点就跑了 1141mm —— 用户看到的是"一碰就飞"。
   *
   * 这里改用变换控件（TransformControls）的经典做法：把轴上一段已知长度
   * （1000mm）投影到屏幕，量出它占多少像素，于是"屏幕位移 → 毫米"是一个
   * 稳定的比例，与相机夹角无关，也不会累积误差。
   *
   * 轴几乎正对相机时（屏幕投影退化成一点）返回 null，由调用方保留上一帧：
   * 这种视角下本来就没有"沿轴拖"的可用手势。
   */
  axisDragDelta(axis: DragAxis, box: Placement3D,
                from: { clientX: number; clientY: number },
                to: { clientX: number; clientY: number }): number | null {
    const c = this.worldOf(box)
    const p0 = new THREE.Vector3(c.x, c.y, c.z)
    const u = axis === 'x' ? new THREE.Vector3(1, 0, 0)
      : axis === 'y' ? new THREE.Vector3(0, 0, 1)
        : new THREE.Vector3(0, 1, 0)
    const p1 = p0.clone().addScaledVector(u, AXIS_PROBE_MM)
    const rect = this.renderer.domElement.getBoundingClientRect()
    const s0 = this.projectToScreen(p0, rect)
    const s1 = this.projectToScreen(p1, rect)
    if (!s0 || !s1) return null
    const dx = s1.x - s0.x
    const dy = s1.y - s0.y
    const len = Math.hypot(dx, dy)
    // 1000mm 在屏幕上不到半像素，说明轴基本正对相机：没有可用的拖动方向。
    if (len < 0.5) return null
    const along = ((to.clientX - from.clientX) * dx + (to.clientY - from.clientY) * dy) / len
    return (along / len) * AXIS_PROBE_MM
  }

  /**
   * Gate VIS-1.2 · SCREEN 拖动视觉辅助（只读叠层，绝不参与判定）。
   *
   * 目标框 = 三维候选位姿；落位框 = 按当前 X/Y 沉降后的预计位置；两者之间用
   * 垂直虚线连接，一眼分清"拖到哪"和"最后会停在哪"。预览通过≠业务验证成功，
   * 所以这里只画虚线/半透明框，不给绿色通过态；落位框在无法可靠计算时直接
   * 不画（调用方据实显示"无法预估"），不伪造一个落点。
   */
  previewScreenLanding(
    cargo: Placement3D | null,
    target: { x: number; y: number; z: number } | null,
    landing: { x: number; y: number; z: number } | null,
    opts?: { cargoId?: string; revision?: number },
  ): void {
    this.clearGroup(this.screenLandingGroup)
    if (!cargo || !target) return
    const size = worldSize(cargo)
    const targetCenter = this.worldOf({ ...cargo, ...target })
    const frame = (center: { x: number; y: number; z: number }, color: number,
                   opacity: number, text: string, kind: 'dragTarget' | 'predictedLanding') => {
      const box = new THREE.LineSegments(
        new THREE.EdgesGeometry(new THREE.BoxGeometry(size.w, size.h, size.d)),
        new THREE.LineBasicMaterial({ color, transparent: true, opacity, depthTest: false }))
      box.position.set(center.x, center.y, center.z)
      box.renderOrder = 996
      // STACK-LINK V1.2：帧对象必须能反查归属与版本，否则无法断言"同货同版本"。
      box.userData = { kind, cargoId: opts?.cargoId ?? cargo.cargo_id ?? null,
        revision: opts?.revision ?? null, size: { ...size } }
      this.screenLandingGroup.add(box)
      const label = this.debugLabel(
        text, color,
        new THREE.Vector3(center.x, center.y + size.h * 0.62, center.z), 26)
      label.userData = { kind, cargoId: opts?.cargoId ?? cargo.cargo_id ?? null,
        revision: opts?.revision ?? null }
      this.screenLandingGroup.add(label)
    }
    if (landing) {
      const landingCenter = this.worldOf({ ...cargo, ...landing })
      if (Math.abs(landingCenter.y - targetCenter.y) > 0.5) {
        const line = new THREE.Line(
          new THREE.BufferGeometry().setFromPoints([
            new THREE.Vector3(targetCenter.x, targetCenter.y, targetCenter.z),
            new THREE.Vector3(landingCenter.x, landingCenter.y, landingCenter.z),
          ]),
          new THREE.LineDashedMaterial({ color: 0xfa8c16, dashSize: 60, gapSize: 36,
            depthTest: false, transparent: true, opacity: 0.85 }))
        line.computeLineDistances()
        line.renderOrder = 995
        this.screenLandingGroup.add(line)
      }
      frame(landingCenter, 0x389e0d, 0.75, '预计落位', 'predictedLanding')
    }
    frame(targetCenter, 0x2f54eb, 0.9, '拖动目标', 'dragTarget')
  }

  /** 清除 SCREEN 拖动辅助叠层。 */
  clearScreenLanding(): void {
    this.clearGroup(this.screenLandingGroup)
  }

  /** 只读探针：当前 SCREEN 辅助叠层对象数（0 = 未画/已清）。 */
  screenLandingCount(): number { return this.screenLandingGroup.children.length }

  /**
   * STACK-LINK V1.2 只读探针：返回蓝/绿帧对象自身的世界坐标、归属与版本。
   * 仅用于验收断言，不参与拾取/物理/业务判定，也不复制成新货物模型。
   */
  screenLandingSnapshot(): Array<{
    kind: string | null
    cargoId: string | null
    revision: number | null
    position: { x: number; y: number; z: number }
    size: { w: number; h: number; d: number } | null
  }> {
    return this.screenLandingGroup.children.map((o) => ({
      kind: (o.userData.kind as string) ?? null,
      cargoId: (o.userData.cargoId as string) ?? null,
      revision: (o.userData.revision as number) ?? null,
      position: { x: o.position.x, y: o.position.y, z: o.position.z },
      size: (o.userData.size as { w: number; h: number; d: number }) ?? null,
    }))
  }

  /** STACK-LINK V1.2 只读探针：紫色实体 mesh 的真实世界中心。 */
  cargoMeshPose(cargoId: string): { x: number; y: number; z: number } | null {
    const mesh = this.meshById.get(cargoId)
    return mesh ? { x: mesh.position.x, y: mesh.position.y, z: mesh.position.z } : null
  }

  /**
   * Gate AUTO-PLACE-1.1 · 智能推荐落位框（只读视觉层）。
   *
   * 绿色 = 已经过 checkPose 的推荐 AABB；与蓝色拖动目标 / 橙色高度差线严格分开。
   * 只在推荐卡片显示期间存在；确认提交或取消后立即 clear，绝不进入拾取链。
   */
  previewRecommendedPlacement(
    cargo: Placement3D | null,
    pose: { x: number; y: number; z: number } | null,
    label = '推荐落位',
  ): void {
    this.clearGroup(this.recommendedGhostGroup)
    if (!cargo || !pose) return
    const size = worldSize(cargo)
    const center = this.worldOf({ ...cargo, ...pose })
    const frame = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(size.w, size.h, size.d)),
      new THREE.LineBasicMaterial({ color: 0x52c41a, transparent: true, opacity: 0.95,
        depthTest: false }))
    frame.position.set(center.x, center.y, center.z)
    frame.renderOrder = 999
    this.recommendedGhostGroup.add(frame)
    this.recommendedGhostGroup.add(this.debugLabel(
      label, 0x389e0d,
      new THREE.Vector3(center.x, center.y + size.h * 0.68, center.z), 26))
  }

  /** 清除智能推荐框。 */
  clearRecommendedPlacement(): void { this.clearGroup(this.recommendedGhostGroup) }

  /** 只读探针：推荐框对象数（0 = 未画/已清）。 */
  recommendedGhostCount(): number { return this.recommendedGhostGroup.children.length }

  /**
   * Gate VIS-1.2：按下手柄时快照 SCREEN 的操纵平面。
   *
   * 平面过货物几何中心、法线 = 相机视线方向（世界坐标）。这就是 SCREEN 的
   * 「屏幕平面」语义：屏幕位移在相机平面内换算成完整三维业务增量（X/Y/Z 都
   * 可能变化）。快照一旦建立，整段拖动只认这一份：相机微动、货位预览都不会
   * 让参考平面漂移，绝不每帧重算 getWorldDirection。
   */
  snapshotManipPlane(): void {
    if (!this.manipBox || !this.manipMode) return
    const c = this.worldOf(this.manipBox)
    this.manipPlanePoint.copy(c)
    this.camera.getWorldDirection(this.manipForward)
  }

  /** 只读诊断探针：最近一次 SCREEN 射线/平面计算，不参与任何判定。 */
  manipDebug() {
    return this.lastScreenProbe ? {
      ...this.lastScreenProbe,
      planePoint: { ...this.lastScreenProbe.planePoint },
      origin: { ...this.lastScreenProbe.origin },
      dirFrom: { ...this.lastScreenProbe.dirFrom },
      dirTo: { ...this.lastScreenProbe.dirTo },
      hitFrom: this.lastScreenProbe.hitFrom ? { ...this.lastScreenProbe.hitFrom } : null,
      hitTo: this.lastScreenProbe.hitTo ? { ...this.lastScreenProbe.hitTo } : null,
      planeNormal: { ...this.lastScreenProbe.planeNormal },
      delta: this.lastScreenProbe.delta ? { ...this.lastScreenProbe.delta } : null,
    } : null
  }

  /**
   * Gate VIS-1.2 · SCREEN 拖动增量（业务坐标 mm，完整三维）。
   *
   * 参考平面在 pointerdown 时由 `snapshotManipPlane()` 固定：过货物当前几何
   * 中心、法线 = 当时的相机视线（世界坐标）。屏幕射线与该相机平面求交，世界
   * 位移差转成业务增量 —— X / Y / Z 都可能变化，这才是 SCREEN 的三维自由
   * 拖拽语义。业务 Z 不在此处置零、不静默裁剪；候选 Z 由后续物理沉降裁决。
   *
   * 透视相机下屏幕射线几乎不会与相机平面平行（分母 ≈ cos(FOV/2) > 0），
   * 所以等轴测/俯视/侧视/端视/近水平视角都能稳定给出三维目标。真遇到退化
   * （非有限 / 背后 / 近平行）时返回 null，并明确标记 DEGENERATE，由调用方
   * 暂停拖动并提示改用 XY 或 Z —— 绝不静默退化为 dz=0 的假拖拽。
   *
   * 合法性（越界 / 穿透 / 支撑）仍由调用方用 moveWithConstraints +
   * firstContactZ + simulateFall + checkPose 裁决，与单轴拖动共用同一入口。
   */
  screenPlaneDragDelta(
    _box: Placement3D,
    from: { clientX: number; clientY: number },
    to: { clientX: number; clientY: number },
  ): BusinessDelta | null {
    const rect = this.renderer.domElement.getBoundingClientRect()
    if (!rect.width || !rect.height) return null
    const ndc = (e: { clientX: number; clientY: number }) => ({
      x: ((e.clientX - rect.left) / rect.width) * 2 - 1,
      y: -((e.clientY - rect.top) / rect.height) * 2 + 1,
    })
    const f = ndc(from), t = ndc(to)
    this.raycaster.setFromCamera(new THREE.Vector2(f.x, f.y), this.camera)
    // 必须 clone：raycaster.ray 是同一个可变对象，第二次 setFromCamera 会就地
    // 改写 origin/direction。若只存引用，dirFrom 会与 dirTo 变成同一向量，
    // 两次求交得到同一交点 → 位移恒为 0（曾导致 screen 拖动完全失效）。
    const origin = this.raycaster.ray.origin.clone()
    const dirFrom = this.raycaster.ray.direction.clone()
    this.raycaster.setFromCamera(new THREE.Vector2(t.x, t.y), this.camera)
    const dirTo = this.raycaster.ray.direction.clone()
    const p = this.manipPlanePoint
    const planePoint = { x: p.x, y: p.y, z: p.z }
    const vo = { x: origin.x, y: origin.y, z: origin.z }
    const vf = { x: dirFrom.x, y: dirFrom.y, z: dirFrom.z }
    const vt = { x: dirTo.x, y: dirTo.y, z: dirTo.z }
    const fwd = this.manipForward
    const planeNormal = { x: fwd.x, y: fwd.y, z: fwd.z }
    // 诊断快照用同一份 math 求交，保证探针与真实判定路径完全同源。
    const intersectForProbe = (dir: typeof vo) => {
      const l = Math.hypot(dir.x, dir.y, dir.z) || 1
      const d = { x: dir.x / l, y: dir.y / l, z: dir.z / l }
      const nl = Math.hypot(planeNormal.x, planeNormal.y, planeNormal.z) || 1
      const n = { x: planeNormal.x / nl, y: planeNormal.y / nl, z: planeNormal.z / nl }
      const den = d.x * n.x + d.y * n.y + d.z * n.z
      if (Math.abs(den) < 1e-4) return null
      const tt = ((planePoint.x - vo.x) * n.x + (planePoint.y - vo.y) * n.y
        + (planePoint.z - vo.z) * n.z) / den
      if (!Number.isFinite(tt) || tt < 0) return null
      return { x: vo.x + d.x * tt, y: vo.y + d.y * tt, z: vo.z + d.z * tt }
    }
    const delta = mathScreenPlaneDelta(vo, vf, vt, planePoint, planeNormal)
    this.lastScreenProbe = {
      planePoint, origin: vo, dirFrom: vf, dirTo: vt, planeNormal,
      hitFrom: intersectForProbe(vf), hitTo: intersectForProbe(vt),
      delta: delta ? { ...delta } : null,
      projection: delta ? 'CAMERA_PLANE_3D' : 'DEGENERATE',
    }
    return delta
  }

  /**
   * Gate Z2-2 · 平面联动拖动增量（业务坐标 mm）。
   *
   * 对平面涉及的两个业务轴各取一次 axisDragDelta（投影法，稳定、无累积误差、
   * 相机旋转后方向天然正确），再用纯函数合成；任一轴退化（正对相机）则整段
   * 返回 null，由调用方保留上一帧，绝不产生半轴跳变。
   */
  planeDragDelta(
    plane: PlaneKind, box: Placement3D,
    from: { clientX: number; clientY: number },
    to: { clientX: number; clientY: number },
  ): BusinessDelta | null {
    const [a, b] = planeAxes(plane)
    const per = { x: null as number | null, y: null as number | null, z: null as number | null }
    per[a] = this.axisDragDelta(a, box, from, to)
    per[b] = this.axisDragDelta(b, box, from, to)
    return mathPlaneDelta([a, b], per)
  }

  /**
   * 货物几何中心在画布上的 CSS 像素坐标。
   *
   * 只用于「跟手」校验：拖动中把它和鼠标坐标一起记下来，就能判断箱子在
   * 屏幕上是不是 1:1 跟着指针走。这是区分「抖动/跳变」和「该视角下 1px
   * 就是值很多毫米」的唯一客观依据——2D 像素差不会撒谎，毫米差会。
   */
  /**
   * 诊断/验收用：某件货的**模型几何尺寸**（mm）。
   *
   * 存在的理由只有一个：证明"眼睛看到的箱子"和"碰撞用的箱子"是同一份尺寸。
   * 它只读 `BoxGeometry.parameters`，不参与任何布局计算。
   */
  /**
   * 只读相机快照（距离 + 位置 + 目标点）。
   *
   * 真机用例必须用真实相机状态证明"Shift+滚轮没有缩放镜头"——状态栏里 Z 变了
   * 不能排除相机同时也动了。这里只读，不改任何东西。
   */
  cameraState(): { distance: number; position: { x: number; y: number; z: number };
    target: { x: number; y: number; z: number }; zoom: number } {
    const c = this.camera.position
    const t = this.controls.target
    const round = (v: number) => Math.round(v * 100) / 100
    return {
      distance: round(c.distanceTo(t)),
      position: { x: round(c.x), y: round(c.y), z: round(c.z) },
      target: { x: round(t.x), y: round(t.y), z: round(t.z) },
      zoom: round(this.camera.zoom),
    }
  }

  meshSizeMm(cargoId: string): { length_mm: number; width_mm: number; height_mm: number } | null {
    const mesh = this.meshById.get(cargoId)
    if (!mesh) return null
    const params = (mesh.geometry as THREE.BoxGeometry).parameters as
      { width: number; height: number; depth: number } | undefined
    if (!params) return null
    return { length_mm: params.width, width_mm: params.depth, height_mm: params.height }
  }

  projectCargoCenter(c: Placement3D): { x: number; y: number } | null {
    const w = this.worldOf(c)
    const rect = this.renderer.domElement.getBoundingClientRect()
    const s = this.projectToScreen(new THREE.Vector3(w.x, w.y, w.z), rect)
    return s ? { x: s.x, y: s.y } : null
  }

  /**
   * 柜内坐标（mm，x=长/y=宽/z=高）→ 画布上的 CSS 像素坐标。
   *
   * 只做投影，不判定任何东西。真机用例用它把"我想放这一格"翻译成真实的鼠标
   * 落点，而不是靠一串硬编码的百分比猜——猜出来的百分比换个柜型就全废。
   */
  projectInteriorMm(x: number, y: number, z: number): { x: number; y: number } | null {
    const rect = this.renderer.domElement.getBoundingClientRect()
    // 柜内 (x, y, z) 与 three 世界 (x, z, y) 的映射见 coords.ts/worldCenter。
    const s = this.projectToScreen(new THREE.Vector3(x, z, y), rect)
    return s ? { x: s.x, y: s.y } : null
  }

  /** 某轴 1000mm 在当前相机下占多少屏幕像素（诊断用；轴正对相机时 null）。 */
  axisScreenLength(axis: DragAxis, box: Placement3D): number | null {
    const c = this.worldOf(box)
    const p0 = new THREE.Vector3(c.x, c.y, c.z)
    const u = axis === 'x' ? new THREE.Vector3(1, 0, 0)
      : axis === 'y' ? new THREE.Vector3(0, 0, 1)
        : new THREE.Vector3(0, 1, 0)
    const p1 = p0.clone().addScaledVector(u, AXIS_PROBE_MM)
    const rect = this.renderer.domElement.getBoundingClientRect()
    const s0 = this.projectToScreen(p0, rect)
    const s1 = this.projectToScreen(p1, rect)
    if (!s0 || !s1) return null
    const len = Math.hypot(s1.x - s0.x, s1.y - s0.y)
    return len < 0.5 ? null : len
  }

  /** 世界点 -> 画布上的 CSS 像素坐标（相机背后的点返回 null）。 */
  private projectToScreen(p: THREE.Vector3, rect: DOMRect) {
    const v = p.clone().project(this.camera)
    if (!Number.isFinite(v.x) || !Number.isFinite(v.y)) return null
    if (v.z > 1) return null
    return {
      x: rect.left + ((v.x + 1) / 2) * rect.width,
      y: rect.top + ((1 - v.y) / 2) * rect.height,
    }
  }

  /**
   * 鼠标射线与「过货物几何中心、方向为 axis」的轴线求最近点。
   *
   * 保留这个纯几何方法用于诊断/校验；**拖动本身不走它**，原因见
   * `axisDragDelta` 的注释（最近点对鼠标位移过度敏感）。
   */
  rayPointOnAxis(axis: DragAxis, box: Placement3D,
                 e: { clientX: number; clientY: number }): { x: number; y: number; z: number } | null {
    this.setRayFromEvent(e)
    const ray = this.raycaster.ray
    const c = this.worldOf(box)
    const origin = new THREE.Vector3(c.x, c.y, c.z)
    const dir = axis === 'x' ? new THREE.Vector3(1, 0, 0)
      : axis === 'y' ? new THREE.Vector3(0, 0, 1)
        : new THREE.Vector3(0, 1, 0)
    const u = dir.clone().normalize()
    const w0 = new THREE.Vector3().subVectors(ray.origin, origin)
    const a = u.dot(u)
    const b = u.dot(ray.direction)
    const c2 = ray.direction.dot(ray.direction)
    const d = u.dot(w0)
    const e2 = ray.direction.dot(w0)
    const denom = a * c2 - b * b
    if (Math.abs(denom) < 0.01) return null
    const s = (c2 * d - b * e2) / denom
    const world = origin.clone().addScaledVector(u, s)
    return toCargoPoint({ x: world.x, y: world.y, z: world.z })
  }

  /**
   * 鼠标射线与「过货物几何中心、法向为 normalAxis」的平面求交。
   *
   * XY 平面拖拽（法向 Z）是最常用的：在柜底或某一层高度上自由平移。
   * 同样以几何中心为基准点，保证「看到的那一层」就是「算的那一层」。
   * 平面与视线平行时返回 null。
   */
  rayPointOnPlane(normalAxis: DragAxis, box: Placement3D,
                  e: { clientX: number; clientY: number }): { x: number; y: number; z: number } | null {
    this.setRayFromEvent(e)
    const c = this.worldOf(box)
    const baseWorld = new THREE.Vector3(c.x, c.y, c.z)
    const n = normalAxis === 'x' ? new THREE.Vector3(1, 0, 0)
      : normalAxis === 'y' ? new THREE.Vector3(0, 0, 1)
        : new THREE.Vector3(0, 1, 0)
    // 视线与平面过于接近平行时，交点会跑到几公里外。
    // `intersectPlane` 只在**严格**平行时返回 null，擦边而过时仍会给一个
    // 巨大坐标，转回 cargo 坐标后再被 clamp，表现就是「箱子突然贴到柜尾，
    // 鼠标回来又跳回原处」。这里设 0.08（约 4.6°）作为可用下限。
    if (Math.abs(this.raycaster.ray.direction.dot(n)) < 0.08) return null
    const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(n, baseWorld)
    const hit = new THREE.Vector3()
    if (!this.raycaster.ray.intersectPlane(plane, hit)) return null
    return toCargoPoint({ x: hit.x, y: hit.y, z: hit.z })
  }

  /**
   * 建立/清除柜外操作暂存区。
   *
   * 只画平台、边框与文字，**不产生任何业务对象**。平台高度为 0（与柜底同面），
   * 所以射线打在平台上与打在柜底平面上得到的 z 都是 0，暂存货物天然贴地。
   */
  setStagingFrame(frame: StagingFrameLike | null, opts?: { refit?: boolean }) {
    this.stagingFrame = frame
    this.clearGroup(this.stagingGroup)
    if (!frame) return
    const { originX, originY, depthMm, spanMm } = frame
    const cx = originX + depthMm / 2
    const cy = originY + spanMm / 2

    const pad = new THREE.Mesh(
      new THREE.BoxGeometry(depthMm, 6, spanMm),
      new THREE.MeshStandardMaterial({
        color: 0xdde5ee, roughness: 0.95, metalness: 0,
        transparent: true, opacity: 0.92, side: THREE.DoubleSide,
      }),
    )
    pad.position.set(cx, -3, cy)
    pad.renderOrder = 1
    this.stagingGroup.add(pad)

    const outline = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(depthMm, 6, spanMm)),
      new THREE.LineBasicMaterial({ color: 0x6b7c8f, transparent: true, opacity: 0.9 }),
    )
    outline.position.copy(pad.position)
    this.stagingGroup.add(outline)

    // 地面网格：让"这是一块操作台"一眼可辨，也便于判断货物是否真的落在上面。
    const step = 500
    const pts: number[] = []
    for (let x = 0; x <= depthMm + 0.5; x += step) {
      pts.push(originX + x, 0.6, originY, originX + x, 0.6, originY + spanMm)
    }
    for (let y = 0; y <= spanMm + 0.5; y += step) {
      pts.push(originX, 0.6, originY + y, originX + depthMm, 0.6, originY + y)
    }
    const gridGeo = new THREE.BufferGeometry()
    gridGeo.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3))
    this.stagingGroup.add(new THREE.LineSegments(gridGeo,
      new THREE.LineBasicMaterial({ color: 0xa8b6c5, transparent: true, opacity: 0.55 })))

    /**
     * 默认**不**重设取景。
     *
     * Gate 49.2 在这里无条件 `fitAll()`，等于"只要挂上暂存区就把相机拉远"，
     * 而暂存区现在会随货量扩到十几米，那样柜子会被压成一个小方块。
     * 需要整体视野时由调用方显式传 `{ refit: true }`，或走 `fitWorkspace()`。
     */
    if (opts?.refit) this.fitWorkspace()
  }

  /** 当前暂存区几何（没有则为 null）。 */
  getStagingFrame(): StagingFrameLike | null { return this.stagingFrame }

  /**
   * 渲染暂存货物。
   *
   * 与柜内货物的视觉区分：灰蓝底 + 虚线边。**不建标签**——标签只给柜内货物，
   * 否则 180 件时暂存区会抢走大量避让空间，柜内反而看不清。
   */
  setStaged(list: Array<{
    id: string; name?: string; sx: number; sy: number; sz?: number
    length_mm: number; width_mm: number; height_mm: number; rotated?: boolean
  }>) {
    const frame = this.stagingFrame
    // F1：暂存货 Mesh 与虚线边均独占 geometry/material，重建前逐项释放。
    this.clearGroup(this.stagedGroup)
    this.stagedMeshById.clear()
    this.stagedExtent = null
    if (!frame) return
    let maxX = -Infinity
    let maxY = -Infinity
    for (const s of list) {
      const wx = frame.originX + s.sx
      const wy = frame.originY + s.sy
      const sz = s.sz ?? 0
      const geo = new THREE.BoxGeometry(s.length_mm, s.height_mm, s.width_mm)
      const mat = new THREE.MeshStandardMaterial({
        color: 0x93a7bd, roughness: 0.82, metalness: 0.04,
        transparent: true, opacity: 0.9, side: THREE.DoubleSide,
      })
      const mesh = new THREE.Mesh(geo, mat)
      // three 的 y 就是高度：箱底在 sz，中心要再抬半个箱高。
      mesh.position.set(wx + s.length_mm / 2, sz + s.height_mm / 2, wy + s.width_mm / 2)
      mesh.userData.cargo = {
        cargo_id: s.id, cargo_name: s.name ?? s.id,
        x: wx, y: wy, z: sz,
        length_mm: s.length_mm, width_mm: s.width_mm, height_mm: s.height_mm,
        rotated: Boolean(s.rotated), staged: true,
      }
      maxX = Math.max(maxX, wx + s.length_mm)
      maxY = Math.max(maxY, wy + s.width_mm)
      mesh.userData.baseColor = 0x93a7bd
      mesh.userData.staged = true
      this.stagedGroup.add(mesh)
      this.stagedMeshById.set(s.id, mesh)

      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(geo),
        new THREE.LineDashedMaterial({
          color: 0x46586c, dashSize: 70, gapSize: 45,
          transparent: true, opacity: 0.95,
        }),
      )
      edges.position.copy(mesh.position)
      edges.computeLineDistances()
      mesh.userData.edge = edges
      this.stagedGroup.add(edges)
    }
    this.stagedExtent = list.length ? { maxX, maxY } : null
  }

  /** 暂存货物 Mesh（供预览移动时直接改位置，不重建整组）。 */
  stagedMesh(id: string): THREE.Mesh | undefined { return this.stagedMeshById.get(id) }

  /** 是否有暂存对象（供 UI 显示"暂存区 N 件"）。 */
  get stagedCount(): number { return this.stagedMeshById.size }

  /**
   * 屏幕点 → 地面（world y=0）上的 cargo 坐标，**不夹在柜内**。
   *
   * 与 `pointOnFloor` 的区别就这一点：那个方法越界返回 null，因为它服务的是
   * "柜内落点"；这个服务的是"柜外暂存"，指针本来就在柜体外面。返回的是原始
   * 世界坐标，调用方自己判断落在暂存区还是别处。
   */
  pointOnWorkspaceFloor(e: { clientX: number; clientY: number }): { x: number; y: number; z: number } | null {
    this.setRayFromEvent(e)
    const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0)
    const hit = new THREE.Vector3()
    if (!this.raycaster.ray.intersectPlane(plane, hit)) return null
    return toCargoPoint({ x: hit.x, y: hit.y, z: hit.z })
  }

  /** 屏幕点 -> 柜底平面上的 cargo 坐标（落点预览用，永远是 z=0 那一层）。 */
  pointOnFloor(e: { clientX: number; clientY: number }): { x: number; y: number; z: number } | null {
    this.setRayFromEvent(e)
    const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0)
    const hit = new THREE.Vector3()
    if (!this.raycaster.ray.intersectPlane(plane, hit)) return null
    const p = toCargoPoint({ x: hit.x, y: hit.y, z: hit.z })
    if (p.x < 0 || p.x > this.interior.length_mm || p.y < 0 || p.y > this.interior.width_mm) {
      return null
    }
    return { x: p.x, y: p.y, z: 0 }
  }

  /**
   * 屏幕点 -> 「箱子**底面**所在水平面」上的 cargo 坐标。
   *
   * 为什么不能沿用 `rayPointOnPlane('z', ...)`：那个平面过箱体**几何中心**。
   * 拖一件 800 mm 高的货时，光标命中的是"中心高度那一层"，而用户判断有没有
   * 放上去，看的是**箱底**与下方顶面是否贴合。两者隔着半个箱高，斜视角下
   * 正好差出几十到上百毫米——用户觉得"就放在它正上方"，实际箱底压在边上，
   * 于是被判"支撑不足"。
   *
   * 以箱底为基准平面后，光标点就是**箱底**的落点：用户指哪，箱底就落在哪，
   * 叠二层时看到的位置与判定用的位置是同一个点。
   */
  rayPointOnBasePlane(box: Placement3D,
                      e: { clientX: number; clientY: number }): { x: number; y: number; z: number } | null {
    this.setRayFromEvent(e)
    const n = new THREE.Vector3(0, 1, 0)
    if (Math.abs(this.raycaster.ray.direction.dot(n)) < 0.08) return null
    // cargo 的 y 轴映射到 world 的 z 轴；箱底在 cargo 坐标里就是 z。
    const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(
      n, new THREE.Vector3(0, box.z, 0))
    const hit = new THREE.Vector3()
    if (!this.raycaster.ray.intersectPlane(plane, hit)) return null
    return toCargoPoint({ x: hit.x, y: hit.y, z: hit.z })
  }

  /** 某件货**顶面中心**投影到屏幕的像素坐标（叠放落点定位用）。 */
  projectCargoTopCenter(c: Placement3D): { x: number; y: number } | null {
    const rect = this.renderer.domElement.getBoundingClientRect()
    const s = this.projectToScreen(
      new THREE.Vector3(c.x + c.length_mm / 2, c.z + c.height_mm, c.y + c.width_mm / 2), rect)
    return s ? { x: s.x, y: s.y } : null
  }

  /** 拖入预览：半透明蓝箱跟随鼠标，合法/非法只换颜色，不改位置。 */
  setGhost(box: (GhostBox & { legal?: boolean | null }) | null) {
    this.clearGroup(this.ghostGroup)
    if (!box) return
    const color = box.legal === false ? 0xd93025 : box.legal === true ? 0x1e9e5a : 0x1677ff
    const geo = new THREE.BoxGeometry(box.length_mm, box.height_mm, box.width_mm)
    const mat = new THREE.MeshStandardMaterial({
      color, transparent: true, opacity: 0.42, depthWrite: false,
    })
    const mesh = new THREE.Mesh(geo, mat)
    mesh.position.set(box.x + box.length_mm / 2, box.z + box.height_mm / 2,
                      box.y + box.width_mm / 2)
    mesh.renderOrder = 500
    this.ghostGroup.add(mesh)
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.95 }))
    edges.position.copy(mesh.position)
    edges.renderOrder = 501
    this.ghostGroup.add(edges)
  }

  clearGhost() {
    this.clearGroup(this.ghostGroup)
  }

  /** 当前会话是否已经有手柄（供组件判断是否要拦截 pointerdown）。 */
  get hasHandles() {
    return this.handleAxis.children.length > 0
  }

  // -- 几何一致性调试叠层（§七 可视化辅助） --------------------------------

  /**
   * 打开/关闭某件货的几何调试叠层。
   *
   * 叠层刻意用不同颜色区分「业务/碰撞边界」和「视觉模型边界」：
   *  · 青绿实线框 = 业务包围盒（同时就是碰撞包围盒，单一来源 worldBounds）
   *  · 洋红细线框 = Mesh 世界包围盒（three 按实际变换算出来的真实占位）
   *    → 完全重合时只能看到洋红线；看到两层错开就是「视觉 ≠ 业务」
   *  · 橙色球 + 三条短轴 = 业务原点（包围盒底部基准角，不是几何中心）
   *  · 蓝色球 = 业务中心（应正好落在青绿框正中）
   *  · 半透明红块 = 与邻居的重叠体积（没有重叠就不画）
   *  · 顶部文字 = 与最近邻居的间隙 / 重叠量
   */
  setGeometryDebugOverlay(cargoId: string | null) {
    this.debugCargoId = cargoId
    this.rebuildDebugOverlay()
  }

  private rebuildDebugOverlay() {
    this.clearGroup(this.debugGroup)
    const id = this.debugCargoId
    if (!id) return
    const p = this.placements.find((x) => x.cargo_id === id)
    if (!p) return

    const wb = worldBounds(p)
    const mid = {
      x: (wb.x0 + wb.x1) / 2, y: (wb.y0 + wb.y1) / 2, z: (wb.z0 + wb.z1) / 2,
    }

    // 1) 业务 / 碰撞包围盒
    this.debugEdges(wb, 0x0FA97A, { depthTest: true, order: 600 })
    // 2) 视觉 Mesh 包围盒（永远画在最上层，便于看出两层是否错开）
    const mesh = this.meshById.get(id)
    if (mesh) {
      mesh.updateWorldMatrix(true, false)
      const b = new THREE.Box3().setFromObject(mesh)
      this.debugEdges(
        { x0: b.min.x, y0: b.min.y, z0: b.min.z, x1: b.max.x, y1: b.max.y, z1: b.max.z },
        0xE0218A, { depthTest: false, order: 601 },
      )
    }

    // 3) 业务原点：底部基准角（这就是 Plan 里 x/y/z 指向的那个点）
    const origin = new THREE.Vector3(wb.x0, wb.y0, wb.z0)
    this.debugDot(origin, 0xF76B1C, 26)
    this.debugArrowLabels(origin)
    // 4) 业务中心
    this.debugDot(new THREE.Vector3(mid.x, mid.y, mid.z), 0x2E7DFF, 22)
    // 5) 底部基准面
    const plane = new THREE.Mesh(
      new THREE.PlaneGeometry(wb.x1 - wb.x0, wb.z1 - wb.z0),
      new THREE.MeshBasicMaterial({
        color: 0x0FA97A, transparent: true, opacity: 0.13,
        side: THREE.DoubleSide, depthWrite: false,
      }),
    )
    plane.rotation.x = -Math.PI / 2
    plane.position.set(mid.x, wb.y0 + 0.8, mid.z)
    plane.renderOrder = 599
    this.debugGroup.add(plane)

    // 6) 与邻居的重叠体积 + 7) 最近间隙文字
    const others = this.placements.filter((x) => x.cargo_id !== id)
    for (const o of others) {
      if (relationBetween(p, o).relation !== 'overlap') continue
      const ob = worldBounds(o)
      this.debugSolid({
        x0: Math.max(wb.x0, ob.x0), y0: Math.max(wb.y0, ob.y0), z0: Math.max(wb.z0, ob.z0),
        x1: Math.min(wb.x1, ob.x1), y1: Math.min(wb.y1, ob.y1), z1: Math.min(wb.z1, ob.z1),
      }, 0xEA1B22)
    }
    const near = nearestNeighbor(p, others)
    const penetration = Math.min(near.overlap.dx, near.overlap.dy, near.overlap.dz)
    const nearText = near.relation === 'none' ? '无邻居'
      : near.relation === 'overlap' ? `重叠 ${Math.round(penetration)}mm → ${near.cargoId ?? ''}`
        : near.relation === 'touch' ? `接触 ${near.cargoId ?? ''}`
          : `间隙 ${Math.round(near.gapMm)}mm → ${near.cargoId ?? ''}`
    this.debugGroup.add(this.debugLabel(nearText, 0x1A2230,
      new THREE.Vector3(mid.x, wb.y1 + 220, mid.z), 34))
  }

  /** 三轴局部短线 + X/Y/Z 标记（业务原点处的朝向提示）。 */
  private debugArrowLabels(origin: THREE.Vector3) {
    const L = 420
    const axes: Array<[THREE.Vector3, number, string]> = [
      [new THREE.Vector3(1, 0, 0), 0xE5484D, 'X'],
      [new THREE.Vector3(0, 1, 0), 0x30A46C, 'Y'],
      [new THREE.Vector3(0, 0, 1), 0x0091FF, 'Z'],
    ]
    for (const [dir, color, name] of axes) {
      const end = origin.clone().add(dir.clone().multiplyScalar(L))
      const g = new THREE.BufferGeometry().setFromPoints([origin, end])
      const line = new THREE.Line(g, new THREE.LineBasicMaterial({
        color, depthTest: false, transparent: true, opacity: 0.95,
      }))
      line.renderOrder = 602
      this.debugGroup.add(line)
      this.debugGroup.add(this.debugLabel(name, color,
        end.clone().add(dir.clone().multiplyScalar(90)), 30))
    }
  }

  private debugEdges(
    b: { x0: number; y0: number; z0: number; x1: number; y1: number; z1: number },
    color: number, o: { depthTest: boolean; order: number },
  ) {
    const geo = new THREE.BoxGeometry(
      Math.max(0.001, b.x1 - b.x0), Math.max(0.001, b.y1 - b.y0),
      Math.max(0.001, b.z1 - b.z0))
    const edge = new THREE.LineSegments(
      new THREE.EdgesGeometry(geo),
      new THREE.LineBasicMaterial({
        color, depthTest: o.depthTest, transparent: true, opacity: 0.95,
      }),
    )
    edge.position.set((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2, (b.z0 + b.z1) / 2)
    edge.renderOrder = o.order
    this.debugGroup.add(edge)
  }

  private debugSolid(
    b: { x0: number; y0: number; z0: number; x1: number; y1: number; z1: number },
    color: number,
  ) {
    const sx = b.x1 - b.x0, sy = b.y1 - b.y0, sz = b.z1 - b.z0
    if (sx <= 0.5 || sy <= 0.5 || sz <= 0.5) return
    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(sx, sy, sz),
      new THREE.MeshBasicMaterial({
        color, transparent: true, opacity: 0.32, depthWrite: false,
      }),
    )
    mesh.position.set((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2, (b.z0 + b.z1) / 2)
    mesh.renderOrder = 603
    this.debugGroup.add(mesh)
  }

  private debugDot(at: THREE.Vector3, color: number, r: number) {
    const dot = new THREE.Mesh(
      new THREE.SphereGeometry(r, 16, 12),
      new THREE.MeshBasicMaterial({ color, depthTest: false }),
    )
    dot.position.copy(at)
    dot.renderOrder = 604
    this.debugGroup.add(dot)
  }

  /** 画布贴图文字。只在调试叠层里用，尺寸按世界单位给。 */
  private debugLabel(text: string, color: number, at: THREE.Vector3, size: number) {
    const pad = 8
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d')
    const font = '600 44px ui-sans-serif, system-ui, "Microsoft YaHei", sans-serif'
    if (ctx) {
      ctx.font = font
      canvas.width = Math.ceil(ctx.measureText(text).width) + pad * 2
      canvas.height = 64
    }
    const c2 = canvas.getContext('2d')
    if (c2) {
      c2.font = font
      c2.fillStyle = 'rgba(255,255,255,0.92)'
      c2.fillRect(0, 0, canvas.width, canvas.height)
      c2.fillStyle = `#${color.toString(16).padStart(6, '0')}`
      c2.textBaseline = 'middle'
      c2.fillText(text, pad, canvas.height / 2)
    }
    const tex = new THREE.CanvasTexture(canvas)
    tex.needsUpdate = true
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
      map: tex, depthTest: false, transparent: true,
    }))
    const aspect = canvas.width / Math.max(1, canvas.height)
    sprite.scale.set(size * aspect, size, 1)
    sprite.position.copy(at)
    sprite.renderOrder = 605
    return sprite
  }

  /**
   * 几何一致性调试：把"业务数字"和"这个 Mesh 真实占的地方"并排交出去。
   *
   * 只读，不参与渲染决策。存在的意义是：当有人问"为什么 800 高的箱子在
   * 805 的位置看着压住了"，可以一次性看到业务包围盒、Mesh 本地尺寸、世界
   * 中心、世界包围盒、缩放，而不是靠截图目测。
   */
  debugGeometry(cargoId: string) {
    const mesh = this.meshById.get(cargoId)
    const p = this.placements.find((x) => x.cargo_id === cargoId)
    if (!mesh || !p) return null
    const params = (mesh.geometry as THREE.BoxGeometry).parameters
    mesh.updateWorldMatrix(true, false)
    const box = new THREE.Box3().setFromObject(mesh)
    return {
      cargoId,
      business: {
        x: p.x, y: p.y, z: p.z,
        length_mm: p.length_mm, width_mm: p.width_mm, height_mm: p.height_mm,
        rotated: Boolean(p.rotated),
      },
      declared: declaredSize(p),
      meshLocal: { w: params.width, h: params.height, d: params.depth },
      meshWorldPos: { x: mesh.position.x, y: mesh.position.y, z: mesh.position.z },
      meshScale: { x: mesh.scale.x, y: mesh.scale.y, z: mesh.scale.z },
      bboxWorld: {
        min: { x: box.min.x, y: box.min.y, z: box.min.z },
        max: { x: box.max.x, y: box.max.y, z: box.max.z },
      },
      businessBounds: businessBounds(p),
      mmPerWorldUnit: MM_PER_WORLD_UNIT,
    }
  }

  /** 选中货物的世界包围盒（调试叠层与几何测试共用同一个来源）。 */
  worldBoxOf(cargoId: string) {
    const mesh = this.meshById.get(cargoId)
    if (!mesh) return null
    mesh.updateWorldMatrix(true, false)
    const box = new THREE.Box3().setFromObject(mesh)
    return { min: box.min.clone(), max: box.max.clone() }
  }

  private resize() {
    const w = this.host.clientWidth || 800
    const h = this.host.clientHeight || 500
    this.renderer.setSize(w, h, false)
    this.camera.aspect = w / h
    this.camera.updateProjectionMatrix()
  }

  private loop = () => {
    if (this.disposed) return
    this.controls.update()
    // 标签按相机距离换算世界尺寸，保证屏幕字号恒定（相机怎么推拉都不变）。
    this.updateLabelScales()
    // 相机动了才重排（节流 120ms）：静止时零成本，拖动时标签不会互相压字。
    this.maybeRelayoutLabels()
    this.renderer.render(this.scene, this.camera)
    this.raf = requestAnimationFrame(this.loop)
  }

  dispose() {
    this.disposed = true
    cancelAnimationFrame(this.raf)
    this.highlightTweens.forEach((h) => h.cancel())
    this.highlightTweens.clear()
    this.cancelPoseTweens()
    this.resizeObserver?.disconnect()
    this.renderer.domElement.removeEventListener('pointermove', this.handlePointerMove)
    this.renderer.domElement.removeEventListener('pointerdown', this.handlePointerDown)
    window.removeEventListener('pointerup', this.handlePointerUp)
    window.removeEventListener('pointercancel', this.handlePointerUp)
    window.removeEventListener('pointerup', this.onWindowRelease)
    window.removeEventListener('pointercancel', this.onWindowRelease)
    window.removeEventListener('blur', this.onWindowRelease)
    this.renderer.domElement.removeEventListener('dblclick', this.onDoubleClick)
    this.controls.dispose()
    // V3.7 groups are added to the scene, but clearing them explicitly keeps a
    // hot-reload from leaving orphan geometries behind.
    this.clearGroup(this.handles)
    this.clearGroup(this.handleAxis)
    this.clearGroup(this.ghostGroup)
    this.clearGroup(this.debugGroup)
    this.clearGroup(this.labelGroup)
    this.clearGroup(this.visualAidGroup)
    this.clearGroup(this.screenLandingGroup)
    this.clearGroup(this.recommendedGhostGroup)
    this.labelById.clear()
    this.labelOffsetPx.clear()
    this.scene.traverse((o) => {
      const m = o as THREE.Mesh
      // Sprite 的 geometry 是 three 共享单例，不能在这里 dispose（F1 所有权审计）。
      if (m.geometry && (o as unknown as { isSprite?: boolean }).isSprite !== true) m.geometry.dispose()
      const mat = m.material as THREE.Material | THREE.Material[]
      if (mat) (Array.isArray(mat) ? mat : [mat]).forEach((x) => x.dispose())
    })
    this.renderer.dispose()
    if (this.renderer.domElement.parentElement === this.host) {
      this.host.removeChild(this.renderer.domElement)
    }
  }
}

/** 像素点 p 到线段 ab 的垂直距离（屏幕空间）。 */
function pointToSegmentPx(
  a: { x: number; y: number }, b: { x: number; y: number }, p: { x: number; y: number },
) {
  const vx = b.x - a.x
  const vy = b.y - a.y
  const len2 = vx * vx + vy * vy
  if (len2 < 1e-9) return Math.hypot(p.x - a.x, p.y - a.y)
  const t = Math.max(0, Math.min(1, ((p.x - a.x) * vx + (p.y - a.y) * vy) / len2))
  return Math.hypot(p.x - (a.x + vx * t), p.y - (a.y + vy * t))
}
