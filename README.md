# 云小绘调度器 (Yunxiaohui Orchestrator) V0.3

本地多 Harness 仿 Kanban 调度器。用 `STATUS.json + 任务目录 + 本地常驻服务`
把 **Hermes / Claude / Codex** 三个 Harness 串起来，按状态机自动交接任务，
只在设计审核、验收等关键人工节点叫人出场。

> 协议核心依据 `2026-06-04_三方Agent调度器工作流会议纪要.md` 附录 E8 + F 的 V0.2 冻结协议。
> V0.3 在状态机之外做了一批正交的人工体验 + 运维增强（详见文末「V0.3 增强」）。

## 这是什么

把原本靠人工搬运的三方协作（Hermes 定方向、Claude 主开发、Codex/Hermes review）
固化成一个本地状态机调度器：

- **共享任务目录 + STATUS.json 状态机**，调度器是唯一写入者，Agent 只产出固定 Markdown 产物。
- 按 `assignee` 自动拉起对应 Harness（`claude -p` / `codex exec` / `hermes -p tester -z`），
  读上一步产物、写本步产物、回写状态，自动推进到下一步。
- 遇设计审核、人工验收等关键节点停下，挂起本地 HTML 控制台等人点按钮。
- 纯本地、仅监听 `127.0.0.1`，不做远程控制、不开机自启。

## 完整链路

```text
人 + Agent 在调度器外讨论 -> 写 计划.md
  -> python import_plan.py --plan 计划.md（建 Epic/Task/STATUS/PLAN）
  -> python orchestrator.py（起控制台 + 自动推进）

每个子任务走固定模板状态机（开关控制可选段）：
  [可选] need_design -> Codex 出 DESIGN.md -> 人工审核设计
  ready_to_build -> Claude 开发 DEV_LOG.md
  need_review -> Codex + Hermes 双审（各出带 VERDICT 的报告）
    两份都 pass -> need_acceptance；任一 reject -> need_fix（带轮次）
  need_fix -> Claude 修复 FIX_LOG.md -> 回 need_review 复审
  need_acceptance -> 人工验收（通过 / 带意见打回回流给 Claude）
  accepted -> 归档 -> 大任务生成 SUMMARY.md -> 自动同步个人 RAG（异步）
```

## 快速开始

```bash
# 1. 自检
python orchestrator.py --selftest

# 2. 写计划.md（YAML frontmatter，见 templates/计划.example.md），导入
python import_plan.py --plan 计划.md

# 3. 编辑各 TASK.md 填目标/范围/验收标准

# 4. 启动调度器
python orchestrator.py            # -> http://127.0.0.1:18790
# 或双击「启动调度器.bat」（带终端窗口）
# 或双击「启动调度器-静默.vbs」（无窗口、后台常驻；关闭用「停止调度器.bat」）
```

> **环境**：本项目在 Windows + Python 3.14 下开发，`config.yaml` 里的三方命令入口是本机绝对路径，
> 换机使用需按本机实际路径修改 `agents.*.exec`。Agent 调用契约（Claude 走 stdin、Codex 带
> `--skip-git-repo-check`）见 `scheduler/agent_runner.py`，有回归测试钉死。

## 硬护栏

1. **STATUS.json 只由调度器写**。Agent 只产出指定产物，人只点按钮。
2. **完成闸门**：自写产物须有 `<!-- DONE: <state> -->` + 非空 + 必备章节。
3. **硬超时**：默认 600s（`config.yaml` 可调），超时杀进程树 → 转人工。
4. **VERDICT 判定**（E8.8）：review 报告须有唯一 `<!-- VERDICT: pass|reject -->`；
   缺失/冲突/拼错 → 转人工，调度器不解析正文猜结论。
5. **非零退出转人工**（C2.2）：Agent 非零退出码不被旧产物蒙混推进。
6. **task_key 唯一定位**（E8.3）：`epic_id/task_id`，多 Epic 同名 Task 不会改错。
7. **轮次产物隔离**（E8.4）：review/fix/design/人工意见按 round 目录分隔，只读当前轮。

## 目录结构

