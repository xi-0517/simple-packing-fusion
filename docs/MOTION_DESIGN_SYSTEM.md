# Motion Design System（P3-V 动态视觉与交互）

> 状态：`VERIFIED`（真实浏览器 E2E 4 项通过；前端单测 436 通过；FPS 样本与截图归档于
> `reports/evidence/`）。实现：`frontend/src/design/motion.ts` + `motion.css`。

## 1. 设计原则

1. **动效只在渲染层**：tween/CSS 动画只改变视觉值（Three.js mesh 位置/缩放/自发光、DOM
   opacity/transform），**永不改写权威坐标、计划状态或场景引擎所有权**。
2. **单一事实源**：所有时长、缓动、状态→反馈映射集中在 `motion.ts`，组件不得自造计时。
3. **不依赖动效传达信息**：状态同时通过文本/颜色/标签/`data-*` 属性表达；开启减少动态效果后
   功能与状态语义完全保留。
4. **不重建引擎、不丢状态**：场景/组合/选择/拖拽/提交等状态变化只触发属性更新与 tween；
   `SceneEngine` / `CompositeSceneEngine` 每个挂载只创建一次。
5. **可度量**：运行时探针 `window.__spfMotion` 记录引擎创建/销毁、tween、交互、反馈状态、
   规范写入与 FPS 样本，供真实浏览器断言而非仅检查 CSS 是否存在。

## 2. Tokens

### 2.1 时长（`MOTION_DURATION`，ms）

| token | 值 | 典型用途 |
| --- | --- | --- |
| `instant` | 0 | 无动画直接应用（减少动效模式统一归 0） |
| `fast` | 120 | hover 抬升、错误抖动、拖拽跟随 |
| `normal` | 200 | 选中、面板进入、状态胶囊过渡 |
| `slow` | 320 | 整体移动/旋转、页面切换、成功脉冲、场景加载 |
| `deliberate` | 480 | 重力落位 |
| `solve` | 640 | 求解/提交中循环脉冲与进度条扫描 |

### 2.2 缓动（`MOTION_EASING`）

| 名称 | 曲线 | 用途 |
| --- | --- | --- |
| `standard` | `cubic-bezier(0.2, 0, 0, 1)` | 默认/悬停/面板 |
| `decelerate` | `cubic-bezier(0, 0, 0.2, 1)` | 进入/落位（先快后慢） |
| `accelerate` | `cubic-bezier(0.4, 0, 1, 1)` | 退出/错误抖动 |
| `emphasized` | `cubic-bezier(0.2, 0, 0, 1.15)` | 选中/旋转/整体变换（允许轻微过冲） |
| `linear` | `linear` | 求解/加载循环脉冲 |

`easingProgress(name, t)` 使用 Newton 迭代求解 cubic-bezier，`createTween` 逐帧插值。

### 2.3 反馈映射（`FEEDBACK_TABLE`）

| 状态 | 时长 | 缓动 | CSS 类 | 反馈 |
| --- | --- | --- | --- | --- |
| `idle` | 200 | standard | `.motion-idle` | 静止，无持续动画 |
| `hover` | 120 | standard | `.motion-hover` | 高亮描边 + 微抬升（渲染层缩放 1.025） |
| `selected` | 200 | emphasized | `.motion-selected` | 聚焦环 + 缩放 1.045 + 自发光 0.55 |
| `dragging` | 120 | decelerate | `.motion-dragging` | 跟随指针平面位移，无累加误差 |
| `rotating` | 320 | emphasized | `.motion-rotating` | 整体/单件姿态插值，成员相对位置不变 |
| `gravity` | 480 | decelerate | `.motion-gravity` | 重力落位到权威 z |
| `loading` | 320 | standard | `.motion-loading` | 场景骨架渐显 + 进度条脉冲 |
| `solving` | 640 | linear | `.motion-solving` | 求解/提交中循环脉冲 |
| `validating` | 200 | standard | `.motion-validating` | 校验/预览扫描条 |
| `success` | 320 | decelerate | `.motion-success` | 绿色确认脉冲（spf-pop） |
| `error` | 120 | accelerate | `.motion-error` | 短促抖动（spf-shake）+ 红色提示 |

