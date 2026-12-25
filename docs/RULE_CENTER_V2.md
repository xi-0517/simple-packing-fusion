# Rule Center V2（CR-01 · 目标 A）

> 状态：`VERIFIED`（后端 CR-01 共 20 项测试通过：8 项规则中心 + 12 项组合单元；真实浏览器 E2E 通过，见
> `reports/evidence/cr01-backend-tests.log`、`reports/evidence/cr01-rule-v2-browser-evidence.json`）。
>
> 权威边界：**规则中心只编译「硬约束 / 条件要求 / 优化目标 / 建议」，不是方案合法性的终审者。**
> 任何评估结果 `is_authoritative=false`；最终方案是否合法仍由独立 Validator
> （`app/services/simple_packing/validator.py` + `plan_authority.validate_snapshot`）判定。

## 1. 目标与不变量

1. 统一承接客户规则、行业标准、企业作业规范与师傅经验，替代散落的临时 if 分支。
2. 缺失证据时保持 `UNKNOWN` / `CONDITIONAL`，**绝不推定为通过**。
3. `HARD` 规则不得跳过验证直接批准（`DRAFT/PROPOSED → APPROVED` 被拒绝）。
4. 师傅经验知识库永不自动生成 `HARD` 规则；历史案例只能产生待审核建议（`PENDING_REVIEW`）。
5. 评估完全确定性：同一输入 + 同一规则快照 → 同一 `snapshot_hash`。
6. 规则生命周期 append-only 版本化：编辑已存在规则必须追加新版本（新版本从 `DRAFT` 起）。
7. 受保护核心语义（`validator.py`、`n_layer.py`、`v351_plan_lifecycle.py`、
   `plan_authority.py`、`parse_anchor.py`、`routes.py`）未作任何修改。

## 2. 模型

### 2.1 六大规则域

| key | 中文 | 覆盖内容 |
| --- | --- | --- |
| `cargo_properties` | 货物属性 | 不可旋转/不可侧放、易碎禁堆、防潮、兼容性隔离、指定朝向 |
| `stacking_load_bearing` | 堆码与承载 | 最大层数、不可堆码、顶部承载、承压面积、重下轻上、垫板 |
| `weight_balance` | 重量与重心 | 总重上限、局部载荷、地板承载、纵向/横向重心与重量分布 |
| `spatial_geometry` | 空间与几何 | 柜内尺寸、门洞净空、越界禁止、间距、客户分区 |
| `loading_operations` | 装卸作业 | 装卸优先级、后进先出可及性、叉车/吊装空间、卸货分区 |
| `customer_expert_knowledge` | 客户与经验知识 | 客户额外限制（只能更严格）、企业规范、已验证师傅经验 |

### 2.2 四级效力

| 效力 | 语义 | 输出桶 |
| --- | --- | --- |
| `HARD` | 硬约束，违反即非法（仍须独立 Validator 复算） | `outputs.hard_constraints` / `hard_violations` |
| `CONDITIONAL` | 满足前提才成立；缺证据或需人工确认 → 条件项 | `outputs.conditional_requirements` |
| `SOFT` | 软偏好/优化倾向，可权衡 | `outputs.optimization_objectives` |
| `ADVISORY` | 仅建议与提示，不改变合法性 | `outputs.advisory_messages` |

排序：`SEVERITY_RANK = {HARD: 0, CONDITIONAL: 1, SOFT: 2, ADVISORY: 3}`。

### 2.3 五态生命周期

```
DRAFT ──▶ PROPOSED ──▶ VALIDATED ──▶ APPROVED ──▶ DEPRECATED
  │          │  ▲          │             │
  │          ▼  │          ▼             │
  └──────▶ DEPRECATED   (DRAFT)        (任意非终态可 DEPRECATED)
```

允许迁移（`catalog.ALLOWED_TRANSITIONS`）：

| 当前 | 允许到 |
| --- | --- |
| `DRAFT` | `PROPOSED`、`DEPRECATED` |
| `PROPOSED` | `VALIDATED`、`DRAFT`、`DEPRECATED` |
| `VALIDATED` | `APPROVED`、`PROPOSED`、`DRAFT`、`DEPRECATED` |
| `APPROVED` | `DEPRECATED` |
| `DEPRECATED` | （终态） |

守卫（`services/rule_v2/engine.py`）：

- 非法迁移 → 422 `RULE_TRANSITION_INVALID`。
- `→ VALIDATED` 必须存在来源证据（`evidence` 或 `source_reference`）且 `definition` 非空，
  否则 422 `RULE_EVIDENCE_REQUIRED` / `RULE_DEFINITION_INVALID`。
- `→ APPROVED` 必须先处于 `VALIDATED`；`HARD` 规则直接从 `DRAFT/PROPOSED` 批准 →
  422 `RULE_REQUIRES_VALIDATION`。
