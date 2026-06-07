"""引擎测试：V0.2 分态推进 / 双审 verdict / 轮次隔离 / 非零退出转人工 / 人工动作。

Agent 调用全部 mock，不调真 Agent / 不依赖 git。
"""

import json
from pathlib import Path

import pytest

from scheduler.config import Config, CONFIG_PATH
from scheduler import status_store, repository, actions, epic_summary
from scheduler import engine, agent_runner
from scheduler import state_machine as sm
from scheduler.agent_runner import AgentResult


def _cfg(auto_retry_attempts: int = 1, auto_retry_backoff_sec: float = 0):
    """测试默认关闭自动重试（attempts=1），让失败用例一次即转人工、跑得快。

    需要验证“重试后转人工 / 重试后成功”的用例显式传 attempts>1 + backoff=0。
    """
    cfg = Config.load(CONFIG_PATH)
    cfg._data.setdefault("orchestrator", {})
    cfg._data["orchestrator"]["auto_retry_attempts"] = auto_retry_attempts
    cfg._data["orchestrator"]["auto_retry_backoff_sec"] = auto_retry_backoff_sec
    return cfg


@pytest.fixture
def epics(tmp_path, monkeypatch):
    ed = tmp_path / "epics"
    ed.mkdir()
    monkeypatch.setattr(repository, "EPICS_DIR", ed)
    return ed


def _make_task(epics_dir, epic="EPIC-0000", task="TASK-0001", **fields):
    tdir = epics_dir / f"{epic}-test" / "tasks" / task
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "TASK.md").write_text("# 目标\n加个按钮\n", encoding="utf-8")
    (tdir / "PLAN.md").write_text("# 计划\n做按钮\n", encoding="utf-8")
    s = status_store.new_status(task, epic_id=epic, project_path=str(tdir))
    s.update(input_files=["TASK.md", "PLAN.md"], **fields)
    status_store.write_status(tdir / "STATUS.json", s)
    return tdir


# ── 桥接态 ──────────────────────────────────────────────
def test_bridge_new_to_ready_when_no_design(epics):
    _make_task(epics, state="new", need_design=False)
    task = repository.all_tasks()[0]
    assert engine.process_task(task, _cfg()) is True
    assert task.read_status()["state"] == "ready_to_build"


def test_bridge_new_to_design_when_need_design(epics):
    _make_task(epics, state="new", need_design=True)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    assert task.read_status()["state"] == "need_design"


def test_bridge_build_done_to_review(epics):
    _make_task(epics, state="build_done")
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    assert task.read_status()["state"] == "need_review"


# ── 双审：两 pass -> need_acceptance ────────────────────
def _fake_review_runner(verdict_codex="pass", verdict_hermes="pass"):
    def fake_codex(prompt, cfg, project_path):
        return AgentResult(True, 0, f"## 审查结论\nok\n<!-- VERDICT: {verdict_codex} -->\n", "", False)

    def fake_hermes(prompt, cfg, cwd=None):
        return AgentResult(True, 0, f"## 审查结论\nok\n<!-- VERDICT: {verdict_hermes} -->\n", "", False)

    return fake_codex, fake_hermes


def test_dual_review_all_pass_to_acceptance(epics, monkeypatch):
    tdir = _make_task(epics, state="need_review")
    fc, fh = _fake_review_runner("pass", "pass")
    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fc)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fh)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["state"] == "need_acceptance"
    assert st["requires_human"] is True
    assert st["review_round"] == 1
    assert st["review_history"][-1] == {"round": 1, "codex": "pass", "hermes": "pass"}
    # 落盘到 round 目录
    assert (tdir / "reviews" / "round-001" / "CODEX_REVIEW.md").exists()
    assert (tdir / "reviews" / "round-001" / "HERMES_REVIEW.md").exists()


def test_dual_review_one_reject_to_need_fix(epics, monkeypatch):
    tdir = _make_task(epics, state="need_review")
    fc, fh = _fake_review_runner("pass", "reject")
    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fc)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fh)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["state"] == "need_fix"
    assert st["fix_round"] == 1
    assert st["assignee"] == "claude"
    assert st["review_history"][-1] == {"round": 1, "codex": "pass", "hermes": "reject"}


def test_dual_review_verdict_missing_halts_human(epics, monkeypatch):
    _make_task(epics, state="need_review")

    def fake_codex(prompt, cfg, project_path):
        return AgentResult(True, 0, "## 审查结论\n忘了写 verdict\n", "", False)

    def fake_hermes(prompt, cfg, cwd=None):
        return AgentResult(True, 0, "<!-- VERDICT: pass -->\n", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fake_hermes)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["requires_human"] is True
    assert st["error"] == "verdict_missing"
    assert st["state"] == "need_review"  # 不推进


