# Simple Packing Fusion

独立的「简易智能装箱」源码仓库：模块化单体（FastAPI + SQLAlchemy 2.0 + SQLite）与
React / TypeScript / Three.js / Dockview 前端，覆盖 2D/3D 装箱求解、专业工作台、人工装柜、
参数/规则中心、Excel 货物导入、以及隔离的 Hybrid / 3D 求解实验体系。

> 这是**源码仓库**，不是安装包。仓库不包含 EXE / MSI / 安装器，也不包含任何真实客户数据、
> 客户名称、真实账号文件或生产数据库；客户规则仅以一个合成示例档案（`sample_customer_profile.json`）示范。

## 能力概览

| 领域 | 内容 |
| --- | --- |
| 正式装箱求解 | 基础装箱（2D 分层/列/Hybrid）、满载多方 案（`full-load`）、3D 人工装柜与交互操控 |
| 方案权威生命周期 | `v351_plan_lifecycle`：DRAFT / AUTO_PLAN / VALIDATED_PLAN / CONFIRMED_PLAN，带哈希链与审计 |
| 规则与参数 | 客户规则档案、Rule Center（规则块编译/预览/测试）、**Rule Center V2**（六大域/四级效力/五态生命周期/冲突检测/确定性快照/经验知识库/32 条目录）、装载条件集、箱型模板、货物库 |
| 组合装载单元 | **Composite Loading Unit**：Cargo Type / Cargo Instance / Composite（SKU_BATCH 输入层、VIRTUAL_GROUP、UNITIZED_LOAD）、4×3 多层排布余量保留、整体/单件操作、展开/拆分/重组、V351 计划桥接、铸件木箱顶载场景 |
| 动态视觉 | **Motion Design System**：统一时长/缓动/状态转换/反馈表、三维交互反馈与状态胶囊、减少动态效果双路径、运行探针与 FPS 采样 |
| P3.1 人工摆放与交接 | 唯一「屏幕」Gizmo、默认人工自由摆放（路径与最终位姿判定解耦）、共享草稿 → 正式人工方案（V351）提交入口、组合编辑器 → 主工作台 `UNITIZED_LOAD` 单一实体交接 |
| Excel 导入 | 上传/检查/模板学习/解析会话/人工修订（amendment）/确认（经 `parse_anchor` 摘要锚定） |
| 报告导出 | 装载方案 PDF / 装箱清单 / 明细 CSV / 多方案对比 / 人工装柜报告 |
| 实验体系（隔离） | `experiments/hybrid`（候选池、Pareto、LNS、TD9 堆码三态、TD1 2D 修复适配）、`experiments/solver3d`、`experiments/shadow`、`experiments/full_load_v22`、`experiments/benchmarks` |
| 认证与权限 | 独立 `app.services.auth`（PBKDF2 密码、HMAC bearer token、模块级权限、accounts.json 同步） |
| 前端工作台 | Dockview 可配置工作台（Cargo Dock / 3D Viewport / Inspector / Diagnostics）、三维场景引擎、暂存区、Z 轴操控 |

## 仓库结构

```
backend/            FastAPI 应用（app/）、测试（tests/）、依赖清单
experiments/        独立实验求解体系（非生产权威）
frontend/           Vite + React + TypeScript 前端（src/、tests/、scripts/）
configs/            示例配置（examples/：环境变量与账号文件示例）
scripts/            开发启动器与运维辅助脚本（非安装器）
docs/               架构、开发、环境、API、测试、变更、路线图、来源映射
tests/              跨模块/集成测试占位
.github/workflows/  CI 工作流
```

## 快速开始（开发）

前置：Python 3.11+（已在 3.13 环境验证）、Node.js >= 22.6（推荐 23.6+）。

```bash
# 后端（隔离端口 8012，独立数据目录）
cd backend
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt      # Windows
# source .venv/bin/activate && pip install -r requirements-dev.txt  # POSIX
cd ..
python scripts/run_local.py --port 8012 --data-dir ./local-data

# 前端（另开终端）
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173 ，/api 代理到 127.0.0.1:8012
```

首次登录前准备账号：把 `configs/examples/accounts.example.json` 复制为
`backend/accounts.json`，用 `python scripts/hash_password.py <密码>` 生成
`password_hash` 替换占位符。详见 [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)。

生产基线端口 **8000 为受保护端口**：开发启动器拒绝绑定 8000；前端开发代理默认指向 8012。

## 验证

