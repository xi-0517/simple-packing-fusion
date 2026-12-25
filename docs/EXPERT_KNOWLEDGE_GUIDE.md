# 师傅经验知识库使用指南（Expert Knowledge Guide）

> 代码：`backend/app/services/rule_v2/knowledge.py`、模型 `app.models.rule_v2`
> （`Rc2ExpertEntry` / `Rc2CaseRecord` / `Rc2ExpertSuggestion`）、
> 前端 `RuleCenterV2Page.tsx` 经验卡片。
>
> **铁律：师傅经验永远不能自动成为 `HARD` 规则。** 经验只能作为 `SOFT` / `ADVISORY` 的
> 建议输出；若经验需要升级为硬约束，必须由人另行走正式规则生命周期
> （`docs/RULE_CENTER_V2.md` §2.3）创建规则并完成 `VALIDATED → APPROVED`。

## 1. 定位

- 把老师傅的装箱经验（如"铸件木箱顶部加 15mm 胶合垫板分散集中载荷"）记录为可追溯条目，
  在规则中心评估时以 `advisory_messages`（`code="expert.advisory"`）提示，不进入硬约束判定。
- 记录成功/失败案例与证据编号，形成可审核的知识积累。
- 历史案例（含人工修订、未装原因、触发的规则、Validator 结果、用户反馈）只能产生
  **待审核建议**（`PENDING_REVIEW`），不会自动写入 `rc2_rules`。

## 2. 数据模型

`rc2_expert_entries`（`Rc2ExpertEntry`）：

| 字段 | 说明 |
| --- | --- |
| `id` | 条目 ID |
| `title` / `description` / `recommended_action` | 经验标题、描述、建议动作 |
| `cargo_types_json` | 适用货物类型（SKU/类型 id/货物名称/cargo_id 等，可匹配评估包） |
| `scenario` | 适用场景（自由文本/标签） |
| `success_cases_json` / `failure_cases_json` | 成功/失败案例（结构化数组） |
| `evidence_refs_json` | 证据编号/引用列表（SOP 编号、检测报告等） |
| `status` | `DRAFT` / `PROPOSED` / `VALIDATED` / `APPROVED` / `REJECTED`（`EXPERT_STATUSES`） |
| `severity_hint` | 仅 `SOFT` / `ADVISORY`，创建/提升时硬校验 |
| `confirmed_by` / `confirmed_at` | 审核确认人与时间 |
| `version` | 每次确认/提升递增 |
| `created_by` / `created_at` / `updated_at` | 审计字段 |

`rc2_case_records`（案例）与 `rc2_expert_suggestions`（建议，含 `status="PENDING_REVIEW"`、
`source_case_id`、提议内容）独立存放；建议表与规则表 `rc2_rules` 无自动写入通道。

## 3. 状态与守卫

| 操作 | 守卫 / 结果 |
| --- | --- |
| 创建经验 `POST /experts` | 强制 `status="DRAFT"`、`severity_hint ∈ {SOFT, ADVISORY}`；声明 `HARD` 或 `CONDITIONAL` → **422 `EXPERT_CANNOT_BE_HARD`** |
| 确认 `POST /experts/{id}/confirm` | 必须提供 `confirmed_by`（否则 422 `EXPERT_CONFIRMER_REQUIRED`）；目标状态须为合法经验状态；`status=APPROVED` 时要求 `evidence_refs` 或 `success_cases` 非空（可随请求补充），否则 **422 `EXPERT_EVIDENCE_REQUIRED`**；`DRAFT → VALIDATED` 不强制证据但记录确认人 |
| 提升 `POST /experts/{id}/promote` | 仅允许 `SOFT` / `ADVISORY`；传 `HARD`（或其它）→ **422 `EXPERT_CANNOT_BE_HARD`**；条目必须已 `APPROVED`，否则 **409 `EXPERT_NOT_APPROVED`** |
| 评估输出 `POST /evaluate` | 仅 `APPROVED` 且与货物匹配的经验条目出现在 `outputs.advisory_messages`（`code="expert.advisory"`），**不改变 `hard_constraints/conditional_requirements/optimization_objectives`，不写 `rc2_rules`** |
| 案例记录 `POST /cases` → `POST /cases/{id}/suggestions` | 仅生成 `PENDING_REVIEW` 建议行；`rules_created` 恒为 0，规则总数不变 |

说明：`confirm` 的 `evidence_refs` / `success_cases` 会**合并追加**到条目既有列表（不覆盖历史）；
确认/提升均递增 `version`。

## 4. API 速查（前缀 `/api/v1/rule-center/v2`）

