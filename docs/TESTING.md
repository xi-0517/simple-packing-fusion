# 测试策略与当前证据

## 后端

- 测试框架：pytest 9，全部测试位于 `backend/tests/`（测试模块 141 个文件，含 conftest/固件）。
- 运行：`./.venv/Scripts/python -m pytest tests -q -p no:cacheprovider`。
  大量重复运行后可设 `PYTEST_KEEP_TMP=1` 跳过会话末清理（`conftest.py` 支持），避免一次性删除
  工作区临时目录造成卡顿。
- 隔离：`conftest.py` 将临时目录固定在仓库内 `.pytest_tmp/`（可被 gitignore 忽略），每个用例
  使用独立数据目录与实验数据库；不触碰正式端口 8000 与任何已有数据。
- 未覆盖样本：`test_excel_cargo_import.py` 的两个示例真实版式样本用例因客户原文件不入库，
  以 `pytest.xfail("NOT_COVERED(REQ_SAMPLE)…")` 显式标记为预期失败，不伪造通过。
- PDF 报告字体：Linux / CI 环境需要任一完整的中文字体（`app/services/fonts.py` 会跨平台查找，
  也可用 `SPF_CJK_FONT` 指定；工作流安装 `fonts-noto-cjk` 并导出该变量）。不同字体的文本提取
  存在差异（不断行空格、兼容汉字、变体连字符等），由 `conftest.py` 的 PDF 文本规范化统一；
  只有单文件 TrueType 字体可被 ReportLab 子集化，使用 TTC/OTF（如 Noto Sans CJK）时
  两个"报告文件体积要小"的断言会自动跳过，其余报告用例照常执行。

### 测试分类

| 分类 | 代表文件 |
| --- | --- |
| 求解与几何 | `test_*layer*`、`test_*stacking*`、`test_*weight*`、`test_*placement*` |
| 方案生命周期与锚定 | `test_v351_plan_contract.py`、`test_v351_gate1r_contract.py`、`test_v37_anchor_hardening.py`、`test_v37_solve_anchor.py`、`test_v37_quality_gate.py` |
| 报告/导出 | `test_*report*`、`test_*export*`、`test_simple_packing_api.py` |
| 实验与任务治理 | `test_v56_task_lifecycle.py`、`test_v53_guards_and_tasks.py`、`test_v511_stack_semantics.py`、`test_v511_2d_repair_adapter.py`、`test_v511_production_route_gate.py` |
| 认证与权限 | `test_*auth*`、`test_*access*`、`test_*module*` |
| Excel 导入 | `test_excel_*`、`test_*parse_session*` |
| **CR-01 Rule Center V2**（8 项） | `test_cr01_rule_center_v2.py`：目录诚实状态、HARD 生命周期不可跳验证、HARD 冲突剔除、缺证据 UNKNOWN、条件项与已批准例外、确定性快照与持久化、经验不可 HARD/需证据/仅 advisory、案例仅待审核建议 |
| **CR-01 / P3.1 Composite Loading Unit**（13 项） | `test_cr01_composite_unit.py`：批量逐件实例与续号、SKU_BATCH 非物理单元、4×3 余量保留、余量 2/26、MOVE 相对位置与 ROTATE 刚体/负 z、单件重叠零写入、预览零写入/幂等/哈希守卫、SPLIT/EXPAND/recombine、UNITIZED 校验与操作、V351 计划桥接预览/提交/重放、铸件木箱 UNKNOWN→独立复算、XYZ 整体位移与失败零写入、**P3.1 无成员 `UNITIZED_LOAD` 单一实体（含 SPLIT/EXPAND 拒绝与 `VIRTUAL_GROUP` 仍要求成员）** |

### 当前结果（公开发布验证）

| 运行 | 结果 | 说明 |
| --- | --- | --- |
| 全量后端（本地 Windows，含中文字体） | `1320 passed, 48 skipped, 178 xfailed, 9 warnings in 1063.89s`（exit 0） | 发布前最终验证；日志为本地文件，不随仓库分发 |
| 全量后端（GitHub Actions，Ubuntu + Noto Sans CJK） | 见 Actions 运行记录 | 工作流安装 `fonts-noto-cjk` 并设置 `SPF_CJK_FONT` 后执行同一命令 |

### 已知根因修正记录

- `test_v351_report_ignores_caller_supplied_db`：原测试在创建方案时未携带服务端解析会话，
  在 `anchor_policy=require` 默认契约下返回 422 `PARSE_SESSION_REQUIRED`。该测试目的是验证
  报告导出不信任请求体中的 `_db`，与输入锚定无关。修正方式是在测试请求中显式声明
  文档化的 `anchor_policy="legacy"`（不放松锚定门、不修改受保护路由语义、不改变原断言）。