# ── I2.1：双 review 不可绕成单人，缺任一方运行时直接转人工 ──
def _guard_runners(monkeypatch):
    """装两个 fake runner（都返回 pass），用于验证护栏在调用 reviewer 前就拦截。"""
    def fake_codex(prompt, cfg, project_path):
        return AgentResult(True, 0, "ok\n<!-- VERDICT: pass -->\n", "", False)

    def fake_hermes(prompt, cfg, cwd=None):
        return AgentResult(True, 0, "ok\n<!-- VERDICT: pass -->\n", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fake_hermes)


@pytest.mark.parametrize("reviewers", [
    ["codex"], ["hermes"], ["codex", "hermes", "claude"],
    ["codex", "hermes", "codex"],   # O3.1：重复 reviewer 运行时也必须拦
])
def test_review_requires_both_reviewers(epics, monkeypatch, reviewers):
    """单 codex / 单 hermes / 混入第三方 / 重复 reviewer，都不得进入 need_acceptance。"""
    tdir = _make_task(epics, state="need_review", reviewers=reviewers)
    _guard_runners(monkeypatch)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["requires_human"] is True
    assert st["error"] == "reviewers_invalid"
    assert st["state"] == "need_review"          # 未推进
    # 护栏在调用任何 reviewer 之前拦截，不应落任何 review 产物
    assert not (tdir / "reviews" / "round-001" / "CODEX_REVIEW.md").exists()
    assert not (tdir / "reviews" / "round-001" / "HERMES_REVIEW.md").exists()


def test_review_both_reviewers_happy_path_still_passes(epics, monkeypatch):
    """护栏不能误伤正常双审：codex + hermes 全 pass 仍进 need_acceptance。"""
    tdir = _make_task(epics, state="need_review", reviewers=["codex", "hermes"])
    _guard_runners(monkeypatch)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["state"] == "need_acceptance"
    assert (tdir / "reviews" / "round-001" / "HERMES_REVIEW.md").exists()


# ── C2.2：非零退出码必须转人工，不被旧产物蒙混 ────────────
def test_build_nonzero_exit_halts_even_with_stale_product(epics, monkeypatch):
    tdir = _make_task(epics, state="ready_to_build")
    # 残留一份「合格」旧 DEV_LOG（应被清理 + 因非零退出而不推进）
    (tdir / "DEV_LOG.md").write_text(
        "## 修改文件\nx\n## 自测结果\nok\n## 未完成风险\n无\n<!-- DONE: build_done -->\n",
        encoding="utf-8",
    )

    def fake_claude_fail(prompt, cfg, cwd=None):
        return AgentResult(False, 1, "", "boom", False, error="nonzero_exit")

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude_fail)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["requires_human"] is True
    assert st["error"] == "nonzero_exit"
    assert st["state"] == "ready_to_build"  # 未被旧产物蒙混推进


def test_review_nonzero_exit_halts(epics, monkeypatch):
    _make_task(epics, state="need_review")

    def fake_codex_fail(prompt, cfg, project_path):
        return AgentResult(False, 2, "", "err", False, error="nonzero_exit")

    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex_fail)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["requires_human"] is True
    assert st["error"] == "nonzero_exit"


# ── max_fix_rounds 超限转人工 ───────────────────────────
def test_max_fix_rounds_exceeded(epics):
    _make_task(epics, state="need_fix", fix_round=3, max_fix_rounds=2)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["requires_human"] is True
    assert st["error"] == "max_fix_rounds_exceeded"


# ── 产物路径自洽：Agent 照 prompt 指示落盘，闸门必须能找到 ──
# 回归 fix 路径错位 bug：prompt 让写 A、闸门去 B 找。fake agent 解析 prompt
# 里的产物路径并写到那里（模拟真实 Agent 只看 prompt），验证两者同源。
import re as _re


def _agent_writes_where_prompt_says(body: str):
    """返回一个 fake runner：从 prompt 抽取产物路径并写入合格内容（闸门视角的真实模拟）。"""
    def fake(prompt, cfg, cwd=None):
        m = _re.search(r"产物文件（[^）]*）：(.+)", prompt)
        assert m, "prompt 未给出产物路径占位符（{product_path} 未填充）"
        target = Path(m.group(1).strip())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return AgentResult(True, 0, "ok", "", False)
    return fake