```bash
# 后端测试
cd backend && ./.venv/Scripts/python -m pytest tests -q

# 前端类型检查 / 单测 / 构建
cd frontend && npx tsc -b && npm test && npm run build

# 真实浏览器 E2E（需先启动隔离 8012 实例；凭据通过环境变量提供，不入库）
cd frontend && PW_USER=<账号> PW_PASSWORD=<密码> npx playwright test
```

当前测试结果与未覆盖项记录在 [docs/TESTING.md](docs/TESTING.md)。

## 示例数据说明

仓库内所有示例数据均为虚构合成，不来自任何真实客户或真实订单：

- `backend/app/resources/sample_customer_profile.json`（示例贸易有限公司 / DEMO TRADING CO., LTD.）
  是合成示例档案，用于演示客户级规则、重量口径与堆码策略的结构；
- `backend/tests/fixtures/`、`frontend/tests/fixtures/` 下的夹具与 `backend/app/api/hybrid_solver.py`
  内置货盘均为合成样例（件数、尺寸、重量均为构造值）；
- `backend/app/resources/scenario_registry.json` 为空场景注册表，不内置任何客户场景。

## 当前限制与已知边界

- **仅源码与合成示例**：不含真实客户档案、客户场景、原始箱单样本、生产数据库或账号文件。
  依赖本地样本的回归用例在样本缺失时会以 `xfail` / `skip` 显式标记，不会伪造通过（见
  [docs/TESTING.md](docs/TESTING.md) 与 `backend/tests/fixtures/REQUIRED_SAMPLES.md`）。
- **单机部署**：持久化使用 SQLite（主库与实验库分离）；无自助注册与密码找回，账号由管理员通过
  `accounts.json`（模板见 `configs/examples/accounts.example.json`）与 `scripts/hash_password.py` 维护。
- **默认访问控制较严**：`SPF_STRICT_MODULE_ACCESS` 默认为 `true`，未携带有效 token 的正式业务请求返回 401；
  本地开发需要时可显式设为 `false`。
- **实验求解非权威**：`experiments/` 下的 Hybrid / 3D / Shadow 求解仅作研究对照，不产出正式方案；
  对应 HTTP 路由默认不注册，需同时满足 `SPF_ENABLE_EXPERIMENTAL_SOLVER_API=true` 与
  `SPF_APP_ENV` 为 `development` 或 `test`。
- **PDF 导出依赖中文字体**：默认加载 Windows 的 `simhei.ttf`，缺失时退回 PyMuPDF 内置 CJK 字体
  （`china-s`）；不同环境的字形与分页可能略有差异。
- **性能基准样本不随仓库分发**：`experiments/benchmarks` 与 `backend/app/services/loading/v32/bench.py`
  保留用例注册表与哈希字段，但引用的历史样本文件需自备，缺样本时相关基准不会运行。
- **前端 E2E**：Playwright 用例需自备已启动的隔离实例（默认 `127.0.0.1:8012`）并通过环境变量
  `PW_USER` / `PW_PASSWORD` 提供凭据，未提供时自动跳过。

## 文档

- [架构](docs/ARCHITECTURE.md) · [来源映射](docs/architecture/SOURCE_PROVENANCE.md)
- [开发指南](docs/DEVELOPMENT.md) · [环境变量](docs/ENVIRONMENT.md)
- [API 概览](docs/API.md) · [测试策略](docs/TESTING.md)
- [Rule Center V2](docs/RULE_CENTER_V2.md) · [规则目录](docs/RULE_CATALOG.md) · [经验知识库指南](docs/EXPERT_KNOWLEDGE_GUIDE.md)
- [Composite Loading Unit](docs/COMPOSITE_LOADING_UNIT.md) · [Composite API](docs/COMPOSITE_API.md) · [Solver/Validator 集成](docs/SOLVER_VALIDATOR_INTEGRATION.md)
- [Motion Design System](docs/MOTION_DESIGN_SYSTEM.md) · [CR-01/P3-V 交付报告](docs/P3_CR01_DELIVERY_REPORT.md) · [P3.1 交付报告](docs/P3_1_DELIVERY_REPORT.md)
- [变更日志](docs/CHANGELOG.md) · [路线图](docs/ROADMAP.md)
- [贡献指南](docs/CONTRIBUTING.md) · [安全策略](docs/SECURITY.md)

## 许可证

[MIT License](LICENSE)。第三方依赖（FastAPI、SQLAlchemy、React、Ant Design、Three.js、Dockview 等）
遵循各自许可证。详见 [docs/architecture/SOURCE_PROVENANCE.md](docs/architecture/SOURCE_PROVENANCE.md)。