- 新建规则若声明 `HARD` 且初始 `status=APPROVED` → 同样 422 `RULE_REQUIRES_VALIDATION`。
- 追加版本（`POST /rules/{rule_id}/versions`）克隆为新行、`rule_version+1`、状态重置为
  `DRAFT`、`approval_status=UNAPPROVED`。

### 2.4 元数据与来源追溯

每条规则保存：`rule_id`、`rule_version`、`rule_name`、`rule_domain`、`severity`、`status`、
`applicability_json`、`preconditions_json`、`parameters_json`、`definition_json`（含
`effect_key` / `effect_value` / `message`）、`source_type`（`REGULATION`/`STANDARD`/`INDUSTRY_PRACTICE`/`CUSTOMER`/`EXPERT`/`CASE_EVIDENCE`/
`INTERNAL_SPEC`/`UNSPECIFIED`）、`source_reference`、`evidence_json`、
`jurisdiction`、`customer_scope`、`effective_from/until`、`approval_status`、
`override_policy_json`（默认 `hard_cannot_be_overridden=true`、`customer_may_tighten=true`、
`customer_may_relax=false`）、`implementation_status`、`operator`、`created_at/updated_at`。

规则视图 `rule_view()` 原样返回上述字段，供审计与前端展示。

### 2.5 冲突检测

评估时若同一 `(cargo_id, effect_key)` 上有两条 **`HARD`** 规则给出不同的 `effect_value`：

- 追加冲突记录 `{code: "HARD_RULE_CONFLICT", cargo_id, effect_key, rules:[{rule_id, rule_version, effect_value}], message}`；
- 参与冲突的规则 **从本次输出的硬约束 `outputs.hard_constraints` 中剔除**（不会任选一条"获胜"）；
- 评估 `status = "CONFLICT"`，`outputs` 中不包含冲突规则；`fired_rules` 仍保留这些规则的命中
  记录（其含义是"规则条件命中过"），消费方必须以 `outputs` / `conflicts` 为准，不能仅凭
  `fired_rules` 认定存在有效硬约束。

### 2.6 RuleSet Snapshot

- `SCHEMA_VERSION = "rc2.snapshot.v1"`。
- 每次评估生成 `snapshot_hash = sha256(canonical JSON)`，包含：schema 版本、参与的规则
  （`rule_id/rule_version/content_hash/severity/implementation_status`）、输出、冲突、unknowns。
  相同输入与规则集重复评估哈希一致（浏览器 E2E 实测两次评估哈希相同）。
- `POST /evaluate` 带 `persist=true` 时写入 `rc2_rule_snapshots`（`snapshot_id`、`snapshot_hash`、
  `rules_json`、`outputs_json`、`unknowns_json`、`conflicts_json`、`context_json`、`packages_hash`），
  可用 `GET /snapshots/{snapshot_id}` 取回；默认 `persist=false` 只计算不落库。

## 3. 评估语义

`engine.evaluate(db, packages, context, persist=False, operator=None)`：

1. 仅加载 `status == "APPROVED"` 的当前规则版本参与编译（`active_only`）。
2. 对每个货物包按 `applicability` 匹配规则（`cargo_fields` 支持
   `eq/ne/in/not_in/gte/lte/gt/lt/truthy/falsy`，并可按 `exists/not_exists` 判定字段存在性；
   另支持 `container_codes`、`customer_scope` 与 `effective_from/until` 生效窗口）、检查
   `preconditions`（证据/上下文），匹配成功记入 `fired_rules`。
3. 按 `severity` 分类输出：
   - `hard_constraints`：命中的 `HARD` 规则；
   - `conditional_requirements`：命中的 `CONDITIONAL` 规则；
   - `optimization_objectives`：命中的 `SOFT` 规则；
   - `advisory_messages`：命中的 `ADVISORY` 规则 + 已确认的专家建议（`expert.advisory`）。
4. 证据缺失不猜测：
   - `_base_unknowns` 对缺少 `stackable_known`/`stackable` 的包给出 `STACKABILITY_UNKNOWN`；
     缺少 `top_load_bearing_known` / `max_top_load_kg` 给出 `TOP_LOAD_UNKNOWN`；
   - 规则前置证据缺失 → `PRECONDITION_EVIDENCE_MISSING`；
   - 参数未解析 → `RULE_PARAMETER_UNRESOLVED`。
5. 状态判定优先级：`CONFLICT` > `VIOLATION` > `CONDITIONAL` > `OK`。
6. `approved_exceptions`（`context["approved_exceptions"]`，每项需含 `rule_id`、`cargo_id`
   或 `"*"`，以及 `reason` 或 `evidence`）可解决指定货物的条件项，标记为
   `RESOLVED_BY_APPROVED_EXCEPTION`（仅限已批准例外，不消除缺失证据类 `UNKNOWN` 的原始事实）。