def test_build_product_path_matches_gate(epics, monkeypatch):
    tdir = _make_task(epics, state="ready_to_build")
    body = "## 修改文件\nx\n## 自测结果\nok\n## 未完成风险\n无\n<!-- DONE: build_done -->\n"
    monkeypatch.setattr(engine.agent_runner, "run_claude",
                        _agent_writes_where_prompt_says(body))
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["state"] == "build_done"
    assert st["error"] is None
    assert (tdir / "DEV_LOG.md").exists()


def test_fix_product_path_matches_gate(epics, monkeypatch):
    """核心回归：need_fix 时 prompt 指示路径必须落在 fixes/round-NNN/，与闸门同源。"""
    tdir = _make_task(epics, state="need_fix", assignee="claude",
                      fix_round=1, max_fix_rounds=2, review_round=1)
    body = "## 修复内容\n改好了\n## 回归自测\n通过\n<!-- DONE: fix_done -->\n"
    monkeypatch.setattr(engine.agent_runner, "run_claude",
                        _agent_writes_where_prompt_says(body))
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["state"] == "fix_done", f"应推进到 fix_done，实际 {st['state']} error={st['error']}"
    assert st["error"] is None
    # 必须落在轮次目录，而非任务根
    assert (tdir / "fixes" / "round-001" / "FIX_LOG.md").exists()
    assert not (tdir / "FIX_LOG.md").exists()


# ── requires_human / 终态不动 ───────────────────────────
def test_requires_human_no_move(epics):
    _make_task(epics, state="ready_to_build", requires_human=True)
    task = repository.all_tasks()[0]
    assert engine.process_task(task, _cfg()) is False


def test_terminal_no_move(epics):
    _make_task(epics, state="archived")
    task = repository.all_tasks()[0]
    assert engine.process_task(task, _cfg()) is False


# ── 设计阶段：Codex 出稿 -> design_acceptance ────────────
def test_design_stage_produces_and_halts_for_human(epics, monkeypatch):
    tdir = _make_task(epics, state="need_design", need_design=True)

    def fake_codex_design(prompt, cfg, project_path):
        return AgentResult(True, 0,
            "## Figma链接\nhttps://figma.com/x\n## 设计说明\n略\n"
            "## 给开发Agent的实现要点\n略\n## 验收关注点\n略\n"
            "<!-- DONE: design_done -->\n", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex_design)

    cfg = _cfg()
    for _ in range(10):
        if engine.tick(cfg) == 0:
            break
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["state"] == "design_acceptance"
    assert st["requires_human"] is True
    assert (tdir / "design" / "round-001" / "DESIGN.md").exists()


# ── 人工动作（A11 + E8.10）──────────────────────────────
def test_action_accept(epics):
    _make_task(epics, state="need_acceptance", requires_human=True)
    st = actions.apply_action("EPIC-0000", "TASK-0001", "accept")
    assert st["state"] == "accepted"
    assert st["requires_human"] is False


def test_action_reject_writes_note_and_bumps_fix_round(epics):
    tdir = _make_task(epics, state="need_acceptance", requires_human=True)
    st = actions.apply_action("EPIC-0000", "TASK-0001", "reject", note="第3行有 bug")
    assert st["state"] == "need_fix"
    assert st["assignee"] == "claude"
    assert st["fix_round"] == 1
    note = (tdir / "human" / "round-001" / "人工意见.md").read_text(encoding="utf-8")
    assert "第3行有 bug" in note


def test_action_design_accept_and_reject(epics):
    tdir = _make_task(epics, state="design_acceptance", requires_human=True, design_round=1)
    st = actions.apply_action("EPIC-0000", "TASK-0001", "design_reject", note="配色不对")
    assert st["state"] == "need_design"
    assert st["design_round"] == 2
    assert (tdir / "design" / "round-001" / "DESIGN_FEEDBACK.md").exists()

    # 重新到 design_acceptance 再通过
    status_store.update_status(tdir / "STATUS.json", state="design_acceptance")
    st = actions.apply_action("EPIC-0000", "TASK-0001", "design_accept")
    assert st["state"] == "ready_to_build"


def test_action_resume_clears_error_no_state_jump(epics):
    _make_task(epics, state="need_review", requires_human=True, error="verdict_missing")
    st = actions.apply_action("EPIC-0000", "TASK-0001", "resume")
    assert st["requires_human"] is False
    assert st["error"] is None
    assert st["state"] == "need_review"  # 不跳状态


