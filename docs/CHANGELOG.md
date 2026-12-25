# 变更日志

## P3.1 — 人工自由摆放、屏幕 Gizmo 收敛与组合交接

> 承接 CR-01 / P3-V；8000 生产基线与受保护核心语义未触碰；全部验证在隔离 8012 上完成。

- 操控收敛：Gizmo 只保留「屏幕」一种模式（`UI_GIZMO_MODES` / `normalizeGizmoMode`），
  历史单轴/平面/三轴/numeric/smart 仅保留类型与纯函数定义；Segmented 只暴露「关 / 屏幕」，
  主工作台默认进入屏幕调整。
- 人工自由摆放：`manualReleaseDecision()` 将拖动路径与最终位姿判定解耦，松手只校验最终位置
  （重叠/越界拒绝并回滚），悬停如实标注 `NO_SUPPORT`；数值 XYZ 与方向键微调只受柜内边界夹紧；
  默认搬运模式 = 人工自由摆放，`__labProbe.transportMode()` 只读探针可查。
- 共享草稿 → 正式人工方案（V351）唯一提交入口：纯函数差异计算、预览/提交互斥、结果可见、
  提交后刷新版本链 head；提交条在主工作台与产品壳层均可见。
- 组合交接：`compositeHandoff.ts` / `CompositeHandoffPanel.tsx` 只在读写双端接受
  `UNITIZED_LOAD` 单一实体，`VIRTUAL_GROUP` 不得进入交接清单；采纳后写入待装清单并走
  V351 parse-session amendment 与 Validator/confirm。
- 无成员物理组合单元：`UNITIZED_LOAD` 允许空 `cargo_ids`/`batch_id`（整箱/托盘自身即单一实体，
  `member_count=0`、`total_count=1`），仍拒绝 SPLIT/EXPAND；`VIRTUAL_GROUP` 仍要求成员。
- 渲染层姿态过渡：`SceneEngine.ts` 增加 P3.1 离散姿态插值与只读探针，不改权威坐标、不重建引擎。
- E2E 兼容：减少动效用例先滚动视口再点击；面板标题精确匹配消除引导文案引起的严格模式歧义；
  新增 `frontend/e2e/p31-workflow.spec.ts`（2 项）。
- 验证：后端全量 `1293 passed, 48 skipped, 178 xfailed`（+1）；前端 `446 pass / 0 fail`（+10）；
  浏览器 E2E `6 passed`；50 件 60.5 FPS，引擎不变量全通过。详见 `docs/P3_1_DELIVERY_REPORT.md`。

## CR-01 / P3-V — Rule Center V2、Composite Loading Unit 与动态视觉专项

> 不重启、不覆盖、不破坏既有 P1–P5 工作；受保护核心语义（`validator.py`、`n_layer.py`、
> `v351_plan_lifecycle.py`、`plan_authority.py`、`parse_anchor.py`、既有 `routes.py` 语义）
> 未修改；8000 生产基线未触碰。

### Rule Center V2（CR-01 A）
- 新增模型 `rc2_rules` / `rc2_rule_snapshots` / `rc2_expert_entries` / `rc2_case_records` /
  `rc2_expert_suggestions`。六大规则域、四级效力、五态生命周期与迁移守卫（HARD 不可跳过
  VALIDATED 直接 APPROVED）；来源元数据与 `override_policy`；append-only 版本。
- 确定性评估引擎：仅 APPROVED 规则参与；输出硬约束/条件要求/优化目标/建议 + `unknowns`；
  同 `(cargo_id, effect_key)` 两条 HARD 冲突 → `status=CONFLICT`、`HARD_RULE_CONFLICT` 且
  冲突规则从输出剔除；`approved_exceptions` 标记 `RESOLVED_BY_APPROVED_EXCEPTION`；
  `SCHEMA_VERSION=rc2.snapshot.v1` 可持久化快照与 `snapshot_hash`；恒 `is_authoritative=false`。
- 师傅经验知识库：创建仅 DRAFT + SOFT/ADVISORY；HARD/CONDITIONAL 声明与提升均 422
  `EXPERT_CANNOT_BE_HARD`；APPROVED 需证据或成功案例（422 `EXPERT_EVIDENCE_REQUIRED`）；
  已批准经验仅输出 advisory；历史案例只生成 `PENDING_REVIEW` 建议，不写规则表。
- 首批 32 条规则目录（12 IMPLEMENTED/APPROVED、10 PARTIAL、10 CATALOG_ONLY），`/catalog`
  返回聚合 summary 与诚实实现状态。
- 新增路由 `/api/v1/rule-center/v2/*`（正式路由）与前端页面「规则中心 V2」。

### Composite Loading Unit（CR-01 B）
- 新增三级模型：`CargoType`、`CompositeBatch` + `CargoInstance`（批量逐件实例、唯一
  `cargo_id`、扩容续号）、`CompositeUnit` + `CompositeUnitVersion` + `CompositeOperation`。
- `SKU_BATCH`（仅输入层）/ `VIRTUAL_GROUP` / `UNITIZED_LOAD`（外廓/毛重校验、单一实体、
  90° 旋转交换外廓、拒绝 SPLIT/EXPAND）。
- 4×3 多层排布与余量保留（`KEEP_AS_PARTIAL_LAYER`）；整体 MOVE/LIFT/ROTATE、单件
  SINGLE_ADJUST、SPLIT/EXPAND、recombine；预览零写入；`operation_id` 必填幂等（冲突 409）；
  `expected_hash` 乐观锁（409）；append-only 版本；失败整体回滚。
