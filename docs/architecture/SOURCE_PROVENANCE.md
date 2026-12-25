# 来源映射（Source Provenance）

本仓库从四个**只读**源项目筛选并迁移装箱相关的最优实现；未修改任何源目录，未迁移客户数据、
真实账号配置或生产数据库。

源项目（只读）：

源项目为四个内部只读仓库（代号 release / candidate / repair / mainline），不随本仓库分发。

迁移方式：以导入闭包（AST/相对导入解析）确定最小文件集合，复制后改写包路径与隔离配置，
不复制无关业务（报价、报关、快递、单据模板填充、OCR、客户档案中的非装箱客户）。

## 后端

| Fusion 路径 | 源 | 说明 |
| --- | --- | --- |
| `backend/app/main.py` | 新写 | 仅挂载装箱业务路由；实验路由受环境门控 |
| `backend/app/core/config.py` | 新写 | `SPF_` 前缀、`SPF_DATA_DIR` 重定位 |
| `backend/app/models/__init__.py`、`entities.py` | release（裁剪） | 仅保留装箱相关表，移除 9 个无关模型 |
| `backend/app/models/auth.py`、`services/auth/` | 新写（替代 `app.services.quotation.auth`） | 独立认证与模块守卫 |
| `backend/app/api/{auth,health}.py` | 新写 | 认证与健康检查 |
| `backend/app/api/{loading,simple_packing,excel_import,customer_profiles,container_templates,conditions,rule_center,cargo_library}.py` 及对应服务 | release / candidate / repair | 取各源中最新且通过测试的实现 |
| `backend/app/services/simple_packing/v351_plan_lifecycle.py`、`plan_authority.py`、`parse_anchor.py`、`validator` 相关、`n_layer.py` | release / repair | 受保护核心语义，逐字保留 |
| `backend/app/api/solver3d.py`、`hybrid_solver.py`、`hybrid_tasks.py` | release/candidate（重构） | 改用独立实验库与隔离门控；`_run_task` 槽位释放修复 |
| `experiments/**` | release / candidate | 移入顶层包并改写相对导入；实验表使用 `ExperimentBase` |
| `backend/app/resources/` | release | 仅保留箱型库、货物库与一个合成示例客户档案（`sample_customer_profile.json`）；不包含任何真实客户档案与客户场景 |
| `backend/tests/` | release / candidate | 保留装箱相关测试模块（含候选模块；当前 `backend/tests/` 共 141 个测试文件，含 conftest/固件）；对缺失本地样本的用例标注 `xfail("NOT_COVERED(REQ_SAMPLE)…")` |

从各源择优的判定以「有对应测试且测试通过」为准；差异点记录在提交说明与 CHANGELOG。

## 前端

| Fusion 路径 | 源 | 说明 |
| --- | --- | --- |
| `frontend/src/main.tsx`、`App.tsx` | 新写 | Fusion 壳（登录门 + 4 个装箱页面） |
| `frontend/src/api/auth.ts` | 新写（替代 `api/quotation.ts`） | token 键 `spf.auth.token`、模块标签 |
| `frontend/src/pages/{SimplePacking,ExcelCargoImport,CustomerRulesPage,HybridLabPage,Gate5Access}.tsx` | release | 仅保留装箱闭包，引用改指 `api/auth` |
| `frontend/src/components/loading3d/**`、`workstation/**`、`manual/**`、`cargo/**`、`loading/**` | release / repair | 三维交互与统一工作台 |
| `frontend/src/design/{tokens.css,ui-v1.css,v3-shell.css,preferences.ts,V3ThemeProvider.tsx,railResize.ts}` | release | Design System 2.0 |
| `frontend/tests/` | release | 保留 42 个可运行的装箱/平台测试（删除 17 个引用已裁剪模块的测试） |
| `frontend/vite.config.ts` | release（修改） | 开发代理指向 8012，去除外部穿透域名 |

## 未迁移（明确出界）

- 报价（quotation）、报关、快递运费等非装箱业务线与客户专线工作台、费率卡管理
- 单据 OCR 识别/填单/模板字段定位/导出（`parsers`、`extraction`、`packing_list_adapter`）
- 与装箱无关的其它客户档案与专有配置
- 安装包/构建脚本（EXE/MSI）、生产环境配置、客户数据与样本文件（`samples/` 不入库）

## 许可证状态

本仓库以 MIT License 发布（见根目录 `LICENSE`）。第三方依赖仍遵循各自许可证。

## 证据等级约定

- `VERIFIED`：本仓库内命令/测试/脚本实际执行并留有可复核输出
- `REPORT_RECORDED`：结论来自读取源文件或报告，尚未在本仓库重跑
- `UNVERIFIED`：尚未验证或缺少授权/环境
- `BLOCKED`：被外部条件阻塞

## CR-01 / P3-V 新增实现（本仓库新写，不复制源项目代码）

以下模块为本仓库在 P1–P5 基础上新写的 CR-01 / P3-V 能力，均为本仓库原创实现，
未从四个只读源项目复制实现代码，也未修改任何源目录：

| Fusion 路径 | 性质 | 说明 |
| --- | --- | --- |
| `backend/app/models/rule_v2.py` | 新写 | Rule Center V2 与组合单元 ORM 模型（`rc2_*`、`composite_*`、`cargo_*`） |
| `backend/app/services/rule_v2/{catalog,engine,knowledge,report}.py` | 新写 | 规则目录、评估引擎、经验知识库、目录聚合 |
| `backend/app/api/rule_v2.py`、`backend/app/api/composite.py` | 新写 | 正式 API 路由（注册于 `FORMAL_ROUTERS`） |
| `backend/app/services/composite/{service,plan_bridge}.py` | 新写 | 组合单元领域服务与 V351 计划桥接（调用既有 `plan_authority.validate_snapshot`、`v351_plan_lifecycle.retarget`，不修改其实现） |
| `backend/tests/test_cr01_rule_center_v2.py`、`backend/tests/test_cr01_composite_unit.py` | 新写 | CR-01 合成数据测试（8 + 12 项） |
| `frontend/src/api/{ruleV2,composite}.ts`、`frontend/src/pages/{RuleCenterV2Page,CompositeWorkbenchPage}.tsx` | 新写 | 前端页面与 API 封装 |
| `frontend/src/design/{motion.ts,motion.css}`、`frontend/src/components/motion/MotionStatusPill.tsx`、`frontend/src/components/composite/CompositeViewport3D.tsx` | 新写 | P3-V Motion Design System 与组合三维视口 |
| `frontend/tests/motion.test.ts`、`frontend/e2e/cr01-composite-motion.spec.ts` | 新写 | 动效单测与真实浏览器 E2E |

对既有文件的修改仅限于接线：`backend/app/main.py`（导入并挂载新路由）、
`backend/app/models/__init__.py`（注册新模型）、`frontend/src/main.tsx`（安装动效环境）、
`frontend/src/App.tsx`（导航与页面路由/过渡容器）、`frontend/src/components/loading3d/LoadingWorkbench3D.tsx`
（探针接线）、`frontend/src/pages/{SimplePacking,HybridLabPage}.tsx`（状态胶囊接入）。
受保护核心语义文件（`validator.py`、`n_layer.py`、`v351_plan_lifecycle.py`、`plan_authority.py`、
`parse_anchor.py`、既有 `routes.py`）未改动。

证据等级：CR-01/P3-V 实现与验证记录为 `VERIFIED`（验证产物见本地 `reports/evidence/`，不入库）；源项目目录保持只读未修改。
