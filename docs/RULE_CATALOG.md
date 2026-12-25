# Rule Catalog（首批规则目录）

> 数据来源：`backend/app/services/rule_v2/catalog.py::baseline_catalog()`，
> 与 `GET /api/v1/rule-center/v2/catalog` 返回一致。`IMPLEMENTED` / `PARTIAL` / `CATALOG_ONLY`
> 是实现状态，**不得把目录条目当作已生效校验**。
>
> 初始种子策略（`engine.ensure_catalog`）：仅 `IMPLEMENTED` 的规则以 `APPROVED` 入库参与评估；
> 其余以 `PROPOSED` 入库，作为规则治理目录与后续实现清单，不参与硬约束判定。

## 汇总

| 统计 | 数值 |
| --- | --- |
| 规则总数 | 32 |
| 规则域 | 6（货物属性 6 / 堆码与承载 8 / 重量与重心 6 / 空间与几何 5 / 装卸作业 4 / 客户与经验知识 3） |
| 效力（初始） | HARD 11 / CONDITIONAL 9 / SOFT 8 / ADVISORY 4 |
| 生命周期（初始） | APPROVED 12 / PROPOSED 20 |
| 实现状态 | IMPLEMENTED 12 / PARTIAL 10 / CATALOG_ONLY 10 |

实现状态含义：

- `IMPLEMENTED`：在现有求解/校验路径中有对应强制校验，规则中心编译输出可直接对应；
- `PARTIAL`：部分实现或仅在部分场景生效，缺口需在实现说明中标注；
- `CATALOG_ONLY`：仅目录化知识与治理条目，尚无执行代码，**不产生硬约束判定**。

## 货物属性 `cargo_properties`（6）

| 规则 ID | 名称 | 效力 | 生命周期 | 实现状态 | 来源 |
| --- | --- | --- | --- | --- | --- |
| `RC2-CARGO-001` | 不允许旋转 | HARD | APPROVED | IMPLEMENTED | 包装运输标志（运输包装指示标志：不得翻转/旋转） |
| `RC2-CARGO-002` | 不允许侧放（仅允许正立） | HARD | APPROVED | IMPLEMENTED | 包装储运图示标志（向上） |
| `RC2-CARGO-003` | 指定朝向 | CONDITIONAL | PROPOSED | CATALOG_ONLY | 客户装箱要求（需逐票确认） |
| `RC2-CARGO-004` | 易碎货物禁止在其上方堆码 | CONDITIONAL | APPROVED | IMPLEMENTED | 包装储运图示标志（易碎物品） |
| `RC2-CARGO-005` | 防潮要求提示 | ADVISORY | PROPOSED | CATALOG_ONLY | 包装储运图示标志（怕雨） |
| `RC2-CARGO-006` | 货物兼容性隔离 | CONDITIONAL | PROPOSED | CATALOG_ONLY | 客户或承运人兼容性规定（需逐票确认） |

## 堆码与承载 `stacking_load_bearing`（8）

| 规则 ID | 名称 | 效力 | 生命周期 | 实现状态 | 来源 |
| --- | --- | --- | --- | --- | --- |
| `RC2-STACK-001` | 最大堆码层数 | HARD | APPROVED | IMPLEMENTED | （通用堆码限制，`source_type=STANDARD`） |
| `RC2-STACK-002` | 不可堆码货物承重要求 | HARD | APPROVED | IMPLEMENTED | （不可堆码约束） |
| `RC2-STACK-003` | 顶部允许承载重量 | HARD | APPROVED | IMPLEMENTED | （顶部承载 `max_top_load_kg`） |
| `RC2-STACK-004` | 接触面积与支撑比例 | CONDITIONAL | PROPOSED | PARTIAL | 堆码稳定性与接触面工程实践 |
| `RC2-STACK-005` | 重货在下、轻货在上 | SOFT | PROPOSED | PARTIAL | 装载作业通行实践 |
| `RC2-STACK-006` | 指定承重区域 | CONDITIONAL | PROPOSED | CATALOG_ONLY | 大型木箱/设备底托承重结构说明（需补充证据） |
| `RC2-STACK-007` | 垫板与荷载分散 | ADVISORY | PROPOSED | CATALOG_ONLY | 装载加固通行实践 |
| `RC2-STACK-008` | 禁止堆放于特定货物顶部 | HARD | APPROVED | IMPLEMENTED | （`forbid_stacked_on`） |

## 重量与重心 `weight_balance`（6）