### 2.4 状态转换矩阵（`STATE_TRANSITIONS`）

文档化关键链路（节选）：`idle→hover→selected→dragging→selected`、`selected→rotating→selected`、
`dragging→gravity→selected`、`idle→loading→idle`、`idle→solving→validating→success/error`、
`validating→error`、`error→idle`、`success→idle`。前端单测断言矩阵合法性及关键链路存在。

## 3. CSS 层（`motion.css`）

- 页面切换：`.page-transition`（`spf-page-in`，320ms decelerate）应用于 `App.tsx` 每个页面
  容器（`key={page}` 触发进入过渡）。
- 面板过渡：`.panel-transition`（`spf-panel-in`，200ms standard；`:nth-child(2..4)` 以
  `--motion-stagger: 24ms` 递增延迟）。
- 状态胶囊：`MotionStatusPill` 输出 `.motion-status-pill.motion-state-<state>` +
  `data-motion-state/data-motion-duration/data-motion-easing/data-motion-busy`；
  `loading/solving/validating` 带进度条扫描（`spf-scan`），`success` 一次 `spf-pop`，
  `error` 一次 `spf-shake`。
- 场景加载骨架：`.motion-scene-skeleton`（复合视口在 `motionState==='loading'` 时显示
  `data-testid="composite-scene-loading"`）。
- 交互状态类：`.motion-hover/.motion-selected/.motion-dragging/.motion-rotating/.motion-gravity`。
- 减少动态效果（两处覆盖，均 `!important`）：
  - `@media (prefers-reduced-motion: reduce)`；
  - `html[data-v3-reduce-motion="1"]`（应用内开关）。
  两处均把 `--motion-duration-*` 与 `--motion-stagger` 归 0、`--motion-lift-scale: 1`，
  并把元素动画/过渡时长压到 `0.01ms`、循环次数 1。

## 4. 运行时（`motion.ts`）

- `installMotionEnvironment()`（`main.tsx` 启动调用）：同步系统 `matchMedia` 与
  `html[data-v3-reduce-motion]` → 写入 CSS 变量（`motionCssVars`）、监听系统偏好变化与
  `v3:prefschange` 事件、挂载 `window.__spfMotion = motionProbe`。
- `createTween(options)`：渲染层 rAF 插值 + `setTimeout(duration+120ms)` 兜底（后台节流/
  rAF 停止时直接落到终值）；`reducedMotionActive()` 或时长 0 时**同步**应用终值且不创建
  tween（不计入 `tweenStarts`）。返回 `{cancel, finish, active}`。
- `reducedMotionActive()`：`systemPrefersReducedMotion() || appPrefersReducedMotion()`；
  `effectiveDuration(ms)` 在减少动效下返回 0。
- `MotionProbe`（`window.__spfMotion`）：`recordEngineInit/recordEngineDispose/
  recordInteraction/recordFeedback/tweenStarted/tweenEnded/recordCanonicalWrite/
  recordStateLoss/reset/snapshot/sampleFps`。
  - `engineInitCount`、`engineInitsByLabel`、`engineAlive`、`engineDisposeCount`；
  - `rebuildsDuringMotion`：在 `activeTweens > 0` 时创建引擎的计数（必须为 0）；
  - `interactions`（`hover/select/drag-start/drag-end/viewport-drag-commit/member-select/
    member-row-select/...`）、`feedbackLog`、`canonicalWrites`、`stateLossEvents`；
  - `tweenStarts/tweenCompletions/activeTweens/tweensByKind`；
  - `sampleFps(durationMs, cargoCount)`：统计 rAF 帧数，记录 `fps/frames/durationMs/
    cargoCount/targetFps=60/meets60fpsTarget(fps>=58.5)/reducedMotion/device{userAgent,
    hardwareConcurrency,viewport,devicePixelRatio}/recordedAt`。
- `snapshot()` 返回当前全部计数、`reducedMotion`、`effectiveSelectedDuration/
  effectiveTweenDuration`、最近 FPS 样本。

## 5. 组件接入

