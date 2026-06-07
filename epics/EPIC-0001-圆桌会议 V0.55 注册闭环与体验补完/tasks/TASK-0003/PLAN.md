# TASK-0003 — 主仓 P1 体验补完（复制总结 + 导出 Markdown 入口 + 空状态优化）

> 由 import_plan.py 从 计划.md 导入。这是调度器交给 Agent 的事实源之一。

所属 Epic：EPIC-0001 圆桌会议 V0.55 注册闭环与体验补完
目标项目：E:\AI项目\圆桌会议
是否 git 仓库：True
设计阶段：False
参与 review：codex, hermes
最大返修轮数：2

## 验收标准
- 总结气泡新增"复制总结"按钮，点击复制总结纯文本到剪贴板并有反馈
- 新增导出 Markdown 前端入口，对接已存在的后端 GET /api/meeting/:id/export，触发文件下载
- 会议列表空状态轻量优化（调整文案/引导），不扩成新首页/落地页
- Codex 与 Hermes 两方 review 均 pass
- 许先生人工验收通过