- V351 `plan_bridge`：`expected_plan_hash` 校验 → 生成含成员世界坐标与 `composite_units` 的
  快照 → `plan_authority.validate_snapshot` 独立校验 → 事务内追加组合版本与 DRAFT 计划版本
  （`lifecycle.retarget`，`CMP:<operation_id>` 幂等）；归档/过期/失败零写入。
- 铸件木箱 + 上层服装纸箱专项场景：缺承载证据保持 `UNKNOWN_REQUIRES_EVIDENCE`（规则中心
  unknowns 保留 `TOP_LOAD_UNKNOWN`），证据完整后独立复算重量/余量/承压面积，恒非权威。
- 新增路由 `/api/v1/composite/*` 与前端「组合装柜工作台」（批量录入、4×3 建组、三维视口
  交互、预览/提交、铸件场景）。

### Motion Design System（P3-V）
- 新增 `frontend/src/design/motion.ts` + `motion.css`：时长/缓动 tokens、11 态反馈表、
  状态转换矩阵、`createTween`（rAF + 定时兜底，减少动效时同步落终值）、`MotionProbe`
  （`window.__spfMotion`，含 `sampleFps` 与设备信息）、页面/面板过渡、状态脉冲/抖动/骨架动画；
  系统 `prefers-reduced-motion: reduce` 与应用内 `html[data-v3-reduce-motion="1"]` 双覆盖。
- 接入：CompositeViewport3D（悬停/选中/拖拽/整体变换/重力落位；未变化网格不建空 tween；
  拖拽仅渲染层，指针松手归位等服务端）、LoadingWorkbench3D 探针、SimplePacking/HybridLab/
  Composite/RuleCenter 状态胶囊、App 页面过渡。
- 真实浏览器 E2E 验证（Playwright/Chromium，隔离 8012）：50 件 4×3 场景 60 FPS 采样
  60.2 FPS（91 帧/1511ms）；全流程 `engineInitCount=1`、`engineDisposeCount=0`、
  `rebuildsDuringMotion=0`、`stateLossEvents=0`；拖拽/整体移动/抬升/重力落位成员偏移
  `maxDeviation=0`，旋转两两距离漂移 0；减少动效模式 `tweenStarts=0` 且状态反馈保留。

### 验证与证据
- 后端 CR-01 定向测试：`20 passed, 1 warning`（12 组合单元 + 8 规则中心），
  `reports/evidence/cr01-backend-tests.log`。
- 后端全量：`1292 passed, 48 skipped, 178 xfailed, 8 warnings`（exit 0），见
  `reports/evidence/backend-pytest-full.log`（及早期基线 `backend-pytest-baseline.log`）。
- 前端：`npx tsc -b` 通过、`npm test` 436 pass / 0 fail、`npm run build` 成功，
  `reports/evidence/frontend-checks.log`。
- 浏览器 E2E：4 项全部通过（CR-01 组合+动效、Rule Center V2、减少动效、既有 fusion shell），
  证据 `reports/evidence/cr01-*` 截图与 JSON、`p3v-e2e-browser.log`。

## 1.0.0 — Simple Packing Fusion（P1–P5）

### P1 独立仓库与迁移
- 新建独立仓库结构：`backend/`、`experiments/`、`frontend/`、`configs/`、`scripts/`、`docs/`、`reports/`。
- 从四个只读源项目（release / candidate / repair / mainline）按导入闭包迁移装箱相关实现；
  移除报价、报关、快递、单据 OCR/填单等无关业务与表。
- 认证从 `app.services.quotation.auth` 解耦为独立 `app.services.auth`，新增 `/auth/*` 路由。
- 实验体系迁至顶层 `experiments/` 包，新增 `ExperimentBase` 与独立实验数据库。
- 前端裁剪至装箱闭包，新增 `api/auth.ts`，重写 `App.tsx` / `main.tsx` 为 Fusion 壳。
- 补充 `configs/examples`、`scripts/run_local.py`、`scripts/hash_password.py`、仓库规范文件。

### P2 契约固化与测试
- 正式路由与受保护核心语义逐字保留；锚定门默认 `anchor_policy=require`。
- 修复 `test_v351_report_ignores_caller_supplied_db` 的 422 根因：测试显式声明
  `anchor_policy="legacy"`（不改变受保护语义与断言）。
- 后端测试集合整理（移除 12 个无对应模块的测试；缺失样本 2 例标记 `xfail`）。

### P3 统一工作台与三维交互
- Dockview 可配置工作台（Cargo Dock / 3D Viewport / Inspector / Diagnostics），求解后自动锚定
  AUTO Plan 并进入三维场景。
- 操控模式（x/y/z/xyz/xy/xz/yz/screen/numeric/smart）与 13 态生命周期统一于 `manipulationModes.ts`；
  `freeMode` 默认关闭，自动重力与堆码约束保留。
- 设计令牌与主题壳（tokens.css / ui-v1.css / v3-shell.css / V3ThemeProvider）。

### P4 实验治理
- `HybridTaskRegistry` 将队列保留与实际持有槽位分离，修复 `Semaphore released too many times`。
- TD9 `stack_semantics.py` 三态语义与 TD1 `two_d_repair_adapter.py` 迁入 `experiments/hybrid/`。
- 实验路由仅在 development/test 且显式开启时挂载；生产不注册；实验产出非权威。

### P5 文档与 CI
- 完整仓库文档与来源映射；CI 工作流（后端测试、前端类型检查/测试/构建）。
- 未选择开源许可证（`UNVERIFIED`），保留所有权利。
