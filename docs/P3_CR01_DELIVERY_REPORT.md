# CR-01 / P3-V 综合交付报告

日期：2026-12-24 · 仓库：Simple Packing Fusion（独立源码仓库，非安装包）
范围：CR-01（Rule Center V2 + Composite Loading Unit）与 P3-V（动态视觉与交互专项验收），
在 P1–P5 基础上连续推进；隔离验证实例 `127.0.0.1:8012`；8000 生产基线未启动、未修改。

## 1. 交付摘要

| 交付域 | 内容 | 状态 |
| --- | --- | --- |
| CR-01 A · Rule Center V2 | 6 域 / 4 效力 / 5 态生命周期 / 冲突检测 / 确定性快照 / 3+1 类输出 / 经验知识库 / 案例建议 / 32 条目录 / API / 前端页面 | `VERIFIED` |
| CR-01 B · Composite Loading Unit | 三级模型 / 批量逐件实例 / 4×3 多层余量保留 / 整体与单件操作 / 展开拆分重组 / V351 计划桥接 / 铸件木箱场景 / API / 工作台 | `VERIFIED` |
| CR-01 C · 前端交互 | 「组合装柜工作台」与「规则中心 V2」页面；批量录入、建组、三维选中/拖拽、预览/提交、铸件评估；经验 HARD 拒绝演示 | `VERIFIED` |
| CR-01 D · 文档 | `RULE_CENTER_V2.md`、`RULE_CATALOG.md`、`EXPERT_KNOWLEDGE_GUIDE.md`、`COMPOSITE_LOADING_UNIT.md`、`COMPOSITE_API.md`、`SOLVER_VALIDATOR_INTEGRATION.md`；ARCHITECTURE/API/CHANGELOG/ROADMAP/TESTING/README/来源映射/证据索引 | 完成 |
| P3-V · Motion Design System | 统一 tokens/缓动/状态转换/反馈表；三维交互与状态动效；页面/面板过渡；减少动态效果双路径；探针与 FPS 采样；真实浏览器验证 | `VERIFIED` |

## 2. 红线与约束合规

- **8000 生产基线**：未启动、未访问、未修改；全部验证在隔离 `scripts/run_local.py --port 8012
  --data-dir ./local-data --experimental` 上进行。
- **不重启、不覆盖、不破坏**：既有 P1–P5 代码与测试保留；新增能力为独立模块 + 接线；
  受保护核心语义文件（`validator.py`、`n_layer.py`、`v351_plan_lifecycle.py`、
  `plan_authority.py`、`parse_anchor.py`、既有 `routes.py` 语义）**未修改**。
- **只读源项目**：四个内部只读源仓库（不随本仓库分发）
  未做任何写操作（无 reset/clean/stash）；未复制 `accounts.e2e.json`；CR-01/P3-V 代码为本仓库新写。
- **数据**：仅使用合成数据与隔离 `local-data`；不写生产 DB/storage/.env/客户数据；不提交凭据
  （E2E 账号仅由环境变量 `PW_USER/PW_PASSWORD` 注入，日志已脱敏）。
- **许可证**：未授权，不选择 MIT/Apache 等许可证；保持 `UNVERIFIED`/保留所有权利。
- **证据等级**：只用 `VERIFIED` / `REPORT_RECORDED` / `UNVERIFIED` / `BLOCKED`；未验证项不写成
  已验证。
- **不造假**：`test_v351_report_ignores_caller_supplied_db` 通过显式 `anchor_policy="legacy"`
  修正根因，未修改断言；缺失样本仍为 `xfail`。

## 3. 关键实现对照

### 3.1 Rule Center V2（CR-01 A）
- 六大域：`cargo_properties`、`stacking_load_bearing`、`weight_balance`、`spatial_geometry`、
  `loading_operations`、`customer_expert_knowledge`。
- 四级效力 HARD/CONDITIONAL/SOFT/ADVISORY；五态 DRAFT/PROPOSED/VALIDATED/APPROVED/DEPRECATED，
  `ALLOWED_TRANSITIONS` + 证据/验证守卫；HARD 不可跳步批准（422 `RULE_REQUIRES_VALIDATION`）。
- 元数据/来源/生效窗口/覆盖策略/`implementation_status` 全量暴露；版本 append-only。
- 冲突：同 `(cargo_id, effect_key)` 两条 HARD 不同值 → `CONFLICT` + `HARD_RULE_CONFLICT`，
  冲突规则从输出剔除。