7. 返回 `{schema_version, status, outputs, conflicts, unknowns, fired_rules, rules,
   snapshot_hash, snapshot_id?, persisted, is_authoritative: False}`。

> 注意：`rules` / `fired_rules` 中的 `rule_version` 与 `content_hash` 用于把结果锚定到具体
> 规则版本；`rules` 是本次参与评估的规则清单，`fired_rules` 是实际命中的规则（带哈希）。

## 4. 与 Solver / Validator 的集成边界

| 角色 | 职责 | 是否权威 |
| --- | --- | --- |
| Rule Center V2（`services/rule_v2`） | 编译约束/条件/目标/建议；冲突检测；UNKNOWN 保留 | 否（`is_authoritative=false`） |
| Solver（2D/3D/Hybrid/人工） | 消费硬约束与优化目标作为搜索/排序输入；不得把规则中心结果当合法性证明 | 否 |
| 独立 Validator（`validator.py` + `plan_authority.validate_snapshot`） | 对最终方案快照逐项复算几何、重量、承载、边界等；唯一合法性判定 | **是** |
| V351 生命周期（`v351_plan_lifecycle`） | 追加版本、哈希链、确认冻结、审计 | 权威状态机 |

- 组合单元写入正式计划时（`services/composite/plan_bridge.py`）同步构造 `per_bin.coords` 与
  `composite_units`，调用 `plan_authority.validate_snapshot(new_snapshot)` 得到
  `validator_verdict`；只有验证通过且请求要求提交时才通过 `lifecycle.retarget(...)` 追加
  DRAFT 版本，`is_authoritative` 归 Validator/生命周期所有，而非规则中心。
- 铸件木箱顶载专项场景（`POST /composite/scenarios/cast-iron-stack`）同样返回
  `is_authoritative=false`，并在 `rule_evaluation` 中附带规则中心评估结果；证据完整后由
  服务端独立复算重量余量与承压面积（见 `COMPOSITE_LOADING_UNIT.md` §5）。

## 5. 师傅经验知识库与案例反馈

详见 `docs/EXPERT_KNOWLEDGE_GUIDE.md`。摘要：

- 经验条目创建为 `DRAFT`，`severity_hint` 仅允许 `SOFT` / `ADVISORY`，声明 `HARD` 或
  `CONDITIONAL` → 422 `EXPERT_CANNOT_BE_HARD`。
- 确认（`POST /experts/{id}/confirm`）到 `APPROVED` 必须提供 `evidence_refs` 或
  `success_cases`，否则 422 `EXPERT_EVIDENCE_REQUIRED`。
- 提升（`POST /experts/{id}/promote`）仅允许 `SOFT` / `ADVISORY`，提升为 `HARD` → 422
  `EXPERT_CANNOT_BE_HARD`；需先 `APPROVED`（否则 409）。
- 已批准经验只能以 `advisory_messages`（`expert.advisory`）形式输出，**不会写入 `rc2_rules`**。
- 历史案例（`POST /cases`）→ 推导建议（`POST /cases/{id}/suggestions`）只生成
  `rc2_expert_suggestions` 行（`status="PENDING_REVIEW"`），不自动创建或修改规则。

## 6. 首批规则目录

共 **32** 条基线规则（`catalog.baseline_catalog()`），初始只把真实实现的 12 条标记为
`APPROVED + IMPLEMENTED`，其余保持 `PROPOSED + PARTIAL/CATALOG_ONLY`，作为诚实目录而非
"声称已生效"：

| 维度 | 分布 |
| --- | --- |
| 规则域 | 货物属性 6 / 堆码与承载 8 / 重量与重心 6 / 空间与几何 5 / 装卸作业 4 / 客户与经验知识 3 |
| 效力 | HARD 11 / CONDITIONAL 9 / SOFT 8 / ADVISORY 4 |
| 生命周期初始值 | APPROVED 12 / PROPOSED 20 |
| 实现状态 | IMPLEMENTED 12 / PARTIAL 10 / CATALOG_ONLY 10 |

完整逐条目录（含来源）见 `docs/RULE_CATALOG.md`；`GET /rule-center/v2/catalog` 返回
`summary`（按域/效力/状态/实现状态聚合）与 `catalog_only_rules` 清单。

## 7. API

