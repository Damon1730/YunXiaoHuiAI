# TASK-0004 开发日志 — 后台系统注册开关 + 用户管理 + 重置密码

任务：在圆桌会议后台管理系统补齐「注册开关 / 用户列表与启停 / 后台重置密码」，落地「忘记密码联系管理员」闭环，并与主仓 register 端点的开关读取口径对齐。

## 进场盘点（先确认已有 vs 缺口）

进场后通读了 server 与 admin-src 全量代码，结论：

- 用户管理（列表 / 详情 / 启停 / 重置密码）后端 + 前端**已完整实现**：
  - 后端 `server/users.js`：`listUsers / getUserDetail / setUserActive / resetPassword / createUser`，启停与改密均 bump `session_version`（旧 cookie 失效）。
  - 后端 `server/index.js`：`/api/admin/users`、`/active`、`/password` 路由齐全，含「不能禁用自己」「Web 不能建 admin」收敛。
  - 前端 `UsersPanel.jsx` / `UserDetail.jsx`：列表、搜索、详情、启停按钮、重置密码输入框俱在。
- 注册开关**后端逻辑已写但未接线**：`server/settings.js` 有 `getRegistrationOpen/setRegistrationOpen`，`server/migrate.js` 有 `REGISTRATION_OPEN_KEY`/默认值/seed（均为本次进场前的未提交改动）。但 `server/index.js` **未 import、未挂任何路由**，前端**无任何 UI**。

因此本次实际工作聚焦在「把注册开关从底层模块接到 API + 前端 + 自测」，并校验用户管理/重置密码的既有实现满足验收。

## 修改文件

- `server/index.js`
  - 从 `./settings.js` 增加 import：`getRegistrationOpen`、`setRegistrationOpen`。
  - 新增 `GET /api/admin/settings/registration`，返回 `{ registrationOpen }`（读取端与主仓 `/api/register` 读同一份 `system_settings.registration_open`）。
  - 新增 `PUT /api/admin/settings/registration`，body `{ open: boolean }`。入参强制真正布尔（非布尔 → 400，fail-closed，避免 `'false'` 字符串被当真值打开注册）；写入后记审计 `set_registration_open`（before/after 快照），返回 `{ registrationOpen }`。
- `admin-src/api.js`
  - 新增 `getRegistrationOpen()` 与 `setRegistrationOpen(open)` 两个客户端方法。
- `admin-src/components/SettingsPanel.jsx`
  - 在原「专家上限」面板之上新增「自助注册开关」卡片：状态徽标（开放中/已关闭）+ 开关按钮（开放→红色「关闭注册」，关闭→主色「开放注册」）+ 右侧说明栏（写入端=本后台、读取端=主仓 /api/register、配置来源=registration_open）。顶部 summary 增加「自助注册」指标。
  - 文案明确「权威开关、非仅前端隐藏入口」「主仓读取端直接拒绝注册」「不会出现后台关了前端仍露注册入口的裂缝」。
- `admin-src/App.jsx`
  - settings tab 标签由「专家上限」改为「系统设置」，描述改为「注册开关与专家上限」（已不止专家上限一项）。
- `admin-src/components/AuditPanel.jsx`
  - `ACTION_LABELS` 增加 `set_registration_open: '修改注册开关'`，使新审计动作在日志页正常显示中文。
- `scripts/smoke.mjs`
  - 新增注册开关闭环用例（9d~9f）：默认开放 → 关闭返回 200/open=false → 读回 false（持久化）→ 非布尔入参 400 → 重新开放。
  - 审计断言扩展为同时校验 `set_registration_open`。
  - `PORT` 改为 `Number(process.env.SMOKE_PORT || 4790)`，默认值不变，仅便于在端口受限环境用 `SMOKE_PORT` 覆盖跑测（不影响线上/CI 既有行为）。

> 说明：`server/settings.js`、`server/migrate.js` 的注册开关底层实现为进场前已存在的未提交改动，本次未改其逻辑，仅依赖并接线。其内置的「读取端兜底（取不到/非布尔→回落默认开放）」与「seed 默认开放」与验收口径一致。

## 与主仓口径对齐确认

- 后台与主仓**共享同一个 SQLite**，注册开关存于共享表 `system_settings`，key 固定为 `registration_open`，值为 JSON 布尔（true=开放 / false=关闭）。单一来源定义在 `server/migrate.js`（`REGISTRATION_OPEN_KEY`），`settings.js` 复用，避免口径分叉。
- 已核对主仓 `E:\AI项目\圆桌会议\server\index.js`：它确实以 `CREATE TABLE IF NOT EXISTS system_settings + SELECT value_json FROM system_settings WHERE key=?` 的同构方式读取该表（现用于 `free_max_auto_roles_default`，带 30s TTL 缓存）。主仓 register 读取端按同一 key/同一表读取即可，无需后台再做任何适配。
- 后台是**写入端**（PUT registration），主仓 `/api/register` 是**读取端**（值为 false 时拒绝注册，TASK-0001 范围）。后台改值即时落库，主仓按短 TTL 最终生效——这与既有专家上限的跨进程缓存口径完全一致，不会出现「后台关了、前端仍露注册入口」的裂缝。

## 自测结果

1. 冒烟自检 `scripts/smoke.mjs`（受限环境用 `SMOKE_PORT=18790` 覆盖端口）：
   - 命令：`SMOKE_PORT=18790 node scripts/smoke.mjs`
   - 结果：**全部通过 ✓**（含全部既有用例 + 新增注册开关用例）。
   - 新增用例逐条通过：
     - 默认注册开关为开放（实际 true）
     - 关闭注册返回 200 且 open=false
     - 读回注册开关为关闭（持久化生效）
     - 注册开关非布尔入参返回 400
     - 重新开放注册返回 200 且 open=true
     - 审计含 create_user/disable_user/reset_password/set_max_auto_roles/set_registration_open
   - 既有用户管理/重置密码用例同样通过：建号 / 重名 409 / Web 建 admin 403 / 禁用 / 禁用后登录被拒 / 重置密码 / 不能禁用自己 / 审计留痕。
2. 前端构建 `npm run build`：**通过**（vite build，39 modules，dist-admin 产物生成，无报错）。
3. 冒烟产生的临时库/备份由脚本 `cleanup()` 跑完即清，已确认工作区无 `smoke-admin.db*` 残留；`dist-admin/` 在 `.gitignore` 内，不污染提交。

## 未完成风险

- 主仓 `/api/register` 读取端（值为 false 时拒绝注册、前端隐藏入口）属 **TASK-0001 范围**，不在本仓。本任务已确保后台写入端 + 共享配置口径就绪；待主仓按 key `registration_open` 接入读取端后，端到端「后台关闭即主仓拒绝注册」才完整闭环。建议两任务联调时实测一次：后台关 → 主仓 register 返回拒绝。
- 跨进程缓存一致性：后台改注册开关清的是**后台进程**缓存，主仓进程的缓存按其自身 TTL（专家上限处为 30s）最终生效，并非毫秒级即时。这是共享 SQLite 双进程的固有特性，与既有专家上限一致，非本次引入的新风险；如需更快生效，主仓读取端可缩短 TTL 或读时校验 `updated_at`。
- `scripts/smoke.mjs` 默认端口仍为 4790；本机 4790 落在 Windows 排除端口段（EACCES）才用 `SMOKE_PORT` 覆盖，线上/CI 环境若 4790 可用则行为不变。
- Codex / Hermes 两方 review 与许先生人工验收为后续闸门，尚未进行。

<!-- DONE: build_done -->
