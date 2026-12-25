# API 概览

统一前缀 `/api/v1`。所有响应采用 envelope：

```json
{ "data": { }, "meta": { "request_id": "...", "timestamp": "..." }, "error": null }
```

错误响应 HTTP 状态码表达语义，`error` 含 `code`、`message` 与可选上下文
（例如 `anchor_policy`、`hard_error_codes`、`details`）。

认证：除 `/health`、`/auth/*` 公开端点外，需要 `Authorization: Bearer <token>`。
`SPF_STRICT_MODULE_ACCESS` 默认 `true`（匿名请求一律 401 `AUTH_REQUIRED`）；
仅显式设置 `SPF_STRICT_MODULE_ACCESS=false` 的开发/测试实例允许匿名调用。
角色、模块权限与 V351 方案归属由服务端在每次调用重新校验。

## 1a. 共享原子草稿批次（PC + 小程序）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/loading/simple-packing/v351/plans/{plan_id}/draft-batch/preview` | dry-run 顺序模拟，不写库；返回候选 `plan_hash`、逐件结果与 Validator 裁决 |
| POST | `/loading/simple-packing/v351/plans/{plan_id}/draft-batch/commit` | 单事务追加一个 `DRAFT_PLAN` 版本；`expected_plan_hash` 乐观锁、稳定 `operation_id` 幂等重放、异体冲突 409、任意步骤失败整批回滚 |

请求包含 `operation_id`、`expected_plan_hash`、`operations[]`（`op_id` + `PLACE|MOVE|ROTATE|UNPLACE|SETTLE` + `cargo_id` + 位姿）。
预览与提交共用 `services/simple_packing/draft_batch.py:simulate_batch` 与权威 `plan_authority` / Validator。
`delivery_eligible` 永远由服务端版本行决定，不接受客户端写入。

## 1b. 微信小程序适配

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/miniprogram/auth/wechat-login` | `wx.login` code → 服务端 `code2Session` → 绑定本地账号 → 签发自有 Bearer token；缺 `WX_APPID`/`WX_APPSECRET` 时返回 503 `WX_CONFIG_MISSING` |
| GET | `/miniprogram/auth/config-status` | 仅返回布尔配置状态，不输出凭证 |
| GET | `/miniprogram/templates` | 官方通用装箱模板列表 |
| GET | `/miniprogram/templates/{template_id}` | 模板详情与字段说明 |
| GET | `/miniprogram/templates/{template_id}/instructions` | 填写说明 |
| GET | `/miniprogram/templates/{template_id}/download` | 下载字节一致的真实 XLSX（SHA-256 校验） |

## 1. 健康与认证

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 版本、环境、能力（实验 API 开关、OCR 禁用等） |
| POST | `/auth/module-hint` | 登录页副标题提示（不暴露账号是否存在） |
| GET | `/auth/config` | 认证配置（是否开放注册恒为否、模块列表） |
| POST | `/auth/login` | 账号密码登录，返回签名 token 与会话视图 |
| GET | `/auth/me` | 当前会话 |
| POST | `/auth/logout` | 吊销当前 token（递增 `token_version`） |
| POST | `/auth/change-password` | 修改密码（旧 token 立即失效） |
| GET/POST | `/auth/users` | 管理员列出/创建账号 |
| POST | `/auth/users/{id}/status` | 管理员启用/停用账号 |
| POST | `/auth/users/{id}/reset-password` | 管理员重置密码 |

## 2. 正式装箱（simple-packing）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/loading/simple-packing/parse` | 解析上传的 Excel/箱单 |
| POST | `/loading/simple-packing/solve` | 基础/多柜求解 |
| POST | `/loading/simple-packing/export`、`/export-pdf` | 导出方案 / PDF |
| GET | `/loading/simple-packing/containers`、`/container-library` | 箱型与箱型库 |
| GET | `/loading/simple-packing/full-load/profiles` | 满载可用规则档案 |
| POST | `/loading/simple-packing/full-load/solve`、`/multi-plan`、`/search-placement` | 满载求解 / 多方案 / 摆位搜索 |
| POST | `/loading/simple-packing/full-load/export-pdf`、`/export-guide-pdf` | 满载 PDF 与装柜指导书 |
| POST | `/loading/simple-packing/workstation/export-pdf` | 工作台导出 PDF |