前缀 `/api/v1/rule-center/v2`，模块守卫 `simple-packing`；写操作额外要求 `optional_write`。
响应统一 envelope `{data, meta, error}`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/catalog` | 域/效力/状态/允许迁移/来源类型/实现状态 + 规则列表 + 聚合 summary |
| GET | `/rules?domain=&severity=&status=&active_only=` | 规则筛选列表 |
| POST | `/rules` | 新建规则（初始默认 DRAFT；HARD 不可直接 APPROVED） |
| GET | `/rules/{rule_id}?version=` | 规则详情（默认当前版本） |
| POST | `/rules/{rule_id}/versions` | 追加新版本（重置为 DRAFT） |
| POST | `/rules/{rule_id}/transition` | 生命周期迁移（`new_status`, `version?`, `note?`） |
| POST | `/evaluate` | 评估 `{packages, context?, persist?}` |
| GET | `/snapshots/{snapshot_id}` | 读取持久化快照 |
| GET/POST | `/experts` | 列出/创建经验条目 |
| POST | `/experts/{id}/confirm` | 人工确认（`confirmed_by`, `status`, `evidence_refs?`, `success_cases?`） |
| POST | `/experts/{id}/promote` | 提升为 `SOFT`/`ADVISORY`（`HARD` 被 422 拒绝） |
| POST/GET | `/cases`、`/cases/{id}` | 记录历史案例 |
| POST | `/cases/{id}/suggestions` | 由案例推导待审核建议（不写规则表） |

### 错误码

| HTTP | code | 触发 |
| --- | --- | --- |
| 422 | `RULE_ID_REQUIRED` / `RULE_ID_EXISTS` | 新建规则缺少/重复 ID |
| 422 | `RULE_DOMAIN_INVALID` / `RULE_SEVERITY_INVALID` / `RULE_STATUS_INVALID` | 枚举非法 |
| 422 | `RULE_SOURCE_TYPE_INVALID` / `RULE_IMPLEMENTATION_INVALID` / `RULE_DEFINITION_INVALID` | 元数据非法 |
| 422 | `RULE_EVIDENCE_REQUIRED` | 进入 VALIDATED 无证据/来源 |
| 422 | `RULE_REQUIRES_VALIDATION` | HARD 或未验证规则试图直接 APPROVED |
| 422 | `RULE_TRANSITION_INVALID` | 非法生命周期迁移 |
| 422 | `EXPERT_CANNOT_BE_HARD` / `EXPERT_EVIDENCE_REQUIRED` / `EXPERT_CONFIRMER_REQUIRED` / `EXPERT_STATUS_INVALID` | 经验条目越权/缺证据确认/缺确认人/状态非法 |
| 409 | `EXPERT_NOT_APPROVED` | 未批准经验尝试提升 |
| 404 | `RULE_NOT_FOUND` / `RULE_SNAPSHOT_NOT_FOUND` / `EXPERT_NOT_FOUND` / `CASE_NOT_FOUND` | 资源不存在 |

## 8. 实现文件

- 模型：`backend/app/models/rule_v2.py`（`Rc2Rule`、`Rc2RuleSnapshot`、`Rc2ExpertEntry`、
  `Rc2CaseRecord`、`Rc2ExpertSuggestion`）。
- 目录：`backend/app/services/rule_v2/catalog.py`、聚合 `report.py`。
- 引擎：`backend/app/services/rule_v2/engine.py`。
- 经验知识库：`backend/app/services/rule_v2/knowledge.py`。
- API：`backend/app/api/rule_v2.py`（注册于 `FORMAL_ROUTERS`）。
- 前端：`frontend/src/pages/RuleCenterV2Page.tsx`、`frontend/src/api/ruleV2.ts`
  （导航项「规则中心 V2」）。

## 9. 验证与证据

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 后端 CR-01 定向测试（含 8 项规则中心 + 12 项组合单元） | `20 passed, 1 warning in 21.60s`（exit 0） | `reports/evidence/cr01-backend-tests.log` |
| 真实浏览器 Rule Center V2 流程 | 6 域 tab、评估 CONDITIONAL + UNKNOWN、确定性哈希、快照保存、经验 HARD 拒绝 422 | `reports/evidence/cr01-rule-v2-browser-evidence.json`、`cr01-rule-center-v2.png` |
| 前端单测（含 `tests/motion.test.ts`） | 436 pass / 0 fail | `reports/evidence/frontend-checks.log` |

## 10. 已知限制（诚实标注）

- 32 条目录中仅 12 条为 `IMPLEMENTED + APPROVED`；10 条 `PARTIAL`、10 条 `CATALOG_ONLY`
  仅作为规则定义与治理目录存在，不参与硬约束判定。`implementation_status` 在 API/前端/
  文档中如实暴露，不把目录命中当作已实现校验。
- Rule Center V2 评估是约束编译层，**尚未替换**传统求解器内部的既有规则判断路径；求解器
  集成以硬约束/优化目标输出为输入，最终仍以 Validator 为准（见 §4）。
- 设备/环境证据为本地隔离实例（8012）与合成数据；未使用客户真实方案或生产数据。
- `HARD_RULE_CONFLICT` 当前只剔除冲突规则并报告，不提供自动消解策略（需人工修订规则）。