def test_action_archive(epics):
    _make_task(epics, state="accepted")
    st = actions.apply_action("EPIC-0000", "TASK-0001", "archive")
    assert st["state"] == "archived"


def test_action_illegal_accept_state(epics):
    _make_task(epics, state="ready_to_build")
    with pytest.raises(actions.ActionError):
        actions.apply_action("EPIC-0000", "TASK-0001", "accept")


def test_action_unknown(epics):
    _make_task(epics, state="need_acceptance")
    with pytest.raises(actions.ActionError):
        actions.apply_action("EPIC-0000", "TASK-0001", "frobnicate")


# ── C2.3：多 Epic 同名 TASK-0001，动作只改对应 Epic ───────
def test_action_targets_correct_epic_when_same_task_id(epics):
    a = _make_task(epics, epic="EPIC-0000", task="TASK-0001", state="need_acceptance", requires_human=True)
    b = _make_task(epics, epic="EPIC-0001", task="TASK-0001", state="need_acceptance", requires_human=True)
    actions.apply_action("EPIC-0001", "TASK-0001", "accept")
    assert status_store.read_status(a / "STATUS.json")["state"] == "need_acceptance"  # 未动
    assert status_store.read_status(b / "STATUS.json")["state"] == "accepted"          # 已改


# ── Epic 汇总（S5）──────────────────────────────────────
def test_epic_summary_generated_when_all_archived(epics):
    _make_task(epics, epic="EPIC-0000", task="TASK-0001", state="archived")
    _make_task(epics, epic="EPIC-0000", task="TASK-0002", state="archived")
    generated = epic_summary.update_epics()
    assert generated == 1
    epic = repository.find_epic("EPIC-0000")
    assert epic.summary_path.exists()
    text = epic.summary_path.read_text(encoding="utf-8")
    assert "TASK-0001" in text and "TASK-0002" in text


def test_epic_not_summarized_if_pending(epics):
    _make_task(epics, epic="EPIC-0000", task="TASK-0001", state="archived")
    _make_task(epics, epic="EPIC-0000", task="TASK-0002", state="need_acceptance")
    generated = epic_summary.update_epics()
    assert generated == 0
    epic = repository.find_epic("EPIC-0000")
    assert not epic.summary_path.exists()
    assert epic_summary.derive_epic_state(epic) == "epic_running"


def test_summary_includes_figma_design_link(epics):
    """I2.3：带 Figma URL 的设计任务归档后，SUMMARY 必须写入该链接。"""
    tdir = _make_task(epics, epic="EPIC-0000", task="TASK-0001",
                      state="archived", need_design=True, design_round=1)
    design = tdir / "design" / "round-001"
    design.mkdir(parents=True, exist_ok=True)
    figma_url = "https://www.figma.com/file/abc123/demo"
    (design / "DESIGN.md").write_text(
        f"## Figma链接\n{figma_url}\n## 设计说明\n略\n<!-- DONE: design_done -->\n",
        encoding="utf-8",
    )
    generated = epic_summary.update_epics()
    assert generated == 1
    text = repository.find_epic("EPIC-0000").summary_path.read_text(encoding="utf-8")
    assert figma_url in text, "SUMMARY 未包含设计 Figma 链接"



# ── C：自动态暂时性失败自动重试，减少无意义人工 ──────────────
def test_build_retries_then_succeeds(epics, monkeypatch):
    """build 第一次没产出 DEV_LOG（gate 失败），重试第二次产出合格 -> 自动推进，不转人工。"""
    tdir = _make_task(epics, state="ready_to_build")
    calls = {"n": 0}

    def fake_claude(prompt, cfg, cwd=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return AgentResult(True, 0, "", "", False)  # 没写产物，gate 会失败
        (Path(cwd) / "DEV_LOG.md").write_text(
            "## 修改文件\nx\n## 自测结果\nok\n## 未完成风险\n无\n<!-- DONE: build_done -->\n",
            encoding="utf-8",
        )
        return AgentResult(True, 0, "done", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg(auto_retry_attempts=2))
    st = task.read_status()
    assert calls["n"] == 2, "应重试一次"
    assert st["state"] == "build_done"
    assert st["requires_human"] is False
    assert st["error"] is None


def test_build_retries_exhausted_then_halts(epics, monkeypatch):
    """build 连续非零退出，重试用尽 -> 转人工，error 沿用失败码。"""
    _make_task(epics, state="ready_to_build")
    calls = {"n": 0}

    def fake_claude_fail(prompt, cfg, cwd=None):
        calls["n"] += 1
        return AgentResult(False, 1, "", "boom", False, error="nonzero_exit")

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude_fail)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg(auto_retry_attempts=3))
    st = task.read_status()
    assert calls["n"] == 3, "应尝试满 attempts 次"
    assert st["requires_human"] is True
    assert st["error"] == "nonzero_exit"
    assert st["state"] == "ready_to_build"


