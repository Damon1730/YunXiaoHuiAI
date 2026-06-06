"""archive_sync 测试：B 自动同步个人 RAG 的触发/幂等/失败留痕，全程 mock claude。"""

import pytest

from scheduler.config import Config, CONFIG_PATH
from scheduler import status_store, repository, epic_summary, archive_sync


def _cfg(enabled=True):
    cfg = Config.load(CONFIG_PATH)
    cfg._data.setdefault("archive_sync", {})
    cfg._data["archive_sync"]["enabled"] = enabled
    return cfg


@pytest.fixture
def epics(tmp_path, monkeypatch):
    ed = tmp_path / "epics"
    ed.mkdir()
    monkeypatch.setattr(repository, "EPICS_DIR", ed)
    return ed


@pytest.fixture(autouse=True)
def _clear_jobs():
    """每个用例前后清空在途归档登记，避免模块级 _jobs 在用例间泄漏。"""
    archive_sync._jobs.clear()
    yield
    archive_sync._jobs.clear()


def _make_task(epics_dir, epic, task, **fields):
    tdir = epics_dir / f"{epic}-test" / "tasks" / task
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "TASK.md").write_text("# 目标\nx\n", encoding="utf-8")
    (tdir / "PLAN.md").write_text("# 计划\nx\n", encoding="utf-8")
    s = status_store.new_status(task, epic_id=epic, project_path=str(tdir))
    s.update(**fields)
    status_store.write_status(tdir / "STATUS.json", s)
    return tdir


def _done_epic(epics):
    """造一个全归档 Epic 并生成 SUMMARY + EPIC_STATUS(epic_done)。"""
    _make_task(epics, "EPIC-0000", "TASK-0001", state="archived")
    epic_summary.update_epics()          # 生成 SUMMARY + 置 epic_done
    return repository.find_epic("EPIC-0000")


def _drain(timeout=5.0):
    """异步化后：等所有后台归档线程跑完并回收结果（把结果回写 EPIC_STATUS）。"""
    import time
    deadline = time.time() + timeout
    while archive_sync.has_inflight() and time.time() < deadline:
        archive_sync.reap_finished()
        time.sleep(0.02)
    archive_sync.reap_finished()


def test_sync_triggers_when_epic_done(epics, monkeypatch):
    epic = _done_epic(epics)
    calls = {"n": 0}

    def fake_run(prompt, cfg):
        calls["n"] += 1
        assert "EPIC-0000" in prompt and "归档" in prompt
        return True, "已写入 02_AI工具链.md"

    monkeypatch.setattr(archive_sync, "_run_claude_archive", fake_run)
    assert archive_sync.sync_pending(_cfg()) == 1   # 起了 1 个后台同步
    _drain()
    assert calls["n"] == 1
    es = status_store.read_status(epic.status_path)
    assert es.get("rag_sync_state") == "done"
    assert es.get("rag_synced_at")
    assert es.get("rag_sync_error") is None


def test_sync_idempotent_not_repeated(epics, monkeypatch):
    """已同步成功的 Epic 再扫不再拉 Claude。"""
    epic = _done_epic(epics)
    monkeypatch.setattr(archive_sync, "_run_claude_archive", lambda p, c: (True, "ok"))
    archive_sync.sync_pending(_cfg())
    _drain()
    calls = {"n": 0}

    def fake_again(prompt, cfg):
        calls["n"] += 1
        return True, "ok"

    monkeypatch.setattr(archive_sync, "_run_claude_archive", fake_again)
    assert archive_sync.sync_pending(_cfg()) == 0
    _drain()
    assert calls["n"] == 0


def test_sync_failure_records_error_and_no_auto_resend(epics, monkeypatch):
    epic = _done_epic(epics)

    def fake_fail(prompt, cfg):
        return False, "timeout: 超时被杀"

    monkeypatch.setattr(archive_sync, "_run_claude_archive", fake_fail)
    assert archive_sync.sync_pending(_cfg()) == 1   # 起线程成功（结果在 reap 时才知失败）
    _drain()
    es = status_store.read_status(epic.status_path)
    assert es.get("rag_sync_state") == "error"
    assert es.get("rag_sync_error") == "timeout: 超时被杀"
    assert not es.get("rag_synced_at")

    # 残留 rag_sync_error 时下轮不自动重发
    calls = {"n": 0}
    monkeypatch.setattr(archive_sync, "_run_claude_archive",
                        lambda p, c: (calls.__setitem__("n", calls["n"] + 1), (True, "ok"))[1])
    assert archive_sync.sync_pending(_cfg()) == 0
    _drain()
    assert calls["n"] == 0


def test_sync_skips_when_disabled(epics, monkeypatch):
    _done_epic(epics)
    monkeypatch.setattr(archive_sync, "_run_claude_archive",
                        lambda p, c: pytest.fail("disabled 时不应拉 Claude"))
    assert archive_sync.sync_pending(_cfg(enabled=False)) == 0
    _drain()


def test_sync_skips_epic_not_done(epics, monkeypatch):
    """有未归档子任务的 Epic 不触发同步。"""
    _make_task(epics, "EPIC-0000", "TASK-0001", state="archived")
    _make_task(epics, "EPIC-0000", "TASK-0002", state="need_acceptance")
    epic_summary.update_epics()
    monkeypatch.setattr(archive_sync, "_run_claude_archive",
                        lambda p, c: pytest.fail("未全归档不应同步"))
    assert archive_sync.sync_pending(_cfg()) == 0
    _drain()


def test_inflight_blocks_until_reaped(epics, monkeypatch):
    """归档在途时 has_inflight 为真（供 orchestrator 判退：不退出进程）。"""
    import threading
    epic = _done_epic(epics)
    gate = threading.Event()

    def fake_block(prompt, cfg):
        gate.wait(timeout=5)
        return True, "ok"

    monkeypatch.setattr(archive_sync, "_run_claude_archive", fake_block)
    archive_sync.sync_pending(_cfg())
    assert archive_sync.has_inflight() is True    # 线程还卡在 fake_block
    es = status_store.read_status(epic.status_path)
    assert es.get("rag_sync_state") == "syncing"  # 已标记同步中
    gate.set()
    _drain()
    assert archive_sync.has_inflight() is False
    assert status_store.read_status(epic.status_path).get("rag_sync_state") == "done"
