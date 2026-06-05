"""git 探测：仅用于判断目标是否 git 仓库，供 review 模式 / prompt 措辞分流。

V0.2 协议变更（E8.6 / E8.14）：
- 双 review 统一走 `codex exec -C <dir>`（A 方案），不再依赖 `codex review --uncommitted`，
  因此不再需要「确保有未提交改动」这类 git 前提拦截。
- 禁止对非 git 任务自动 `git init`——废弃 V0.1 的 auto_init / ensure_git_ready。
- is_git_repo 由计划.md 声明并写入 STATUS；此处探测仅作校验/兜底用途。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from scheduler.logger import get_logger

log = get_logger()


def _run_git(args: list[str], cwd: Path, git_exec: str = "git") -> subprocess.CompletedProcess:
    return subprocess.run(
        [git_exec, *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def is_git_repo(project_path: Path, git_exec: str = "git") -> bool:
    """探测目标目录是否在 git 工作树内（不做任何写操作）。"""
    if not project_path.exists():
        return False
    try:
        r = _run_git(["rev-parse", "--is-inside-work-tree"], project_path, git_exec)
    except (FileNotFoundError, OSError) as e:
        log.warning("git 探测失败（git 不可用？）: %s", e)
        return False
    return r.returncode == 0 and r.stdout.strip() == "true"