- 输出：`hard_constraints` / `conditional_requirements` / `optimization_objectives` /
  `advisory_messages` + `unknowns`（`STACKABILITY_UNKNOWN`、`TOP_LOAD_UNKNOWN`、
  `PRECONDITION_EVIDENCE_MISSING`、`RULE_PARAMETER_UNRESOLVED`）+ `conflicts`。
- 确定性 `snapshot_hash`（`rc2.snapshot.v1`），支持持久化与按 id 读取；两次相同评估哈希一致
  （浏览器实测）。
- 经验知识库：仅 SOFT/ADVISORY；HARD/CONDITIONAL 声明/提升 422 `EXPERT_CANNOT_BE_HARD`；
  APPROVED 需证据/成功案例（422 `EXPERT_EVIDENCE_REQUIRED`）；已批准经验仅 advisory；案例仅生成
  `PENDING_REVIEW` 建议（`rules_created=0`），不写 `rc2_rules`。
- 目录：32 条（IMPLEMENTED 12 / PARTIAL 10 / CATALOG_ONLY 10；初始 APPROVED 12 / PROPOSED 20），
  如实标注实现状态。

### 3.2 Composite Loading Unit（CR-01 B）
- 三级模型：`CargoType` → `CompositeBatch`/`CargoInstance`（逐件唯一 `cargo_id`，扩容续号）→
  `CompositeUnit`/`CompositeUnitVersion`/`CompositeOperation`。
- 三态组合：`SKU_BATCH`（仅输入层）/`VIRTUAL_GROUP`/`UNITIZED_LOAD`（外廓、毛重、单一实体、
  拒绝 SPLIT/EXPAND）。
- 4×3 多层布局，余量保留（`KEEP_AS_PARTIAL_LAYER`）：30 件 → 3 层余 6（z=500）、envelope
  1200×1200×750；50 件 → 5 层余 2、高 1250；26 件余 2。
- 操作：MOVE/LIFT（仅 origin，相对位置不变）、ROTATE（刚体，成对距离保持；UNITIZED 90° 交换
  外廓）、SINGLE_ADJUST（重叠 422 零写入）、SPLIT/EXPAND（detached 世界坐标 + 释放实例）、
  recombine（新 id v1 + 旧 SUPERSEDED）。
- 并发/幂等/零写入：`operation_id` 必填；同 op 同请求重放 `idempotent_replay=true`；同 op 异请求
  409 `OPERATION_ID_CONFLICT`；`expected_hash` 不符 409 `COMPOSITE_HASH_MISMATCH`；非 ACTIVE
  409；预览零写入；提交追加版本+操作行；异常整体回滚。
- V351 桥接：`plan_id` + `expected_plan_hash`（缺 422、不符 409 `PLAN_HASH_STALE`、归档 409）；
  `per_bin[slot].coords` 写世界坐标 + `composite_units` 元数据；`plan_authority.validate_snapshot`
  独立校验；`lifecycle.retarget` 事务内 append-only DRAFT 版本（`operation_id="CMP:<op>"`）。
- 铸件木箱场景：缺证据 `UNKNOWN_REQUIRES_EVIDENCE`（规则中心 unknowns 含 `TOP_LOAD_UNKNOWN`）；
  证据完整后独立复算：10 箱 65kg/100kg → `FEASIBLE_INDEPENDENT_RECOMPUTE`（margin 35，面积 OK，
  命中 `RC2-STACK-003`）；20 箱 130kg → `VIOLATION_TOP_LOAD_EXCEEDED`（margin -30）。

### 3.3 前端页面（CR-01 C）
- `CompositeWorkbenchPage`：批量建档/录入、4×3 建组（余量提示）、三维视口（Three.js）、
  操作预览/提交（幂等号、待提交标记、版本与哈希）、成员清单、铸件场景（建示例类型/评估/
  写入承载证据复算）。
- `RuleCenterV2Page`：统计卡片、六域 tab 规则表（效力/生命周期/实现状态/来源）、评估台
  （JSON 输入、不落库/保存快照、UNKNOWN/冲突展示）、经验知识库（创建 DRAFT、尝试提升 HARD
  显示 `预期拒绝 → EXPERT_CANNOT_BE_HARD`、提升 SOFT 成功）。
- 导航：`App.tsx` 增加「组合装柜工作台」「规则中心 V2」菜单项与页面过渡容器。

### 3.4 P3-V 动态视觉与交互验收对照
1. **统一 Motion Design System**：`motion.ts` 定义 `MOTION_DURATION`（0/120/200/320/480/640ms）、
   `MOTION_EASING`（standard/decelerate/accelerate/emphasized/linear）、`FEEDBACK_TABLE`（11 态）、
   `STATE_TRANSITIONS` 矩阵；组件不自行计时。