| 组件 | 接入内容 |
| --- | --- |
| `CompositeViewport3D.tsx`（`CompositeSceneEngine`） | 单引擎实例；`setData` 复用 mesh、位置/旋转变化用 `createTween`（`transform` 320ms emphasized / `gravity-drop` 480ms decelerate）；选中/悬停只动 scale/emissive（`select-pulse` 200ms / `hover-lift` 120ms）；未变化的网格不创建空 tween；拖拽只改渲染层 mesh，`pointerup` 先还原再等服务端预览；`window.__compositeProbe` 暴露 `memberScreenPos/meshPosition/memberIds/canvasRect` |
| `LoadingWorkbench3D.tsx` | 引擎 init/dispose 探针；hover/select/drag/gravity/turn 交互与 feedback 记录；场景宿主 `data-motion-state` |
| `SimplePacking.tsx` / `HybridLabPage.tsx` | 求解状态胶囊（`sp-solve-motion` / `hybrid-solve-motion`）：idle/solving/validating/success/error |
| `CompositeWorkbenchPage.tsx` | `scene-status-pill` 随状态切换（loading/validating/rotating/gravity/solving/success/error/idle）；预览→提交状态链；`data-motion-state` 透传视口 |
| `RuleCenterV2Page.tsx` | `rule-v2-status` 状态胶囊（loading/validating/success/error/idle） |
| `App.tsx` | 页面容器 `.page-transition` + `data-testid="page-<key>"`；卡片/评估台 `.panel-transition` |

## 6. 验证结果（真实 Chromium，隔离 8012）

测试：`frontend/e2e/cr01-composite-motion.spec.ts`（Playwright，真实登录、真实 DOM/WebGL
指针事件；凭据来自 `PW_USER/PW_PASSWORD` 环境变量，未入库）。

### 6.1 场景与设备（要求 7）

| 项 | 值 |
| --- | --- |
| 浏览器 | HeadlessChrome/153.0.0.0（Playwright Chromium 1243），Windows NT 10.0; Win64; x64 |
| 逻辑核数 / DPR | `hardwareConcurrency=8`，`devicePixelRatio=1` |
| 视口 | 1440×900 |
| 货物规模 | 50 件独立货物实例（`E2E-BOX-*`），4×3 多层排布，5 层（最后一层 2 件余量保留），包络 1200×1200×1250 mm，总重 325 kg |
| 场景 | 普通三维组合预览场景（每帧渲染 50 个 Box mesh + 柜体线框 + 地面网格） |
| 采样 | `sampleFps(1500, 50)`：91 帧 / 1511 ms → **60.2 FPS**，`meets60fpsTarget=true`（目标 60，阈值 ≥58.5） |

> 说明：这是单台本机 headless Chromium 的实测样本，不代表所有低配设备；若在低端设备
> 低于阈值，应记录为未达标并优化，而不是降低目标。证据见
> `reports/evidence/cr01-p3v-composite-browser-evidence.json`（`fpsSample.device/cargoCount`）。

### 6.2 交互与动效不变量（要求 2/3/5/6）

真实操作链路：批量录入 50 件 → 创建 4×3 虚拟货组 → 3D 悬停/点击选中 → 3D 拖拽预览 →
整体 X+100 预览 → 整体旋转 90° 预览 → 抬升 +300 预览并提交 v2 → 重力落位预览 → 提交 v3 →
拆分重组（新组合 v1，旧 SUPERSEDED）。

