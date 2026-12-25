# Composite Loading Unit（CR-01 · 目标 B）

> 状态：`VERIFIED`（后端 12 项组合单元专项测试 + 真实浏览器三维交互 E2E 通过）。
>
> 目标：把「一件货物」提升为可管理的 **Cargo Type / Cargo Instance / Composite Loading Unit**
> 三级模型，支持 4×3 多层排布（余量保留）、整体变换、单件调整、展开/拆分/重组，并接入
> V351 方案生命周期（哈希乐观锁、operation_id 幂等、append-only、失败零写入）。

## 1. 三级模型

| 层级 | 表 / 模型 | 说明 |
| --- | --- | --- |
| L1 Cargo Type | `CargoType`（`composite_cargo_types`） | SKU 主数据：尺寸、单重、包装类型、是否可 90° 旋转、`stackable/stackable_known`、`max_stack_layers`、`max_top_load_kg`、`top_load_bearing_known`、`forbid_stacked_on` 等 |
| L2 Cargo Instance | `CompositeBatch` + `CargoInstance`（`composite_batches` / `cargo_instances`） | 批量录入产生**逐件独立实例**：`cargo_id = "<批次号>-<%04d>"`，唯一、可单独流转/占用，`composite_id` 记录所属组合 |
| L3 Composite Loading Unit | `CompositeUnit` + 版本/操作（`composite_units` / `composite_unit_versions` / `composite_operations`） | 组合实体：`VIRTUAL_GROUP` 或 `UNITIZED_LOAD`；`current_version` / `current_hash`、`status`、`plan_ref` |

> `SKU_BATCH` 只是 L2 的**输入层批量**（`is_input_layer_only=true`、`is_physical_unit=false`），
> 不会生成物理组合单元；`POST /composites` 传 `composite_kind=SKU_BATCH` 等价于建批次。

### 1.1 批量录入（逐件实例化）

- 创建批次 `POST /composite/batches`：`quantity ∈ [1, 5000]`，为每件生成一个 `CargoInstance`
  （如 `quantity=24` → 24 个唯一 `cargo_id`，`active_count=24`），`batch_view` 返回 `cargo_ids`
  与逐件 `instances`（含尺寸、单重、状态、所属组合）。
- 批次号缺省 `"<SKU>-B<NN>"`（冲突时递增；显式 `batch_code` 重复 → 409 `BATCH_CODE_EXISTS`）。
- 数量调整 `PATCH /composite/batches/{id}/quantity`：
  - 缩减只退役末尾 ACTIVE 实例；**被组合占用的实例不可缩减**（409 `BATCH_INSTANCE_IN_USE`）；
  - 扩容从该批次历史最大序号继续递增（含已退役行的 `instance_index`），确保 `cargo_id`
    永不复用、不与旧实例冲突；
  - 示例：24 → 20（退役 4 件）→ 26（新增 6 件，最小新号 `...-0021`，最大 `...-0026`）。

### 1.2 三态组合类型

| `composite_kind` | 语义 | 关键约束 |
| --- | --- | --- |
| `SKU_BATCH` | 仅输入层批量 | 非物理单元；不出现于组合单元生命周期 |
| `VIRTUAL_GROUP` | 虚拟组合（多件实例的集合） | 生成世界坐标/包络；可整体移动/旋转/抬升/单件调整/展开/拆分/重组 |
| `UNITIZED_LOAD` | 实体集成（托盘/打托/装箱成一体） | 必须提供 `unitized_spec.outer_*` 与 `gross_weight_kg`；`is_single_entity=true`；成员排布不得超出外廓（422 `UNITIZED_MEMBERS_EXCEED_OUTER`）；成员重+皮重不得超过毛重（422 `UNITIZED_WEIGHT_EXCEEDS_GROSS`）；90°/270° 旋转交换外廓长宽；`SPLIT`/`EXPAND` 返回 422（`SPLIT_UNSUPPORTED_UNITIZED` / `EXPAND_UNSUPPORTED_UNITIZED`） |

