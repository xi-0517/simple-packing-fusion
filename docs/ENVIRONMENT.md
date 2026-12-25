# 环境变量与运行配置

所有配置使用 `SPF_` 前缀，优先级：进程环境 > `backend/.env` > 代码默认值。

## 核心变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SPF_APP_ENV` | `development` | `development` / `test` / `production` |
| `SPF_DATA_DIR` | 空 | 一次性重定位：`<dir>/data/app.db` 与 `<dir>/storage/` |
| `SPF_DATABASE_URL` | `sqlite:///./data/app.db` | 正式数据库 |
| `SPF_STORAGE_DIR` | `./storage` | 文件存储根（original/templates/exports/work/hybrid_runs） |
| `SPF_EXPERIMENT_DATABASE_URL` | 空 | 实验数据库；为空时取主 SQLite 同目录 `experiments.db` |
| `SPF_ENABLE_EXPERIMENTAL_SOLVER_API` | `false` | 实验求解 HTTP 路由开关（仅 development/test 生效） |
| `SPF_AUTH_SECRET` | 空 | bearer token HMAC 密钥；空则每次启动随机生成 |
| `SPF_AUTH_ADMIN_BOOTSTRAP` | 空 | `username:password`，仅账号表为空时生效 |
| `SPF_ACCOUNTS_FILE` | `./accounts.json` | 手工账号与模块权限文件 |
| `SPF_STRICT_MODULE_ACCESS` | `true` | 未携带有效 token 的正式业务请求返回 401；开发/测试需显式设 `false` 才允许匿名访问 |
| `SPF_FRONTEND_DIST` | 空 | 构建后的前端目录；为空时回退 `../frontend/dist` |
| `SPF_CJK_FONT` | 空 | PDF 报告使用的中文字体文件；为空时自动查找系统字体（simhei/msyh/Noto Sans CJK/WenQuanYi 等） |

## 环境矩阵

| 场景 | APP_ENV | EXPERIMENTAL API | 数据目录 | 端口 |
| --- | --- | --- | --- | --- |
| 生产基线（受保护，不在本仓库启动） | production | 永不挂载 | 生产数据 | 8000（禁止开发占用） |
| 本地开发 | development | 默认关闭；`--experimental` 开启 | `./local-data`（gitignore） | 8012 |
| 自动化测试 | test | 测试按需 | pytest 临时目录 | TestClient |

## 隔离验证实例（端口 8012）

```bash
python scripts/run_local.py --port 8012 --data-dir ./local-data --experimental
```

`scripts/run_local.py` 强制规则：

1. 拒绝绑定 8000；
2. 拒绝 `SPF_APP_ENV=production`；
3. 始终设置 `SPF_DATA_DIR`（显式参数或 `<repo>/local-data`），不触碰任何已有生产数据目录。

## 账号文件

`backend/accounts.json`（已 gitignore）顶层键为 `users`，格式见 `configs/examples/accounts.example.json`：

- `email`（即登录用户名）、`display_name`、`role`（`admin`/`sales`）
- `password_hash`：`pbkdf2_sha256$200000$<salt_b64>$<hash_b64>`，用 `scripts/hash_password.py` 生成；
  新建账号也接受 ≥8 位的明文 `password`（同步时哈希），已存在账号保留原哈希
- `modules`：模块键列表（`sales` 必填，`admin` 缺省获得全部模块）
- `access_level`：`write` / `read`
- `must_change_password`：首次登录强制改密

模块键：`simple-packing`、`loading`、`loading-experiments`、`excel`、`templates`、
`customer-rules`、`history`、`accounts`。

## 前端变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `VITE_DEV_API_TARGET` | `http://127.0.0.1:8012` | 开发代理目标 |
| `FRONTEND_OUT_DIR` | `dist` | 构建输出目录（隔离构建用） |

## 示例文件

- `configs/examples/.env.example`
- `configs/examples/accounts.example.json`