| 规则 ID | 名称 | 效力 | 生命周期 | 实现状态 | 来源 |
| --- | --- | --- | --- | --- | --- |
| `RC2-WEIGHT-001` | 集装箱总载重上限 | HARD | APPROVED | IMPLEMENTED | 集装箱箱体铭牌 / 箱型规格 |
| `RC2-WEIGHT-002` | 局部载荷限制 | CONDITIONAL | PROPOSED | CATALOG_ONLY | 柜底局部承载能力说明（需柜型证据） |
| `RC2-WEIGHT-003` | 地板承载限制 | CONDITIONAL | PROPOSED | CATALOG_ONLY | 箱型技术规范 |
| `RC2-WEIGHT-004` | 纵向重心优化 | SOFT | PROPOSED | PARTIAL | 装载配载实践 |
| `RC2-WEIGHT-005` | 横向偏载控制 | SOFT | PROPOSED | PARTIAL | 装载配载实践 |
| `RC2-WEIGHT-006` | 重量分布优化 | SOFT | PROPOSED | PARTIAL | 装载配载实践 |

## 空间与几何 `spatial_geometry`（5）

| 规则 ID | 名称 | 效力 | 生命周期 | 实现状态 | 来源 |
| --- | --- | --- | --- | --- | --- |
| `RC2-SPACE-001` | 柜体内部尺寸约束 | HARD | APPROVED | IMPLEMENTED | 箱型规格（权威表） |
| `RC2-SPACE-002` | 柜门净空约束 | HARD | APPROVED | IMPLEMENTED | 箱型规格（门洞尺寸） |
| `RC2-SPACE-003` | 边界与超出禁止 | HARD | APPROVED | IMPLEMENTED | （边界/越界校验） |
| `RC2-SPACE-004` | 货物间距要求 | SOFT | PROPOSED | PARTIAL | 装卸操作需要 |
| `RC2-SPACE-005` | 区域限制（客户分区） | CONDITIONAL | PROPOSED | CATALOG_ONLY | 客户分区要求（需逐票确认） |

## 装卸作业 `loading_operations`（4）

| 规则 ID | 名称 | 效力 | 生命周期 | 实现状态 | 来源 |
| --- | --- | --- | --- | --- | --- |
| `RC2-OPS-001` | 装卸优先级 | SOFT | PROPOSED | PARTIAL | 客户装卸顺序要求 |
| `RC2-OPS-002` | 卸货顺序（后进先出可及性） | SOFT | PROPOSED | PARTIAL | 客户送货顺序 |
| `RC2-OPS-003` | 叉车/吊装作业空间 | ADVISORY | PROPOSED | CATALOG_ONLY | 现场装卸作业规范 |
| `RC2-OPS-004` | 客户分区（装卸便利） | CONDITIONAL | PROPOSED | CATALOG_ONLY | 客户送货分区要求 |

## 客户与经验知识 `customer_expert_knowledge`（3）

| 规则 ID | 名称 | 效力 | 生命周期 | 实现状态 | 来源 |
| --- | --- | --- | --- | --- | --- |
| `RC2-CUST-001` | 客户额外限制（只能更严格） | HARD | APPROVED | IMPLEMENTED | 客户规则档案 |
| `RC2-CUST-002` | 企业作业规范 | SOFT | PROPOSED | PARTIAL | 企业装箱作业规范 |
| `RC2-EXPERT-001` | 已验证师傅经验（仅建议/软约束） | ADVISORY | PROPOSED | PARTIAL | Expert Knowledge Library（需审核记录） |

## 机器可读字段

`GET /rule-center/v2/catalog` 返回每条规则的完整视图：`rule_id/rule_version/rule_name/
rule_domain/severity/status/approval_status/implementation_status/applicability/preconditions/
parameters/definition/source_type/source_reference/evidence/jurisdiction/customer_scope/
override_policy/content_hash`，并附带：

- `rule_domains`：`[{key, label}]`（顺序同 `catalog.RULE_DOMAINS`）；
- `severities` / `severity_rank` / `statuses` / `allowed_transitions` / `source_types` /
  `implementation_statuses`；
- `summary`：`total_rules`、`by_domain`（含 `label/total/approved/hard/implemented/partial/
  catalog_only`）、`by_severity`、`by_status`、`implementation`、`catalog_only_rules`。

新增/修改规则请走规则生命周期（`POST /rules` → `transition` 或 `POST /rules/{id}/versions`），
不要直接编辑种子；`IMPLEMENTED` 标注必须有对应实现与测试证据（`docs/RULE_CENTER_V2.md` §10）。
