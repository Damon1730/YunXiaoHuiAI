"""V0.4 D2 单实例锁 + D7 孤儿回收测试。

不依赖真 Agent / 真调度器：用真子进程（python sleep）+ psutil 验证机制。
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scheduler import single_instance as si


@pytest.fixture(autouse=True)
def _reset_module_state():
    """每个用例重置模块级台账，避免互相污染。"""
    si._child_pids.clear()
    si._lock_path = None
    si._exec_names = set()
    yield
    si._child_pids.clear()
    si._lock_path = None


# ── D2 单实例锁 ────────────────────────────────────────────
def test_acquire_writes_lock_with_pid_and_port(tmp_path: Path):
    lock = tmp_path / ".orchestrator.lock"
    si.acquire(lock, port=18790)
    assert lock.exists()
    data = json.loads(lock.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["port"] == 18790
    assert data["child_pids"] == []
    si.release()
    assert not lock.exists()


def test_second_acquire_rejected_when_owner_alive(tmp_path: Path, monkeypatch):
    """owner 仍存活时，第二次 acquire 抛 AlreadyRunning（第二个实例应退出）。"""
    lock = tmp_path / ".orchestrator.lock"
    # 手工写一个 owner=当前进程（必存活）的锁
    lock.write_text(
        json.dumps({"pid": os.getpid(), "port": 18790, "child_pids": []}),
        encoding="utf-8",
    )
    with pytest.raises(si.AlreadyRunning) as ei:
        si.acquire(lock, port=18790)
    assert ei.value.pid == os.getpid()
    assert ei.value.port == 18790


def test_stale_lock_is_reclaimed(tmp_path: Path):
    """owner pid 已死（陈旧锁）→ 自动清理接管，新锁写入当前 pid。"""
    lock = tmp_path / ".orchestrator.lock"
    dead_pid = _spawn_and_kill()  # 一个已死的 pid
    lock.write_text(
        json.dumps({"pid": dead_pid, "port": 18790, "child_pids": []}),
        encoding="utf-8",
    )
    si.acquire(lock, port=18790)
    data = json.loads(lock.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()  # 已接管
    si.release()


def test_release_is_idempotent(tmp_path: Path):
    lock = tmp_path / ".orchestrator.lock"
    si.acquire(lock, port=18790)
    si.release()
    si.release()  # 第二次不应抛
    assert not lock.exists()


# ── D7 子进程台账 + 回收 ────────────────────────────────────
def test_register_unregister_child_updates_lock(tmp_path: Path):
    lock = tmp_path / ".orchestrator.lock"
    si.acquire(lock, port=18790)
    si.register_child(12345)
    data = json.loads(lock.read_text(encoding="utf-8"))
    assert 12345 in data["child_pids"]
    si.unregister_child(12345)
    data = json.loads(lock.read_text(encoding="utf-8"))
    assert 12345 not in data["child_pids"]
    si.release()


def test_reap_children_kills_live_subprocess(tmp_path: Path):
    """reap_children 杀掉登记的存活子进程。"""
    lock = tmp_path / ".orchestrator.lock"
    si.acquire(lock, port=18790)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    si.register_child(proc.pid)
    n = si.reap_children()
    assert n == 1
    # 给 OS 一点时间收尸
    try:
        proc.wait(timeout=10)
    except Exception:
        pass
    assert proc.poll() is not None  # 已死
    si.release()


def test_reclaim_orphans_skips_unrelated_pid(tmp_path: Path):
    """防误杀：台账里的 pid 现已是无关进程（核验不命中）→ 跳过不杀。

    用一个真实存活的 python 子进程冒充"被复用成无关进程的旧 pid"，
    exec_names 故意给一个绝不命中的名字，断言它没被杀。
    """
    if si.psutil is None:
        pytest.skip("psutil 不可用，跳过身份核验路径")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        killed = si._reclaim_orphans([proc.pid], exec_names={"definitely_not_a_match.exe"})
        assert killed == 0  # 核验不命中，没杀
        assert proc.poll() is None  # 仍存活
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_reclaim_orphans_kills_matching_agent(tmp_path: Path):
    """台账 pid 核验命中 agent 名 → 回收。用 python 自身名命中。"""
    if si.psutil is None:
        pytest.skip("psutil 不可用，跳过身份核验路径")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        # exec_names 给 python，cmdline 必含 -> 命中
        killed = si._reclaim_orphans([proc.pid], exec_names={"python"})
        assert killed == 1
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()


def _spawn_and_kill() -> int:
    """起一个子进程立刻杀掉，返回它（已死）的 pid。"""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pid = proc.pid
    proc.kill()
    proc.wait(timeout=10)
    # 确认已死
    for _ in range(50):
        if not si._is_alive(pid):
            break
        time.sleep(0.1)
    return pid
