# P3.1 交付报告：人工自由摆放、屏幕 Gizmo 收敛与组合交接

日期：2026-12-24 · 仓库：Simple Packing Fusion（源码仓库）
范围：P3.1 产品收敛与工作台闭环，承接 CR-01 / P3-V（见 `docs/P3_CR01_DELIVERY_REPORT.md`）。
隔离验证实例 `127.0.0.1:8012`（`local-data`）；8000 生产基线未启动、未修改。

## 1. 交付摘要

| 交付域 | 内容 | 状态 |
| --- | --- | --- |
| P3.1 A · 操控收敛 | 只保留「屏幕」Gizmo；历史轴向/平面/数值/智能模式仅保留类型与纯函数定义，界面不暴露、不传给 SceneEngine；默认开启屏幕调整 | `VERIFIED` |
| P3.1 B · 人工自由摆放 | 默认搬运模式 = 人工自由摆放；拖动路径与最终位姿判定解耦；松手只校验最终位置（重叠/越界拒绝并回滚），悬停如实标注未支撑 | `VERIFIED` |
| P3.1 C · 共享草稿提交 | 共享三维草稿 → 正式人工方案（V351）的唯一提交入口；预览/提交互斥、结果可见、提交后刷新版本链 head | `VERIFIED` |
| P3.1 D · 组合交接 | 组合编辑器 → 主工作台「组合货物」清单；仅接受 `UNITIZED_LOAD` 单一实体（读写双端过滤），采纳写入待装清单 | `VERIFIED` |
| P3.1 E · 无成员物理组合单元 | 整箱/托盘自身即单一不可分实体时允许 `UNITIZED_LOAD` 空成员创建；仍拒绝 SPLIT/EXPAND；`VIRTUAL_GROUP` 仍要求成员 | `VERIFIED` |
| P3.1 F · 渲染层姿态过渡 | 离散姿态变化在渲染层插值，不改权威坐标；不重建引擎、不丢状态 | `VERIFIED` |
| P3.1 G · 验证与证据 | 单测 + 全量回归 + 6 项真实浏览器 E2E + 截图/JSON/日志归档 | `VERIFIED` |

## 2. 红线与约束合规

- 8000 生产基线、源项目目录、生产 DB/storage/.env 均未触碰；全部验证在隔离 8012 上执行。
- 受保护核心语义（`validator.py`、`n_layer.py`、`v351_plan_lifecycle.py`、`plan_authority.py`、
  `parse_anchor.py`）未修改；新增能力为独立模块 + 接线。
- 组合交接 `localStorage` 草稿仅为跨页面提示，不是权威数据；采纳后仍走 V351 parse-session
  amendment 与 Validator/confirm，服务端按独立 `package_id` 落库。
- 不提交真实账号/密钥；E2E 凭据仅由 `PW_USER`/`PW_PASSWORD` 注入，日志与文档脱敏；
  许可证保持 `UNVERIFIED`，未选择开源许可证。
- 证据等级只用 `VERIFIED` / `REPORT_RECORDED` / `UNVERIFIED` / `BLOCKED`；失败如实保留。

## 3. 关键实现对照

### 3.1 调整方式收敛（`frontend/src/components/loading3d/lab/manipulationModes.ts`）
- `UI_GIZMO_MODES = ['screen']`，`normalizeGizmoMode()` 把任意历史/外部模式收敛为 `screen`
  （`null`/`numeric`/`smart` 保持关闭）。
- Segmented 只暴露「关 / 屏幕」；主工作台默认进入屏幕调整；历史类型、数学定义与状态迁移表
  保留以兼容既有纯函数测试，但不再传给 SceneEngine。
- 单测 `frontend/tests/p31-manip-convergence.test.ts`（4 项）。

### 3.2 人工自由摆放（`frontend/src/components/loading3d/lab/manualFreePlacement.ts`）
- `manualReleaseDecision()` 把路径与最终位置彻底解耦：拖动过程不做中间货物拦截；松手只检查
  最终位姿，返回 `OK` / `OVERLAP` / `OUT_OF_BOUNDS` / `OVERLAP_OUT_OF_BOUNDS` 与中文原因。
- `clampManualPose()` 只夹柜内三轴边界，绝不把 Z 归零；`manualGeometricVerdict()` /
  `manualLanding()` 明确区分「几何合法」与「物理支撑」，悬停 `unsupported=true` 如实显示，
  绝不写成已落定；显式「重力落位」仍走 `gravitySettlePose()` / `settledLanding()`。
