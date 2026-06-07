# TASK-0001 — 主仓注册闭环（前端注册/改密页 + 后端 register/改密端点）

> 由 import_plan.py 从 计划.md 导入。这是调度器交给 Agent 的事实源之一。

所属 Epic：EPIC-0001 圆桌会议 V0.55 注册闭环与体验补完
目标项目：E:\AI项目\圆桌会议
是否 git 仓库：True
设计阶段：False
参与 review：codex, hermes
最大返修轮数：2

## 验收标准
- 后端新增 /api/register 端点，复用 createUser、登录同款限频机制、createSessionToken + buildSetCookie 实现注册成功自动登录
- 后端新增自助改密端点，复用 session_version bump，改密后旧 cookie 立即失效
- 前端新增注册页（用户名+密码+确认密码，含必填/两次一致/格式前端校验）
- LoginPage 加入登录/注册切换入口，不另起落地页
- 注册成功后自动跳首页（拿到 cookie 直接进会议列表，不要求二次登录）
- 前端新增自助改密页，改密成功提示重新登录
- 注册关闭态：后台开关关闭时前端隐藏注册入口并对直链访问拦截提示，受同一配置控制
- E2E 覆盖：注册成功自动登录、重名拒绝、限频、注册关闭时拒绝、跨用户隔离仍成立、改密后旧 cookie 失效
- Codex 与 Hermes 两方 review 均 pass
- 许先生人工验收通过
