"""S1 状态机测试：V0.2 转移校验 / 自动态路由 / 桥接态 / 防乱跳。"""

import pytest

from scheduler import state_machine as sm
from scheduler.status_store import new_status


# ── 合法转移（V0.4 D5：经进行态，不再直跳）──────────────────
def test_valid_forward_transitions():
    assert sm.is_valid_transition("ready_to_build", "building")
    assert sm.is_valid_transition("building", "build_done")
    assert sm.is_valid_transition("build_done", "need_review")
    assert sm.is_valid_transition("need_review", "reviewing")
    assert sm.is_valid_transition("reviewing", "review_done")
    assert sm.is_valid_transition("review_done", "need_acceptance")
    assert sm.is_valid_transition("review_done", "need_fix")
    assert sm.is_valid_transition("need_acceptance", "accepted")
    assert sm.is_valid_transition("accepted", "archived")


def test_design_stage_transitions():
    assert sm.is_valid_transition("new", "need_design")
    assert sm.is_valid_transition("need_design", "designing")
    assert sm.is_valid_transition("designing", "design_done")
    assert sm.is_valid_transition("design_done", "design_acceptance")
    assert sm.is_valid_transition("design_acceptance", "ready_to_build")
    assert sm.is_valid_transition("design_acceptance", "need_design")  # 设计打回


# ── V0.4 D5 进行态：进出 + 回落 ──────────────────────────
def test_progress_states_enter_and_exit():
    # 等待态 -> 进行态
    assert sm.is_valid_transition("ready_to_build", "building")
    assert sm.is_valid_transition("need_design", "designing")
    assert sm.is_valid_transition("need_review", "reviewing")
    assert sm.is_valid_transition("need_fix", "fixing")
    # 进行态 -> 产物态
    assert sm.is_valid_transition("building", "build_done")
    assert sm.is_valid_transition("designing", "design_done")
    assert sm.is_valid_transition("reviewing", "review_done")
    assert sm.is_valid_transition("fixing", "fix_done")


def test_progress_states_can_fall_back_to_predecessor():
    """崩溃/超时/僵尸：进行态可回落前驱等待态重跑。"""
    assert sm.is_valid_transition("building", "ready_to_build")
    assert sm.is_valid_transition("designing", "need_design")
    assert sm.is_valid_transition("reviewing", "need_review")
    assert sm.is_valid_transition("fixing", "need_fix")


def test_old_direct_jumps_removed():
    """许先生拍板：废弃旧直跳路径，强制经进行态。"""
    assert not sm.is_valid_transition("ready_to_build", "build_done")
    assert not sm.is_valid_transition("need_design", "design_done")
    assert not sm.is_valid_transition("need_review", "review_done")
    assert not sm.is_valid_transition("need_fix", "fix_done")


def test_progress_maps_consistent():
    """ENTER_PROGRESS / PROGRESS_PREDECESSOR / PROGRESS_SUCCESS 自洽。"""
    assert set(sm.ENTER_PROGRESS.values()) == sm.PROGRESS_STATES
    for wait, prog in sm.ENTER_PROGRESS.items():
        assert sm.PROGRESS_PREDECESSOR[prog] == wait
        assert sm.is_valid_transition(wait, prog)            # 进得去
        assert sm.is_valid_transition(prog, wait)            # 回得来
        succ = sm.PROGRESS_SUCCESS[prog]
        assert sm.is_valid_transition(prog, succ)            # 成功推得动


def test_human_pushback_transition():
    assert sm.is_valid_transition("need_acceptance", "need_fix")


def test_fix_loop_back_to_review():
    assert sm.is_valid_transition("fix_done", "need_review")


# ── 防乱跳（A3 状态校验核心）──────────────────────────────
def test_illegal_jump_blocked():
    assert not sm.is_valid_transition("ready_to_build", "need_acceptance")
    assert not sm.is_valid_transition("new", "archived")
    assert not sm.is_valid_transition("build_done", "accepted")
    # V0.1 旧态已废弃
    assert not sm.is_valid_transition("build_done", "need_codex_review")


def test_assert_transition_raises_on_illegal():
    with pytest.raises(ValueError):
        sm.assert_transition("ready_to_build", "need_acceptance")


def test_assert_transition_passes_on_legal():
    sm.assert_transition("build_done", "need_review")


# ── 异常态兜底 ──────────────────────────────────────────
def test_error_states_reachable_from_anywhere():
    for st in ("ready_to_build", "need_review", "need_fix"):
        assert sm.is_valid_transition(st, "timeout")
        assert sm.is_valid_transition(st, "failed")
        assert sm.is_valid_transition(st, "blocked")


