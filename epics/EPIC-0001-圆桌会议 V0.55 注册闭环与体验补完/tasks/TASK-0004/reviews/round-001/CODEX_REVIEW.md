## 审查结论

可进入人工验收。

本仓后台侧实现满足 TASK-0004 验收口径：注册开关已通过 `system_settings.registration_open` 统一读写，后台 UI/API 已接线；用户列表、启用/禁用、重置密码链路已存在且可用；禁用与重置密码都会 bump `session_version`，旧 cookie 会失效；注册开关操作也已纳入审计日志。

已验证：
- `npm run build`：通过
- `SMOKE_PORT=18790 node scripts/smoke.mjs`：全部通过，覆盖注册开关闭环、用户启停、重置密码、审计与 session 行为

说明：主仓 `/api/register` 实际拒绝注册、用户端注册入口隐藏不在本仓代码内，仍需在 TASK-0001/联调阶段做端到端人工验收。本仓已提供共享 SQLite key 与后台写入端。

## 问题清单

无阻塞问题。

<!-- VERDICT: pass -->
