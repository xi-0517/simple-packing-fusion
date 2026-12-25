# Composite Loading Unit API

前缀 `/api/v1/composite`；模块守卫 `simple-packing`（`module_guard("simple-packing")`），
写操作额外要求 `optional_write`；登录 token 通过 `Authorization: Bearer <token>` 传递。
响应统一 envelope：`{ "data": ..., "meta": {...}, "error": null }`；错误时 `error` 含
`code` / `message` / 可选上下文（HTTP 状态码表达语义）。

> 领域语义与不变量见 `docs/COMPOSITE_LOADING_UNIT.md`；计划桥接细节见同文 §4。
> 所有接口只操作隔离库中的数据；不读写生产 8000 实例或客户数据。

## 1. Cargo Types（SKU 主数据）

### `POST /cargo-types`

```json
{
  "sku_code": "APPAREL-BOX", "name": "服装纸箱",
  "length_mm": 400, "width_mm": 300, "height_mm": 250,
  "unit_weight_kg": 6.5, "packaging_type": "carton",
  "can_rotate_90": true,
  "stackable": true, "stackable_known": true,
  "max_stack_layers": 4, "max_top_load_kg": 120, "top_load_bearing_known": true,
  "fragile": false, "moisture_sensitive": false,
  "orientation": {}, "attributes": {}
}
```

- 返回 `cargo_type_view`（含 `id`、尺寸、`sku_code`、包装/堆码/承载字段、`created_at` 等）。
- 错误：422 `SKU_CODE_REQUIRED` / `CARGO_DIMENSION_INVALID` / `CARGO_WEIGHT_INVALID`；
  409 `SKU_CODE_EXISTS`。

### `GET /cargo-types` → `{cargo_types: [...], count}`；`GET /cargo-types/{ident}`
`ident` 可为 `id` 或 `sku_code`；不存在 404 `CARGO_TYPE_NOT_FOUND`。

### `PATCH /cargo-types/{ident}`
部分更新（如补充承载证据）：

```json
{ "top_load_bearing_known": true, "max_top_load_kg": 100, "stackable": true, "stackable_known": true }
```

## 2. SKU_BATCH（批量录入，输入层）

### `POST /batches`

```json
{ "cargo_type_id": "<id>", "sku_code": "APPAREL-BOX", "quantity": 24, "batch_code": null }
```

- `cargo_type_id` 与 `sku_code` 至少一个（否则 422 `CARGO_TYPE_REQUIRED`）；`quantity`
  必须为 1..5000 整数（422 `BATCH_QUANTITY_INVALID`）。
- 生成 `quantity` 个独立 `CargoInstance`：`cargo_id = "<batch_code>-<%04d>"`；
  `batch_code` 缺省自动 `"<SKU>-B<NN>"`，显式重复 → 409 `BATCH_CODE_EXISTS`。
- 返回 `batch_view`：`id/mode="SKU_BATCH"/is_physical_unit=false/is_input_layer_only=true/
  cargo_type_id/batch_code/name/quantity/active_count/total_weight_kg/cargo_ids/instances/
  created_at`。

### `GET /batches`、`GET /batches/{batch_id}`（404 `BATCH_NOT_FOUND`）

### `PATCH /batches/{batch_id}/quantity`

```json
{ "quantity": 30 }
```

- 缩减：退役末尾 ACTIVE 实例；若实例已加入组合 → 409 `BATCH_INSTANCE_IN_USE`。
- 扩容：从该批次历史最大 `instance_index` 继续递增，不复用旧 `cargo_id`。

## 3. Composites

### `POST /composites`

`VIRTUAL_GROUP`（从实例列表或批次创建）：

```json
{
  "composite_kind": "VIRTUAL_GROUP",
  "name": "服装纸箱 · 4×3 虚拟货组",
  "batch_id": "<batch_id>",
  "layout": { "rows": 4, "cols": 3, "gap_mm": 0 }
}
```

也可用 `cargo_ids: [...]` 代替 `batch_id`；`origin: {x,y,z}` 可指定起点（z 不得为负）。

`UNITIZED_LOAD`：