# ── 自动态路由 ──────────────────────────────────────────
def test_route_need_design_goes_to_codex():
    r = sm.route(new_status("T1", state="need_design"))
    assert r.assignee == "codex"
    assert r.next_action == "design"
    assert r.success_state == "design_done"


def test_route_design_acceptance_is_human():
    r = sm.route(new_status("T1", state="design_acceptance"))
    assert r.assignee == "human"
    assert r.requires_human


def test_route_ready_to_build_goes_to_claude():
    r = sm.route(new_status("T1", state="ready_to_build"))
    assert r.assignee == "claude"
    assert r.output_file == "DEV_LOG.md"
    assert r.success_state == "build_done"
    assert not r.requires_human


def test_route_need_review_is_dual():
    r = sm.route(new_status("T1", state="need_review"))
    assert r.assignee == "reviewers"
    assert r.next_action == "dual_review"
    assert r.output_file is None  # engine 处理两份产物


def test_route_need_fix_goes_to_claude():
    r = sm.route(new_status("T1", state="need_fix"))
    assert r.assignee == "claude"
    assert r.output_file == "FIX_LOG.md"
    assert r.success_state == "fix_done"


def test_route_need_acceptance_is_human():
    r = sm.route(new_status("T1", state="need_acceptance"))
    assert r.assignee == "human"
    assert r.requires_human
    assert r.output_file is None


def test_route_non_auto_state_returns_none():
    assert sm.route(new_status("T1", state="build_done")) is None
    assert sm.route(new_status("T1", state="review_done")) is None
    assert sm.route(new_status("T1", state="design_done")) is None


# ── 桥接态 ──────────────────────────────────────────────
def test_bridge_transitions():
    # new 据 need_design 分流
    assert sm.next_bridge("new", {"need_design": False}) == "ready_to_build"
    assert sm.next_bridge("new", {"need_design": True}) == "need_design"
    assert sm.next_bridge("build_done") == "need_review"
    assert sm.next_bridge("design_done") == "design_acceptance"
    assert sm.next_bridge("fix_done") == "need_review"


def test_bridge_returns_none_for_non_bridge():
    assert sm.next_bridge("ready_to_build") is None
    assert sm.next_bridge("need_acceptance") is None
    assert sm.next_bridge("review_done") is None  # 需 verdict 判定，非簿记桥接
    assert sm.next_bridge("archived") is None


# ── 桥接态目标必须是合法转移（一致性校验）────────────────
def test_bridge_targets_are_valid_transitions():
    assert sm.is_valid_transition("new", sm.next_bridge("new", {"need_design": False}))
    assert sm.is_valid_transition("new", sm.next_bridge("new", {"need_design": True}))
    for src, dst in sm.BRIDGE_TRANSITIONS.items():
        if src == "new":
            continue
        assert sm.is_valid_transition(src, dst), f"{src}->{dst} 桥接但非法"


# ── 自动态路由目标经进行态可达（V0.4 D5：success_state 是进行态的产物态）──
def test_route_success_states_reachable_via_progress():
    for st in sm.AUTO_STATES:
        r = sm.route(new_status("T1", state=st))
        assert r is not None
        if r.requires_human:
            continue  # 人工态由按钮驱动，success_state 仅作记录
        # 自动 Agent 态先进进行态，进行态再推到 success_state
        prog = sm.ENTER_PROGRESS[st]
        assert sm.is_valid_transition(st, prog), f"{st}->{prog} 进行态入口非法"
        assert sm.is_valid_transition(prog, r.success_state), (
            f"{prog}->{r.success_state} 进行态产物推进非法"
        )


# ── 终态 ────────────────────────────────────────────────
def test_terminal_states():
    assert sm.is_terminal("archived")
    assert sm.is_terminal("blocked")
    assert not sm.is_terminal("need_acceptance")


def test_state_counts():
    # V0.2 的 13 个稳定态 + V0.4 D5 的 4 个进行态 = 17
    assert len(sm.TASK_STATES) == 17
    assert len(sm.EPIC_STATES) == 5
    assert sm.PROGRESS_STATES == {"designing", "building", "reviewing", "fixing"}
    for p in sm.PROGRESS_STATES:
        assert p in sm.TASK_STATES
    # V0.1 旧态确已移除
    assert "need_codex_review" not in sm.TASK_STATES
    assert "need_review" in sm.TASK_STATES
    assert "need_design" in sm.TASK_STATES