2. **三维选中/悬停/拖拽/旋转/重力落位连贯反馈**：CompositeSceneEngine 高亮 scale/emissive
   tween（hover 120ms、select 200ms）、变换/旋转 320ms emphasized、重力 480ms decelerate；
   LoadingWorkbench3D 通过探针记录 hover/select/drag/gravity/turn。
3. **求解/场景加载/校验/异常动态反馈**：状态胶囊覆盖 idle/loading/validating/solving/success/
   error（spf-pulse/spf-pop/spf-shake）；组合视口 loading 骨架；提交走 validating→solving→
   success 并在浏览器 `feedbackLog` 实测出现。
4. **面板切换与布局过渡**：`.page-transition`（spf-page-in 320ms）、`.panel-transition`
   （spf-panel-in 200ms + 24ms 阶梯延迟）；真实浏览器计算样式实测 `spf-page-in`/`spf-panel-in`。
5. **整体移动保持相对位置**：浏览器 50 件拖拽/整体 X+100/抬升 +300/重力落位全成员偏移
   `maxDeviation=0`；后端测试 MOVE local 不变、ROTATE 刚体距离保持。
6. **动效不重建引擎/不漂移/不丢状态**：`engineInitCount=1`、`engineDisposeCount=0`、
   `rebuildsDuringMotion=0`、`stateLossEvents=0`；拖拽仅改渲染层，松手归位后等服务器预览；
   初始挂载不产生空 tween（清理了未变化网格的 tween 与初始 emissiveIntensity 导致的冗余 tween）。
7. **60 FPS 目标**：真实 Chromium 50 件 4×3 场景 `sampleFps(1500, 50)` = **60.2 FPS**（91 帧 /
   1511ms，`meets60fpsTarget=true`）；设备 HeadlessChrome/153（Windows）、8 逻辑核、1440×900、
   DPR 1；记录于证据 JSON 与 `MOTION_DESIGN_SYSTEM.md` §6.1。
8. **减少动态效果**：系统 `prefers-reduced-motion: reduce` 实测时长 0ms、`tweenStarts=0`、
   activeTweens=0 且状态仍正确应用并记录；应用内 `data-v3-reduce-motion="1"` 切换 0ms↔320ms 实测。
9. **真实浏览器交互测试**：Playwright/Chromium 4 项（新增 3 + 既有 1）全通过；证据 JSON/截图/
   日志归档于 `reports/evidence/`；非仅凭 CSS/组件存在判定。

## 4. 验证矩阵（实际结果）

| 验证 | 命令（摘要） | 结果 | 证据 |
| --- | --- | --- | --- |
| 后端 CR-01 定向 | `PYTEST_KEEP_TMP=1 pytest tests/test_cr01_rule_center_v2.py tests/test_cr01_composite_unit.py -q` | **20 passed, 1 warning in 21.60s**（exit 0） | `cr01-backend-tests.log` |
| 后端全量 | `PYTEST_KEEP_TMP=1 pytest tests -q` | **1292 passed, 48 skipped, 178 xfailed, 8 warnings in 826.08s**（exit 0；含 20 项 CR-01 新增，较基线 1272 增 20） | `backend-pytest-full.log`、`backend-pytest-baseline.log` |
| 前端类型检查 | `npx tsc -b` | 通过（exit 0） | `frontend-checks.log` |
| 前端单测 | `npm test` | **436 pass / 0 fail**（含 motion.test.ts 9 项） | `frontend-checks.log` |
| 前端构建 | `npm run build` | 成功（仅既有 chunk 体积提示） | `frontend-checks.log` |
| 浏览器 E2E | `PW_USER=… PW_PASSWORD=… npx playwright test`（8012） | **4 passed (55.9s)**（exit 0） | `p3v-e2e-browser.log` |
| 浏览器 FPS/不变量 | 由 E2E 写入 | 60.2 FPS@50 件；engineInit=1、rebuildsDuringMotion=0、偏移 0 | `cr01-p3v-composite-browser-evidence.json` |
| 减少动效 E2E | 同上（系统 reduce） | 时长 0ms、tweenStarts=0、状态保留 | `cr01-p3v-reduced-motion-evidence.json` |
| 规则中心 E2E | 同上 | 6 tab、CONDITIONAL+UNKNOWN、哈希确定性、经验 HARD 422 | `cr01-rule-v2-browser-evidence.json` |