```json
{
  "composite_kind": "UNITIZED_LOAD",
  "name": "打托单元",
  "cargo_ids": ["..."],
  "layout": { "rows": 2, "cols": 2 },
  "unitized_spec": {
    "outer_length_mm": 1200, "outer_width_mm": 1000, "outer_height_mm": 1200,
    "gross_weight_kg": 500, "tare_weight_kg": 30,
    "pallet_type": "EUR", "stackable": true, "max_stack_layers": 2,
    "max_top_load_kg": 400, "wrapping": "stretch", "seal_no": "S-001"
  }
}
```

`{"composite_kind":"SKU_BATCH", "sku_code":"...", "quantity":24}` 等同于建批次
（返回 `mode="SKU_BATCH"` 且不建物理单元）。

- 成功返回 `composite_view` + `operation_id`（缺省 `CREATE:<id>`）+ `version=1` +
  `content_hash`；`id` 即 `composite_id`。
- 错误：422 `COMPOSITE_KIND_INVALID`、`MEMBERS_REQUIRED`、`COMPOSITE_NAME_REQUIRED`、
  `LAYOUT_INVALID`、`COMPOSITE_Z_NEGATIVE`、`UNITIZED_SPEC_INVALID`、
  `UNITIZED_MEMBERS_EXCEED_OUTER`、`UNITIZED_WEIGHT_EXCEEDS_GROSS`、`CARGO_ID_DUPLICATE`、
  `BATCH_EMPTY`、`MEMBERS_REQUIRED`；409 `CARGO_ALREADY_IN_COMPOSITE`；
  404 `CARGO_INSTANCE_NOT_FOUND`、`CARGO_TYPE_NOT_FOUND`。

### `GET /composites?status=&kind=`、`GET /composites/{composite_id}`、`GET /composites/{composite_id}/versions`

- 组合视图字段：`id/composite_id/name/composite_kind/is_physical_unit/is_single_entity/batch_id/
  status/origin/envelope/layout_spec/unitized_spec/members[]/member_count/total_count/
  total_weight_kg/plan_ref/current_version/current_hash/created_by/created_at/updated_at`。
- `members[i]`：`cargo_id/cargo_type_id/sku_code/local{x,y,z}/world{x,y,z}/rotation/rotated/
  length_mm/width_mm/height_mm/weight_kg/tier`。
- `versions`：`{composite_id, versions: [{id, composite_id, version, content_hash, operation_id,
  operator, created_at}]}`（append-only）。

### `POST /composites/{composite_id}/operations`

请求字段（`OperationIn`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `operation_id` | string | **必填**；幂等键（同一组合内唯一） |
| `op_type` | string | `MOVE` / `LIFT` / `ROTATE` / `SINGLE_ADJUST` / `SPLIT` / `EXPAND` / `UNPLACE` |
| `params` | object | 操作参数；也可用顶层快捷字段 `dx/dy/dz/z/angle/rotation/cargo_id/cargo_ids` |
| `preview` | bool | `true` 时只计算不落库（等价 `persist=false`） |
| `persist` | bool | 默认 `true`；`false` 强制预览 |
| `expected_hash` | string\|null | 乐观锁：必须等于当前 `current_hash` |
| `plan_id` | string\|null | 关联 V351 计划时的计划版本 id |
| `expected_plan_hash` | string\|null | 关联计划时必填，乐观锁 |
| `slot` | int | 写入的柜位槽号（默认 0） |
| `plan_preview` | bool | `true` 时即便组合提交也只预览计划（组合仍按 persist 决定） |
| `commit_plan` | bool | 默认 `true`；`false` 时计划只做校验不追加 |
| `operator` | string\|null | 审计操作者（默认取当前用户） |

> 支持的操作类型以 `services/composite/service.py::OP_TYPES` 为准：`("MOVE", "LIFT", "ROTATE",
> "SINGLE_ADJUST", "SPLIT", "EXPAND", "UNPLACE")`（其它值 422 `OP_TYPE_INVALID`）。

示例（整体移动预览）：

