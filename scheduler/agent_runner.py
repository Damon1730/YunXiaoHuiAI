"""Agent 调用层：subprocess 拉起 claude / codex / hermes，含硬超时 + 进程树清理。

依据（V0.2 冻结协议）：
- A10.3 硬超时：subprocess timeout 默认 600s 可配；超时杀进程 -> error=timeout。
- C2.2：非零退出码必须被当作失败（error=nonzero_exit），由 engine 转人工。
- E8.6 + A 方案：双 review 统一用 `codex exec -C <dir>`，让 Codex 自写 VERDICT，
  调度器捕获 stdout 落盘（不再用 codex review --uncommitted）。
- E8.7 + F2：Hermes tester review 命令写在 config.yaml，必须用 `-p tester`
  （`-z` 单次模式不读 tester_profile，会跑错 profile，已实测）。

落盘责任（E8.5）：
- claude -p（build/fix）：Agent 自写产物文件，engine 检查。
- codex exec / hermes 审查 / 设计：engine 捕获 stdout 写入当前 round 产物。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from scheduler.config import Config, ROOT_DIR
from scheduler.logger import get_logger
from scheduler import single_instance

_HEARTBEAT_PATH = ROOT_DIR / "heartbeat.json"


def _heartbeat_keepalive(done: threading.Event, interval: int = 20) -> None:
    """Agent 执行期间旁路刷新心跳，防止前端误判调度器已死。"""
    while not done.wait(interval):
        try:
            data = json.loads(_HEARTBEAT_PATH.read_text(encoding="utf-8"))
            data["ts"] = datetime.now().isoformat(timespec="seconds")
            tmp = _HEARTBEAT_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, _HEARTBEAT_PATH)
        except Exception:
            pass

log = get_logger()


@dataclass
class AgentResult:
    ok: bool
    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool
    error: Optional[str] = None      # 失败原因：timeout / launch_error / nonzero_exit ...


def _kill_tree(proc: subprocess.Popen) -> None:
    """杀掉进程及其子进程。Windows 用 taskkill /T，POSIX 用 kill。"""
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
            )
        else:
            proc.kill()
    except Exception as e:  # 兜底，杀进程失败不应再抛
        log.warning("杀进程失败 pid=%s: %s", proc.pid, e)


def _run(
    cmd: list[str],
    cwd: Optional[Path],
    timeout_sec: int,
    stdin_input: Optional[str] = None,
    env_overlay: Optional[dict[str, str]] = None,
    watchdog_grace_sec: int = 30,
) -> AgentResult:
    """统一的子进程执行：捕获输出、硬超时、超时杀进程树。

    stdin_input：若提供，则经管道喂给子进程的标准输入（utf-8 编码）。
    用于 Windows 下规避 `.cmd` 经 cmd.exe 传中文命令行参数被截断的问题
    （见会议纪要附录 U：claude.cmd -p "<中文>" 会坏，改 stdin 喂即解）。

    env_overlay：若提供，则在「继承当前进程环境」的基础上叠加这些键值并覆盖
    同名变量，再交给子进程（根因修复：覆盖父进程如 Hermes 注入的 ANTHROPIC_*，
    让 claude.cmd 始终用调度器自己的认证身份）。为 None 时行为不变，纯继承。

    watchdog_grace_sec（D3）：communicate(timeout) 之外的第二道保险。起一个独立的
    wall-clock 看门狗线程，到 timeout_sec + watchdog_grace_sec 仍未返回则强制杀进程树。
    根因：子进程被外部 taskkill 后，communicate 的 timeout 在这个边界不可靠（管道句柄
    仍开着、communicate 永不返回），主循环会被一棒卡死（本次 TASK-0003 8 分钟假死）。
    看门狗保证 _run 必在宽限期内脱身、主循环必恢复。
    """
    log.info("调用命令: %s (cwd=%s, timeout=%ss, stdin=%s, env_overlay=%s)",
             " ".join(cmd), cwd, timeout_sec,
             "是" if stdin_input is not None else "否",
             ",".join(sorted(env_overlay)) if env_overlay else "无")
    child_env = None
    if env_overlay:
        child_env = os.environ.copy()
        child_env.update(env_overlay)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.PIPE if stdin_input is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
    except (FileNotFoundError, OSError) as e:
        log.error("命令启动失败: %s", e)
        return AgentResult(False, None, "", str(e), False, error="launch_error")

    # D7：登记本调度器拉起的子进程 PID，崩溃/退出时可回收，不留孤儿。
    single_instance.register_child(proc.pid)

    # D3：独立 wall-clock 看门狗。communicate 在子进程被外部杀掉的边界可能永不返回，
    # 看门狗到「硬超时 + 宽限」仍见进程存活就强杀进程树，逼 communicate 脱身。
    watchdog_done = threading.Event()  # communicate 返回后置位，通知看门狗撤退
    watchdog_killed = threading.Event()  # 看门狗确实动手强杀了 -> 按 timeout 语义归类

    # 心跳保活：communicate 阻塞期间旁路刷新心跳，防前端误报调度器已死
    hb_done = threading.Event()
    hb = threading.Thread(target=_heartbeat_keepalive, args=(hb_done,),
                          daemon=True, name=f"hb-keepalive-{proc.pid}")
    hb.start()

    def _watchdog() -> None:
        deadline = timeout_sec + max(watchdog_grace_sec, 0)
        if watchdog_done.wait(deadline):
            return  # communicate 已返回，看门狗撤退
        if proc.poll() is None:
            log.error("看门狗触发：命令超过 %ss 仍未返回，强杀进程树 pid=%s",
                      deadline, proc.pid)
            watchdog_killed.set()
            _kill_tree(proc)

    wd = threading.Thread(target=_watchdog, daemon=True, name=f"watchdog-{proc.pid}")
    wd.start()

    # TODO: 长任务会阻塞 —— proc.communicate() 是同步阻塞调用，整个调度器主循环在此期间
    # 无法处理其他任务（答疑、心跳之外的新任务调度）。后续改进方向：将 Agent 调用改为
    # asyncio 子进程（asyncio.create_subprocess_exec + communicate()），让主循环可在
    # 等待期间处理其他 tick 事件，彻底解决单任务长耗时饿死其余任务的问题。
    try:
        try:
            stdout, stderr = proc.communicate(input=stdin_input, timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            log.error("命令超时 (%ss)，杀进程树 pid=%s", timeout_sec, proc.pid)
            _kill_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except Exception:
                stdout, stderr = "", ""
            return AgentResult(False, None, stdout, stderr, True, error="timeout")
        finally:
            watchdog_done.set()  # 通知看门狗撤退（communicate 已返回，无论正常还是超时）
            hb_done.set()        # 心跳保活线程撤退
    finally:
        single_instance.unregister_child(proc.pid)  # D7：子进程已了结，出台账

    # 看门狗强杀场景：communicate 因子进程被外部强杀而返回，按超时语义归类，
    # 而非 nonzero_exit —— 让 engine 的 RetryableFailure(timeout) 走对的重试/转人工路径。
    if watchdog_killed.is_set():
        log.error("命令被看门狗强杀（communicate 未自行超时返回）-> error=timeout")
        return AgentResult(False, None, stdout, stderr, True, error="timeout")

    rc = proc.returncode
    ok = rc == 0
    if not ok:
        log.warning("命令退出码非零: rc=%s", rc)
    return AgentResult(
        ok, rc, stdout, stderr, False, error=None if ok else "nonzero_exit"
    )


def _fill_template(template: list[str], prompt: str) -> list[str]:
    """把命令模板里的 {prompt} 占位符替换成实际 prompt（E8.7 配置化命令）。"""
    return [part.replace("{prompt}", prompt) for part in template]


# ── 三方调用入口 ────────────────────────────────────────
def run_claude(prompt: str, cfg: Config, cwd: Optional[Path] = None) -> AgentResult:
    """claude -p [extra_args]  非交互一次性执行（build / fix，自写产物）。

    prompt 经 stdin 管道喂入，不当命令行参数传。
    原因（会议纪要附录 U / U8 / V）：Windows 下 claude 入口是 .cmd，Python 调它必经
    cmd.exe，中文命令行参数在这一层会被截断/破坏，导致 Claude 收不到完整任务正文。
    改走 stdin（_run 的 stdin_input）完全绕开命令行参数，中文无损。Codex/Hermes
    走原生 .exe，不受影响，故只改这一条。回归测试钉死此契约，防回退。
    """
    cmd = [cfg.agent_exec("claude"), "-p", *cfg.agent_extra_args("claude")]
    return _run(cmd, cwd, cfg.agent_timeout("claude"),
                stdin_input=prompt, env_overlay=cfg.claude_env(),
                watchdog_grace_sec=cfg.agent_watchdog_grace_sec)


def run_codex_exec(prompt: str, cfg: Config, project_path: Path) -> AgentResult:
    """codex exec --skip-git-repo-check -C <项目目录> "<prompt>"  非交互执行。

    V0.2 用于 review（A 方案：git/非 git 统一）与设计稿。stdout 由 engine 落盘。

    --skip-git-repo-check（会议纪要附录 X）：`codex exec` 默认要求工作目录是
    git 受信目录，否则 rc=1 拒绝运行。非 git 目录（如桌面任务）会双审第一步即撞墙。
    无条件加此标志：非 git 目录解阻塞，git 目录里它是无操作（已实测 rc=0 无害），
    故不按 is_git 分支、统一加，少一处易错判的条件。回归测试钉死此契约。
    """
    cmd = [cfg.agent_exec("codex"), "exec", "--skip-git-repo-check",
           "-C", str(project_path), prompt]
    return _run(cmd, project_path, cfg.agent_timeout("codex"),
                watchdog_grace_sec=cfg.agent_watchdog_grace_sec)


def run_hermes_review(prompt: str, cfg: Config, cwd: Optional[Path] = None) -> AgentResult:
    """按 config 的 review_command 调 Hermes tester（F2：必须 -p tester）。

    缺省回退到 ["hermes", "-p", "tester", "-z", "{prompt}"]。stdout 由 engine 落盘。
    """
    template = cfg.get(
        "agents.hermes.review_command",
        ["hermes", "-p", "tester", "-z", "{prompt}"],
    )
    # 模板首元素若是裸 "hermes"，替换成配置的真实可执行路径
    template = list(template)
    if template and template[0] == "hermes":
        template[0] = cfg.agent_exec("hermes")
    cmd = _fill_template(template, prompt)
    return _run(cmd, cwd, cfg.agent_timeout("hermes"),
                watchdog_grace_sec=cfg.agent_watchdog_grace_sec)
