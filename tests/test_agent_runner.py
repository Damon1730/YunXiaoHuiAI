"""S2 测试：subprocess 硬超时 / 启动失败 / 正常退出；git 探测；命令拼装。"""

import sys
import time
from pathlib import Path

from scheduler.agent_runner import _run, _fill_template, run_claude, run_codex_exec
from scheduler import agent_runner
from scheduler import git_utils
from scheduler.config import Config, _load_dotenv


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


def test_run_watchdog_fires_when_communicate_hangs(monkeypatch):
    """D3 双保险：communicate 不返回时，独立看门狗在宽限期内强杀并返回 timeout。

    模拟本次 TASK-0003 事故的边界：子进程被外部杀掉后 communicate 永不返回。
    用 monkeypatch 把 proc.communicate 替换成"永久阻塞"，验证看门狗仍能让 _run
    在 timeout + grace 内脱身（error=timeout），主循环不被一棒卡死。
    """
    import scheduler.agent_runner as ar

    real_popen = ar.subprocess.Popen

    class HangingPopen:
        """包装真 Popen：进程真实存在（看门狗能 poll/kill），但 communicate 在
        子进程仍存活时阻塞，子进程一旦被杀（无论 proc.kill 还是外部 taskkill）即返回。"""

        def __init__(self, *a, **k):
            self._proc = real_popen(*a, **k)
            self.pid = self._proc.pid

        def communicate(self, input=None, timeout=None):
            # 无视 timeout：轮询底层进程，直到它被杀掉才放行（模拟 communicate 不自行超时）
            while self._proc.poll() is None:
                time.sleep(0.05)
            return ("", "")

        def poll(self):
            return self._proc.poll()

        def kill(self):
            self._proc.kill()

        @property
        def returncode(self):
            return self._proc.returncode

    monkeypatch.setattr(ar.subprocess, "Popen", HangingPopen)

    start = time.time()
    r = _run(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        None,
        timeout_sec=1,
        watchdog_grace_sec=2,  # 看门狗应在 ~3s 触发
    )
    elapsed = time.time() - start
    assert r.error == "timeout"
    assert r.timed_out
    assert elapsed < 20, f"看门狗未及时脱身，用了 {elapsed:.1f}s"


def test_run_registers_and_unregisters_child(monkeypatch):
    """D7：_run 启动子进程登记 PID、返回后注销，台账归零（不留孤儿）。"""
    import scheduler.agent_runner as ar
    from scheduler import single_instance as si

    registered = []
    unregistered = []
    monkeypatch.setattr(si, "register_child", lambda pid: registered.append(pid))
    monkeypatch.setattr(si, "unregister_child", lambda pid: unregistered.append(pid))

    r = _run([sys.executable, "-c", "print('ok')"], None, timeout_sec=30)
    assert r.ok
    assert len(registered) == 1
    assert registered == unregistered  # 登记的最终都注销了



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

    def fake_run(cmd, cwd, timeout_sec, stdin_input=None, env_overlay=None, watchdog_grace_sec=30):
        captured["cmd"] = cmd
        captured["stdin_input"] = stdin_input
        captured["env_overlay"] = env_overlay
        from scheduler.agent_runner import AgentResult
        return AgentResult(True, 0, "", "", False)

    class FakeCfg:
        def agent_exec(self, agent):
            return "C:/fake/claude.cmd"

        def agent_extra_args(self, agent):
            return ["--dangerously-skip-permissions"]

        def agent_timeout(self, agent):
            return 600

        agent_watchdog_grace_sec = 30

        def claude_env(self):
            return {}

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


# ── 认证身份注入（根因修复：覆盖父进程继承的 ANTHROPIC_*）──────────
def test_run_claude_injects_claude_env_overlay(monkeypatch):
    """契约钉死：run_claude 必须把 cfg.claude_env() 的结果作为 env_overlay 传给 _run。

    防回退：调度器被 Hermes 等父进程拉起时会继承麦冬 key，必须用调度器自己的
    ANTHROPIC_* 覆盖，否则 claude.cmd 用错认证而 403。
    """
    captured = {}

    def fake_run(cmd, cwd, timeout_sec, stdin_input=None, env_overlay=None, watchdog_grace_sec=30):
        captured["env_overlay"] = env_overlay
        from scheduler.agent_runner import AgentResult
        return AgentResult(True, 0, "", "", False)

    fake_overlay = {
        "ANTHROPIC_BASE_URL": "https://api.mdapi.vip",
        "ANTHROPIC_AUTH_TOKEN": "sk-test-token",
    }

    class FakeCfg:
        def agent_exec(self, agent):
            return "C:/fake/claude.cmd"

        def agent_extra_args(self, agent):
            return []

        def agent_timeout(self, agent):
            return 600

        agent_watchdog_grace_sec = 30

        def claude_env(self):
            return fake_overlay

    monkeypatch.setattr(agent_runner, "_run", fake_run)
    run_claude("任务正文", FakeCfg())
    assert captured["env_overlay"] == fake_overlay