同一 `cargo_id` 同时只能属于一个 ACTIVE 组合（409 `CARGO_ALREADY_IN_COMPOSITE`）；重复提交
成员 → 422 `CARGO_ID_DUPLICATE`；实例不存在/失效 → 404 `CARGO_INSTANCE_NOT_FOUND`。

## 2. 4×3 多层排布与余量保留

`layout_members(instances, layout)`（`services/composite/service.py`）：

- `rows` / `cols ∈ [1, 50]`（否则 422 `LAYOUT_INVALID`），`gap_mm >= 0`。
- 网格槽位按组内最大尺寸统一：
  `slot_x = max(length_mm)`、`slot_y = max(width_mm)`、`slot_z = max(height_mm)`。
- 每层 `per_layer = rows × cols`；层数 `layers = ceil(n / per_layer)`（可显式增大 `layers`）；
  第 `idx` 件：`layer = idx // per_layer`、`within = idx % per_layer`、`row = within // cols`、
  `col = within % cols`，其局部坐标：
  - `local.x = col × (slot_x + gap)`
  - `local.y = row × (slot_y + gap)`
  - `local.z = layer × (slot_z + gap)`
- **余量绝不丢弃**：`remainder_count = n % per_layer`；余量按行优先占满最后一层的部分槽位，
  `remainder_policy = "KEEP_AS_PARTIAL_LAYER"`（整除时为 `"EXACT_FIT"`，余量 0）。
  例：30 件 4×3 → 3 层，最后一层 6 件（`local.z = 500`），`envelope = 1200×1200×750 mm`；
  50 件 4×3 → 5 层（最后一层 2 件），`envelope.height_mm = 1250`。
- 包络 `compute_envelope` 由成员最大 `local + footprint/height` 与 `origin` 计算，输出
  `length_mm/width_mm/height_mm/origin/gross_weight_kg/volume_m3/max_*_mm`。
- 初始创建即做重叠检查（422 `COMPOSITE_MEMBER_OVERLAP`）；创建时 `origin.z < 0` → 422
  `COMPOSITE_Z_NEGATIVE`。

## 3. 操作（整体 / 单件 / 展开 / 拆分 / 重组）

所有操作走 `POST /composite/composites/{id}/operations`，必须携带 `operation_id`
（缺省 422 `OPERATION_ID_REQUIRED`）与 `op_type`；`preview=true` 或 `persist=false` 只计算、
**不写任何行**。`params` 可在嵌套 `params` 或顶层字段（`dx/dy/dz/z/angle/rotation/cargo_id/
cargo_ids`）提供。

| `op_type` | 参数 | 语义 | 关键错误 |
| --- | --- | --- | --- |
| `MOVE` / `LIFT` | `dx, dy, dz`（或 `z` 绝对值） | 只改组合 `origin`，成员 `local` 与相对位置不变；`LIFT` 可用 `z` 指定目标高度 | 422 `COMPOSITE_Z_NEGATIVE` |
| `ROTATE` | `angle ∈ {90,180,270}` | 整体刚体旋转：成员绕原点/中心旋转、必要时整体平移回非负坐标；两两距离保持不变。`UNITIZED_LOAD` 的 90°/270° 会交换外廓长宽 | 422 `ROTATE_ANGLE_INVALID` |
| `SINGLE_ADJUST` | `cargo_id` + `dx/dy/dz` 与/或 `rotation ∈ {0,90,180,270}` | 只调整指定成员局部坐标/朝向；随后全组重叠检查 | 404 `MEMBER_NOT_FOUND`、422 `COMPOSITE_NEGATIVE_LOCAL`、422 `COMPOSITE_MEMBER_OVERLAP`、422 `ROTATE_NOT_ALLOWED` |
| `SPLIT` | `cargo_ids`（非空且不得等于全部成员） | 仅 `VIRTUAL_GROUP`：移除部分成员并返回 `detached`（世界坐标），成员实例释放（`composite_id=null`）；剩余仍为组合 | 422 `SPLIT_UNSUPPORTED_UNITIZED`、`SPLIT_CARGO_IDS_REQUIRED`、`SPLIT_INVALID_SCOPE`、404 `MEMBER_NOT_FOUND` |
| `EXPAND` | — | 展开为散件：组合置 `EXPANDED`，返回全部 `detached` 世界坐标并释放实例占用；`UNITIZED_LOAD` 拒绝 | 422 `EXPAND_UNSUPPORTED_UNITIZED` |
| `UNPLACE` | — | 仅把组合状态置为 `UNPLACED`（当前占位语义，不移动/不分离成员） | — |

