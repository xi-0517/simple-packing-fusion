# Solver / Validator 集成说明（CR-01 边界与链路）

> 本文件说明 Rule Center V2 与 Composite Loading Unit 如何接入既有求解与校验链路，
> 以及为什么它们**没有**改变受保护核心语义。状态：`VERIFIED`（代码审阅 + 20 项 CR-01 后端
> 测试 + 4 项真实浏览器 E2E；受保护文件 `validator.py`、`n_layer.py`、
> `v351_plan_lifecycle.py`、`plan_authority.py`、`parse_anchor.py` 未改动）。

## 1. 职责边界

```
输入货物/箱型/客户规则
        │
        ▼
Rule Center V2（services/rule_v2）                 ── 只编译，不判合法
  outputs.hard_constraints   → 求解器硬过滤/约束
  outputs.conditional_requirements → 条件待确认/需证据
  outputs.optimization_objectives  → 求解目标/排序权重
  outputs.advisory_messages  → 提示/经验建议
  unknowns                  → 必须保留 UNKNOWN，不得当作通过
  is_authoritative=false
        │
        ▼
Solver（2D/3D/Hybrid/人工装柜/Composite 操作）      ── 产出候选/草稿
        │
        ▼
Composite plan_bridge（可选）                      ── 组合世界坐标 → Plan 快照
  build_plan_snapshot → plan_authority.validate_snapshot
        │
        ▼
独立 Validator（simple_packing/validator.py）      ── 唯一合法性判定
  plan_authority.validate_snapshot / 路由 /plans/{id}/validate
        │
        ▼
V351 生命周期（v351_plan_lifecycle）               ── append-only 版本 + 哈希链
  DRAFT_PLAN / VALIDATED_PLAN / CONFIRMED_PLAN / ARCHIVED_PLAN
```

| 组件 | 是否可宣称方案合法 | 是否写正式计划 | 受保护核心语义 |
| --- | --- | --- | --- |
| Rule Center V2 `evaluate` | 否（`is_authoritative=false`） | 否（仅规则快照表） | 否（新增独立服务） |
| Composite `apply_operation`（不带 `plan_id`） | 否 | 否（组合表） | 否 |
| Composite `plan_bridge` | 否（结果归 Validator） | 是，经 `lifecycle.retarget` 追加 DRAFT | 否（调用受保护 API，不改其实现） |
| Validator `validate_snapshot` | **是** | 否（纯校验） | **是，未改动** |
| V351 生命周期 `/confirm` | 冻结 `plan_hash` | 是 | **是，未改动** |

## 2. Rule Center V2 → Solver

- 规则中心评估结果结构（`evaluate`）：
  - `outputs.hard_constraints`：命中的 HARD 规则（含规则 id/version/effect_key/effect_value/
    message），供求解器做硬约束过滤与合法性前置；若存在 `CONFLICT`（同 `(cargo_id,effect_key)`
    两条 HARD 给出不同值），冲突规则已从输出剔除，求解器不得任选其一继续，应阻断并要求人
    工修订规则。
  - `outputs.conditional_requirements`：条件项（例如需承重区域证据/需逐票确认朝向），求解器
    不得把它当已满足；未提供 `approved_exceptions` 时保持条件待确认。
  - `outputs.optimization_objectives`：SOFT 规则（含方向/权重/描述），可作为求解排序或
    启发式权重来源。
  - `outputs.advisory_messages`：ADVISORY 规则 + 已批准师傅经验（`expert.advisory`），只提示。
  - `unknowns`：证据缺失项（`STACKABILITY_UNKNOWN`、`TOP_LOAD_UNKNOWN`、
    `PRECONDITION_EVIDENCE_MISSING`、`RULE_PARAMETER_UNRESOLVED`）。求解器/前端必须显式展示。
- `status` 语义：`OK`（无命中/全满足）、`CONDITIONAL`（存在条件项或 UNKNOWN）、`VIOLATION`
  （硬约束违反，如通用硬规则校验发现违规）、`CONFLICT`（规则冲突）。即使 `status=OK`，最终
  方案仍须通过独立 Validator。