```http
POST /experts
{
  "title": "师傅经验：铸件木箱顶部加垫板",
  "description": "顶面集中载荷须加垫板分散，避免局部压坏木箱顶板",
  "recommended_action": "顶部加 15mm 胶合垫板",
  "cargo_types": ["CAST-CRATE"],
  "scenario": "cast_iron_crate_top_load",
  "severity_hint": "ADVISORY"
}
→ data: { id, status: "DRAFT", severity_hint: "ADVISORY", ... }

POST /experts/{id}/confirm
{ "confirmed_by": "qa-reviewer", "status": "APPROVED", "evidence_refs": ["SOP-2026-07"] }
→ 无证据/案例时 422 EXPERT_EVIDENCE_REQUIRED；带证据成功并记录 confirmed_by

POST /experts/{id}/promote
{ "severity": "HARD" }   → 422 EXPERT_CANNOT_BE_HARD（真实浏览器已验收）
{ "severity": "SOFT" }   → 200，severity_hint="SOFT"

GET  /experts?status=APPROVED&severity=SOFT
POST /cases             { case_key, source, original_plan, final_plan, manual_changes,
                          unplaced_reasons, triggered_rules, validator_result,
                          user_feedback, verification_status }
GET  /cases/{case_id}
POST /cases/{case_id}/suggestions   → 生成 PENDING_REVIEW 建议（不写规则）
```

## 5. 审核流程建议（人工）

1. **记录**：一线/师傅提交经验，保持 `DRAFT`，写清适用条件与建议动作。
2. **验证**：由复核人确认（`confirm` → `VALIDATED`），检查是否与既有 `HARD` 规则冲突。
3. **批准为经验**：提供 `evidence_refs`（SOP/检测报告/事故复盘）或 `success_cases` 后
   确认 `APPROVED`；此时才参与评估的 advisory 输出。
4. **提升级别**：可提升为 `SOFT`（软偏好，进入优化目标）或保持 `ADVISORY`（仅提示）；
   **不可**提升为 `HARD`。
5. **若要成为硬规则**：脱离经验库，走 `docs/RULE_CENTER_V2.md` 的规则生命周期：
   新建规则（`DRAFT`）→ `PROPOSED` → 补证据 `VALIDATED` → `APPROVED`，并配置 `IMPLEMENTED`
   状态前先有代码实现与测试。
6. **案例复盘**：把人工修订/未装原因/Validator 结果写入 `/cases`，由
   `/cases/{id}/suggestions` 生成待审核建议，人工评审后再决定是否进入步骤 5。

## 6. 前端演示路径

`frontend/src/pages/RuleCenterV2Page.tsx`「师傅经验知识库（永不可自动 HARD）」卡片：

1. 填写标题/描述/建议动作 → 点击「新增经验（DRAFT / ADVISORY）」→ 列表出现 `DRAFT` +
   `ADVISORY`，提示"需人工确认后才能参与建议输出，永不会自动成为 HARD 规则"。
2. 点击「尝试提升为 HARD（应 422 拒绝）」→ 前端先确认（`confirmed_by=qa-reviewer`,
   `status=APPROVED`, `evidence_refs=["SOP-2026-07"]`），再调用 promote HARD；页面显示
   `预期拒绝 → EXPERT_CANNOT_BE_HARD: 经验规则只能提升为 SOFT 或 ADVISORY；升级为 HARD
   必须走正式规则验证流程`，列表中条目已变为 `APPROVED`（`确认人 qa-reviewer`）但效力仍
   `ADVISORY`。
3. 点击「确认并提升为 SOFT」→ 提示"已提升为 SOFT（仅作为软偏好/建议），不会进入 HARD 约束"。

浏览器实测证据：`reports/evidence/cr01-rule-v2-browser-evidence.json`
（`expertKnowledge.hardPromotionRejected=true`、`rejectionCode="EXPERT_CANNOT_BE_HARD"`）。

## 7. 验证与限制

- 后端测试 `tests/test_cr01_rule_center_v2.py::test_expert_knowledge_cannot_be_hard_and_needs_review`
  与 `test_case_feedback_only_raises_pending_suggestions` 覆盖：创建 HARD 被拒、无证据确认 422、
  带证据确认成功、提升 HARD 422、提升 SOFT 200、APPROVED 经验仅输出 advisory 且规则表不变、
  案例仅生成 `PENDING_REVIEW` 建议（`rules_created=0`）。
- 经验匹配目前基于 `cargo_types` / SKU / 货物名称 / `cargo_id` 的字段包含匹配，不做自然语言
  语义匹配；建议内容为模板化建议，不调用外部 LLM。
- 经验状态机较规则生命周期简化（不进入 `rc2_rules` 的 `DRAFT/PROPOSED/VALIDATED/APPROVED/
  DEPRECATED` 五态），经验库的 `APPROVED` 只代表"经验经人工审核"，不代表硬规则批准。
