"""单实例锁 + 子进程台账 + 孤儿回收（V0.4 D2 + D7）。

事故依据（纪要附录 AC / V0.4 设计补充）：
- D2：19:09–19:31 多个启动入口互相抢任务、互相 taskkill，根因是没有任何机制
  阻止第二个实例启动。本模块在启动第一步获取单实例锁，第二个实例直接退出。
- D7：调度器崩溃/被强杀后，它拉起的 claude/codex 子进程变孤儿继续空转。
  本模块维护"本调度器拉起的子进程 PID 台账"（落盘到锁文件），正常退出 reap 干净，
  重启时清理上次遗留、且**可确证为自己拉起**的孤儿，绝不误杀 Hermes gateway 等无关进程。

设计要点：
- 主锁：原子创建 .orchestrator.lock（O_CREAT|O_EXCL），写 {pid, started_at, port, child_pids}。
- 陈旧锁：锁存在但 owner pid 已死 → 自动清理接管，并回收上次遗留的孤儿子进程。
- 防误杀：回收前用 psutil 核验该 pid 的 cmdline 命中 agent 可执行名；psutil 不可用时
  降级为"只杀台账内仍存活的 pid"（PID 复用是小概率，记日志）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from scheduler.logger import get_logger

log = get_logger()

try:
    import psutil  # 可选：用于进程身份核验，缺失时降级
except Exception:  # pragma: no cover - psutil 缺失路径
    psutil = None  # type: ignore


def _is_alive(pid: int) -> bool:
    """探活：进程是否存在。psutil 优先，否则 os.kill(pid,0) 兜底。"""
    if pid <= 0:
        return False
    if psutil is not None:
        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)  # 信号 0：只探测不发送
        return True
    except OSError:
        return False
    except Exception:
        return False


def _proc_matches_agent(pid: int, exec_names: set[str]) -> bool:
    """该 pid 是否是"调度器拉起的 Agent 子进程"（防误杀的身份核验）。

    用 psutil 读 cmdline，命中任一 agent 可执行名（claude/codex/hermes 等）才算。
    psutil 不可用时返回 False（调用方据此降级为"只认台账内存活 pid"）。
    """
    if psutil is None:
        return False
    try:
        proc = psutil.Process(pid)
        parts = [str(x).lower() for x in (proc.cmdline() or [])]
        blob = " ".join(parts)
        return any(name.lower() in blob for name in exec_names if name)
    except Exception:
        return False


def _kill_pid_tree(pid: int) -> None:
    """杀掉 pid 及其子进程树。Windows 用 taskkill /T，POSIX 用 psutil/os。"""
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
            )
        elif psutil is not None:
            proc = psutil.Process(pid)
            for child in proc.children(recursive=True):
                try:
                    child.kill()
                except Exception:
                    pass
            proc.kill()
        else:
            os.kill(pid, 9)
    except Exception as e:
        log.warning("回收子进程失败 pid=%s: %s", pid, e)


# ── D7 子进程台账：本调度器拉起的 Agent 子进程 PID ──────────────
# 内存集合 + 落盘到锁文件，供 atexit reap 与重启清孤儿用。
_child_pids: set[int] = set()
_lock_path: Optional[Path] = None
_exec_names: set[str] = set()


def register_child(pid: int) -> None:
    """登记一个本调度器拉起的子进程 PID（agent_runner 启动子进程后调用）。"""
    if pid and pid > 0:
        _child_pids.add(int(pid))
        _persist_children()


def unregister_child(pid: int) -> None:
    """注销已退出的子进程 PID（agent_runner communicate 返回后调用）。"""
    _child_pids.discard(int(pid))
    _persist_children()


def _persist_children() -> None:
    """把当前子进程台账写回锁文件（best-effort，失败不抛）。"""
    if _lock_path is None or not _lock_path.exists():
        return
    try:
        data = json.loads(_lock_path.read_text(encoding="utf-8"))
        data["child_pids"] = sorted(_child_pids)
        _lock_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:
        log.debug("写子进程台账失败: %s", e)


def reap_children() -> int:
    """杀光本调度器名下登记的子进程树（atexit/finally 兜底）。返回回收数。"""
    n = 0
    for pid in sorted(_child_pids):
        if _is_alive(pid):
            _kill_pid_tree(pid)
            n += 1
    if n:
        log.info("已回收本调度器名下子进程 %d 个", n)
    _child_pids.clear()
    return n


def _reclaim_orphans(child_pids: list[int], exec_names: set[str]) -> int:
    """清理上次遗留、且可确证为本调度器拉起的孤儿子进程（D7 防误杀核心）。

    判定：pid 仍存活 且（psutil 核验 cmdline 命中 agent 名 / psutil 不可用则只认存活台账 pid）。
    绝不碰不在台账内的进程，也不碰核验不通过的同 pid（防 PID 复用误杀）。
    """
    n = 0
    for pid in child_pids:
        if not _is_alive(pid):
            continue
        if psutil is not None and not _proc_matches_agent(pid, exec_names):
            # PID 已被复用成别的进程（如 Hermes gateway），核验不通过，绝不杀
            log.warning("陈旧台账 pid=%s 现已是无关进程，跳过不杀（防误杀）", pid)
            continue
        _kill_pid_tree(pid)
        n += 1
    if n:
        log.info("启动清理：回收上次遗留的孤儿子进程 %d 个", n)
    return n


class AlreadyRunning(Exception):
    """已有调度器实例在运行，第二个实例应据此退出。"""

    def __init__(self, pid: int, port: int):
        self.pid = pid
        self.port = port
        super().__init__(
            f"调度器已在运行 PID={pid}（控制台 http://127.0.0.1:{port}）"
        )


def acquire(lock_path: Path, port: int, exec_names: Optional[set[str]] = None) -> Path:
    """获取单实例锁（D2）。成功返回锁文件路径；已有实例运行则抛 AlreadyRunning。

    流程：
    1) 原子创建锁文件（O_CREAT|O_EXCL）。成功 → 持锁。
    2) 创建失败（已存在）→ 读锁内 owner pid：
       - owner 仍存活 → 抛 AlreadyRunning（第二个实例退出，绝不抢任务）。
       - owner 已死（陈旧锁）→ 清理上次遗留的孤儿子进程，删旧锁后重新接管。
    """
    global _lock_path, _exec_names
    _exec_names = exec_names or set()
    lock_path = Path(lock_path)

    for attempt in range(2):  # 至多一次"清陈旧锁后重试"
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            owner_pid, prev_children = _read_lock(lock_path)
            if owner_pid and _is_alive(owner_pid):
                raise AlreadyRunning(owner_pid, _read_lock_port(lock_path) or port)
            # 陈旧锁：owner 已死。先回收它遗留的孤儿，再删锁重试接管。
            log.warning("发现陈旧锁（owner PID=%s 已退出），自动清理接管", owner_pid)
            _reclaim_orphans(prev_children, _exec_names)
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass
            continue
        else:
            payload = {
                "pid": os.getpid(),
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "port": port,
                "child_pids": [],
            }
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            _lock_path = lock_path
            _child_pids.clear()
            log.info("已获取单实例锁 PID=%s -> %s", os.getpid(), lock_path)
            return lock_path
    # 两次都没拿到（极端竞态）：保守当作已有实例
    owner_pid, _ = _read_lock(lock_path)
    raise AlreadyRunning(owner_pid or -1, port)


def release() -> None:
    """释放单实例锁（finally/atexit）：先 reap 子进程，再删锁文件。"""
    reap_children()
    global _lock_path
    if _lock_path is not None:
        try:
            if _lock_path.exists():
                _lock_path.unlink()
                log.info("已释放单实例锁 -> %s", _lock_path)
        except OSError as e:
            log.warning("删除锁文件失败 %s: %s", _lock_path, e)
        _lock_path = None


def _read_lock(lock_path: Path) -> tuple[Optional[int], list[int]]:
    """读锁文件，返回 (owner_pid, child_pids)。读不出返回 (None, [])。"""
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        pid = data.get("pid")
        children = data.get("child_pids", []) or []
        return (int(pid) if pid else None, [int(x) for x in children])
    except Exception:
        return (None, [])


def _read_lock_port(lock_path: Path) -> Optional[int]:
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        p = data.get("port")
        return int(p) if p else None
    except Exception:
        return None