def test_run_env_overlay_overrides_inherited_env(monkeypatch):
    """_run 的 env_overlay 必须覆盖父进程同名变量，并保留其余继承变量。

    用真实 subprocess 验证：子进程读 os.environ，确认被覆盖的值生效、未覆盖的仍在。
    """
    # 先在父进程里塞一个「错误」的继承值，模拟 Hermes 注入的麦冬 key
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "WRONG_INHERITED_TOKEN")
    monkeypatch.setenv("KEEP_ME", "inherited_value")

    reader = (
        "import os,sys;"
        "sys.stdout.write(os.environ.get('ANTHROPIC_AUTH_TOKEN','')+'|'"
        "+os.environ.get('KEEP_ME',''))"
    )
    r = _run(
        [sys.executable, "-c", reader],
        None,
        timeout_sec=30,
        env_overlay={"ANTHROPIC_AUTH_TOKEN": "CORRECT_TOKEN"},
    )
    assert r.ok
    # 覆盖生效（不是继承的 WRONG），且未覆盖的 KEEP_ME 仍被继承
    assert r.stdout.strip() == "CORRECT_TOKEN|inherited_value"


def test_run_without_env_overlay_inherits_only(monkeypatch):
    """不传 env_overlay 时纯继承父进程环境（向后兼容，不动既有行为）。"""
    monkeypatch.setenv("SOME_INHERITED", "yes")
    reader = "import os,sys;sys.stdout.write(os.environ.get('SOME_INHERITED',''))"
    r = _run([sys.executable, "-c", reader], None, timeout_sec=30)
    assert r.ok
    assert r.stdout.strip() == "yes"


def test_run_codex_exec_includes_skip_git_repo_check(monkeypatch, tmp_path):
    """契约钉死：run_codex_exec 必须带 --skip-git-repo-check（附录 X）。

    防回退：codex exec 默认拒绝非 git 目录运行，缺这个标志非 git 任务双审第一步
    就 rc=1 撞墙。无条件加，git 目录里无害。
    """
    captured = {}

    def fake_run(cmd, cwd, timeout_sec, stdin_input=None, env_overlay=None, watchdog_grace_sec=30):
        captured["cmd"] = cmd
        from scheduler.agent_runner import AgentResult
        return AgentResult(True, 0, "", "", False)

    class FakeCfg:
        def agent_exec(self, agent):
            return "C:/fake/codex.exe"

        def agent_timeout(self, agent):
            return 600

        agent_watchdog_grace_sec = 30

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


# ── claude_env：按 inject_env 列表从 .env 取值（认证身份固定）──────
def test_load_dotenv_parses_kv_skips_comments(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_text(
        "# 注释\n"
        "ANTHROPIC_BASE_URL=https://api.mdapi.vip\n"
        "\n"
        "ANTHROPIC_AUTH_TOKEN=sk-abc123\n"
        "QUOTED=\"with-quotes\"\n",
        encoding="utf-8",
    )
    d = _load_dotenv(p)
    assert d["ANTHROPIC_BASE_URL"] == "https://api.mdapi.vip"
    assert d["ANTHROPIC_AUTH_TOKEN"] == "sk-abc123"
    assert d["QUOTED"] == "with-quotes"


def test_load_dotenv_missing_file_returns_empty(tmp_path: Path):
    assert _load_dotenv(tmp_path / "nope.env") == {}


def test_claude_env_reads_only_declared_vars(tmp_path: Path, monkeypatch):
    """claude_env 只注入 inject_env 声明、且 .env 里有值的变量。"""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ANTHROPIC_BASE_URL=https://api.mdapi.vip\n"
        "ANTHROPIC_AUTH_TOKEN=sk-real\n"
        "UNDECLARED=should-not-appear\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("scheduler.config.ENV_PATH", env_file)
    cfg = Config(
        {"agents": {"claude": {"inject_env": ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "MISSING_VAR"]}}},
        tmp_path / "config.yaml",
    )
    overlay = cfg.claude_env()
    assert overlay == {
        "ANTHROPIC_BASE_URL": "https://api.mdapi.vip",
        "ANTHROPIC_AUTH_TOKEN": "sk-real",
    }
    # 声明了但 .env 没给值的 MISSING_VAR 不出现（不注入空串）
    assert "MISSING_VAR" not in overlay
    # .env 里有但没声明的 UNDECLARED 不出现
    assert "UNDECLARED" not in overlay


def test_claude_env_empty_when_no_inject_list(tmp_path: Path):
    """没配 inject_env 时返回空 dict（行为=不注入，纯继承）。"""
    cfg = Config({"agents": {"claude": {}}}, tmp_path / "config.yaml")
    assert cfg.claude_env() == {}
