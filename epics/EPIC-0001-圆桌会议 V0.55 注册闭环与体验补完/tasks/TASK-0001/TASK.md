# TASK-0001 主仓注册闭环（前端注册/改密页 + 后端 register/改密端点）

## 目标

在圆桌会议主仓补齐用户自助注册闭环：前端注册页/改密页 + 后端 /api/register 与自助改密端点，让真实用户能自己注册账号并登录使用，而不只靠管理员建号。

## 范围

要做：
- 后端 `/api/register` 端点：复用现有 `createUser`、登录同款限频机制、`createSessionToken` + `buildSetCookie`（注册成功即自动登录下发 cookie）
- 后端自助改密端点：复用现成 `session_version` bump 机制，改密后旧 cookie 立即失效
- 前端注册页：用户名 + 密码 + 确认密码，含前端校验（必填、两次一致、用户名/密码格式）
- `LoginPage` 加登录/注册切换入口（不另起落地页）
- 注册成功自动跳首页（拿到 cookie 直接进会议列表，不要求二次登录）
- 前端自助改密页，改密成功提示重新登录
- 注册关闭态：后台开关关闭时前端隐藏注册入口 + 对直链访问拦截提示，受同一配置控制

不在范围：头像集成、邮箱/手机验证、OAuth、计费、团队空间、视觉大改。后台注册开关的写入端在 TASK-0004（后台仓），本任务只做主仓侧读取与遵从。

## 验收标准

- /api/register 端点：复用 createUser + 登录同款限频 + createSessionToken/buildSetCookie 实现注册成功自动登录
- 自助改密端点：复用 session_version bump，改密后旧 cookie 立即失效
- 前端注册页：用户名+密码+确认密码，含必填/两次一致/格式校验
- LoginPage 登录/注册切换入口，不另起落地页
- 注册成功自动跳首页，不要求二次登录
- 自助改密页，改密成功提示重新登录
- 注册关闭态：前端隐藏入口 + 直链拦截，受同一配置控制
- E2E 覆盖：注册成功自动登录、重名拒绝、限频、注册关闭时拒绝、跨用户隔离仍成立、改密后旧 cookie 失效
- Codex 与 Hermes 两方 review 均 pass
- 许先生人工验收通过

## 备注

- 认证地基已是生产级（`auth.js` HMAC 签名 cookie + timingSafeEqual + session_version；`users.js` createUser/findUserByUsername + 唯一约束），本任务主要是组装而非从零造。
- 注册开关必须前后端同一份配置驱动，与 TASK-0004 后台仓对齐"开关读取/写入"口径，避免"后台关了、前端仍露注册入口"裂缝。
- 忘记密码入口的弹窗 UI 在 TASK-0002，不在本任务。
