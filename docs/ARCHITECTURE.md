# 架构说明

## 1. 总体形态

Simple Packing Fusion 是一个**模块化单体**：

```
前端 SPA (React/TS/Three.js/Dockview)
        │  HTTP /api/v1（同源，bearer token）
        ▼
FastAPI 应用（backend/app/main.py）
  ├─ API 层        app/api/*            路由、入参校验、envelope 包装
  ├─ 应用服务层     app/services/*       业务编排（loading / simple_packing / rule_center / ...）
  ├─ 领域层         simple_packing/*     规则、算法、生命周期、锚定、导出
  ├─ 认证与权限     app/services/auth     独立会话与模块守卫
  ├─ 基础设施       app/db/*             SQLAlchemy 2.0 / SQLite / 轻量迁移
  └─ 资源           app/resources/*      箱型、客户档案、场景等只读数据
```

实验能力位于仓库顶层 `experiments/`，以独立的 `ExperimentBase` 和独立数据库运行，
生产路径默认不挂载其实验 HTTP 路由。

## 2. 数据库边界

| 库 | Metadata | 内容 |
| --- | --- | --- |
| 正式库（`SPF_DATABASE_URL` 或 `SPF_DATA_DIR/data/app.db`） | `app.db.session.Base` | 账号、客户规则档案、解析会话与修订、方案与生命周期、条件集、草稿、规则中心、Rule Center V2（`rc2_*`）、组合单元（`composite_*`、`cargo_types`、`cargo_instances`） |
| 实验库（`SPF_EXPERIMENT_DATABASE_URL`，默认主库同级 `experiments.db`） | `app.db.experiment.ExperimentBase` | `hybrid_experiment_runs` 等实验运行记录 |

- 实验表不会在正式库中创建；`init_experiment_db()` 仅在启动时针对实验引擎建表。
- 正式模型清单由 `app/models/__init__.py` 显式注册；未迁移的业务表（报价、报关、快递、
  单据模板等）不在 `Base.metadata` 中。
- 启动时执行 `apply_lightweight_migrations()`（仅增量加列）与 `repair_relocated_storage_paths()`
  （`SPF_DATA_DIR` 重定位后修复已存绝对路径）。

## 3. 认证与模块权限

- `app/services/auth/service.py` 是唯一事实源：PBKDF2-HMAC-SHA256 密码哈希、HMAC 签名
  token（含 `token_version` 吊销）、`accounts.json` 同步、首次改密策略。
- FastAPI 依赖：`get_current_user`、`get_optional_user`、`require_admin`、`require_write`、
  `require_module`、`require_module_write`、`module_guard`、`module_guard_any`、`optional_write`。
- 模块键：`simple-packing`、`loading`、`loading-experiments`、`excel`、`templates`、
  `customer-rules`、`history`、`accounts`。
- 前端 `src/api/auth.ts` 是认证客户端唯一入口（token 存储键 `spf.auth.token`），
  `Gate5Access` 是登录与首次改密门禁。

## 4. 正式装箱链路（关键不变量）

1. **输入锚定**：`POST /loading/simple-packing/v351/plans` 默认 `anchor_policy="require"`，
   必须携带服务端解析会话（`parse_session_id`）或等价服务端锚点；货物与解析摘要不一致时
   返回 `PARSE_DIGEST_MISMATCH`，只能通过已记录的 amendment 解决。旧客户端必须显式声明
   `anchor_policy="legacy"`，其方案被记录为 unanchored。
2. **求解**：2D 基础/满载求解与 3D 人工/实验求解产生候选；AUTO_PLAN 由 V351 生命周期写入，
   求解器结果不是权威方案。
3. **验证**：`/plans/{id}/validate` 由服务端 Validator 重新计算（`validator.py`），
   不信任调用方提交的 verdict。
4. **确认**：`/plans/{id}/confirm` 冻结 `plan_hash`；报告导出只接受冻结哈希一致的快照。
5. **审计**：`plan_authority` 记录方案来源（anchored/unanchored、规则版本、操作者、备注）。