其他规则：

- 每次非预览操作递增版本（`current_version + 1`），计算内容哈希 `_state_hash(new_state)`
  并追加 `CompositeUnitVersion`（唯一 `(composite_id, version)`）与 `CompositeOperation`
  （唯一 `(composite_id, operation_id)`）。
- **幂等**：同 `operation_id` + 同请求哈希 → 返回已存结果并标记 `idempotent_replay=true`，
  不新增版本/操作；同 `operation_id` 不同请求 → 409 `OPERATION_ID_CONFLICT`。
- **乐观锁**：请求带 `expected_hash`（兼容 `expected_composite_hash`）且与
  `unit.current_hash` 不一致 → 409 `COMPOSITE_HASH_MISMATCH`。
- **状态守卫**：`status ∈ {EXPANDED, SUPERSEDED}` 时任何操作 → 409 `COMPOSITE_NOT_ACTIVE`。
- **失败零写入**：参数校验/重叠/哈希/计划桥接任一失败均在写入前抛错；写入阶段异常
  `db.rollback()`，组合版本、操作记录、实例占用、计划版本全部回滚。
- **重组** `POST /composite/composites/{id}/recombine`：以当前成员与给定 `layout` 新建组合
  （新 `composite_id`、从 v1 开始），旧组合置 `SUPERSEDED` 并追加一条版本记录，成员实例
  转移到新组合；旧组合已 `SUPERSEDED` 时再重组 → 409 `COMPOSITE_ALREADY_SUPERSEDED`。

## 4. 接入 V351 方案生命周期（`plan_bridge.py`）

操作请求可携带 `plan_id`、`expected_plan_hash`、`slot`（默认 0）、`plan_preview`、
`commit_plan`（默认 true）：

1. **校验**：必须同时提供 `plan_id`（否则 422 `PLAN_ID_REQUIRED`）与 `expected_plan_hash`
   （否则 422 `EXPECTED_PLAN_HASH_REQUIRED`）；与 `V351PlanVersion.plan_hash` 不一致 →
   409 `PLAN_HASH_STALE`；已归档计划 → 409 `CANNOT_EDIT_ARCHIVED_PLAN`；计划不存在 →
   404 `PLAN_NOT_FOUND`。以上均在写任何行之前完成。
2. **构造快照** `build_plan_snapshot`：把组合成员的**世界坐标**写入对应 `per_bin[slot].coords`
   （先从所有 bin 的 `coords/unplaced` 移除这些 cargo_id 再落入目标 slot，更新 `placed`），
   并更新 `composite_units` 记录（`composite_id/composite_kind/version/content_hash/op_type/
   envelope/origin/member_ids/slot`）；成员主数据取自计划快照的货物主数据，维度不一致 →
   422 `PLAN_CARGO_DIM_MISMATCH`；无箱位 → 422 `PLAN_HAS_NO_BINS`；`UNITIZED_LOAD` 虚拟成员
   无法落坐标 → 422 `UNITIZED_NOT_PLACEABLE_WITHOUT_MEMBERS`。