- 数值 X/Y/Z 与方向键微调在自由摆放态下同样只受柜体边界夹紧，不被中间货物阻挡。
- `PhysicsLabPanel.tsx` 增加 `data-testid="lab-transport-mode"` / `lab-free-mode` /
  `__labProbe.transportMode()` 只读探针；单测 `frontend/tests/p31-free-placement.test.ts`（6 项）。

### 3.3 共享草稿 → 正式方案提交
- `SimplePacking.tsx` 提供纯函数差异计算与唯一提交入口，预览/提交互斥、结果可见；
  `UnifiedWorkbench.tsx`、`v561/ConfigurableWorkbench.tsx` 在顶部工具栏下方呈现提交条；
  `ManualLoadingPanel.tsx` 在提交后按新版本链 head 刷新。

### 3.4 组合交接与无成员物理单元
- `compositeHandoff.ts` / `CompositeHandoffPanel.tsx` / `p31.css`：读写双端只接受
  `UNITIZED_LOAD`，`VIRTUAL_GROUP` 不得进入交接清单；`localStorage` 按 id 去重覆盖，
  通过 `spf:composite-handoff` 与 `storage` 事件订阅。
- `backend/app/services/composite/service.py`：`UNITIZED_LOAD` 且无 `cargo_ids`/`batch_id`
  时允许空成员创建（整托/整箱自身即单一实体，`member_count=0`、`total_count=1`、校验外廓与
  毛重）；仍拒绝 SPLIT/EXPAND，`VIRTUAL_GROUP` 仍返回 `MEMBERS_REQUIRED`。
- 后端新增 `test_unitized_load_without_members_is_single_entity`；浏览器端验证组合编辑器
  「加入正式装箱工作台」→ 主工作台采纳 → 待装清单出现该物理货物。

### 3.5 渲染层动效
- `SceneEngine.ts` 增加 P3.1 动效层与只读探针：悬停/选中高亮渐变、离散姿态过渡仅改渲染层，
  不写权威坐标；配合 `Motion Design System` 的减少动效双路径。

### 3.6 E2E 兼容修复
- `cr01-composite-motion.spec.ts`：组合编辑器改双栏后滚动高度增加，减少动效用例点击前先
  `scrollIntoViewIfNeeded()`，避免鼠标坐标指向屏幕外。
- `fusion-shell.spec.ts`：P3.1 空态引导文案也含「Cargo Dock」，改为精确匹配面板标题
  「Cargo Dock · 货物工作区」，消除 Playwright 严格模式歧义。
- 新增 `frontend/e2e/p31-workflow.spec.ts`（2 项），固化 P3.1 操控收敛与组合交接闭环。

## 4. 验证矩阵（实际结果）

| 验证 | 命令（摘要） | 结果 | 证据 |
| --- | --- | --- | --- |
| 后端 CR-01/P3.1 定向 | `./.venv/Scripts/python -m pytest tests/test_cr01_composite_unit.py -q` | **13 passed, 1 warning**（含新增空成员单实体用例，exit 0） | `e2e-artifacts/_p31/pytest-cr01.log` |
| 后端全量 | `PYTEST_KEEP_TMP=1 ./.venv/Scripts/python -m pytest tests -q -p no:cacheprovider` | **1293 passed, 48 skipped, 178 xfailed, 8 warnings in 1074.96s**（exit 0；较 CR-01 的 1292 +1） | `e2e-artifacts/_p31/pytest-full-p31.log` |
| 前端类型检查 | `npx tsc -b` | 通过（exit 0） | `e2e-artifacts/_p31/checks-p31-final.log` |
| 前端单测 | `npm test` | **446 pass / 0 fail**（436 + P3.1 新增 10 项） | `e2e-artifacts/_p31/checks-p31-final.log` |
| 前端构建 | `npm run build` | 成功（34.15s，仅既有 chunk 体积提示） | `e2e-artifacts/_p31/checks-p31-final.log` |
| 浏览器 E2E 全量 | `PW_USER=… PW_PASSWORD=… npx playwright test` | **6 passed (1.3m)**（exit 0） | `reports/evidence/p31-e2e-browser.log` |
| P3.1 操控探针 | 同上 | 默认 `transport.mode=free`、`pathCollision=false`、`finalPositionCheck=true`；Gizmo 仅「关/屏幕」、`manipMode=screen` | `reports/evidence/p31-free-placement-browser-evidence.json` |
| P3.1 组合交接 | 同上 | `UNITIZED_LOAD` 0 成员创建、EXPAND 422 拒绝、交接采纳写入待装清单 | `reports/evidence/p31-composite-handoff-browser-evidence.json` |
| 动效不变量（复测） | 同上 | 50 件 **60.5 FPS**（91 帧/1505ms）；`engineInitCount=1`、`rebuildsDuringMotion=0`、`stateLossEvents=0`、偏移 0 | `reports/evidence/cr01-p3v-composite-browser-evidence.json` |
| 业务流扩展验证 | `node e2e-artifacts/_p31/flow6.mjs`（本地临时脚本，不入库） | 虚拟货组 → 单件调整 → 拆分 → 展开 → 重组 → 无成员 UNITIZED_LOAD → MOVE → EXPAND 拒绝 → 交接 → 采纳，全流程通过 | 临时脚本与截图（gitignored） |