受保护核心语义：`validator.py`、`n_layer.py`、`v351_plan_lifecycle.py`、`plan_authority.py`、
`parse_anchor.py`、`app/api/simple_packing.py` 路由语义。任何变更需独立评审与证据。

## 5. 实验体系

| 包 | 作用 |
| --- | --- |
| `experiments/hybrid/` | 候选生成（candidate_pool）、算子、LNS、Pareto 排序、共享验证、TD9 堆码三态语义（`stack_semantics.py`）、TD1 2D 修复适配（`two_d_repair_adapter.py`）、任务并发守卫（`task_guard.py`） |
| `experiments/solver3d/` | 3D 空间约束求解器实验 |
| `experiments/shadow/` | 影子求解器/校验基准 |
| `experiments/full_load_v22/` | 满载求解上一代引擎 |
| `experiments/benchmarks/` | 基准工具 |

约束：

- 实验产出一律 `is_authoritative_plan=False`；不得绕过 V351 生命周期成为正式方案。
- 实验 HTTP 路由（`/api/v1/solver3d/*`、`/api/v1/hybrid-solver/*`）仅在
  `app_env ∈ {development, test}` 且 `SPF_ENABLE_EXPERIMENTAL_SOLVER_API=true` 时挂载。
- `experiments/hybrid/task_guard.py` 的 `HybridTaskRegistry` 将**队列保留**（reservation）
  与**实际持有槽位**（held slot）分离：`release(task_id)` 只释放真正由该任务持有的槽位，
  取消/超时/队列溢出路径不会产生 `Semaphore released too many times`。
- 依赖方向：`app → experiments` 允许（受控实验入口）；`experiments` 只可引用
  `app.services.simple_packing.*` 与 `app.services.rule_center.preferences` 等稳定模块，
  不得引用 API 层或认证内部实现。

## 6. 前端结构

```
src/
  api/            axios 客户端 + 各业务 API（auth、simplePacking、loading、ruleCenter、ruleV2、composite、hybridSolver…）
  pages/          SimplePacking、ExcelCargoImport、CustomerRulesPage、CompositeWorkbenchPage、RuleCenterV2Page、HybridLabPage、Gate5Access
  components/
    workstation/  统一工作台外壳、Dockview 可配置工作台（v561/）、会话与指标
    loading3d/    三维场景引擎（SceneEngine）、LoadingWorkbench3D、lab/（物理交互、操控模式、暂存区、Z 轴、导出）
    composite/    CompositeViewport3D（CompositeSceneEngine，组合单元三维视口）
    motion/       MotionStatusPill（统一状态胶囊）
    manual/       人工装柜对照与裁决
    cargo/        货物库面板
  design/         Design System 2.0 tokens、ui-v1.css、v3-shell.css、preferences、motion.ts/motion.css（P3-V Motion Design System）
```

工作台状态单一来源：`ConfigurableWorkbench` 管理 Dockview 布局（Cargo Dock / 3D Viewport /
Inspector / Diagnostics），求解成功自动锚定 AUTO Plan 并打开三维场景；`freeMode` 默认关闭，
操控模式与物理约束由 `manipulationModes.ts` 与 `PhysicsLabPanel` 统一定义。

## 7. 导入方向规则

- `app.api.*` → `app.services.*` → `app.models.*` / `app.db.*` / `app.core.*`
- `app.services.auth` 不依赖任何业务模块；业务模块通过依赖注入引用 auth 守卫。
- `experiments.*` 不得被 `app.api.*`（除受门控的实验路由）或 `app.models.*` 引用。

## 8. Rule Center V2（CR-01 A）

- 代码：`app/services/rule_v2/{catalog,engine,knowledge,report}.py`、模型 `app/models/rule_v2.py`、
  路由 `app/api/rule_v2.py`（`/api/v1/rule-center/v2`，正式路由，注册于 `FORMAL_ROUTERS`）。
