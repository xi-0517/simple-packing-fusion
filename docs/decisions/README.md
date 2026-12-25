# 架构决策记录（ADR）

## ADR-0001 认证模块独立于报价业务
- 状态：已采纳
- 决策：以新的 `app.services.auth`（PBKDF2 + HMAC token + 模块守卫）替代源项目中的
  `app.services.quotation.auth`，API 路由为 `/api/v1/auth/*`。
- 原因：报价业务不在 Fusion 范围内；认证被装箱、规则、导入等所有模块依赖，必须独立且无业务耦合。
- 影响：前端 token 键改为 `spf.auth.token`，会话存储键 `spf.auth.session`。

## ADR-0002 实验体系独立包与独立数据库
- 状态：已采纳
- 决策：实验求解代码位于顶层 `experiments/`，实验 ORM 使用独立 `ExperimentBase` 与
  `experiments.db`；实验 HTTP 路由仅在 `app_env ∈ {development,test}` 且
  `SPF_ENABLE_EXPERIMENTAL_SOLVER_API=true` 时挂载。
- 原因：实验输出可能不稳定且非权威；与正式库混用会污染审计与迁移。
- 影响：实验产出恒为 `is_authoritative_plan=False`；生产路由表不含实验路径。

## ADR-0003 HYBRID 任务并发槽位会计
- 状态：已采纳
- 决策：`HybridTaskRegistry` 把「队列保留」与「实际持有槽位」分开记账，`release(task_id)`
  仅对持有者幂等释放；排队任务取消只撤销保留。
- 原因：旧实现中取消/超时路径会对同一信号量重复释放，出现 `Semaphore released too many times`。
- 影响：`app/api/hybrid_tasks.py` 的 `_run_task` 仅在 `try_acquire` 成功后释放，并在 `finally` 按任务 ID 释放。

## ADR-0004 解析锚定默认 require，旧测试显式声明 legacy
- 状态：已采纳
- 决策：保持 V351 方案创建默认 `anchor_policy="require"`；历史测试
  `test_v351_report_ignores_caller_supplied_db` 的造数步骤显式声明 `anchor_policy="legacy"`。
- 原因：该测试断言报告导出忽略请求体 `_db`，与输入来源无关；422 来自后续新增的解析会话锚定门。
- 影响：不放松锚定契约、不改动受保护路由语义、不修改原断言。

## ADR-0005 开发端口与数据目录隔离
- 状态：已采纳
- 决策：开发启动器默认 8012 并拒绝 8000 与 production；前端开发代理默认 8012；
  测试临时目录固定在仓库 `.pytest_tmp/`。
- 原因：8000 为受保护生产基线；避免任何本地验证写入生产数据或占用生产端口。

## ADR-0006 许可证暂不选定
- 状态：待定（UNVERIFIED）
- 决策：仓库不声明开源许可证，保留所有权利。
- 原因：源项目缺少明确许可证，需所有者授权与第三方依赖审计后再选择。
