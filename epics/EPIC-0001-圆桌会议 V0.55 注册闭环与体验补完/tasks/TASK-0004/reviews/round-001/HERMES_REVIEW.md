好的，代码阅读和实测都完成了。现在出具正式 review。

---

## 审查结论

本次提交针对 TASK-0004 验收标准逐条达标：

1. 注册开关：后端 `PUT/GET /api/admin/settings/registration` 完整实现，入参强制布尔（fail-closed）、审计留痕、缓存失效一应俱全。前端 SettingsPanel 有状态徽标 + 切换按钮 + 权威性说明文案。配置存 `system_settings` 表 `registration_open` key，与主仓共享同一 SQLite，口径明确：后台写、主仓读。
2. 用户列表 + 禁用/启用：`listUsers`、`setUserActive` 后端 + 前端 `UsersPanel` 均已就位，禁用 bump `session_version` 令旧 cookie 失效，有"不能禁用自己"安全兜底。
3. 后台重置密码：`resetPassword` 改密 + bump `session_version`，闭环"忘记密码联系管理员"。
4. 与主仓口径对齐：key `registration_open`、表 `system_settings`、JSON 布尔值格式，与主仓现有 `SELECT value_json FROM system_settings WHERE key=?` 同构读取方式完全对齐。主仓只需按 TASK-0001 接入读取端即可端到端闭环。

冒烟测试 44 项全部通过（含注册开关 5 个专项用例），前端 vite build 通过。代码逻辑清晰、注释到位、安全设计合理。

可进入人工验收。

## 问题清单

| # | 严重度 | 描述 | 定位 |
|---|--------|------|------|
| 无 | — | 未发现阻塞级或严重问题 | — |

补充观察（非阻塞，供后续迭代参考）：
- `settings.js` 缓存是进程内 Map，无 TTL 过期。后台进程自身读写不受影响（写入时同步更新缓存），但如果未来后台水平扩展为多实例，缓存一致性会有问题。当前单实例场景无影响。
- `smoke.mjs` 的 `SMOKE_PORT` 默认 4790 在本机落入 Windows 排除端口段需手动覆盖，但这是环境特定问题，不影响 CI 或其它机器。
- 主仓读取端尚未实现（属 TASK-0001），后台写入端已就绪，端到端验证需两任务联调。

<!-- VERDICT: pass -->
