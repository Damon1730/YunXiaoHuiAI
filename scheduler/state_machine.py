"""状态机：V0.2 子任务状态 + 大任务 5 状态，含转移校验与自动态路由。

依据（V0.2 冻结协议 E2 / E8）：
- 可选设计阶段：need_design -> design_acceptance（人工闸门，E8.9）。
- 双 review：need_review -> Codex + Hermes 各出带 VERDICT 报告（E8.8）。
- 全 pass -> need_acceptance；任一 reject -> need_fix（fix_round+1）。
- 验收打回带意见回流（E8.10）。
- 失败统一转人工（E8.11）。

废弃 V0.1 的单 Codex review（need_codex_review / codex_review_done）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# ── 子任务状态（V0.2，顺序即推荐流转顺序）───────────────────
TASK_STATES: list[str] = [
    "new",
    "need_design",        # 可选：Codex 出 figma 设计稿
    "design_done",        # 设计产物达标（桥接到人工审核）
    "design_acceptance",  # 人工审核设计稿
    "ready_to_build",
    "build_done",
    "need_review",        # Codex + Hermes 双审
    "review_done",        # 双审产物齐 + verdict 解析完（桥接判定）
    "need_fix",
    "fix_done",
    "need_acceptance",
    "accepted",
    "archived",
]

# 异常态（A5 error 配合），不在正常链路内，可从任意自动态进入
TASK_ERROR_STATES: set[str] = {"failed", "timeout", "blocked"}

# ── 双 review 协议不变量（V0.2 冻结）─────────────────────────
# 单一真相源：reviewers 恒为 codex + hermes。import_plan 导入校验与 engine 运行时
# 护栏都调用 reviewers_ok，避免两端各写一份判定而漂移（I2.1 单人绕过 / O3.1 重复绕过）。
REQUIRED_REVIEWERS: list[str] = ["codex", "hermes"]


def reviewers_ok(reviewers) -> bool:
    """reviewers 是否恰为 codex + hermes：不缺、不多、不重、不空。

    顺序宽松、大小写宽松；规范化后须满足「长度 2 且 set 等于 {codex,hermes}」。
    """
    if not isinstance(reviewers, list):
        return False
    norm = [str(r).strip().lower() for r in reviewers]
    return len(norm) == 2 and set(norm) == set(REQUIRED_REVIEWERS)

# ── 合法转移图（防乱跳）──────────────────────────────────
VALID_TRANSITIONS: dict[str, set[str]] = {
    "new": {"need_design", "ready_to_build"},      # need_design=false 直接开发
    "need_design": {"design_done"},
    "design_done": {"design_acceptance"},
    "design_acceptance": {"ready_to_build", "need_design"},  # 通过 / 打回重设计
    "ready_to_build": {"build_done"},
    "build_done": {"need_review"},
    "need_review": {"review_done"},
    "review_done": {"need_fix", "need_acceptance"},  # 任一 reject -> 修；全 pass -> 验收
    "need_fix": {"fix_done"},
    "fix_done": {"need_review"},                     # 修复后必回双审复核
    "need_acceptance": {"accepted", "need_fix"},     # 人工：通过 / 打回带意见
    "accepted": {"archived"},
    "archived": set(),                               # 终态
}

# 自动态：调度器主动调 Agent / 等人工（其余为桥接/终态）。
AUTO_STATES: set[str] = {
    "need_design",
    "ready_to_build",
    "need_review",
    "need_fix",
    "design_acceptance",
    "need_acceptance",
}

# 桥接态：调度器自动前进、不调用 Agent、不等人工，仅做状态簿记。
# review_done 不在此处：它需要读 verdict 才能决定去 need_fix 还是 need_acceptance，
# 由 engine 在双审落盘后显式判定推进（见 engine._do_review）。
BRIDGE_TRANSITIONS: dict[str, str] = {
    "new": "ready_to_build",          # need_design=false 的默认路径（engine 据 need_design 改写）
    "build_done": "need_review",
    "design_done": "design_acceptance",
    "fix_done": "need_review",
}

# 终态：调度器无需再推进
TERMINAL_STATES: set[str] = {"archived", "blocked"}


# ── 大任务 5 状态（A3）──────────────────────────────────
EPIC_STATES: list[str] = [
    "epic_new",
    "epic_planning",
    "epic_running",
    "epic_review",
    "epic_done",
]


@dataclass
class Routing:
    """某个自动态触发的动作描述。"""
    state: str
    assignee: str                 # claude / codex / hermes / human
    next_action: str              # 语义动作名
    output_file: Optional[str]    # 单产物动作的目标文件（双审为 None，由 engine 处理两份）
    success_state: str            # 产物达标后推进到的状态
    requires_human: bool = False  # 是否需要人工介入（不自动调用 Agent）


def is_valid_transition(from_state: str, to_state: str) -> bool:
    """校验状态转移是否合法。异常态可从任意态进入（兜底）。"""
    if to_state in TASK_ERROR_STATES:
        return True
    return to_state in VALID_TRANSITIONS.get(from_state, set())


def assert_transition(from_state: str, to_state: str) -> None:
    """非法转移直接抛错，作为调度器写状态前的硬护栏。"""
    if not is_valid_transition(from_state, to_state):
        raise ValueError(
            f"非法状态转移: {from_state} -> {to_state}（不在合法转移图内）"
        )


def is_auto_state(state: str) -> bool:
    return state in AUTO_STATES


def next_bridge(state: str, status: dict | None = None) -> Optional[str]:
    """返回桥接态应自动前进到的下一态；非桥接态返回 None。

    new 态据 need_design 分流：need_design=true -> need_design，否则 -> ready_to_build。
    """
    if state == "new":
        if status and status.get("need_design"):
            return "need_design"
        return "ready_to_build"
    return BRIDGE_TRANSITIONS.get(state)


def is_terminal(state: str) -> bool:
    return state in TERMINAL_STATES


def route(status: dict) -> Optional[Routing]:
    """根据当前状态计算调度动作。非自动态返回 None（仅记录/桥接）。

    V0.2 目标链路：
      need_design       -> Codex 出设计稿 -> DESIGN.md          -> design_done
      design_acceptance -> 人工审核设计（挂起等按钮）
      ready_to_build    -> Claude 开发    -> DEV_LOG.md          -> build_done
      need_review       -> Codex + Hermes 双审（engine 特殊处理两份产物）
      need_fix          -> Claude 修复    -> FIX_LOG.md          -> fix_done
      need_acceptance   -> 人工验收（挂起等按钮）
    """
    state = status.get("state")

    if state == "need_design":
        return Routing(
            state=state, assignee="codex", next_action="design",
            output_file="DESIGN.md", success_state="design_done",
        )
    if state == "design_acceptance":
        return Routing(
            state=state, assignee="human", next_action="await_design_acceptance",
            output_file=None, success_state="ready_to_build", requires_human=True,
        )
    if state == "ready_to_build":
        return Routing(
            state=state, assignee="claude", next_action="build",
            output_file="DEV_LOG.md", success_state="build_done",
        )
    if state == "need_review":
        # 双审：engine 据 reviewers 调 Codex/Hermes 各出报告 + 解析 verdict
        return Routing(
            state=state, assignee="reviewers", next_action="dual_review",
            output_file=None, success_state="review_done",
        )
    if state == "need_fix":
        return Routing(
            state=state, assignee="claude", next_action="fix_review_findings",
            output_file="FIX_LOG.md", success_state="fix_done",
        )
    if state == "need_acceptance":
        return Routing(
            state=state, assignee="human", next_action="await_human_acceptance",
            output_file=None, success_state="accepted", requires_human=True,
        )
    return None