3. **服务端独立校验**：调用 `plan_authority.validate_snapshot(new_snapshot)`（内部走
   `validator.py` 语义）得到 `validator_verdict`，结果按 `is_authoritative=true` 归
   Validator/生命周期所有，而不是组合服务自证。
4. **三种模式**（结果 `plan.mode`）：
   - `PREVIEW`：`plan_preview=true` 或纯预览（`preview=true/persist=false`）→ 不写组合也不写
     计划（`persisted=false`）；
   - `PREVIEW_DEFERRED`：需要提交时先在同一事务写组合版本，最后才 `commit_plan`；计划提交
     失败则整个事务回滚（组合与计划零写入）；
   - `COMMITTED`：`lifecycle.retarget(..., operation_id="CMP:<operation_id>",
     expected_hash=expected_plan_hash)` 追加一个 DRAFT 计划版本；若同一 `operation_id` 已
     提交过（计划 `operation_id` 唯一）→ 幂等重放 `idempotent_plan_replay=true`，不再追加版本。
5. 提交后组合 `unit.plan_ref` 指向新的计划版本 id，操作结果中包含 `plan.plan_id`、
   `plan_version_id`、`revision`、`plan_hash`、`snapshot_hash`、`validator_verdict`、
   `delivery_eligible`。

## 5. 专项场景：大型铸件木箱底层 + 上层多件服装纸箱

`POST /composite/scenarios/cast-iron-stack`（`evaluate_top_load_scenario`）：

- 输入 `base_sku`、`top_sku`、`top_count`、`layout{rows,cols,layers}`、`container_code`
  （默认 `40GP`）、`customer_scope`。
- 证据规则：**缺少顶部承载证据时绝不推定可承重**。
  - 木箱 `top_load_bearing_known=false` 或 `max_top_load_kg` 为空 → `verdict =
    "UNKNOWN_REQUIRES_EVIDENCE"`，`reasons` 含 `TOP_LOAD_BEARING_EVIDENCE_MISSING`；
    `stackable_known=false` → 追加 `STACKABILITY_EVIDENCE_MISSING`；`independent_recompute=false`；
    规则中心评估的 `unknowns` 同时保留 `TOP_LOAD_UNKNOWN` / `STACKABILITY_UNKNOWN`。
  - 木箱 `stackable=false` → `NOT_ALLOWED`（`BASE_NOT_STACKABLE`）。
- 证据完整（`top_load_bearing_known=true`、`max_top_load_kg` 有值、`stackable_known=true`）
  后独立复算：
  - 上层总重 `top_weight_kg = top_count × 单件重量`，与 `max_top_load_kg` 比较：
    超重 → `VIOLATION_TOP_LOAD_EXCEEDED`（`TOP_LOAD_EXCEEDED`，`margin_kg < 0`）；
  - 承压面积：按层实际占用槽位计算 `top_footprint_area_mm2` 与木箱顶面
    `base_top_area_mm2 = base.length × base.width` 比较，超出 → `VIOLATION_BEARING_AREA_EXCEEDED`
    （`TOP_LOAD_AREA_EXCEEDED`）；
  - 否则 `FEASIBLE_INDEPENDENT_RECOMPUTE`（`independent_recompute=true`），并返回
    `load_check`（`top_weight_kg/capacity_kg/weight_ok/margin_kg/bearing_area_ratio/
    bearing_area_ok/bearing_zone_within_base/arrangement`）与 `rule_evaluation`
    （规则中心 `status/snapshot_hash/fired_rules/outputs/unknowns/conflicts`，含命中
    `RC2-STACK-003` 顶部允许承载重量）。
- 响应始终 `is_authoritative=false`，`validator_note` 说明最终合法性仍由独立 Validator 判定。

## 6. 前端集成

- 页面：`frontend/src/pages/CompositeWorkbenchPage.tsx`（导航「组合装柜工作台」），
  入口 API 封装 `frontend/src/api/composite.ts`。