def test_reviewers_invalid_not_retried(epics, monkeypatch):
    """逻辑错（reviewers 非法）不该被重试：一次即转人工，不浪费 Agent 调用。"""
    _make_task(epics, state="need_review", reviewers=["codex"])
    _guard_runners(monkeypatch)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg(auto_retry_attempts=3))
    st = task.read_status()
    assert st["requires_human"] is True
    assert st["error"] == "reviewers_invalid"


# ── 提问旁路（与状态正交，人工节点答疑）────────────────────
def test_ask_writes_pending_question_no_state_change(epics):
    """提问只挂 pending_question，不改 state、不动 fix_round。"""
    _make_task(epics, state="need_acceptance", requires_human=True, fix_round=0)
    st = actions.apply_action("EPIC-0000", "TASK-0001", "ask", note="第3条怎么实现的？")
    assert st["state"] == "need_acceptance"     # state 不动
    assert st["requires_human"] is True          # 仍挂起
    assert st["fix_round"] == 0                   # 不算返修
    assert st["pending_question"]["text"] == "第3条怎么实现的？"


def test_ask_rejected_when_not_human_node(epics):
    """非人工节点不能提问。"""
    _make_task(epics, state="ready_to_build", requires_human=False)
    with pytest.raises(actions.ActionError):
        actions.apply_action("EPIC-0000", "TASK-0001", "ask", note="问题")


def test_ask_empty_question_rejected(epics):
    _make_task(epics, state="need_acceptance", requires_human=True)
    with pytest.raises(actions.ActionError):
        actions.apply_action("EPIC-0000", "TASK-0001", "ask", note="   ")


def test_engine_answers_pending_question_and_clears(epics, monkeypatch):
    """引擎答疑：调 claude 只读作答，写 QA_LOG，清标记，state/requires_human 不变。"""
    tdir = _make_task(epics, state="need_acceptance", requires_human=True,
                      pending_question={"text": "第3条满足吗？", "asked_at": "2026-06-06 10:00:00"})

    def fake_claude(prompt, cfg, cwd=None):
        assert "答疑" in prompt or "只回答" in prompt  # 用的是 QA 模板
        return AgentResult(True, 0, "第3条满足：DEV_LOG 已列出两条要点。", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude)
    task = repository.all_tasks()[0]
    changed = engine.process_task(task, _cfg())
    st = task.read_status()
    assert changed is True
    assert st["pending_question"] is None          # 已清
    assert st["state"] == "need_acceptance"         # state 不动
    assert st["requires_human"] is True             # 仍挂起等验收
    assert st["last_qa"]["ok"] is True
    assert "第3条满足" in st["last_qa"]["answer"]
    qa_log = (tdir / "QA_LOG.md").read_text(encoding="utf-8")
    assert "第3条满足吗？" in qa_log and "claude" in qa_log


def test_engine_qa_failure_does_not_halt(epics, monkeypatch):
    """答疑失败（非零退出）不转人工：把失败原因当答案写回，仍挂起原状态。"""
    tdir = _make_task(epics, state="need_acceptance", requires_human=True, error=None,
                      pending_question={"text": "为啥超时？", "asked_at": "2026-06-06 10:00:00"})

    def fake_claude_fail(prompt, cfg, cwd=None):
        return AgentResult(False, 1, "", "boom", False, error="nonzero_exit")

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude_fail)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["pending_question"] is None           # 仍清掉，不卡死
    assert st["requires_human"] is True              # 不因答疑失败改动刹车语义
    assert st["state"] == "need_acceptance"
    assert st["error"] is None                       # 答疑失败不污染 error 字段
    assert st["last_qa"]["ok"] is False


