# 云小绘调度器 (Yunxiaohui Orchestrator) V0.2

本地多 Harness 仿 Kanban 调度器。用 `STATUS.json + 任务目录 + 本地常驻服务`
把 **Hermes / Claude / Codex** 三个 Harness 串起来，按状态机自动交接任务，
只在设计审核、验收等关键人工节点叫许先生出场。

> 依据 `2026-06-04_三方Agent调度器工作流会议纪要.md` 附录 E8 + F 的 V0.2 冻结协议实现。

## V0.2 完整链路

```text
许先生 + Agent 在调度器外讨论 -> 写 计划.md
  -> python import_plan.py --plan 计划.md（建 Epic/Task/STATUS/PLAN）
  -> python orchestrator.py（起控制台 + 自动推进）

每个子任务走固定模板状态机（开关控制可选段）：
  [可选] need_design -> Codex 出 DESIGN.md -> 人工审核设计
  ready_to_build -> Claude 开发 DEV_LOG.md
  need_review -> Codex + Hermes 双审（各出带 VERDICT 的报告）
    两份都 pass -> need_acceptance；任一 reject -> need_fix（带轮次）
  need_fix -> Claude 修复 FIX_LOG.md -> 回 need_review 复审
  need_acceptance -> 人工验收（通过 / 带意见打回回流给 Claude）
  accepted -> 归档 -> 大任务生成 SUMMARY.md
```

## 快速开始

```bash
# 1. 自检
python orchestrator.py --selftest

# 2. 写计划.md（YAML frontmatter，见 templates/计划.example.md），导入
python import_plan.py --plan 计划.md

# 3. 编辑各 TASK.md 填目标/范围/验收标准

# 4. 启动调度器（或双击「启动调度器.bat」）
python orchestrator.py   # -> http://127.0.0.1:18790
```

## 三条硬护栏 + V0.2 新护栏

1. **STATUS.json 只由调度器写**。Agent 只产出指定产物，许先生只点按钮。
2. **完成闸门**：自写产物须有 `<!-- DONE: <state> -->` + 非空 + 必备章节。
3. **硬超时**：默认 600s（`config.yaml` 可调），超时杀进程树 → 转人工。
4. **VERDICT 判定**（E8.8）：review 报告须有唯一 `<!-- VERDICT: pass|reject -->`；
   缺失/冲突/拼错 → 转人工，调度器不解析正文猜结论。
5. **非零退出转人工**（C2.2）：Agent 非零退出码不被旧产物蒙混推进。
6. **task_key 唯一定位**（E8.3）：`epic_id/task_id`，多 Epic 同名 Task 不会改错。
7. **轮次产物隔离**（E8.4）：review/fix/design/人工意见按 round 目录分隔，只读当前轮。

## 目录结构

```text
orchestrator.py        # 主入口：主循环 + 控制台
import_plan.py         # 计划.md 导入器（建 Epic/Task/STATUS/PLAN）
create_task.py         # 单任务快捷脚手架
config.yaml            # 三方命令路径、超时、闸门、Hermes tester 命令
启动调度器.bat          # 双击启动器（强制 UTF-8）
scheduler/             # 核心包
  config.py            # 配置加载
  logger.py            # 日志（控制台 + logs/ 文件）
  status_store.py      # STATUS.json 原子读写（唯一写入者）
  state_machine.py     # 状态校验 + 路由 + 桥接
  agent_runner.py      # subprocess 调三方 + 硬超时 + 杀进程树
  git_utils.py         # git 仓库探测（不再 auto_init）
  gate.py              # 完成闸门（DONE + 章节）+ VERDICT 解析
  prompts.py           # prompt 模板装配（轮次感知）
  repository.py        # epics/tasks 发现 + task_key + 轮次路径
  engine.py            # 单 tick 分态推进引擎
  actions.py           # 人工按钮动作
  console.py           # 本地 HTML 控制台
  epic_summary.py      # Epic 进度 + SUMMARY.md 生成
epics/                 # 大任务/子任务（EPIC-0000 为基线校准）
templates/             # EPIC/TASK/PLAN/STATUS 模板 + 五类 prompt + 计划示例
logs/                  # 运行日志
tests/                 # pytest 测试
```

## 人工按钮

控制台 `http://127.0.0.1:18790`，每 5 秒自动刷新：

| 按钮 | 作用 | 状态变更 |
|------|------|----------|
| 设计通过 | design_acceptance → ready_to_build | — |
| 打回设计 | design_acceptance → need_design | 写 DESIGN_FEEDBACK，design_round+1 |
| 验收通过 | need_acceptance → accepted | 可进而归档 |
| 打回修改 | need_acceptance → need_fix | 文本框意见写人工意见.md，fix_round+1 |
| 暂停任务 | requires_human=True | 停止自动推进 |
| 继续任务 | requires_human=False | 松刹车，重跑当前态（不跳状态） |
| 归档任务 | accepted → archived | 全归档触发 SUMMARY |
| 打开目录 | 文件管理器打开任务目录 | — |

## 测试

```bash
python -m pytest -q
```

## EPIC-0000 基线校准（E8.13）

V0.2 不以 mock 通过为最终完成。须真实跑通两条校准任务：非 git 桌面任务 +
git 代码任务（含至少一次打回再修复）。计划见
`epics/EPIC-0000-基线校准/校准计划.md`。
**注意**：真正调用会拉起真实 Agent（耗 token、耗时），需在真实目标项目上跑。