| 指标 | 实测 |
| --- | --- |
| `engineInitCount` / `engineInitsByLabel['composite-scene']` | 1 / 1（整个会话只建一次引擎） |
| `engineDisposeCount` / `engineAlive` | 0 / 1（重组换 `composite_id` 也不重建/不销毁） |
| `rebuildsDuringMotion` | 0（tween 活跃期间从未创建引擎） |
| `stateLossEvents` | 0 |
| `canonicalWrites` | 5（批量录入、建组、2 次提交、重组各 1；预览不计） |
| 反馈状态序列（实测） | `validating → success → loading → idle → rotating → solving → gravity`（均被探针记录） |
| tween 统计 | `transform×236`、`gravity-drop×50`、`select-pulse×1`、`hover-lift×1`、`hover-release×1`；初始挂载 tweenStarts=0 |
| 悬停/选中 | `hover≥1`、`select≥2`；3D 点击后 `data-selected-id` 生效、选中网格 scale>1.02、`selected-member-info` 可见 |
| 拖拽 | `drag-start/drag-end` 记录、`viewport-drag-commit=1`；仅预览（`data-preview=true`、`data-persisted=false`、持久化版本保持 v1）；全组 50 件位移一致（`maxDeviation=0`） |
| 整体 X+100 | 全组 x 精确 +100（`maxDeviation=0`），y/z 变化 0 |
| 旋转 90° | 50 件两两距离最大漂移 0 mm（刚体） |
| 抬升 +300 | 全组上轴精确 +300，局部坐标不变（`maxDeviation=0`） |
| 重力落位 | 从 v2（z=300）落到地面基准，回到初始基准偏差 0（`maxDeviation=0`）；`gravity-drop` tween 50 个 |
| 提交 | 版本 v1→v2→v3，pending 标记消失，banner `data-persisted=true`、`data-preview=false`，通知"已提交" |
| 面板/页面过渡 | `.page-transition` 计算样式 `animationName=spf-page-in`（0.32s）；`.panel-transition` `animationName=spf-panel-in`（0.2s） |
| 状态动画 | loading/solving/validating=`spf-pulse`（0.64s/0.64s/0.2s），success=`spf-pop` 0.32s，error=`spf-shake` 0.12s |

### 6.3 减少动态效果（要求 8）

- **系统偏好**（`test.use({ reducedMotion: 'reduce' })` + 真实 Chromium）：
  - `html[data-v3-system-reduce-motion="1"]`；探针 `reducedMotion=true`、
    `effectiveSelectedDuration=0`、`effectiveTweenDuration=0`；
  - CSS 变量 `--motion-duration-slow` 内联/计算值均为 `0ms`，`--motion-lift-scale=1`；
  - error 状态元素计算 `animationDuration=1e-05s`（即 0.01ms）；
  - 12 件场景中创建组合（tweenStarts=0）、点击选中（实时高亮，无缩放动画）、预览 MOVE X+100
    （`tweenStarts` 仍为 0、`activeTweens=0`，网格立即到达 +100 的权威位置）；
  - 状态仍通过文字/属性表达：`validating/rotating/success` 均写入 `feedbackLog`、`data-motion-state`
    正常更新——**关闭动效不等于丢失状态反馈**。
- **应用内开关**（主流程中写入/移除 `html[data-v3-reduce-motion="1"]` 并派发
  `v3:prefschange`）：开启后 `appReduceMotion=true`、变量 0ms；关闭后恢复 `320ms` 且
  `reducedMotion=false`。

### 6.4 单测与构建

- `frontend/tests/motion.test.ts`（9 项）：时长/缓动 token 单调性；11 个状态反馈表完整；
  转换矩阵合法且含关键链路；easing 边界/单调性；reduced motion 时长归 0 与 liftScale=1；
  CSS 含两处 reduced-motion 覆盖与状态过渡类；无 rAF 环境 tween 同步落终值；probe 计数
  （含 `rebuildsDuringMotion`）；`sampleFps` 结构化返回。
- 全量：`npx tsc -b` 0 错、`npm test` 436 pass / 0 fail、`npm run build` 成功（仅既有 chunk
  体积警告），日志见 `reports/evidence/frontend-checks.log`。
- Playwright 全部 4 项通过（含既有 `fusion-shell.spec.ts`），输出见
  `reports/evidence/p3v-e2e-browser.log`。

## 7. 维护约定

- 新交互必须先在 `FEEDBACK_TABLE`/`STATE_TRANSITIONS` 登记状态，再在组件使用对应
  state/pill，不得绕过探针；涉及 Three.js 的动画只允许在渲染层做 `createTween`/高亮更新，
  不得在动画回调里修改权威状态或重建引擎。
- 新增动画要同时验证 `prefers-reduced-motion: reduce` 与 `html[data-v3-reduce-motion="1"]`
  两条路径。
- 性能样本须注明设备（UA/核数/视口/DPR）、货物规模、布局与采样时长；仅以真实浏览器
  `sampleFps` 数据为准，不使用估算值。