> `frontend/e2e-artifacts/_p31/` 下的日志为本机验证产物（gitignored）；跨机器可查的归档证据
> 以 `reports/evidence/` 为准。P3.1 复测同时更新了 `reports/evidence/` 中 CR-01/P3-V 的 JSON
> 与截图（50 件 FPS 由 60.2 变为 60.5），历史 4 passed 日志仍保留于 `p3v-e2e-browser.log`。

## 5. 新增/修改文件清单

**新增（前端）**
- `frontend/src/components/loading3d/lab/manualFreePlacement.ts`（P3.1 释放判定扩展）
- `frontend/src/components/composite/{compositeHandoff.ts,CompositeHandoffPanel.tsx}`
- `frontend/src/design/p31.css`
- `frontend/tests/{p31-free-placement.test.ts,p31-manip-convergence.test.ts}`（6 + 4 项）
- `frontend/e2e/p31-workflow.spec.ts`（2 项）

**修改（后端）**
- `backend/app/services/composite/service.py`（`UNITIZED_LOAD` 允许无成员单一实体）
- `backend/tests/test_cr01_composite_unit.py`（新增第 13 项测试）

**修改（前端）**
- `frontend/src/components/loading3d/lab/{manipulationModes.ts,PhysicsLabPanel.tsx}`、
  `frontend/src/components/loading3d/SceneEngine.ts`
- `frontend/src/pages/{SimplePacking.tsx,CompositeWorkbenchPage.tsx}`、`frontend/src/App.tsx`、
  `frontend/src/main.tsx`
- `frontend/src/components/workstation/{ManualCargoPanel.tsx,UnifiedWorkbench.tsx}`、
  `frontend/src/components/workstation/v561/ConfigurableWorkbench.tsx`、
  `frontend/src/components/manual/ManualLoadingPanel.tsx`
- `frontend/e2e/{cr01-composite-motion.spec.ts,fusion-shell.spec.ts}`

**文档与证据**
- 新增：`docs/P3_1_DELIVERY_REPORT.md`
- 更新：`docs/ROADMAP.md`、`docs/CHANGELOG.md`、`docs/TESTING.md`、
  `reports/evidence/README.md`、`README.md`
- 证据：`reports/evidence/{p31-e2e-browser.log,p31-free-placement-browser-evidence.json,
  p31-composite-handoff-browser-evidence.json,p31-free-mode.png,p31-handoff-adopted.png}`
  及 CR-01/P3-V 证据的 P3.1 复测更新。

## 6. 诚实限制与后续

- 人工自由摆放仅解耦路径碰撞，不改变服务端权威 Validator：`OVERLAP` / `OUT_OF_BOUNDS` 仍由最终位姿
  几何校验拒绝，悬停未支撑如实显示 `NO_SUPPORT`，不伪造落定或顶载证据。
- `UNITIZED_LOAD` 无成员只适用于整箱/托盘自身即单一实体的场景；成员重量/包络校验在空成员时自然
  通过，由 `unitized_spec` 提供外廓与毛重。
- 组合交接清单为跨页面草稿提示（`localStorage`），清浏览器数据会丢失草稿；采纳后的权威数据仍在
  服务端 parse-session 与 V351 方案中。
- `e2e-artifacts/_p31/` 为本机临时业务流脚本与截图（含隔离实例凭据的脚本不入库，且已 gitignore）；
  核心链路已由 `frontend/e2e/p31-workflow.spec.ts` 固化，凭据只通过环境变量注入。
- 许可证仍未选定（`UNVERIFIED`）；FPS 样本来自本机 headless Chromium 50 件场景，未覆盖低端设备与
  >200 件超大场景。
