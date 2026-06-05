"""S2 测试：subprocess 硬超时 / 启动失败 / 正常退出；git 探测；命令拼装。"""

import sys
from pathlib import Path

from scheduler.agent_runner import _run, _fill_template
from scheduler import git_utils


# ── Agent 调用层机制（用假命令验证 runner，不依赖真 Agent）────
def test_run_success():
    r = _run([sys.executable, "-c", "print('hi')"], None, timeout_sec=30)
    assert r.ok
    assert r.returncode == 0
    assert "hi" in r.stdout
    assert not r.timed_out


def test_run_nonzero_exit():
    r = _run([sys.executable, "-c", "import sys; sys.exit(3)"], None, timeout_sec=30)
    assert not r.ok
    assert r.returncode == 3
    assert r.error == "nonzero_exit"


def test_run_timeout_kills_process():
    # 睡 60s，但 timeout=2s，必须被杀且标记 timeout
    r = _run(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        None,
        timeout_sec=2,
    )
    assert not r.ok
    assert r.timed_out
    assert r.error == "timeout"


def test_run_launch_error():
    r = _run(["this_command_does_not_exist_xyz"], None, timeout_sec=5)
    assert not r.ok
    assert r.error == "launch_error"
    assert r.returncode is None


# ── 命令模板拼装（E8.7 配置化 {prompt} 占位）──────────────
def test_fill_template_replaces_prompt():
    cmd = _fill_template(["hermes", "-p", "tester", "-z", "{prompt}"], "审一下")
    assert cmd == ["hermes", "-p", "tester", "-z", "审一下"]


# ── git 探测（V0.2：只探测，不再 auto_init）───────────────
def test_not_a_git_repo(tmp_path: Path):
    assert not git_utils.is_git_repo(tmp_path)


def test_git_utils_has_no_auto_init():
    # E8.14：废弃 ensure_git_ready / auto_init，确保不再存在
    assert not hasattr(git_utils, "ensure_git_ready")