```json
{
  "operation_id": "web-1798080600000-1",
  "op_type": "MOVE",
  "params": { "dx": 100, "dy": 0, "dz": 0 },
  "preview": true, "persist": false,
  "expected_hash": "<current_hash>"
}
```

示例（单件调整）：

```json
{ "operation_id": "op-single-1", "op_type": "SINGLE_ADJUST",
  "params": { "cargo_id": "APPAREL-BOX-B01-0001", "dx": 50, "dy": 0, "dz": 0, "rotation": 90 },
  "expected_hash": "<current_hash>" }
```

示例（拆分 / 展开）：

```json
{ "operation_id": "op-split-1", "op_type": "SPLIT",
  "params": { "cargo_ids": ["APPAREL-BOX-B01-0001", "APPAREL-BOX-B01-0002"] },
  "expected_hash": "<current_hash>" }
```

响应 `data`：

```json
{
  "composite": { "...": "composite state view (version/content_hash/persisted)" },
  "composite_id": "...", "operation_id": "...", "op_type": "MOVE", "params": {...},
  "previous_hash": "...", "content_hash": "...", "version": 2,
  "detached": [],
  "plan": null,
  "persisted": false, "preview": true, "idempotent_replay": false
}
```

- 预览：`persisted=false`、`preview=true`，数据库零写入。
- 提交：追加版本 + 操作记录，更新 `current_version/current_hash`；返回 `version` 为新版本。
- 幂等重放：同 `operation_id` 同请求 → HTTP 200，`idempotent_replay=true`、`persisted=true`、
  `preview=false`，版本不新增；同 id 不同请求 → 409 `OPERATION_ID_CONFLICT`。
- 关联计划时 `data.plan` 为 `plan_bridge` 结果：`{plan_id, plan_state, mode: PREVIEW|
  PREVIEW_DEFERRED|COMMITTED, persisted, snapshot_hash, validator_verdict, member_placements,
  is_authoritative: true, authority, delivery_eligible, plan_version_id?, revision?, plan_hash?,
  idempotent_plan_replay?}`。

操作错误码汇总：

| HTTP | code | 触发 |
| --- | --- | --- |
| 422 | `OPERATION_ID_REQUIRED` / `OP_TYPE_INVALID` | 缺幂等键 / 未知操作 |
| 409 | `OPERATION_ID_CONFLICT` / `COMPOSITE_HASH_MISMATCH` / `COMPOSITE_NOT_ACTIVE` | 幂等冲突 / 哈希过期 / 组合非 ACTIVE |
| 422 | `COMPOSITE_Z_NEGATIVE` / `COMPOSITE_NEGATIVE_LOCAL` / `COMPOSITE_MEMBER_OVERLAP` | 几何非法 |
| 422 | `ROTATE_ANGLE_INVALID` / `ROTATE_NOT_ALLOWED` | 旋转非法 |
| 404 | `COMPOSITE_NOT_FOUND` / `MEMBER_NOT_FOUND` | 组合/成员不存在 |
| 422 | `CARGO_ID_REQUIRED` / `SPLIT_CARGO_IDS_REQUIRED` / `SPLIT_INVALID_SCOPE` | 单件/拆分参数缺失或范围非法 |
| 422 | `SPLIT_UNSUPPORTED_UNITIZED` / `EXPAND_UNSUPPORTED_UNITIZED` | 实体集成不支持拆分/展开 |
| 422 | `PLAN_ID_REQUIRED` / `EXPECTED_PLAN_HASH_REQUIRED` / `PLAN_HAS_NO_BINS` / `PLAN_CARGO_NOT_IN_MASTER` / `PLAN_CARGO_DIM_MISMATCH` / `UNITIZED_NOT_PLACEABLE_WITHOUT_MEMBERS` | 计划桥接输入非法 |
| 404 | `PLAN_NOT_FOUND` | 计划版本不存在 |
| 409 | `PLAN_HASH_STALE` / `CANNOT_EDIT_ARCHIVED_PLAN` | 计划哈希过期 / 已归档 |
| 422 | `COMPOSITE_INVALID` / 400 `COMPOSITE_ERROR` | 兜底（`ValueError` / 未预期异常） |

### `POST /composites/{composite_id}/recombine`

