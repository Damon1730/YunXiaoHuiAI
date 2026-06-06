"""S2 测试：subprocess 硬超时 / 启动失败 / 正常退出；git 探测；命令拼装。"""

import sys
from pathlib import Path

from scheduler.agent_runner import _run, _fill_template, run_claude, run_codex_exec
from scheduler import agent_runner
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


# ── stdin 喂入机制（附录 U：规避 .cmd 中文命令行传参损坏）──────
def test_run_stdin_input_delivered_intact():
    """_run 经 stdin 喂入的中文长 prompt，子进程能 utf-8 原样取回。

    这是 Hermes V2 点的验证盲点：手动 cat 成功 != subprocess stdin 成功。
    用真实 subprocess（python 读 stdin）钉死「stdin 编码无损」。
    """
    payload = "任务正文：请在中文目录下写出 DEV_LOG.md —— 校准用例 ✅"
    # 子进程从 stdin 读全文并原样打印，验证字节经管道往返无损
    reader = "import sys; sys.stdout.write(sys.stdin.read())"
    r = _run([sys.executable, "-c", reader], None, timeout_sec=30, stdin_input=payload)
    assert r.ok
    assert r.returncode == 0
    assert payload in r.stdout


def test_run_without_stdin_still_works():
    """不传 stdin_input 时行为不变（向后兼容，stdin 不开管道）。"""
    r = _run([sys.executable, "-c", "print('ok')"], None, timeout_sec=30)
    assert r.ok
    assert "ok" in r.stdout


def test_run_claude_passes_prompt_via_stdin_not_argv(monkeypatch):
    """契约钉死：run_claude 绝不把 prompt 当命令行参数传，必须走 stdin。

    回归防线（Codex U8.2.5）：防后续维护把 prompt 改回 argv 而重新触发
    Windows .cmd 中文传参 bug。
    """
    captured = {}

    def fake_run(cmd, cwd, timeout_sec, stdin_input=None):
        captured["cmd"] = cmd
        captured["stdin_input"] = stdin_input
        from scheduler.agent_runner import AgentResult
        return AgentResult(True, 0, "", "", False)

    class FakeCfg:
        def agent_exec(self, agent):
            return "C:/fake/claude.cmd"

        def agent_extra_args(self, agent):
            return ["--dangerously-skip-permissions"]

        def agent_timeout(self, agent):
            return 600

    monkeypatch.setattr(agent_runner, "_run", fake_run)
    prompt = "中文任务正文：实现登录接口并写产物"
    run_claude(prompt, FakeCfg())

    # ① prompt 不得出现在命令行参数里（哪怕作为子串）
    assert all(prompt not in part for part in captured["cmd"]), \
        "prompt 泄漏进了命令行参数，会触发 .cmd 中文传参 bug"
    # ② prompt 必须经 stdin 原样传入
    assert captured["stdin_input"] == prompt
    # ③ 命令骨架仍是 claude -p [extra_args]
    assert captured["cmd"][0].endswith("claude.cmd")
    assert captured["cmd"][1] == "-p"
    assert "--dangerously-skip-permissions" in captured["cmd"]


def test_run_codex_exec_includes_skip_git_repo_check(monkeypatch, tmp_path):
    """契约钉死：run_codex_exec 必须带 --skip-git-repo-check（附录 X）。

    防回退：codex exec 默认拒绝非 git 目录运行，缺这个标志非 git 任务双审第一步
    就 rc=1 撞墙。无条件加，git 目录里无害。
    """
    captured = {}

    def fake_run(cmd, cwd, timeout_sec, stdin_input=None):
        captured["cmd"] = cmd
        from scheduler.agent_runner import AgentResult
        return AgentResult(True, 0, "", "", False)

    class FakeCfg:
        def agent_exec(self, agent):
            return "C:/fake/codex.exe"

        def agent_timeout(self, agent):
            return 600

    monkeypatch.setattr(agent_runner, "_run", fake_run)
    run_codex_exec("审一下这个产物", FakeCfg(), tmp_path)

    cmd = captured["cmd"]
    assert "--skip-git-repo-check" in cmd, "缺 --skip-git-repo-check，非 git 目录会被 codex 拒绝"
    assert cmd[0].endswith("codex.exe")
    assert cmd[1] == "exec"
    assert "-C" in cmd
    # codex 走命令行参数传 prompt（.exe 直传中文无损，非 stdin）
    assert cmd[-1] == "审一下这个产物"


# ── git 探测（V0.2：只探测，不再 auto_init）───────────────
def test_not_a_git_repo(tmp_path: Path):
    assert not git_utils.is_git_repo(tmp_path)


def test_git_utils_has_no_auto_init():
    # E8.14：废弃 ensure_git_ready / auto_init，确保不再存在
    assert not hasattr(git_utils, "ensure_git_ready")