def test_engine_qa_design_node_uses_codex(epics, monkeypatch):
    """design_acceptance 的提问由 codex 答（设计者）。"""
    _make_task(epics, state="design_acceptance", requires_human=True, design_round=1,
               pending_question={"text": "配色依据？", "asked_at": "2026-06-06 10:00:00"})
    used = {"codex": False, "claude": False}

    def fake_codex(prompt, cfg, project_path):
        used["codex"] = True
        return AgentResult(True, 0, "配色取自品牌色板。", "", False)

    def fake_claude(prompt, cfg, cwd=None):
        used["claude"] = True
        return AgentResult(True, 0, "x", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex)
    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    assert used["codex"] is True and used["claude"] is False
    assert task.read_status()["last_qa"]["assignee"] == "codex"


# ── V0.4 D5：真进行态进出 + 执行元数据 + 僵尸回落 ─────────────
def test_build_enters_progress_and_writes_meta(epics, monkeypatch):
    """build 调 Agent 时任务先进 building 进行态、带 active_pid；成功后清元数据 -> build_done。"""
    import os
    tdir = _make_task(epics, state="ready_to_build")
    seen = {}

    def fake_claude(prompt, cfg, cwd=None):
        # Agent 执行的当下，STATUS 应处于 building 且写好执行元数据
        st = status_store.read_status(tdir / "STATUS.json")
        seen["state"] = st["state"]
        seen["active_pid"] = st["active_pid"]
        seen["started_at"] = st["started_at"]
        seen["run_id"] = st["active_run_id"]
        (Path(cwd) / "DEV_LOG.md").write_text(
            "## 修改文件\nx\n## 自测结果\nok\n## 未完成风险\n无\n<!-- DONE: build_done -->\n",
            encoding="utf-8")
        return AgentResult(True, 0, "ok", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    # 执行当下确实在进行态、元数据齐
    assert seen["state"] == "building"
    assert seen["active_pid"] == os.getpid()
    assert seen["started_at"] and seen["run_id"]
    # 成功收尾：推进到 build_done，元数据清回 None
    assert st["state"] == "build_done"
    assert st["active_pid"] is None
    assert st["started_at"] is None
    assert st["active_run_id"] is None


def test_build_failure_falls_back_to_predecessor(epics, monkeypatch):
    """build 非零退出（重试用尽）：进行态回落 ready_to_build，转人工，元数据清掉。"""
    _make_task(epics, state="ready_to_build")

    def fake_fail(prompt, cfg, cwd=None):
        return AgentResult(False, 1, "", "boom", False, error="nonzero_exit")

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_fail)
    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg(auto_retry_attempts=1))
    st = task.read_status()
    assert st["state"] == "ready_to_build"     # 回落前驱，不卡在 building
    assert st["requires_human"] is True
    assert st["error"] == "nonzero_exit"
    assert st["active_pid"] is None             # 元数据已清，重启不会误判僵尸


def test_zombie_progress_recovered_when_pid_dead(epics, monkeypatch):
    """僵尸进行态：停在 building 且 active_pid 已死 -> 回落 ready_to_build 重跑。"""
    _make_task(epics, state="building",
               started_at="2026-06-06 10:00:00", active_pid=999999,
               active_run_id="building-x-999999")
    # active_pid 已死
    monkeypatch.setattr(engine.single_instance, "_is_alive", lambda pid: False)
    task = repository.all_tasks()[0]
    changed = engine.process_task(task, _cfg())
    st = task.read_status()
    assert changed is True
    assert st["state"] == "ready_to_build"      # 回落重跑
    assert st["active_pid"] is None
    assert st["started_at"] is None


def test_zombie_progress_left_alone_when_pid_alive(epics, monkeypatch):
    """进行态 active_pid 仍存活（非本进程）：保守不动，避免双重执行。"""
    _make_task(epics, state="reviewing",
               started_at="2026-06-06 10:00:00", active_pid=424242,
               active_run_id="reviewing-x-424242")
    monkeypatch.setattr(engine.single_instance, "_is_alive", lambda pid: True)
    task = repository.all_tasks()[0]
    changed = engine.process_task(task, _cfg())
    st = task.read_status()
    assert changed is False
    assert st["state"] == "reviewing"           # 未动
    assert st["active_pid"] == 424242


def test_dual_review_passes_through_reviewing(epics, monkeypatch):
    """双审经 reviewing 进行态：全 pass 收尾后元数据清空 -> need_acceptance。"""
    tdir = _make_task(epics, state="need_review")
    fc, fh = _fake_review_runner("pass", "pass")
    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fc)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fh)

    task = repository.all_tasks()[0]
    engine.process_task(task, _cfg())
    st = task.read_status()
    assert st["state"] == "need_acceptance"
    assert st["active_pid"] is None            # 进行态元数据已清
    assert st["started_at"] is None