- 六大规则域、四级效力（HARD/CONDITIONAL/SOFT/ADVISORY）、五态生命周期（DRAFT/PROPOSED/
  VALIDATED/APPROVED/DEPRECATED，`ALLOWED_TRANSITIONS` 守卫）、冲突检测（同 `(cargo_id,
  effect_key)` 的 HARD 冲突 → `CONFLICT` 并剔除冲突规则）、证据缺失保持 UNKNOWN、
  确定性 RuleSet Snapshot（`rc2.snapshot.v1` + `snapshot_hash`）。
- 输出三类：硬约束/优化目标/建议（+ 条件项与 unknowns）；**`is_authoritative=false`**，
  最终合法性仍由独立 Validator 判定；不修改受保护核心语义。
- 师傅经验知识库与案例建议独立于规则表：经验永不可 HARD，案例仅生成 `PENDING_REVIEW` 建议。
- 详见 `docs/RULE_CENTER_V2.md`、`docs/RULE_CATALOG.md`、`docs/EXPERT_KNOWLEDGE_GUIDE.md`。

## 9. Composite Loading Unit（CR-01 B）

- 代码：`app/services/composite/{service,plan_bridge}.py`、模型 `app/models/rule_v2.py`
  （`CargoType`/`CompositeBatch`/`CargoInstance`/`CompositeUnit`/`CompositeUnitVersion`/
  `CompositeOperation`）、路由 `app/api/composite.py`（`/api/v1/composite`，正式路由）。
- 三级模型：Cargo Type → Cargo Instance（批量逐件唯一 `cargo_id`）→ Composite Loading Unit
  （`SKU_BATCH` 仅输入层 / `VIRTUAL_GROUP` 虚拟组合 / `UNITIZED_LOAD` 实体集成）。
- 4×3 多层排布与余量保留（`KEEP_AS_PARTIAL_LAYER`）；MOVE/LIFT/ROTATE/SINGLE_ADJUST/SPLIT/
  EXPAND/UNPLACE；`operation_id` 必填幂等、`expected_hash` 乐观锁、append-only 版本与操作、
  预览零写入、失败整体回滚；`recombine` 创建新组合并 SUPERSEDED 旧组合。
- V351 桥接（`plan_bridge`）：`expected_plan_hash` 校验 → 生成含 `per_bin.coords` 与
  `composite_units` 的快照 → `plan_authority.validate_snapshot` 独立校验 → 事务内追加
  组合版本与 DRAFT 计划版本（`lifecycle.retarget`，`operation_id="CMP:<op>"`，幂等重放）。
- 前端：`CompositeWorkbenchPage` + `CompositeViewport3D`（Three.js，单引擎实例，动效仅渲染层）。
- 详见 `docs/COMPOSITE_LOADING_UNIT.md`、`docs/COMPOSITE_API.md`、`docs/SOLVER_VALIDATOR_INTEGRATION.md`。

## 10. Motion Design System（P3-V）

- 代码：`frontend/src/design/motion.ts`（tokens/缓动/状态转换/反馈表/`createTween`/
  `MotionProbe`/`sampleFps`）与 `motion.css`（页面/面板过渡、状态动画、两路 reduced-motion
  覆盖）；`main.tsx` 启动安装环境并挂 `window.__spfMotion`。
- 统一接入：组合视口（悬停/选中/拖拽/整体变换/重力落位）、LoadingWorkbench3D 探针、
  SimplePacking/HybridLab/Composite/RuleCenter 状态胶囊、App 页面过渡。
- 约束：动效不重建 SceneEngine（探针 `engineInitCount` 恒 1、`rebuildsDuringMotion=0`）、
  不改写权威坐标（拖拽仅预览，以服务端返回为准）、支持系统与应用内减少动态效果偏好。
- 详见 `docs/MOTION_DESIGN_SYSTEM.md`；浏览器 FPS/不变量证据见 `reports/evidence/`。
