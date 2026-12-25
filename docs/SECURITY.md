# 安全策略

## 认证与会话

- 密码使用 PBKDF2-HMAC-SHA256（200,000 次迭代，随机 16 字节盐）存储。
- 会话为 HMAC-SHA256 签名的无状态 token，携带 `token_version`；修改密码/登出/停用账号后
  旧 token 立即失效。
- 生产环境必须设置强随机 `SPF_AUTH_SECRET`；未设置时进程启动生成随机密钥（重启即失效）。
- 登录失败限制：默认 5 次失败后锁定 15 分钟（`SPF_LOGIN_MAX_ATTEMPTS` / `SPF_LOGIN_LOCK_SECONDS`）。
- 无自助注册、无密码找回；账号由管理员或 `accounts.json` 维护。

## 权限模型

- 角色：`admin`（全部模块、账号管理）与 `sales`（按 `modules` 授权）。
- `access_level=read` 时写操作被拒绝（`optional_write` / `require_write` 守卫）。
- `SPF_STRICT_MODULE_ACCESS` 默认 `true`：未携带有效 Bearer token 的正式业务请求返回
  401 `AUTH_REQUIRED`；开发/测试需要显式设为 `false` 才允许匿名访问。
- 微信登录 `WX_APPID` / `WX_APPSECRET` 只从服务端环境变量读取，绝不进入代码、日志或响应。
- V351 方案按 `case_key` 绑定创建者归属（`resource_ownership` 表）；非管理员跨用户访问
  返回 403 `RESOURCE_FORBIDDEN`；历史无归属方案仅对已认证用户开放，避免桌面端回归。
- 服务端每次请求重新校验 token、模块权限与资源归属；前端隐藏菜单不构成安全边界。

## 数据边界

- 正式库与实验库分离；实验库默认位于主 SQLite 同目录的 `experiments.db`。
- 实验路由生产环境不注册；`/api/v1/health` 不暴露敏感内部路径。
- 上传大小上限 `SPF_MAX_UPLOAD_BYTES`（默认 30 MB）。
- 报告导出只接受服务端方案库中的冻结快照，忽略请求体中的任何 `_db` 或类似字段。

## 报告漏洞

不要在公开 issue 中披露漏洞细节。请通过仓库所有者提供的私有渠道报告，并附复现步骤与影响评估。
本仓库尚处于内部阶段，未建立公开安全邮箱（`UNVERIFIED`）。
