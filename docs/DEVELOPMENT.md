# 开发指南

## 环境准备

- Python 3.11+，Node.js >= 22.6（推荐 23.6+）。
- 后端依赖：`backend/requirements.txt`（运行）、`backend/requirements-dev.txt`（测试）。
- 前端依赖：`frontend/package.json`（`npm install`）。

```bash
# 后端
cd backend
python -m venv .venv
./.venv/Scripts/python -m pip install -r requirements-dev.txt   # Windows
# source .venv/bin/activate && pip install -r requirements-dev.txt  # POSIX
```

## 本地运行

```bash
# 1) 准备账号文件（首次）
cp configs/examples/accounts.example.json backend/accounts.json
./backend/.venv/Scripts/python scripts/hash_password.py "你的密码"
# 把输出替换 accounts.json 中的 REPLACE_WITH_GENERATED_HASH

# 2) 启动隔离后端（默认 8012，拒绝 8000 与 production）
python scripts/run_local.py --port 8012 --data-dir ./local-data
# 需要 Hybrid/3D 实验路由时加 --experimental

# 3) 启动前端开发服务器（/api 代理到 8012）
cd frontend && npm run dev
```

后端挂载前端构建产物：`npm run build` 后访问 `http://127.0.0.1:8012/` 可直接使用同源版本。

## 目录约定

- 后端模块按 `api → services → models/db/core` 单向依赖；`app.services.auth` 不依赖业务模块。
- 实验代码只放 `experiments/`，不得反向依赖 `app.api`。
- 前端业务页面放 `src/pages/`，可复用组件按领域放 `src/components/<domain>/`。

## 测试

```bash
# 后端全量
cd backend && ./.venv/Scripts/python -m pytest tests -q

# 单文件 / 单用例
./.venv/Scripts/python -m pytest tests/test_simple_packing_api.py -q
./.venv/Scripts/python -m pytest tests/test_v56_task_lifecycle.py -q

# 前端
cd frontend
npx tsc -b          # 类型检查
npm test            # Node test runner（Node 22.6+ 需 --experimental-strip-types，由 scripts/ 自动处理）
npm run build       # 类型检查 + Vite 生产构建
```

Windows 下首次运行全量后端测试可能较慢（SQLite 临时目录清理开销），建议使用文件日志记录结果：

```bash
./.venv/Scripts/python -m pytest tests -q --tb=line -rf > pytest.log 2>&1
```

## 受保护核心

以下文件的语义属于受保护契约，修改前必须：

1. 有可复现的失败用例或明确需求；
2. 以新增测试证明兼容或经批准变更；
3. 在 PR/提交说明中单独列出并附证据。

清单：`app/services/simple_packing/validator*`、`app/services/loading/n_layer.py`、
`app/services/simple_packing/v351_plan_lifecycle.py`、`plan_authority.py`、`parse_anchor.py`、
`app/api/simple_packing.py`（路由语义）。

## 前端工作台

- `ConfigurableWorkbench`（Dockview）四面板：`cargo-dock` / `viewport` / `inspector` / `diagnostics`。
- 三维交互逻辑位于 `src/components/loading3d/lab/`：`manipulationModes.ts`（模式与状态机）、
  `PhysicsLabPanel.tsx`（场景交互）、`manualFreePlacement.ts`、`labGravity.ts`、`labStaging.ts`、`zAxis.ts`。
- `freeMode` 默认关闭；重力与堆码约束保持在自动模式生效。

## 提交规范

- 一类变更一个提交，信息用祈使句说明「为什么」。
- 不提交 `.env`、`accounts.json`、数据库、`storage/`、`node_modules/`、构建产物、客户样本。
- 不修改、不重置任何源项目目录。