## 前端

- 类型检查：`npx tsc -b`（0 错）。
- 单元测试：Node 原生 test runner（`npm test`，由 `scripts/test-command.mjs` 依据 Node 版本
  自动选择类型剥离参数）。`frontend/tests/` 共 46 个文件、449 个用例全部通过；其中
  `tests/motion.test.ts`（9 项）覆盖 tokens、11 态反馈表、状态转换矩阵、cubic-bezier 缓动、
  reduced-motion 双路径 CSS、无 rAF 环境 tween 落终值、probe 计数（`rebuildsDuringMotion`）、
  `sampleFps` 结构化返回；P3.1 新增 `tests/p31-free-placement.test.ts`（6 项，路径/最终位置
  解耦、重叠/越界拒绝、悬停不伪造落定、物理搬运路径仍生效）与
  `tests/p31-manip-convergence.test.ts`（4 项，界面只有「关 / 屏幕」、历史模式归一为 screen、
  主工作台默认屏幕调整）。
- 构建：`npm run build`（`tsc -b` + Vite 7 生产构建）成功；仅保留既有主包 >1100kB 的
  chunk 体积提示（非错误）。
- 结果日志保存在本地验证目录（`e2e-artifacts/`、`reports/evidence/`），不随仓库分发。

## 真实浏览器 E2E（Playwright）

- 配置：`frontend/playwright.config.ts`，`baseURL` 默认 `http://127.0.0.1:8012`（隔离实例），
  `workers: 1`（共享单一 SQLite 数据目录），90s/用例；可用 `PW_BASE_URL`、`PW_CHROMIUM_EXECUTABLE`
  覆盖；凭据只来自环境变量 `PW_USER` / `PW_PASSWORD`，未提供则 `test.skip`。
- 运行：先启动隔离实例
  `SPF_AUTH_SECRET=<local> backend/.venv/Scripts/python scripts/run_local.py --port 8012 --data-dir ./local-data --experimental`，
  再执行 `cd frontend && PW_USER=... PW_PASSWORD=... npx playwright test`。
- 规格：
  - `e2e/fusion-shell.spec.ts`（既有）：登录门、Dockview 四面板、页面导航与登出。
  - `e2e/cr01-composite-motion.spec.ts`（新增 3 项）：
    1. 组合工作台：50 件批量录入 → 4×3 建组（5 层含 2 件余量）→ 3D 悬停/点击选中 → 拖拽
       预览 → 整体 X+100 / 旋转 90° / 抬升 +300 预览 → 提交 v2 → 重力落位 → 提交 v3 →
       重组；断言 FPS 采样（50 件 60.2 FPS）、`engineInitCount=1`、`engineDisposeCount=0`、
       `rebuildsDuringMotion=0`、`stateLossEvents=0`、成员偏移 `maxDeviation=0`、旋转距离漂移 0、
       预览不持久化、页面/面板动画、应用内减少动效开关；
    2. 规则中心 V2：6 域 tab、评估 `CONDITIONAL` + UNKNOWN、确定性快照哈希、持久化快照、
       创建经验 DRAFT/ADVISORY → 确认 → 提升 HARD 422 `EXPERT_CANNOT_BE_HARD` → 提升 SOFT 成功；
    3. 减少动效：系统 `prefers-reduced-motion: reduce` 下时长 0ms、`tweenStarts=0`、无缩放/
       位移动画但状态反馈仍写入（`validating/rotating/success`），权威坐标立即生效。
  - `e2e/p31-workflow.spec.ts`（P3.1 新增 2 项）：
    1. 操控收敛与人工自由摆放默认态：`__labProbe.transportMode()` 为 `free`、
       `pathCollision=false`、`finalPositionCheck=true`；Segmented 仅「关 / 屏幕」且
       `manipMode=screen`；
    2. 成员为空的 `UNITIZED_LOAD` 单一实体创建 → EXPAND 422 拒绝 → 加入正式装箱工作台 →
       主工作台「组合货物」采纳 → 待装清单出现该物理货物。
- 本轮公开发布验证未重跑浏览器 E2E（需要本机启动隔离实例并提供 `PW_USER` / `PW_PASSWORD`）；
  历史本地记录为 6 passed，探针/交接/性能证据文件保存在本地 `reports/evidence/`（不随仓库分发），
  设计口径见 `docs/MOTION_DESIGN_SYSTEM.md` §6。

## 证据等级

- `VERIFIED`：本仓库实际执行并留有日志/产物。
- `REPORT_RECORDED`：依据源项目报告或代码审阅记录，未在本仓库重跑。
- `UNVERIFIED` / `BLOCKED`：未执行或被外部条件阻塞，均如实标注。
