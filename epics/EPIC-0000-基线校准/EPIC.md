# EPIC-0000 基线校准 (V0.2)

> 依据会议纪要 E8.13：V0.2 不以 mock 测试通过为最终完成，必须真实跑通两条校准任务。
> 本 Epic 用于在真实 Agent 上校准整条 V0.2 闭环（设计/开发/双审/验收/归档）。

## 目标
在真实 hermes / codex / claude 上跑通「Claude 开发 → Codex+Hermes 双审 → 人工验收 → 归档 → SUMMARY」
完整链路，让 Agent 在零聊天历史下只读 input_files（TASK/PLAN/DESIGN/review/人工意见）
就能稳定产出规范产物，VERDICT 判定与轮次隔离均按协议工作。

## 范围
- 用两条 E8.13 校准任务验证链路，覆盖 git / 非 git 与「打回一次再修复」回环。
- 重点观察：DEV_LOG / CODEX_REVIEW / HERMES_REVIEW / FIX_LOG 是否稳定带
  DONE / VERDICT 标记 + 必备章节；轮次产物是否正确隔离。
- 调超时、调 prompt 模板措辞，收敛人工干预次数。

## 验收标准（E8.13）
1. 非 git 桌面任务：创建/修改 TXT，Codex + Hermes 双审，许先生验收，归档生成 SUMMARY。
2. git 代码任务：README 小改，Claude 开发，Codex + Hermes 双审，至少打回一次，
   Claude 修复后双 pass，许先生验收归档。
- 两条均真实跑通（非 mock），prompt 模板定稿，方可进入 EPIC-0001 真业务。

## 子任务清单
- [ ] TASK-0001 — 非 git 桌面任务（TXT 签名，验证最简双审链路）
- [ ] TASK-0002 — git 代码任务（README 小改，验证 reject→fix→复审 回环）

## 执行说明
本 Epic 的两条任务**会真实拉起 hermes / codex / claude**（耗 token、耗时），
施工阶段不自动导入、不自动跑。待许先生确认执行节奏后，用：

```bash
python import_plan.py --plan epics/EPIC-0000-基线校准/校准计划.md
python orchestrator.py
```
