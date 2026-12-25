# 贡献指南

## 开始之前

- 阅读 [ARCHITECTURE.md](ARCHITECTURE.md) 与 [DEVELOPMENT.md](DEVELOPMENT.md)。
- 不修改任何源项目目录（只读）；不提交 `.env`、`accounts.json`、数据库、`storage/`、客户样本。
- 不占用 8000 端口；本地验证使用 8012 与独立 `SPF_DATA_DIR`。

## 提交检查清单

- [ ] `cd backend && ./.venv/Scripts/python -m pytest tests -q` 无新增失败（xfail 保持显式）
- [ ] `cd frontend && npx tsc -b && npm test && npm run build` 通过
- [ ] 修改受保护核心时，提交说明列出原因、兼容性证据与新增测试
- [ ] 实验能力不进入生产路由；不改变 `is_authoritative_plan=false`
- [ ] 新配置使用 `SPF_` 前缀并更新 `docs/ENVIRONMENT.md`

## 代码风格

- Python：4 空格缩进，类型注解优先，公共函数保留中文或英文 docstring 说明不变量。
- TypeScript：严格模式，避免 `any`；业务纯逻辑与 UI 分离，便于 Node test runner 直接测试。
- 提交信息使用祈使句，说明动机与影响面。
