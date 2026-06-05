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
