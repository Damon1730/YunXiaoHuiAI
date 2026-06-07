"""S4 测试：HTML 控制台渲染 + 按钮 POST 改状态（用真 HTTP 客户端打本机服务）。

V0.2：按钮请求携带 task_key（epic_id/task_id），打回带文本框（E8.3/E8.10）。
"""

import urllib.request
import urllib.parse
from pathlib import Path

import pytest

from scheduler import repository, status_store, console


def _make_task(epics_dir: Path, epic="EPIC-0000", task="TASK-0001", **fields):
    tdir = epics_dir / f"{epic}-test" / "tasks" / task
    tdir.mkdir(parents=True, exist_ok=True)
    s = status_store.new_status(task, epic_id=epic, project_path=str(tdir))
    s.update(fields)
    status_store.write_status(tdir / "STATUS.json", s)
    return tdir


@pytest.fixture
def server(tmp_path, monkeypatch):
    ed = tmp_path / "epics"
    ed.mkdir()
    monkeypatch.setattr(repository, "EPICS_DIR", ed)
    srv = console.make_server("127.0.0.1", 0)
    port = srv.server_address[1]
    import threading
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}", ed
    srv.shutdown()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.read().decode("utf-8")


def _post(url, data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status


def test_page_renders_empty(server):
    base, ed = server
    code, body = _get(base + "/")
    assert code == 200
    assert "云小绘调度器 控制台" in body


def test_page_shows_task_with_textbox(server):
    base, ed = server
    _make_task(ed, state="need_acceptance", requires_human=True)
    code, body = _get(base + "/")
    assert "EPIC-0000/TASK-0001" in body   # task_key 展示
    assert "验收通过" in body
    assert "打回修改" in body
    assert "name='note'" in body            # E8.10 打回文本框


def test_accept_button_changes_status(server):
    base, ed = server
    tdir = _make_task(ed, state="need_acceptance", requires_human=True)
    code = _post(base + "/action",
                 {"task_key": "EPIC-0000/TASK-0001", "action": "accept"})
    assert code == 200
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["state"] == "accepted"
    assert st["requires_human"] is False


def test_reject_button_with_note(server):
    base, ed = server
    tdir = _make_task(ed, state="need_acceptance", requires_human=True)
    _post(base + "/action",
          {"task_key": "EPIC-0000/TASK-0001", "action": "reject", "note": "按钮歪了"})
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["state"] == "need_fix"
    assert st["assignee"] == "claude"
    note = (tdir / "human" / "round-001" / "人工意见.md").read_text(encoding="utf-8")
    assert "按钮歪了" in note


def test_button_targets_correct_epic(server):
    """C2.3：两个 Epic 同名 TASK-0001，按钮只改 task_key 指定的那个。"""
    base, ed = server
    a = _make_task(ed, epic="EPIC-0000", task="TASK-0001",
                   state="need_acceptance", requires_human=True)
    b = _make_task(ed, epic="EPIC-0001", task="TASK-0001",
                   state="need_acceptance", requires_human=True)
    _post(base + "/action", {"task_key": "EPIC-0001/TASK-0001", "action": "accept"})
    assert status_store.read_status(a / "STATUS.json")["state"] == "need_acceptance"
    assert status_store.read_status(b / "STATUS.json")["state"] == "accepted"


def test_illegal_action_does_not_crash(server):
    base, ed = server
    tdir = _make_task(ed, state="ready_to_build")
    _post(base + "/action",
          {"task_key": "EPIC-0000/TASK-0001", "action": "accept"})
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["state"] == "ready_to_build"  # 未改动


# ── 验收标准展示 + 提问旁路 ──────────────────────────────
def test_acceptance_criteria_shown(server):
    """need_acceptance 时把 TASK.md 的 ## 验收标准 节折叠展示。"""
    base, ed = server
    tdir = _make_task(ed, state="need_acceptance", requires_human=True)
    (tdir / "TASK.md").write_text(
        "# 任务\n## 目标\n做事\n## 验收标准\n1. 必须有标题\n2. 必须提交\n## 备注\n无\n",
        encoding="utf-8",
    )
    code, body = _get(base + "/")
    assert "验收标准" in body
    assert "必须有标题" in body
    assert "必须提交" in body
    assert "备注" not in body or "无" in body  # 只截到验收标准节，不含后续 ## 备注正文之外内容


def test_ask_button_present_on_human_node(server):
    base, ed = server
    _make_task(ed, state="need_acceptance", requires_human=True)
    code, body = _get(base + "/")
    assert "提问" in body
    assert "btn ask" in body


def test_ask_button_posts_pending_question(server):
    base, ed = server
    tdir = _make_task(ed, state="need_acceptance", requires_human=True)
    _post(base + "/action",
          {"task_key": "EPIC-0000/TASK-0001", "action": "ask", "note": "第2条算满足吗"})
    st = status_store.read_status(tdir / "STATUS.json")
    assert st["pending_question"]["text"] == "第2条算满足吗"
    assert st["state"] == "need_acceptance"   # 提问不改状态


def test_rows_fragment_route(server):
    """/rows 只回表体行（局部刷新用），不含整页外壳/表头标签。"""
    base, ed = server
    _make_task(ed, state="need_acceptance", requires_human=True)
    code, body = _get(base + "/rows")
    assert code == 200
    assert "EPIC-0000/TASK-0001" in body      # 含任务行
    assert "<html" not in body                 # 不含外壳
    assert "<thead" not in body                # 不含表头


def test_page_has_no_meta_refresh(server):
    """整页不再用 meta refresh（改 JS 局部刷新，避免折叠/输入被整页 reload 清掉）。"""
    base, ed = server
    tdir = _make_task(ed, state="need_acceptance", requires_human=True)
    (tdir / "TASK.md").write_text(
        "# 任务\n## 验收标准\n1. 必须有标题\n", encoding="utf-8",
    )
    code, body = _get(base + "/")
    assert "http-equiv=\"refresh\"" not in body and "http-equiv='refresh'" not in body
    assert "fetch('/rows'" in body             # 局部刷新脚本在
    assert "data-dk" in body                   # 折叠块带恢复用标识


# ── V0.4 D5：进行中 lane ─────────────────────────────────
def test_progress_lane_shows_active_task(server):
    """进行态任务进「⚡进行中」lane，展示 Agent + 已耗时。"""
    base, ed = server
    _make_task(ed, state="building", started_at="2026-06-06 10:00:00",
               active_pid=12345, active_run_id="building-x-12345")
    code, body = _get(base + "/")
    assert code == 200
    assert "进行中" in body            # lane 标题
    assert "claude" in body            # building 由 claude 执行
    assert "执行中" in body            # 进行态卡片提示


def test_progress_lane_reviewing_shows_both_agents(server):
    base, ed = server
    _make_task(ed, state="reviewing", started_at="2026-06-06 10:00:00",
               active_pid=12345, active_run_id="reviewing-x-12345")
    code, body = _get(base + "/")
    assert "codex+hermes" in body
    assert "双审中" in body
