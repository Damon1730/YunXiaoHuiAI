# TASK-0002 — 主仓忘记密码入口（自定义 UI 弹窗，非原生 alert）

> 由 import_plan.py 从 计划.md 导入。这是调度器交给 Agent 的事实源之一。

所属 Epic：EPIC-0001 圆桌会议 V0.55 注册闭环与体验补完
目标项目：E:\AI项目\圆桌会议
是否 git 仓库：True
设计阶段：True
参与 review：codex, hermes
最大返修轮数：2

## 验收标准
- Codex 先出忘记密码弹窗设计稿（布局/配色/交互），经许先生审核通过后再开发
- 登录页新增"忘记密码"入口
- 点击后弹出自定义 UI 弹窗（禁止使用原生 alert/confirm），文案"请联系管理员重置密码"
- 弹窗有关闭按钮/遮罩点击关闭，样式与现有 LoginPage 风格一致
- 本轮不做找回流程、不接邮箱/手机验证
- Codex 与 Hermes 两方 review 均 pass
- 许先生人工验收通过