- 功能：批量录入（SKU/名称/尺寸/单重/数量）→ 创建 4×3 虚拟货组（显示层数/余量/包络/版本/哈希）
  → 三维视口（Three.js；真实货物实例网格）交互（悬停、点击选中、左键拖拽预览、右键 orbit、
  滚轮缩放）→ 预览/提交（幂等 operation_id、版本与哈希刷新、待提交标记）→ 单件调整/旋转/
  抬升/重力落位 → 展开/重组 → 铸件木箱场景（创建示例类型、评估、写入承载证据并复算）。
- 预览不写：前端每次按钮先发 `preview:true, persist:false, expected_hash=<已持久化哈希>`，
  点「提交当前预览」才以同 `operation_id` 发 `preview:false, persist:true`，与后端幂等契约一致。
- 三维动效只作用于渲染层（见 `docs/MOTION_DESIGN_SYSTEM.md`）：服务端返回的成员坐标是唯一
  权威；拖拽松手先归位，再等待服务端预览结果并插值到新姿态；整体操作期间不重建
  `CompositeSceneEngine`（浏览器探针实测 `engineInitCount=1`、`engineDisposeCount=0`、
  `rebuildsDuringMotion=0`、`stateLossEvents=0`）。

## 7. API 一览（前缀 `/api/v1/composite`）

详细请求/响应与错误码见 `docs/COMPOSITE_API.md`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET/POST | `/cargo-types` | 列出/创建 SKU 主数据 |
| GET/PATCH | `/cargo-types/{ident}` | 读取/更新（含承载证据 `top_load_bearing_known`、`max_top_load_kg`） |
| GET/POST | `/batches` | 列出/创建批量实例（`quantity` 逐件实例化） |
| GET | `/batches/{batch_id}` | 批次详情（含实例清单） |
| PATCH | `/batches/{batch_id}/quantity` | 增/减数量（退役/续号，已占用实例不可减） |
| GET/POST | `/composites` | 列出（可按 `kind`）/创建组合（`VIRTUAL_GROUP` / `UNITIZED_LOAD` / `SKU_BATCH` 转批次） |
| GET | `/composites/{id}` | 组合视图（成员 local/world、envelope、版本、哈希、`plan_ref`） |
| GET | `/composites/{id}/versions` | 版本历史（append-only） |
| POST | `/composites/{id}/operations` | 预览/提交操作（含幂等、哈希守卫、计划桥接） |
| POST | `/composites/{id}/recombine` | 重组为新组合 |
| POST | `/scenarios/cast-iron-stack` | 铸件木箱顶载专项场景评估 |

## 8. 测试与证据（合成数据，隔离库）

`backend/tests/test_cr01_composite_unit.py`（12 项）与 `test_cr01_rule_center_v2.py`（8 项），
运行结果 `20 passed, 1 warning`（`reports/evidence/cr01-backend-tests.log`，exit 0）：