```json
{
  "cargo_ids": ["APPAREL-BOX-B01-0001", "..."],
  "layout": { "rows": 3, "cols": 4 },
  "origin": { "x": 0, "y": 0, "z": 0 },
  "name": "重组后的组合",
  "operation_id": "recombine-1"
}
```

- 返回 `{new_composite: composite_view, superseded_composite_id, operation_id, ...}`；
  旧组合状态置 `SUPERSEDED` 并追加一条版本；新组合从 v1 开始，成员实例转移到新组合。
- 错误：409 `COMPOSITE_ALREADY_SUPERSEDED`；其余同创建/操作。

## 4. 专项场景

### `POST /scenarios/cast-iron-stack`

```json
{
  "base_sku": "CAST-CRATE", "top_sku": "APPAREL-BOX",
  "top_count": 10, "layout": { "rows": 2, "cols": 3, "layers": 2 },
  "container_code": "40GP", "customer_scope": null
}
```

响应 `data`（节选）：

```json
{
  "scenario": "large_cast_iron_crate_bottom_apparel_cartons_on_top",
  "base": { "...cargo_type_view" }, "top": { "...cargo_type_view" },
  "verdict": "UNKNOWN_REQUIRES_EVIDENCE | FEASIBLE_INDEPENDENT_RECOMPUTE | VIOLATION_TOP_LOAD_EXCEEDED | VIOLATION_BEARING_AREA_EXCEEDED | NOT_ALLOWED",
  "reasons": ["TOP_LOAD_BEARING_EVIDENCE_MISSING"],
  "evidence_complete": false,
  "independent_recompute": false,
  "load_check": {
    "top_weight_kg": 65.0, "capacity_kg": 100.0, "weight_ok": true, "margin_kg": 35.0,
    "top_footprint_area_mm2": 480000.0, "base_top_area_mm2": 1920000.0,
    "bearing_area_ratio": 0.25, "bearing_area_ok": true, "bearing_zone_within_base": true,
    "arrangement": {"rows":2,"cols":3,"layers_used":2,"slots_per_layer":6},
    "stackable": true, "stackable_known": true, "top_load_bearing_known": true
  },
  "rule_evaluation": {"status": "...", "snapshot_hash": "...", "fired_rules": [...],
                      "outputs": {...}, "unknowns": [...], "conflicts": [], "is_authoritative": false},
  "is_authoritative": false,
  "validator_note": "规则中心仅编译约束/条件；最终方案合法性仍由独立 Validator 判定"
}
```

- 无承载证据：`verdict="UNKNOWN_REQUIRES_EVIDENCE"`，`evidence_complete=false`。
- 证据完整后按 `load_check` 独立复算：超重 → `VIOLATION_TOP_LOAD_EXCEEDED`；承压面积超限 →
  `VIOLATION_BEARING_AREA_EXCEEDED`；否则 `FEASIBLE_INDEPENDENT_RECOMPUTE`。
- 422 `SCENARIO_INPUT_INVALID`（缺 `base_sku/top_sku` 或 `top_count<=0`）。

## 5. 浏览器端参考实现

`frontend/src/api/composite.ts` 是上述接口的 TypeScript 封装（`createCargoType`、
`createBatch`、`createComposite`、`applyCompositeOperation`、`recombineComposite`、
`evaluateCastIronScenario` 等）；页面调用约定：

- 每次操作生成唯一 `operation_id`（`web-<timestamp>-<seq>`），预览与提交复用同一 id；
- 预览始终带 `preview:true, persist:false, expected_hash=<已持久化哈希>`；
- 提交带 `preview:false, persist:true, expected_hash=<已持久化哈希>`，成功后刷新版本/哈希；
- 失败显示 `code: message`，不更新本地持久化版本。

## 6. 验证

- 后端：`reports/evidence/cr01-backend-tests.log`（20 passed，含本 API 全部错误分支）；
- 浏览器：`reports/evidence/cr01-p3v-composite-browser-evidence.json`（真实登录后调用同一组
  HTTP 端点，预览/提交/重组/场景，版本 v1→v2→v3→重组 v1）。
