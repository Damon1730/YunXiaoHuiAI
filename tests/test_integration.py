"""端到端集成测试：完整生命周期 build->双审->验收->归档->SUMMARY（V0.2）。

Agent 调用被 mock 成产出合格产物，验证分态协同（不依赖真 Agent / git）。
"""

from pathlib import Path

import pytest

from scheduler.config import Config, CONFIG_PATH
from scheduler import (
    repository, status_store, engine, actions, epic_summary, agent_runner,
)
from scheduler.agent_runner import AgentResult


def _cfg():
    return Config.load(CONFIG_PATH)


@pytest.fixture
def epics(tmp_path, monkeypatch):
    ed = tmp_path / "epics"
    ed.mkdir()
    monkeypatch.setattr(repository, "EPICS_DIR", ed)
    return ed


def _make_task(epics_dir, epic="EPIC-0000", task="TASK-0001", **fields):
    tdir = epics_dir / f"{epic}-demo" / "tasks" / task
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "TASK.md").write_text("# 目标\n加个按钮\n", encoding="utf-8")
    (tdir / "PLAN.md").write_text("# 计划\n做按钮\n", encoding="utf-8")
    s = status_store.new_status(task, epic_id=epic, project_path=str(tdir))
    s.update(input_files=["TASK.md", "PLAN.md"], **fields)
    status_store.write_status(tdir / "STATUS.json", s)
    return tdir


def _good_dev_log(out: Path):
    (out / "DEV_LOG.md").write_text(
        "## 修改文件\nbtn.py\n## 自测结果\n通过\n## 未完成风险\n无\n"
        "<!-- DONE: build_done -->\n", encoding="utf-8")


def _fix_log(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    (out / "FIX_LOG.md").write_text(
        "## 修复内容\n改好了\n## 回归自测\n通过\n<!-- DONE: fix_done -->\n",
        encoding="utf-8")


def test_full_lifecycle_dual_pass(epics, monkeypatch):
    cfg = _cfg()
    tdir = _make_task(epics, state="new", is_git_repo=False)

    def fake_claude(prompt, cfg, cwd=None):
        _good_dev_log(Path(cwd) if cwd else tdir)
        return AgentResult(True, 0, "ok", "", False)

    def fake_codex(prompt, cfg, project_path):
        return AgentResult(True, 0, "## 审查结论\nok\n<!-- VERDICT: pass -->\n", "", False)

    def fake_hermes(prompt, cfg, cwd=None):
        return AgentResult(True, 0, "## 审查结论\nok\n<!-- VERDICT: pass -->\n", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude)
    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fake_hermes)

    for _ in range(30):
        if engine.tick(cfg) == 0:
            break
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["state"] == "need_acceptance"
    assert st["requires_human"] is True
    assert st["review_history"][-1] == {"round": 1, "codex": "pass", "hermes": "pass"}

    actions.apply_action("EPIC-0000", "TASK-0001", "accept")
    assert status_store.read_status(tdir / "STATUS.json")["state"] == "accepted"

    actions.apply_action("EPIC-0000", "TASK-0001", "archive")
    assert status_store.read_status(tdir / "STATUS.json")["state"] == "archived"

    generated = epic_summary.update_epics()
    assert generated == 1
    epic = repository.find_epic("EPIC-0000")
    assert epic.summary_path.exists()


def test_lifecycle_reject_then_fix_then_pass(epics, monkeypatch):
    """首轮 Hermes reject -> Claude 修复 -> 复审双 pass -> need_acceptance。轮次隔离。"""
    cfg = _cfg()
    tdir = _make_task(epics, state="build_done", is_git_repo=True)
    _good_dev_log(tdir)

    rounds = {"n": 0}

    def fake_claude(prompt, cfg, cwd=None):
        # 修复落到 fixes/round-NNN/，由 engine 决定目录；这里写任务根的也行，但
        # engine 校验的是 fixes/round 目录，故按 fix_round 写。
        st = status_store.read_status(tdir / "STATUS.json")
        fr = max(int(st.get("fix_round", 0)), 1)
        _fix_log(tdir / "fixes" / f"round-{fr:03d}")
        return AgentResult(True, 0, "ok", "", False)

    def fake_codex(prompt, cfg, project_path):
        return AgentResult(True, 0, "## 审查结论\nok\n<!-- VERDICT: pass -->\n", "", False)

    def fake_hermes(prompt, cfg, cwd=None):
        # 第一轮 reject，之后 pass
        rounds["n"] += 1
        v = "reject" if rounds["n"] == 1 else "pass"
        return AgentResult(True, 0, f"## 审查结论\nx\n<!-- VERDICT: {v} -->\n", "", False)

    monkeypatch.setattr(engine.agent_runner, "run_claude", fake_claude)
    monkeypatch.setattr(engine.agent_runner, "run_codex_exec", fake_codex)
    monkeypatch.setattr(engine.agent_runner, "run_hermes_review", fake_hermes)

    for _ in range(40):
        if engine.tick(cfg) == 0:
            break
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["state"] == "need_acceptance"
    assert st["review_round"] == 2          # 两轮 review
    assert st["fix_round"] == 1             # 修了一轮
    # 轮次隔离：两轮 review 各自落盘
    assert (tdir / "reviews" / "round-001" / "HERMES_REVIEW.md").exists()
    assert (tdir / "reviews" / "round-002" / "HERMES_REVIEW.md").exists()
    assert (tdir / "fixes" / "round-001" / "FIX_LOG.md").exists()
    # verdict 留痕两轮
    assert st["review_history"][0]["hermes"] == "reject"
    assert st["review_history"][1]["hermes"] == "pass"