关键错误码（锚定门）：`PARSE_SESSION_REQUIRED`、`PARSE_DIGEST_MISMATCH`（409）、
`PARSE_SESSION_NOT_ANCHORABLE`（409）、`INVALID_ANCHOR_POLICY`。

## 3. V351 方案生命周期

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/loading/simple-packing/v351/manual-parse-sessions` | 手工货物解析会话 |
| POST/GET | `/loading/simple-packing/v351/parse-sessions/{id}/amendments` | 记录/查看数据修订（唯一解决摘要不一致的途径） |
| POST | `/loading/simple-packing/v351/plans` | 创建 AUTO_PLAN（默认 `anchor_policy=require`） |
| POST | `/loading/simple-packing/v351/manual-plans` | 人工装柜方案 |
| GET | `/loading/simple-packing/v351/plans/{id}`、`/history` | 读取方案与历史 |
| POST | `/loading/simple-packing/v351/plans/{id}/validate` | 服务端校验（写入 VALIDATED_PLAN） |
| POST | `/loading/simple-packing/v351/plans/{id}/confirm` | 确认并冻结 `plan_hash` |
| POST | `/loading/simple-packing/v351/plans/{id}/{archive,undo,redo,restore}` | 归档与撤销/重做 |
| POST | `/loading/simple-packing/v351/plans/{id}/{draft,container-type,container-slots,support-surfaces}` | 草稿与场景上下文 |
| POST | `/loading/simple-packing/v351/plans/{id}/placements/{confirm,preview,move}`、`/unplace` | 人工摆放 |
| POST | `/loading/simple-packing/v351/plans/{id}/lab-validate`、`/lab-report.pdf`、`/report-3d` | 实验台校验与报告 |
| POST | `/loading/simple-packing/v351/plans/{id}/report/client`、`/internal` | 冻结快照导出 PDF（只信服务端计划库） |
| GET/POST/DELETE | `/loading/simple-packing/v351/lab-drafts` | 实验台草稿 |
| POST | `/loading/simple-packing/v3/confirmed-session/run` | 从已确认解析会话执行正式链 |

## 4. Excel 导入与规则

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/loading/excel/inspect`、`/import`、`/templates/learn` | 检查、导入、模板学习 |
| POST/GET | `/loading/excel/parse-sessions`、`/{id}`、`/edits`、`/revert`、`/acknowledge`、`/confirm` | 解析会话全生命周期 |
| GET/POST/PUT/DELETE | `/loading/customer-profiles[/{id}]`、`/versions`、`/export`、`/import`、`/explain`、`/plan` | 客户规则档案 |
| GET/POST | `/loading/conditions`、`/condition-sets[/{id}]` | 装载条件与条件集 |
| GET/POST/PATCH | `/loading/container-templates` | 箱型模板 |
| GET/POST | `/rule-center/capabilities`、`/rule-blocks[/compile]`、`/rule-sets[/{id}]`、`/compile-preview`、`/test` | 规则中心 |
| GET/POST | `/cargo-library/types`、`/validate`、`/templates`、`/annotate`、`/space/query-point` | 货物库 |

## 5. 实验路由（仅 development/test 且显式开启）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST/GET | `/hybrid-solver/tasks`、`/tasks/{id}`、`/tasks/{id}/cancel`、`/limits` | Hybrid 任务（并发上限 2、队列 4，超时 6s） |
| POST/GET | `/solver3d/*` | 3D 求解实验路由（非权威） |

生产环境（`SPF_APP_ENV=production`）下这些路由不注册，访问返回 404；即使开启开关，
实验产出 `is_authoritative_plan=false`，不能替代正式方案生命周期。

## 6. Rule Center V2（CR-01 A，`/rule-center/v2`）