```text
orchestrator.py        # 主入口：主循环 + 控制台（后台常驻，不跑完就退）
import_plan.py         # 计划.md 导入器（建 Epic/Task/STATUS/PLAN）
create_task.py         # 单任务快捷脚手架
config.yaml            # 三方命令路径、超时、闸门、Hermes tester 命令、归档同步
启动调度器.bat          # 双击启动器（带终端窗口，强制 UTF-8）
启动调度器-静默.vbs      # 无窗口后台启动
停止调度器.bat          # 按端口找进程并 taskkill（静默启动时用它关闭）
scheduler/             # 核心包
  config.py            # 配置加载
  logger.py            # 日志（控制台 + logs/ 文件）
  status_store.py      # STATUS.json 原子读写（唯一写入者）
  state_machine.py     # 状态校验 + 路由 + reviewers_ok 单一真相源
  agent_runner.py      # subprocess 调三方 + 硬超时 + 杀进程树（Claude 走 stdin）
  git_utils.py         # git 仓库探测（不再 auto_init）
  gate.py              # 完成闸门（DONE + 章节）+ VERDICT 解析
  prompts.py           # prompt 模板装配（轮次感知 + QA 问答）
  repository.py        # epics/tasks 发现 + task_key + 轮次路径
  engine.py            # 单 tick 分态推进引擎 + QA 问答旁路
  actions.py           # 人工按钮动作（含提问）
  console.py           # 本地 HTML 控制台（局部刷新 + 卡口原因 + 验收标准）
  epic_summary.py      # Epic 进度 + SUMMARY.md 生成
  archive_sync.py      # Epic 归档后异步同步个人 RAG（后台线程 + 主循环回收）
epics/                 # 大任务/子任务（EPIC-0000 为基线校准）
templates/             # EPIC/TASK/PLAN/STATUS 模板 + prompt（含 prompt_qa）+ 计划示例
logs/                  # 运行日志
tests/                 # pytest 测试
```

## 人工按钮

控制台 `http://127.0.0.1:18790`，每 5 秒 JS 局部刷新（只换表格，展开项与输入框不会被刷掉）：

| 按钮 | 作用 | 状态变更 |
|------|------|----------|
| 设计通过 | design_acceptance → ready_to_build | — |
| 打回设计 | design_acceptance → need_design | 写 DESIGN_FEEDBACK，design_round+1 |
| 验收通过 | need_acceptance → accepted | 可进而归档 |
| 打回修改 | need_acceptance → need_fix | 文本框意见写人工意见.md，fix_round+1 |
| 提问 | 向干活的 Agent 提问让它解释（只读问答） | 不改状态、不动 fix_round，答案写 QA_LOG |
| 暂停任务 | requires_human=True | 停止自动推进 |
| 继续任务 | requires_human=False | 松刹车，重跑当前态（不跳状态） |
| 归档任务 | accepted → archived | 全归档触发 SUMMARY |
| 打开目录 | 文件管理器打开任务目录 | — |

控制台还会在人工卡口处显示**为什么需要人工**（区分「正常卡口」如待验收，vs「异常刹车」
如超时/非零退出，后者附处理建议），并在验收节点折叠展示该任务的验收标准。

## 测试

```bash
python -m pytest -q
```

## EPIC-0000 基线校准（E8.13）

V0.2 不以 mock 通过为最终完成。须真实跑通两条校准任务：非 git 桌面任务 +
git 代码任务（含至少一次打回再修复）。计划见
`epics/EPIC-0000-基线校准/校准计划.md`，跑通收口见同目录 `SUMMARY.md`。
**注意**：真正调用会拉起真实 Agent（耗 token、耗时），需在真实目标项目上跑。

> 现状：EPIC-0000 两条校准任务（非 git 桌面 + git 代码）已真实跑通并归档，
> 调度器全链路（导入 → 开发 → 双审带 VERDICT → 人工验收 → 归档 → 自动 SUMMARY）
> 在真实三方 Agent 上端到端验证通过。

## V0.3 增强

在不动状态机核心协议（STATUS.json 唯一写入者、双审 + VERDICT、轮次隔离）的前提下，
做了一批正交的人工体验 + 运维增强：

1. **人工卡口可读化**——控制台对 `requires_human` 节点说明*为什么*需要人工，区分
   「⏳ 正常卡口」（待验收等，非错误）与「⚠️ 异常刹车」（超时/非零退出/reviewers 非法等，附处理建议）。
2. **提问旁路（QA sidecar）**——人工卡口时可向干活的 Agent 提问让它解释。
   严格只读：只回答、不改代码、不改状态、不动 fix_round，答案追加到 `QA_LOG.md`。
3. **验收标准折叠展示**——验收节点从 `TASK.md` 抽「## 验收标准」段折叠展示，知道按什么标准验。
4. **控制台局部刷新**——弃整页 meta refresh，改 JS 每 5s 拉 `/rows` 片段替换表格，
   保留展开项与输入框内容（修了「展开验收标准会自动缩回」的问题）。
5. **归档异步化**——Epic 归档后同步个人 RAG 改为后台线程执行，主循环单点回收，
   不阻塞调度；控制台显示同步状态徽章；归档模型可经 `archive_sync.extra_args` 换轻模型提速。
6. **调度器常驻**——干完所有任务也不退出，后台待命等新任务/验收，仅 `Ctrl+C` 或
   `停止调度器.bat` 才停。静默 VBS 启动无终端窗口，关闭走 `停止调度器.bat`。

测试随之增至 **119 passed**。

## 安全边界

- 仅监听 `127.0.0.1`，无对外端口、无远程控制、无开机自启。
- `config.yaml` 只含本机可执行路径与参数，**不含任何密钥/token**；密钥走环境变量。
- `.gitignore` 排除缓存、日志、第三方技能包；归档同步只写结论摘要，不导入密钥/原始日志。