> 截图：`cr01-composite-group-50.png`、`cr01-composite-gravity-preview.png`、
> `cr01-composite-after-commit.png`、`cr01-composite-reduced-motion.png`、`cr01-rule-center-v2.png`。

## 5. 新增/修改文件清单

**新增（后端）**
- `backend/app/models/rule_v2.py`
- `backend/app/services/rule_v2/{__init__,catalog,engine,knowledge,report}.py`
- `backend/app/services/composite/{__init__,service,plan_bridge}.py`
- `backend/app/api/{rule_v2,composite}.py`
- `backend/tests/test_cr01_rule_center_v2.py`（8 项）、`backend/tests/test_cr01_composite_unit.py`（12 项）

**新增（前端）**
- `frontend/src/design/{motion.ts,motion.css}`
- `frontend/src/components/motion/MotionStatusPill.tsx`
- `frontend/src/components/composite/CompositeViewport3D.tsx`
- `frontend/src/pages/{CompositeWorkbenchPage,RuleCenterV2Page}.tsx`
- `frontend/src/api/{composite.ts,ruleV2.ts}`
- `frontend/tests/motion.test.ts`（9 项）
- `frontend/e2e/cr01-composite-motion.spec.ts`（3 项）

**修改（仅接线）**
- `backend/app/main.py`（导入并挂载新路由到 `FORMAL_ROUTERS`）、`backend/app/models/__init__.py`（注册模型）
- `frontend/src/main.tsx`（安装 motion 环境）、`frontend/src/App.tsx`（导航、路由、页面过渡）
- `frontend/src/components/loading3d/LoadingWorkbench3D.tsx`（探针/反馈接线）
- `frontend/src/pages/{SimplePacking,HybridLabPage}.tsx`（状态胶囊接线）

**新增/更新（文档）**
- 新增：`docs/RULE_CENTER_V2.md`、`docs/RULE_CATALOG.md`、`docs/EXPERT_KNOWLEDGE_GUIDE.md`、
  `docs/COMPOSITE_LOADING_UNIT.md`、`docs/COMPOSITE_API.md`、`docs/SOLVER_VALIDATOR_INTEGRATION.md`、
  `docs/MOTION_DESIGN_SYSTEM.md`、`docs/P3_CR01_DELIVERY_REPORT.md`
- 更新：`docs/ARCHITECTURE.md`、`docs/API.md`、`docs/CHANGELOG.md`、`docs/ROADMAP.md`、
  `docs/TESTING.md`、`docs/architecture/SOURCE_PROVENANCE.md`、`README.md`、`reports/evidence/README.md`
- 证据：`reports/evidence/{cr01-backend-tests.log,frontend-checks.log,p3v-e2e-browser.log,
  backend-pytest-full.log,cr01-*.json,cr01-*.png}`

## 6. 诚实限制与后续

- Rule Center V2 目前是**约束编译与治理层**，未替换既有求解器内部规则路径（避免改变受保护
  核心语义）；32 条目录中 12 条 `IMPLEMENTED`，其余 10 `PARTIAL`/10 `CATALOG_ONLY` 尚未执行，
  API/前端/文档均如实标注。后续接入求解器需独立评审与回归。
- 组合单元：单件仅支持局部平移与 90° 倍数旋转；`UNITIZED_LOAD` 不支持 SPLIT/EXPAND；
  `UNPLACE` 为状态占位语义；工作台尚未提供 SPLIT/EXPAND 的独立提交按钮（后端 API 与测试
  已覆盖全生命周期），展开按钮仅预览。
- 铸件木箱场景的承压面积按轴对齐矩形包络估算，不做结构工程级偏心/局部屈曲分析，恒
  `is_authoritative=false`。
- FPS 样本来自本机 headless Chromium（SwiftShader/软件渲染路径可能不同于真实 GPU 桌面浏览器）
  的 50 件普通场景；已记录设备与规模，未覆盖低端设备/超大场景（>200 件），后续可归档更多
  基准。
- 真实浏览器验证需要隔离 8012 实例与本地账号（不入库），CI 中默认不运行需凭据的 E2E；
  无凭据时用例 `skip` 而非伪造通过。
- 后端全量耗时约 14 分钟且本地 `.pytest_tmp/` 会累积，建议使用 `PYTEST_KEEP_TMP=1` 并按需
  清理；不影响仓库内容（已 gitignore）。
- 许可证仍未选定（`UNVERIFIED`），对外分发前需完成审查与授权。