- 当前仓库中**没有**把 Rule Center V2 直接插进既有 `n_layer.py` / 实验求解器内部循环：既有
  求解器继续沿用自己的规则/校验路径（受保护语义），Rule Center V2 作为独立编译层与前端
  评估台提供约束/目标/建议；二者对接以输出契约为边界。此边界是刻意的，避免触碰受保护核心
  语义与未经验证的求解回归。

## 3. Composite Loading Unit → V351 Plan

链路：`POST /composite/composites/{id}/operations`（带 `plan_id`、`expected_plan_hash`）
→ `plan_bridge.preview_or_commit` → `plan_bridge.commit_plan`。

1. **前置校验**（写任何行之前）：`plan_id` 必填（422 `PLAN_ID_REQUIRED`）；计划存在
   （404 `PLAN_NOT_FOUND`）；`expected_plan_hash` 必填（422 `EXPECTED_PLAN_HASH_REQUIRED`）
   且等于当前 `plan.plan_hash`（否则 409 `PLAN_HASH_STALE`）；非 `ARCHIVED_PLAN`（否则
   409 `CANNOT_EDIT_ARCHIVED_PLAN`）。
2. **快照构造**：`per_bin[slot].coords` 写入组合成员世界坐标（先清理其它 bin 中同 cargo_id
   的已放/未放记录），`composite_units` 追加/更新该组合元数据；成员主数据来自计划快照
   （缺失 422 `PLAN_CARGO_NOT_IN_MASTER` / 维度不一致 422 `PLAN_CARGO_DIM_MISMATCH`）。
3. **独立验证**：`plan_authority.validate_snapshot(new_snapshot)` 返回 `validator_verdict`，
   随结果返回（`is_authoritative=true`，authority 字符串注明
   `loading.validator.validate via plan_authority.validate_snapshot`）。
4. **原子提交**：同一数据库事务内追加 `CompositeUnitVersion` + `CompositeOperation`，最后
   调用 `lifecycle.retarget(db, plan_id=..., snapshot=..., validation=verdict, operation_id=
   f"CMP:{operation_id}", expected_hash=expected_plan_hash, ...)` 追加 DRAFT 计划版本；
   任一失败 `db.rollback()`（组合与计划零写入）。
5. **幂等**：同一 `CMP:<operation_id>` 已存在于计划历史时不再追加（`idempotent_plan_replay=
   true`）；组合操作本身由 `(composite_id, operation_id)` 幂等。
6. **预览**：`plan_preview=true` 或 `preview=true/persist=false` → `mode="PREVIEW"`，不写组合
   与计划。

已验证（`test_cr01_composite_unit.py::test_plan_bridge_preview_and_commit_append_draft`）：
预览零写入；错误 `expected_plan_hash` 409 零写入；提交后组合 v2、计划 revision 2、
`operation_id="CMP:op-plan-commit-0001"`、coords 6 件、`composite_units[0].composite_id`
正确、组合 `plan_ref` 指向新计划版本；同 op 重放幂等且历史仍为 2 条。

## 4. 专项场景与 Validator

`POST /composite/scenarios/cast-iron-stack` 只做证据检查 + 规则中心评估 + 独立复算（重量/
余量/承压面积），不写计划、不写规则，返回 `is_authoritative=false`。其结论不能替代正式
Validator 对整柜方案的校验；若要把该摆放写入正式计划，仍走上面 §3 的桥接 + Validator +
V351 生命周期。

## 5. 不变量检查清单（变更时必查）

- [ ] 不修改 `validator.py`、`n_layer.py`、`v351_plan_lifecycle.py`、`plan_authority.py`、
      `parse_anchor.py` 与既有 `routes.py` 语义（本 CR-01 未修改）。
- [ ] 规则中心评估结果恒为 `is_authoritative=false`；Validator 仍是唯一合法判定。
- [ ] 经验知识库不可创建/提升为 HARD，不写 `rc2_rules`。
- [ ] 组合操作 `preview` 零写入；`operation_id` 必填；哈希不符 409；失败整体回滚。
- [ ] 计划桥接提交必须经 `lifecycle.retarget`（append-only），不得直接改计划快照或状态。
- [ ] 8000 生产基线不启动、不修改；验证只用隔离 8012 实例与合成数据。
- [ ] 证据等级标注遵守 `docs/architecture/SOURCE_PROVENANCE.md`（VERIFIED / REPORT_RECORDED /
      UNVERIFIED / BLOCKED）；未授权不选择开源许可证。