| # | 测试 | 覆盖 |
| --- | --- | --- |
| 1 | `test_batch_entry_materialises_one_instance_per_piece` | 24 件批量→24 个唯一实例；缩减到 20、扩容到 26/30 序号持续递增；`SKU_BATCH` 视图字段 |
| 2 | `test_batch_creation_with_kind_sku_batch_does_not_create_physical_unit` | 以 `composite_kind=SKU_BATCH` 创建不产生物理组合单元 |
| 3 | `test_virtual_group_layout_4x3_multi_layer_keeps_remainder` | 30 件 4×3 → 3 层、余量 6 件保留最后一层（z=500）、envelope 1200×1200×750、槽位唯一 |
| 4 | `test_virtual_group_remainder_two_of_twenty_six` | 26 件余量 2 件保留 |
| 5 | `test_move_preserves_relative_positions_and_rotation_is_rigid` | MOVE 相对位置不变；ROTATE 90° 刚体距离保持；负 z 422 且零写入/版本不变 |
| 6 | `test_single_adjust_overlap_rejected_and_writes_nothing` | 单件调整重叠 422 `COMPOSITE_MEMBER_OVERLAP` 零写入；合法调整成功升版 |
| 7 | `test_preview_writes_nothing_idempotent_replay_and_hash_guard` | 预览不写；提交后同 operation_id 重放幂等；不同请求 409 `OPERATION_ID_CONFLICT`；`expected_hash` 错 409 `COMPOSITE_HASH_MISMATCH` |
| 8 | `test_split_expand_recombine_lifecycle` | SPLIT/EXPAND 返回 detached 世界坐标并释放实例；EXPAND 后操作 409 `COMPOSITE_NOT_ACTIVE`；recombine 新 id v1 + 旧 `SUPERSEDED` |
| 9 | `test_unitized_load_validation_and_ops` | UNITIZED 成员超外廓 422 `UNITIZED_MEMBERS_EXCEED_OUTER`、超毛重 422 `UNITIZED_WEIGHT_EXCEEDS_GROSS`、`is_single_entity`、ROTATE 90 交换长宽、EXPAND 422 `EXPAND_UNSUPPORTED_UNITIZED` |
| 10 | `test_plan_bridge_preview_and_commit_append_draft` | V351 计划预览零写入；错误 `expected_plan_hash` 409 `PLAN_HASH_STALE` 零写入；提交原子追加组合 v2 + 计划 DRAFT revision 2（`operation_id="CMP:<op>"`、coords 6 件、`composite_units` 记录、`plan_ref`）；同 op 重放幂等且历史仍 2 条 |
| 11 | `test_cast_iron_crate_scenario_unknown_then_independent_recompute` | 无承载证据 `UNKNOWN_REQUIRES_EVIDENCE`（规则 unknowns 含 `TOP_LOAD_UNKNOWN`）；补证据（100kg）后 10 箱 65kg 可行（margin 35kg、面积 OK、命中 `RC2-STACK-003`）；20 箱 130kg → `VIOLATION_TOP_LOAD_EXCEEDED`（margin -30kg） |
| 12 | `test_xyz_origin_ops_and_failed_operations_write_nothing` | 整体 XYZ 位移（dx=50,dy=20,dz=40）成员世界坐标一致平移、local 不变；负 z/重叠/未知 op/缺 operation_id 全部 4xx 拒绝且版本、哈希、版本历史零变化（all-or-nothing） |

真实浏览器证据（`reports/evidence/cr01-p3v-composite-browser-evidence.json` +
`cr01-composite-*.png`）：50 件 4×3 场景（5 层含 2 件余量）在 Chromium 中完成批量录入 →
建组 → 悬停/选中/拖拽 → X+100 → 旋转 90° → 抬升 +300 → 提交 v2 → 重力落位 → 提交 v3 →
重组；几何断言：拖拽/移动/抬升/落位全成员偏移 `maxDeviation=0`，旋转两两距离漂移 0。

## 9. 已知限制

- 单件调整只支持局部平移与 90° 倍数旋转，不做任意角度旋转或非轴对齐碰撞检测。
- `UNITIZED_LOAD` 的 `SPLIT`/`EXPAND` 不支持（实体集成只能整体操作或 `UNPLACE`）。
- 计划桥接将整组写入单个 `slot` 的 `coords`；未提供跨多柜位拆分/跨 slot 分布 UI。
- 铸件场景承压面积按轴对齐矩形包络估算（假设顶面均布、无偏心），不替代结构工程验算；
  结论恒为 `is_authoritative=false`。
- 前端「展开散件」仅在预览层展示状态变化，提交展开/重组后的成员回收由后端 API 保证；
  E2E 覆盖到重组路径与后端 SPLIT/EXPAND 全生命周期测试。