模块守卫 `simple-packing`；写操作要求 `optional_write`。完整契约见 `docs/RULE_CENTER_V2.md`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/rule-center/v2/catalog` | 六大域/四级效力/五态生命周期/实现状态 + 规则列表 + summary |
| GET | `/rule-center/v2/rules?domain=&severity=&status=&active_only=` | 规则筛选 |
| POST | `/rule-center/v2/rules` | 新建规则（HARD 不可直接 APPROVED） |
| GET | `/rule-center/v2/rules/{rule_id}?version=` | 规则详情 |
| POST | `/rule-center/v2/rules/{rule_id}/versions` | 追加版本（重置 DRAFT） |
| POST | `/rule-center/v2/rules/{rule_id}/transition` | 生命周期迁移（`new_status/version?/note?`） |
| POST | `/rule-center/v2/evaluate` | 评估 `{packages, context?, persist?}`（输出硬约束/条件/优化目标/建议 + unknowns/conflicts + snapshot_hash） |
| GET | `/rule-center/v2/snapshots/{snapshot_id}` | 读取持久化 RuleSet Snapshot |
| GET/POST | `/rule-center/v2/experts` | 经验条目列表/创建（DRAFT，仅 SOFT/ADVISORY） |
| POST | `/rule-center/v2/experts/{id}/confirm` | 人工确认（`confirmed_by/status/evidence_refs?/success_cases?`） |
| POST | `/rule-center/v2/experts/{id}/promote` | 提升（SOFT/ADVISORY；HARD → 422 `EXPERT_CANNOT_BE_HARD`） |
| POST/GET | `/rule-center/v2/cases`、`/cases/{id}` | 案例记录 |
| POST | `/rule-center/v2/cases/{id}/suggestions` | 生成待审核建议（不写规则，`rules_created=0`） |

关键错误码：`RULE_REQUIRES_VALIDATION`、`RULE_TRANSITION_INVALID`、`RULE_EVIDENCE_REQUIRED`、
`EXPERT_CANNOT_BE_HARD`、`EXPERT_EVIDENCE_REQUIRED`、`EXPERT_NOT_APPROVED`（409）、
`RULE_NOT_FOUND`/`RULE_SNAPSHOT_NOT_FOUND`。评估返回 `is_authoritative=false`。

## 7. Composite Loading Unit（CR-01 B，`/composite`）

模块守卫 `simple-packing`；写操作要求 `optional_write`。完整契约见 `docs/COMPOSITE_API.md`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET/POST | `/composite/cargo-types` | SKU 主数据列表/创建 |
| GET/PATCH | `/composite/cargo-types/{ident}` | 读取/更新（含承载证据字段） |
| GET/POST | `/composite/batches` | 批量录入（`quantity` 件 → 逐件独立 `CargoInstance`） |
| GET | `/composite/batches/{batch_id}` | 批次详情（实例清单） |
| PATCH | `/composite/batches/{batch_id}/quantity` | 增/减数量（退役/续号，已占用不可减） |
| GET/POST | `/composite/composites` | 组合列表/创建（`VIRTUAL_GROUP`/`UNITIZED_LOAD`/`SKU_BATCH` 转批次） |
| GET | `/composite/composites/{id}` | 组合视图（local/world 坐标、envelope、版本/哈希、plan_ref） |
| GET | `/composite/composites/{id}/versions` | append-only 版本历史 |
| POST | `/composite/composites/{id}/operations` | 操作（MOVE/LIFT/ROTATE/SINGLE_ADJUST/SPLIT/EXPAND/UNPLACE）；`operation_id` 幂等、`expected_hash` 乐观锁、预览零写入、失败整体回滚；可带 `plan_id/expected_plan_hash/slot/plan_preview/commit_plan` 接入 V351 |
| POST | `/composite/composites/{id}/recombine` | 重组为新组合（旧组合 SUPERSEDED） |
| POST | `/composite/scenarios/cast-iron-stack` | 铸件木箱 + 上层纸箱顶载场景（缺证据 UNKNOWN；完整后独立复算；`is_authoritative=false`） |

关键错误码：`OPERATION_ID_REQUIRED`、`OPERATION_ID_CONFLICT`（409）、`COMPOSITE_HASH_MISMATCH`
（409）、`COMPOSITE_NOT_ACTIVE`（409）、`COMPOSITE_MEMBER_OVERLAP`、`COMPOSITE_Z_NEGATIVE`、
`UNITIZED_MEMBERS_EXCEED_OUTER`、`UNITIZED_WEIGHT_EXCEEDS_GROSS`、`SPLIT_UNSUPPORTED_UNITIZED`、
`PLAN_HASH_STALE`（409）、`PLAN_ID_REQUIRED`、`EXPECTED_PLAN_HASH_REQUIRED`、
`CANNOT_EDIT_ARCHIVED_PLAN`（409）。计划桥接结果归独立 Validator（`is_authoritative=true`
仅指 Validator 校验链路）。

完整 OpenAPI：开发模式下访问 `/docs`（FastAPI 自动生成）。
